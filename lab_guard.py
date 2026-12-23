"""Pre-review backup check. Never promotes a candidate or recreates past scans."""
import argparse
import datetime as dt
import json
import os
import re
import urllib.request
from pathlib import Path
from radar_lab import GROUPS, STEP, millis, iso

BACKUP_CRON = "25,45 3,9,15,21 * * *"
PRIMARY_CRON = "3,18,33,48 * * * *"
MAX_SNAPSHOT_AGE = 25 * 60_000
MAX_CLOSE_AGE = 40 * 60_000
REPO = "xj519245751-a11y/okx-radar-15m-lab"
PATH = ".github/workflows/radar-15m.yml"

def check_digest(d, s, now):
    """Return a reason to run the scanner or None if ready for run provenance check."""
    if d.get("event") != "schedule":
        return "prior_digest_not_scheduled"
    if (d.get("schema"),d.get("engine"),d.get("rule")) != (
        "okx-public-digest-v1","V3.3","strict-v3.3-liquidity"):
        return "schema_or_engine_mismatch"
    rid=d["run_id"]
    if not isinstance(rid,str) or not re.fullmatch(r"[0-9]+",rid):
        return "invalid_run_id"
    if not re.fullmatch(r"[0-9a-f]{40}",d["head_sha"]):
        return "invalid_source_sha"
    if d["request_id"] != "lab-auto-"+rid:
        return "request_mismatch"
    close=millis(d["confirmed_close_15m_utc"])
    shot,finished=millis(d["snapshot_utc"]),millis(d["finished_utc"])
    if not close==shot//STEP*STEP or not close<=shot<=finished<=now:
        return "invalid_or_future_timestamps"
    if now-shot>MAX_SNAPSHOT_AGE or now-close>MAX_CLOSE_AGE:
        return "stale_digest"
    if (millis(d["volume_end_utc"])!=close or
            millis(d["volume_start_utc"])!=close-24*3600000):
        return "wrong_volume_window"
    if s.get("schema")!="radar-lab-state-v1" or s["last_run"]!=rid or s["last_bar"]!=close:
        return "state_mismatch"
    cycle=s["cycles"][-1]
    if cycle["run_id"]!=rid or millis(cycle["slot"])!=close:
        return "cycle_mismatch"
    cov=d["coverage"]
    eligible=cov["volume_eligible"]; complete=cov["four_period_complete"]
    # Extra safety for deciding to skip a retry; does not change A/B rules.
    if (cov["unknown_category"]!=0 or cov["volume_missing"]!=0 or eligible<=0
            or not 0<=complete<=eligible or complete*100<eligible*95):
        return "coverage_below_backup_gate"
    if set(d["groups"])!=set(GROUPS) or set(cycle["final_groups"])!=set(GROUPS):
        return "group_mismatch"
    for g,v in d["groups"].items():
        if ({grade:v[grade+"_count"] for grade in ("A","B","C")}!=cycle["final_groups"][g]
                or sum(v[x+"_count"] for x in ("A","B","C"))!=eligible):
            return "summary_count_mismatch"
        if (len(v["A"])!=v["verified_A_count"] or v["verified_A_count"]!=v["A_count"]
                or len(v["B"])!=v["verified_B_count"] or v["verified_B_count"]>v["B_count"]
                or [r["symbol"] for r in v["B"][:3]]!=v["B_shortlist"]):
            return "verified_candidate_mismatch"
    return None

def assess(d,s,now,fetch_run):
    """Errors mean recovery scan, not permission to suppress it."""
    try:
        reason=check_digest(d,s,now)
    except Exception:
        reason="missing_or_malformed_digest_state"
    if reason:
        return {"decision":"run_recovery","reason":reason}
    rid=d["run_id"]
    try:
        run=fetch_run(rid)
        valid=(str(run.get("id"))==rid and run.get("head_sha")==d["head_sha"]
               and run.get("event")=="schedule" and run.get("head_branch")=="main"
               and run.get("path")==PATH and run.get("status")=="completed"
               and run.get("conclusion")=="success"
               and millis(run["updated_at"])<=now)
    except Exception:
        return {"decision":"run_recovery","reason":"source_run_lookup_failed","source_run":rid}
    if not valid:
        return {"decision":"run_recovery","reason":"source_run_not_verified_success","source_run":rid}
    return {"decision":"skip_fresh","reason":"verified_recent_scheduled_scan",
            "source_run":rid,"snapshot_utc":d["snapshot_utc"],
            "confirmed_close_15m_utc":d["confirmed_close_15m_utc"]}

def source_run(rid):
    if os.environ.get("GITHUB_REPOSITORY")!=REPO or not re.fullmatch(r"[0-9]+",rid):
        raise ValueError("unexpected repository or run")
    token=os.environ.get("GH_TOKEN")
    if not token:
        raise ValueError("missing read permission")
    req=urllib.request.Request(
        "https://api.github.com/repos/"+REPO+"/actions/runs/"+rid,
        headers={"Accept":"application/vnd.github+json","Authorization":"Bearer "+token,
                 "X-GitHub-Api-Version":"2022-11-28","User-Agent":"okx-independent-backup"})
    with urllib.request.urlopen(req,timeout=10) as response:
        return json.load(response)

def read_optional(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError,ValueError):
        return {}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--source",default="state-repo")
    p.add_argument("--now-ms",type=int,default=None) # synthetic unit/local checks only
    a=p.parse_args()
    now=a.now_ms if a.now_ms is not None else int(dt.datetime.now(dt.timezone.utc).timestamp()*1000)
    event=os.environ.get("GITHUB_EVENT_NAME","")
    payload=read_optional(os.environ.get("GITHUB_EVENT_PATH",""))
    cron=payload.get("schedule")
    d=read_optional(Path(a.source)/"latest-digest.json")
    s=read_optional(Path(a.source)/"state.json")
    result={"run_id":os.environ.get("GITHUB_RUN_ID"),"at_utc":iso(now),
            "event":event,"schedule":cron}
    if event=="schedule" and cron==BACKUP_CRON:
        result.update(assess(d,s,now,source_run))
        run_scan=result["decision"]!="skip_fresh"
    else:
        result.update({"decision":"run_primary","reason":"normal_scan_or_acceptance"})
        run_scan=True
        # The push acceptance records what the backup would decide on real state.
        # It never impersonates a scheduled recovery or suppresses the regular scan.
        if event=="push":
            result["acceptance_probe"]=assess(d,s,now,source_run)
    print("RADAR_GUARD",json.dumps(result,allow_nan=False),flush=True)
    with open(os.environ["GITHUB_OUTPUT"],"a") as out:
        out.write("run_scan="+str(run_scan).lower()+"\n")

if __name__=="__main__":
    main()
