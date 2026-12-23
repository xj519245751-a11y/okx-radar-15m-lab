"""Aggregate completed matrix logs with no artifact storage. Read-only GitHub token."""
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from replay90_opt import PROTOCOL, CANDIDATES, STRATEGIES
ROOT=Path(__file__).parent
HORIZONS=("long","medium","short")
DIRECTIONS=("up","down")
def metrics(rows,s,strategy,h,d):
    k=f"{s}:{strategy}:{h}:{d}"
    values=[r["stats"][k] for r in rows if k in r["stats"]]
    n=sum(v["n"] for v in values)
    pos=sum(v["positive"] for v in values)
    days={day for v in values for day in v["days"]}
    return {"raw":sum(r["counts"].get("raw:"+k,0) for r in rows),
        "n":n,"positive":pos,"negative":sum(v["negative"] for v in values),
        "flat":sum(v["flat"] for v in values),"direction_pct":100*pos/n if n else None,
        "avg_directional_pct":sum(v["sum_directional_pct"] for v in values)/n if n else None,
        "avg_adverse_pct":sum(v["sum_adverse_pct"] for v in values)/n if n else None,
        "coins":len(values),"calendar_days":len(days),
        "largest_coin_share":max(v["n"] for v in values)/n if n else None}
def gate(m,b,grade_b):
    out=[]
    if m["n"]<30: out.append("n<30")
    if m["coins"]<10: out.append("coins<10")
    if m["calendar_days"]<8: out.append("calendar_days<8")
    if m["largest_coin_share"] is None or m["largest_coin_share"]>0.20: out.append("coin_concentration")
    if m["direction_pct"] is None or m["direction_pct"]<55: out.append("hit<55%")
    if m["direction_pct"] is None or b["direction_pct"] is None or m["direction_pct"]<b["direction_pct"]+5: out.append("lift_vs_unconditional<5pp")
    if m["direction_pct"] is None or grade_b is None or m["direction_pct"]<grade_b+3: out.append("lift_vs_B<3pp")
    if m["avg_directional_pct"] is None or m["avg_directional_pct"]<=0: out.append("mean_directional<=0")
    if m["avg_adverse_pct"] is None or b["avg_adverse_pct"] is None or m["avg_adverse_pct"]<b["avg_adverse_pct"]: out.append("mean_adverse_worse_than_unconditional")
    return out
def aggregate(rows,baseline):
    expect={r["symbol"]:r for r in baseline["coverage"]}
    if len(rows)!=len(expect) or set(r["symbol"] for r in rows)!=set(expect):
        raise ValueError("matrix missing or duplicated symbols")
    if not all(r["baseline_reproduced"] and r["protocol"]==PROTOCOL and r["quote_status"]=="UNVERIFIED" and not r["full_v33"] for r in rows):
        raise ValueError("inconsistent experiment result")
    for r in rows:
        for k in ("windows","evaluated","below_volume","missing_warmup"):
            if r["counts"].get(k,0)!=expect[r["symbol"]][k]:
                raise ValueError("coverage mismatch")
    results={}
    for h in HORIZONS:
        for d in DIRECTIONS:
            key=f"{h}:{d}"
            phases=[]
            for s in range(3):
                ms={strategy:metrics(rows,s,strategy,h,d) for strategy in STRATEGIES}
                original=baseline["stats"].get(f"{s}:candle_proxy:{h}:{d}:A",{})
                raw=baseline["counts"].get(f"raw:{s}:candle_proxy:{h}:{d}:A",0)
                strict=ms["strict_proxy_A"]
                if strict["n"]!=original.get("n",0) or strict["positive"]!=original.get("positive",0) or strict["raw"]!=raw:
                    raise ValueError("baseline phase mismatch "+key)
                grades={}
                for g in ("A","B","C"):
                    old=baseline["stats"].get(f"{s}:candle_proxy:{h}:{d}:{g}",{})
                    n=old.get("n",0)
                    grades[g]={"n":n,"positive":old.get("positive",0),"direction_pct":100*old["positive"]/n if n else None}
                reasons={}
                prefix=f"reason:{s}:{h}:{d}:"
                for r in rows:
                    for k,v in r["counts"].items():
                        if k.startswith(prefix):reasons[k[len(prefix):]]=reasons.get(k[len(prefix):],0)+v
                phases.append({"phase":s,"metrics":ms,"baseline_grades":grades,
                    "gate_failures":{name:gate(ms[name],ms["unconditional"],grades["B"]["direction_pct"]) for name in CANDIDATES},
                    "top_original_B_reasons":sorted(reasons.items(),key=lambda x:-x[1])[:10]})
            decisions={}
            for name in CANDIDATES:
                train_val=all(not p["gate_failures"][name] for p in phases[:2])
                historical_test=train_val and not phases[2]["gate_failures"][name]
                decisions[name]={"passes_train_and_validation":train_val,"passes_retrospective_test":historical_test,
                    "live_promotion":False}
            results[key]={"phases":phases,"decisions":decisions}
    return {"protocol":PROTOCOL,"source_run":baseline["source_run"],"symbols":len(rows),
        "quote_status":"UNVERIFIED","full_v33":False,"historical_test_previously_seen":True,
        "selection":"fixed active cohort; descriptive, correlated observations; no cost or true independent test",
        "groups":results,"any_live_promotion":False}
