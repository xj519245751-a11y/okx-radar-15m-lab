"""Public-market A/B screening report, not a trade decision or alert delivery."""
import argparse, json, math
from pathlib import Path
from radar_lab import BARS, GROUPS, STEP, millis, iso, finite_number, validate_report, write_json

def build_digest(report, state, run_id, head_sha, event):
    slot, snapshot, finish, index, usable=validate_report(report,"lab-auto-"+str(run_id))
    if state.get("last_run")!=str(run_id) or state.get("last_bar")!=slot:
        raise ValueError("state did not persist this scan (duplicate/stale may not replace latest digest)")
    if not state.get("cycles") or state["cycles"][-1]["run_id"]!=str(run_id):
        raise ValueError("latest state cycle mismatch")
    cycle=state["cycles"][-1]
    if cycle["final_groups"]!=report["groups"]:raise ValueError("state counts mismatch")
    groups={g:{"A":[],"B":[],"A_count":report["groups"][g]["A"],
        "B_count":report["groups"][g]["B"],"C_count":report["groups"][g]["C"]} for g in GROUPS}
    for key,grade in usable.items():
        if grade not in ("A","B"):continue
        symbol,g=key.split("|")
        row=index[symbol]; det=row["multi_timeframe"]; q=row["liquidity_quality"]; vol=row["volume24"]
        if (finite_number(vol["quote_usdt"])<1000000 or finite_number(row["last"])<=0
            or abs(millis(row["ticker_utc"])-snapshot)>120000
            or millis(vol["end_utc"])!=slot or millis(vol["start_utc"])!=slot-86400000
            or q.get("rule")!=report["rule"]):
            if grade=="A":raise ValueError("A evidence failed digest checks")
            continue
        ev={"symbol":symbol,"group":g,"grade":grade,"quote":row["last"],"ticker_utc":row["ticker_utc"],
            "quote_volume_24h":vol["quote_usdt"],"spread_bps":q.get("quote_spread_bps"),
            "trends":{b:det[b].get("trend") for b in BARS},
            "closed":{b:det[b].get("confirmed_close_utc") for b in BARS},
            "macd_hist_x2":{b:(det[b].get("histogram_x2") or [None])[-1] for b in BARS},
            "relative_notional_15m":det["15m"].get("quote_volume_ratio_to_prior20_median"),
            "rsi14_15m":det["15m"].get("rsi14"),"support_20_15m":det["15m"].get("support_20"),
            "resistance_20_15m":det["15m"].get("resistance_20"),
            "reasons":row["groups"][g].get("reasons",[]),
            "liquidity_pass":True,"four_period_warmed":True}
        groups[g][grade].append(ev)
    for g,v in groups.items():
        want="bullish" if g.endswith("_up") else "bearish"
        opp="bearish" if want=="bullish" else "bullish"
        def ranking(row):
            return (sum(x==opp for x in row["trends"].values()),len(row["reasons"]),
                -sum(x==want for x in row["trends"].values()),-row["quote_volume_24h"],row["symbol"])
        for grade in ("A","B"):v[grade].sort(key=ranking)
        v["verified_A_count"]=len(v["A"]);v["verified_B_count"]=len(v["B"])
        v["B_shortlist"]=[a["symbol"] for a in v["B"][:3]]
        if v["verified_A_count"]!=v["A_count"]:raise ValueError("not all A candidates verified")
    cover={k:report.get(k) for k in ("live_contracts","target_count","crypto_count","excluded_non_crypto",
        "unknown_category","volume_eligible","volume_below","volume_missing","four_period_complete",
        "four_period_warmed","detail_missing","liquidity_tiers")}
    return {"schema":"okx-public-digest-v1","run_id":str(run_id),"head_sha":head_sha,"event":event,
        "request_id":report["config"]["request_id"],"engine":report["engine"],"rule":report["rule"],
        "policy_revision":report.get("policy_revision",0),"snapshot_utc":iso(snapshot),"finished_utc":iso(finish),
        "confirmed_close_15m_utc":iso(slot),"volume_start_utc":iso(slot-86400000),"volume_end_utc":iso(slot),
        "coverage":cover,"groups":groups,"gap_slots_before":cycle["missing_slots_since_prior"],
        "errors":report.get("errors",[]),"ranking":"fewer opposing structures, fewer unresolved reasons, more aligned structures, higher quote turnover; review ordering only, not a grade change or predicted probability",
        "limits":"public quote snapshot; no orders or private plans; A/B are research labels; B needs manual confirmation; C excluded; stale and missing scans are not fresh opportunities"}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--run-id",required=True);p.add_argument("--head-sha",required=True);p.add_argument("--event",required=True)
    p.add_argument("--state",default="state-repo/state.json");p.add_argument("--report",default="radar-result.json")
    p.add_argument("--output",default="state-repo/latest-digest.json")
    a=p.parse_args()
    state=json.loads(Path(a.state).read_text());report=json.loads(Path(a.report).read_text())
    if state.get("last_run")!=a.run_id:
        print("LAB_DIGEST_SKIPPED duplicate/stale; retained previous snapshot",flush=True);return
    d=build_digest(report,state,a.run_id,a.head_sha,a.event)
    write_json(a.output,d)
    print("LAB_DIGEST_SUMMARY",json.dumps({k:v for k,v in d.items() if k not in ("groups","errors")}|
        {"groups":{g:{k:v[k] for k in ("A_count","B_count","C_count","verified_A_count","verified_B_count","B_shortlist")} for g,v in d["groups"].items()}},allow_nan=False),flush=True)

if __name__=="__main__":main()
