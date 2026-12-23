"""Replicate the existing tightly bounded weekly policy check in the independent lab only."""
import argparse,datetime as dt,json
from pathlib import Path
import okx_radar_engine as e
from radar_lab import millis, write_json

def prepare(run_id):
    return {"mode":"evolution_backtest","bar":"4H","signal":"all","min_quote_volume":1000000,
        "volume_bar":"15m","hist_count":3,"deep_limit":0,"backtest_days":60,
        "symbols":sorted(e.EVO_COHORT),"request_id":"lab-weekly-"+str(run_id)}

def check(report, policy, request):
    d=report.get("evolution",{})
    if d.get("engine")!="V3.5-evolution" or d.get("config")!=request or d.get("before_policy")!=policy:
        raise ValueError("weekly engine/request/policy mismatch")
    if set(d.get("required_cohort",[]))!=e.EVO_COHORT or d.get("quote_status")!="UNVERIFIED" or d.get("full_live_v33_validation") is not False:
        raise ValueError("weekly cohort or quote limitations mismatch")
    if d.get("successful_symbols")!=12 or d.get("failed_symbols")!=0 or not d.get("complete") or report.get("missing_history_windows")!=0:
        return policy,"incomplete; no policy changes"
    if not d.get("fresh_epoch"):return policy,"already evaluated epoch; no policy changes"
    last=policy["last_epoch_end"]
    s1=millis(d["validation1_start_utc"]);s2=millis(d["validation2_start_utc"]);end=millis(d["epoch_end_utc"])
    start=millis(d["window_start_utc"]);day=86400000
    if (s1-start,s2-s1,end-s2)!=(32*day,14*day,14*day) or (last and millis(last)>s1):
        raise ValueError("invalid or overlapping historical epoch")
    if set(d["groups"])!=set(e.BT_GROUPS):raise ValueError("missing weekly groups")
    groups={g:list(v) for g,v in policy["groups"].items()};promoted=False
    for g,v in d["groups"].items():
        old=groups.get(g,[])
        if v.get("champion_filters")!=old:raise ValueError("champion filter mismatch")
        if not v.get("promote"):continue
        f=v.get("selected")
        if (not isinstance(f,list) or len(f)!=len(old)+1 or f[:len(old)]!=old
            or len(set(f))!=len(f) or any(x not in e.EVO_FILTERS for x in f)):
            raise ValueError("filter must extend existing policy by one allowed condition")
        bs=v.get("champion");cs=v.get("challenger")
        if (not isinstance(bs,list) or not isinstance(cs,list) or len(bs)!=3 or len(cs)!=3
            or v.get("checks")!=[True,True,True] or not all(e.evo_gate(b,c) for b,c in zip(bs,cs))):
            raise ValueError("three-phase gate failed")
        groups[g]=f;promoted=True
    expected={"schema":e.EVO_SCHEMA,"revision":policy["revision"]+int(promoted),"groups":groups,"last_epoch_end":d["epoch_end_utc"]}
    if d.get("next_policy")!=expected or bool(d.get("promotion"))!=promoted or not d.get("checkpoint_changed"):
        raise ValueError("computed policy decision mismatch")
    return expected,"lab-only extra A filter" if promoted else "no promotion; fresh checkpoint recorded"

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--run-id",required=True);p.add_argument("--head-sha",default="")
    p.add_argument("--prepare",action="store_true");p.add_argument("--state-dir",default="state-repo")
    a=p.parse_args();cfg=prepare(a.run_id);state=Path(a.state_dir);pfile=state/"policy.json"
    if a.prepare:
        if pfile.exists():
            Path("okx-radar-policy.json").write_text(pfile.read_text())
        e.read_evo_policy()
        write_json("okx-radar-request.json",cfg);return
    policy=e.read_evo_policy()
    if pfile.exists() and json.loads(pfile.read_text())!=policy:raise ValueError("state policy changed since start")
    report=json.loads(Path("radar-result.json").read_text())
    next_policy,note=check(report,policy,cfg)
    d=report["evolution"]
    result={"schema":"okx-lab-weekly-v1","run_id":a.run_id,"head_sha":a.head_sha,
        "status":note,"policy_changed":next_policy!=policy,"before_policy":policy,"after_policy":next_policy,
        "decision":d,"finished_utc":dt.datetime.now(dt.timezone.utc).isoformat(),
        "limits":"research only; historic quote status unverified; cannot broaden A; no production writes, fees, trading, or guarantee"}
    if next_policy!=policy or not pfile.exists():write_json(pfile,next_policy)
    write_json(state/"weekly-evolution.json",result)
    print("LAB_WEEKLY_SUMMARY",json.dumps(result,allow_nan=False),flush=True)

if __name__=="__main__":main()