def gh_get(path):
    # Do not forward the workflow token when GitHub redirects to log storage.
    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            new=super().redirect_request(req,fp,code,msg,headers,newurl)
            if new is not None and not newurl.startswith("https://api.github.com/"):
                new.remove_header("Authorization")
            return new
    opener=urllib.request.build_opener(SafeRedirect())
    req=urllib.request.Request("https://api.github.com/"+path,
        headers={"Authorization":"Bearer "+os.environ["GH_TOKEN"],"Accept":"application/vnd.github+json","User-Agent":"okx-public-research"})
    for attempt in range(5):
        try:
            with opener.open(req,timeout=60) as resp:return resp.read().decode("utf-8")
        except Exception:
            if attempt==4:raise
            time.sleep(2**attempt)
def selftest():
    good={"n":40,"coins":15,"calendar_days":10,"largest_coin_share":.1,"direction_pct":60,"avg_directional_pct":1,"avg_adverse_pct":-2}
    base={"direction_pct":50,"avg_adverse_pct":-3}
    assert gate(good,base,50)==[]
    assert "n<30" in gate({**good,"n":0},base,50)
    assert "lift_vs_B<3pp" in gate(good,base,59)
    assert "mean_adverse_worse_than_unconditional" in gate({**good,"avg_adverse_pct":-4},base,50)
    print("OPT90_AGG_SELFTEST passed",flush=True)
if __name__=="__main__":
    selftest()
    if sys.argv[1:]==["--selftest"]:sys.exit(0)
    repo=os.environ["GITHUB_REPOSITORY"];run=os.environ["GITHUB_RUN_ID"]
    path=f"repos/{repo}/actions/runs/{run}/jobs?per_page=100"
    jobs=json.loads(gh_get(path))["jobs"]
    jobs=[j for j in jobs if j["name"].startswith("replay (")]
    if len(jobs)!=50 or any(j["conclusion"]!="success" for j in jobs):
        raise ValueError("expected 50 successful replay jobs")
    rows=[]
    for j in jobs:
        path=f"repos/{repo}/actions/jobs/{j['id']}/logs"
        found=[]
        for retry in range(4):
            log=gh_get(path)
            found=[line.split("OPT90_RESULT ",1)[1] for line in log.splitlines() if re.search(r"OPT90_RESULT \{",line)]
            if len(found)==1:break
            time.sleep(2**retry)
        if len(found)!=1:raise ValueError("missing or duplicate OPT90_RESULT "+j["name"])
        rows.append(json.loads(found[0]))
    baseline=json.loads((ROOT/"replay90-baseline-summary.json").read_text())
    result=aggregate(rows,baseline)
    print("OPT90_SUMMARY",json.dumps(result,allow_nan=False,separators=(",",":")),flush=True)
    for group,data in result["groups"].items():
        print("OPT90_DECISION",json.dumps({"group":group,"decisions":data["decisions"]},separators=(",",":")),flush=True)
