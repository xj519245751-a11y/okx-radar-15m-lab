"""Prospective quality research for the public 6-hour radar review shortlist.
No grade changes, trades, notifications or backfilled candidate observations.
"""
import argparse
import datetime as dt
import hashlib
import json
import statistics
from collections import defaultdict
from pathlib import Path
from radar_lab import GROUPS, HOURS, STEP, millis, iso, evaluate_event, write_json

HOUR = 3600000
DAY = 24 * HOUR
PERIOD = 6 * HOUR
OFFSET = 4 * HOUR  # Beijing 00/06/12/18 = UTC 16/22/04/10
COHORT_SCHEMA = "okx-quality-cohorts-v1"
RESULT_SCHEMA = "okx-quality-events-v1"
MAX_AGE = 45 * DAY
KINDS = ("A_sample", "B_priority", "B_comparison")

def read(path, default=None):
    p = Path(path)
    if not p.exists() and default is not None:
        return default
    return json.loads(p.read_text())

def cutoff_after(t):
    return ((t - OFFSET) // PERIOD + 1) * PERIOD + OFFSET

def stable_subset(rows, key, n):
    return sorted(rows, key=lambda x: hashlib.sha256(
        (key+"|"+x["symbol"]).encode()).hexdigest())[:n]

def capture(archive, digest, state, run_id):
    """Keep the latest completed eligible scheduled scan *before* each push slot.
    This is a proxy for the human-review report, not proof of actual delivery.
    """
    if archive.get("schema") != COHORT_SCHEMA:
        raise ValueError("quality archive schema invalid")
    if (digest.get("schema") != "okx-public-digest-v1" or digest.get("engine") != "V3.3"
            or digest.get("rule") != "strict-v3.3-liquidity"):
        raise ValueError("digest schema/engine mismatch")
    if digest["run_id"] != str(run_id) or state["last_run"] != str(run_id):
        return "not_current_scan"
    if digest["event"] != "schedule":
        return "not_scheduled"
    close = millis(digest["confirmed_close_15m_utc"])
    shot, finish = millis(digest["snapshot_utc"]), millis(digest["finished_utc"])
    if not close <= shot <= finish or state["last_bar"] != close:
        raise ValueError("digest/state time mismatch")
    cutoff = cutoff_after(finish)
    if cutoff-shot > 90*60000 or cutoff-close > 105*60000:
        return "outside_fresh_review_window"
    cache = archive["cohorts"]
    key = str(cutoff)
    prior = cache.get(key)
    if prior and millis(prior["finished_utc"]) >= finish:
        return "already_captured_or_older"
    if set(digest["groups"]) != set(GROUPS):
        raise ValueError("missing groups")
    rows, counts = [], {}
    for g, group in digest["groups"].items():
        A, B = group["A"], group["B"]
        if len(A) != group["verified_A_count"] or len(B) != group["verified_B_count"]:
            raise ValueError("verified count mismatch")
        if len({r["symbol"] for r in A+B}) != len(A+B):
            raise ValueError("duplicate or conflicting grade")
        if group["B_shortlist"] != [r["symbol"] for r in B[:3]]:
            raise ValueError("shortlist mismatch")
        selections = {
            "A_sample": stable_subset(A,key+"|"+g+"|A",12),
            "B_priority": B[:3],
            "B_comparison": stable_subset(B[3:],key+"|"+g+"|B",3),
        }
        counts[g] = {"verified_A":len(A),"verified_B":len(B),
                     "sampled_A":len(selections["A_sample"]),
                     "priority_B":len(selections["B_priority"]),
                     "comparison_B":len(selections["B_comparison"])}
        for kind, selected in selections.items():
            for r in selected:
                if (r["grade"] != ("A" if kind=="A_sample" else "B") or r["group"] != g
                        or r["liquidity_pass"] is not True or r["four_period_warmed"] is not True
                        or not r["symbol"].endswith("-USDT-SWAP")):
                    raise ValueError("selected candidate not verified")
                rows.append({"symbol":r["symbol"],"group":g,"kind":kind,
                             "quote_volume_24h":r["quote_volume_24h"]})
    cache[key] = {"cutoff_utc":iso(cutoff), "source_run":digest["run_id"],
                  "source_head_sha":digest["head_sha"], "finished_utc":digest["finished_utc"],
                  "snapshot_utc":digest["snapshot_utc"],"close_utc":digest["confirmed_close_15m_utc"],
                  "policy_revision":digest["policy_revision"],"counts":counts,"rows":rows}
    archive["cohorts"] = {k:v for k,v in cache.items() if int(k) >= cutoff-MAX_AGE}
    return "captured"

def collect_events(archive, results, now):
    if archive.get("schema") != COHORT_SCHEMA or results.get("schema") != RESULT_SCHEMA:
        raise ValueError("quality schema mismatch")
    events = results["events"]
    for k,c in sorted(archive["cohorts"].items()):
        cutoff = int(k)
        if cutoff > now or cutoff < now-MAX_AGE:
            continue
        if millis(c["finished_utc"]) >= cutoff or millis(c["cutoff_utc"]) != cutoff:
            raise ValueError("cohort has future evidence")
        # First 15m open strictly after scheduled review cutoff; not actual entry.
        start = cutoff + STEP
        for row in c["rows"]:
            group = row["group"]
            for hours in (1, HOURS[group.split("_")[0]]):
                eid = f'{k}|{row["symbol"]}|{group}|{hours}'
                e = {"event_id":eid,"symbol":row["symbol"],"group":group,
                     "kind":row["kind"],"policy_revision":c["policy_revision"],
                     "source_run":c["source_run"],"cutoff_utc":c["cutoff_utc"],
                     "direction":group.split("_")[1],"hours":hours,
                     "reference_open_utc":iso(start),"due_close_utc":iso(start+hours*HOUR),
                     "status":"pending"}
                if eid in events:
                    if any(events[eid][f]!=e[f] for f in ("source_run","kind","policy_revision","reference_open_utc")):
                        raise ValueError("frozen observation changed")
                else:
                    events[eid] = e
    results["events"] = {k:v for k,v in events.items() if millis(v["cutoff_utc"])>=now-MAX_AGE}

def mature(results, now, fetch, max_queries=120):
    """One historical request sequence per symbol/window; validate exact coverage for each horizon."""
    buckets=defaultdict(list)
    for e in results["events"].values():
        if (e["status"] in ("evaluated","missing_final") or millis(e["due_close_utc"])+120000>now
                or e.get("last_attempt_ms",0)>now-HOUR):
            continue
        buckets[(e["symbol"],millis(e["reference_open_utc"]))].append(e)
    completed = 0
    for (symbol, start), es in sorted(buckets.items(), key=lambda x:(x[0][1],x[0][0]))[:max_queries]:
        end=max(millis(e["due_close_utc"]) for e in es)
        try:
            rows=fetch(symbol,"15m",start,end)
            error=None
        except Exception as exc:
            rows=[];error=str(exc)
        for e in es:
            e["attempts"]=e.get("attempts",0)+1
            e["last_attempt_ms"]=now
            try:
                due=millis(e["due_close_utc"])
                if error:raise ValueError(error)
                e.update(evaluate_event(e,[row for row in rows if start<=int(row[0])<due]))
                e.pop("error",None)
                completed+=1
            except Exception as exc:
                e["status"]="missing_final" if e["attempts"]>=5 else "missing_retry"
                e["error"]=str(exc)[:160]
    return {"query_groups":min(len(buckets),max_queries),"deferred_query_groups":max(0,len(buckets)-max_queries),
            "new_evaluated":completed}

def statistics_for(events):
    # Exclude overlapping same-symbol/group/horizon windows across grade changes,
    # before separating by grade. Related contracts are still correlated.
    accepted=[]; end={}
    for e in sorted(events,key=lambda e:(e["reference_open_utc"],e["event_id"])):
        key=(e["symbol"],e["group"],e["hours"])
        start=millis(e["reference_open_utc"])
        if start>=end.get(key,0):
            end[key]=millis(e["due_close_utc"]); accepted.append(e)
    by=defaultdict(list)
    for e in accepted:
        by[(e["policy_revision"],e["group"],e["hours"],e["kind"])].append(e)
    out={}
    for (revision,group,hours,kind), es in sorted(by.items()):
        done=[e for e in es if e["status"]=="evaluated"]
        x=[e["directional_pct"] for e in done]
        out[f"r{revision}|{group}|{hours}h|{kind}"]={
            "nonoverlap_observations":len(es),"evaluated":len(done),
            "positive":sum(v>0 for v in x),"negative":sum(v<0 for v in x),"flat":sum(v==0 for v in x),
            "pending_or_missing":len(es)-len(done),"missing_final":sum(e["status"]=="missing_final" for e in es),
            "distinct_symbols":len({e["symbol"] for e in done}),
            "distinct_review_slots":len({e["cutoff_utc"] for e in done}),
            "direction_fraction_descriptive":sum(v>0 for v in x)/len(x) if x else None,
            "median_directional_pct":statistics.median(x) if x else None,
            "median_max_adverse_pct":statistics.median(e["max_adverse_pct"] for e in done) if x else None,
            "insufficient_sample":len(x)<30 or len({e["cutoff_utc"] for e in done})<10 or len(done)<0.8*len(es)}
    comparisons={}
    # Compare only within the same review slot and final policy revision; report
    # matched-slot averages rather than treating varying sample sizes as paired.
    paired=defaultdict(lambda:defaultdict(lambda:defaultdict(list)))
    for e in accepted:
        if e["kind"] in ("B_priority","B_comparison"):
            k=f'r{e["policy_revision"]}|{e["group"]}|{e["hours"]}h'
            paired[k][e["cutoff_utc"]][e["kind"]].append(e)
    for k, slots in sorted(paired.items()):
        diffs=[]; n_p=n_c=0
        for each in slots.values():
            p,c=each.get("B_priority",[]),each.get("B_comparison",[])
            if not p or not c or any(e["status"]!="evaluated" for e in p+c):
                continue
            diffs.append(sum(e["directional_pct"]>0 for e in p)/len(p)-
                         sum(e["directional_pct"]>0 for e in c)/len(c))
            n_p+=len(p);n_c+=len(c)
        ready=len(diffs)>=10 and n_p>=30 and n_c>=30
        comparisons[k]={"matched_complete_slots":len(diffs),"priority_n":n_p,"comparison_n":n_c,
            "status":"descriptive_only_requires_independent_validation" if ready else "insufficient_sample",
            "matched_slot_mean_difference_percentage_points":100*statistics.mean(diffs) if ready else None}
    return out, comparisons, len(events)-len(accepted)

def health(state, archive, now):
    most_recent=now//STEP*STEP-STEP # exclude current still-running slot
    expected=set(range(most_recent-95*STEP,most_recent+STEP,STEP))
    actual={millis(c["slot"]) for c in state["cycles"]}&expected
    last=state.get("last_bar")
    last_cutoff=cutoff_after(now)-PERIOD
    slots={str(last_cutoff-i*PERIOD) for i in range(4)}
    captures=slots&set(archive["cohorts"])
    return {"expected_15m_slots_last_24h":96,"observed_15m_slots":len(actual),
            "missing_15m_slots":96-len(actual),"coverage_fraction":len(actual)/96,
            "latest_confirmed_close_utc":iso(last) if last is not None else None,
            "latest_scan_age_minutes":round((now-last)/60000,1) if last is not None else None,
            "status":"stale_or_missing" if last is None or now-last>105*60000 else "recent_scan",
            "expected_review_slots_last_24h":4,"captured_review_slots":len(captures),
            "missing_review_slots":4-len(captures)}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("capture","review"))
    p.add_argument("--run-id",required=True)
    p.add_argument("--source",default="state-repo")
    p.add_argument("--output",default="quality-repo")
    a=p.parse_args()
    source=Path(a.source); archive_path=source/"quality-cohorts.json"
    archive=read(archive_path,{"schema":COHORT_SCHEMA,"cohorts":{}})
    state=read(source/"state.json")
    if a.mode=="capture":
        result=capture(archive,read(source/"latest-digest.json"),state,a.run_id)
        if result=="captured":write_json(archive_path,archive)
        print("QUALITY_CAPTURE",json.dumps({"status":result,"run_id":a.run_id,"cohorts":len(archive["cohorts"])}),flush=True)
        return
    from okx_radar_engine import historical_rows
    out=Path(a.output); events_path=out/"quality-events.json"
    results=read(events_path,{"schema":RESULT_SCHEMA,"events":{}})
    now=int(dt.datetime.now(dt.timezone.utc).timestamp()*1000)
    collect_events(archive,results,now)
    work=mature(results,now,historical_rows)
    stats,comparisons,excluded=statistics_for(list(results["events"].values()))
    report={"schema":"okx-quality-report-v1","run_id":a.run_id,"as_of_utc":iso(now),
            "health":health(state,archive,now),"maturity":work,
            "cohorts":len(archive["cohorts"]),"events":len(results["events"]),
            "overlap_excluded":excluded,"descriptive_stats":stats,"ranking_comparison":comparisons,
            "limits":"prospective sample of latest valid scheduled scans before review slots, not proof of GPT delivery; max 12 A, top 3 B and deterministic sample of up to 3 remaining B per group; one-hour and 6/24/72-hour group horizons; 45-day rolling observation; no cost/funding/slippage or actual trading; cross-symbol correlation and selection bias; no automatic grade or ranking changes; missing data unknown"}
    write_json(events_path,results);write_json(out/"quality-report.json",report)
    print("QUALITY_REVIEW",json.dumps({k:v for k,v in report.items() if k not in ("descriptive_stats","ranking_comparison")}),flush=True)
    print("QUALITY_STATS",json.dumps({"descriptive_stats":stats,"ranking_comparison":comparisons}),flush=True)

if __name__=="__main__":
    main()
