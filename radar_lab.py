"""Shadow scanner state and forward direction research. Public data only, no orders.

The copied live engine is unchanged. This module accepts its completed report and
only records final A research events. A fresh exact close, comparison baseline, and
persistent state are required; missing evidence never becomes a new signal.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import statistics
from pathlib import Path

STEP = 900_000
HOURS = {"short": 6, "medium": 24, "long": 72}
GROUPS = tuple(f"{h}_{d}" for h in HOURS for d in ("up", "down"))
BARS = ("1D", "4H", "1H", "15m")
SCHEMA = "radar-lab-state-v1"


def millis(value):
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("timestamp lacks timezone")
    return int(stamp.timestamp() * 1000)


def iso(value):
    return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc).isoformat()


def finite_number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("nonfinite value")
    return value


def initial_state():
    return {"schema": SCHEMA, "last_bar": None, "last_run": None,
            "previous": {}, "active": {}, "seen": {}, "events": [], "cycles": []}


def prepare_request(path, run_id):
    cfg = {"mode": "multi", "bar": "4H", "signal": "all", "min_quote_volume": 1000000,
           "volume_bar": "15m", "hist_count": 3, "deep_limit": 0, "symbols": [],
           "request_id": "lab-auto-" + str(run_id)}
    Path(path).write_text(json.dumps(cfg, separators=(",", ":")) + "\n")
    return cfg


def validate_report(report, expected_request):
    if report.get("engine") != "V3.3" or report.get("rule") != "strict-v3.3-liquidity":
        raise ValueError("wrong live engine / rule")
    cfg = report.get("config", {})
    if (cfg.get("request_id") != expected_request or cfg.get("mode") != "multi"
            or cfg.get("min_quote_volume") != 1000000 or cfg.get("volume_bar") != "15m"
            or cfg.get("symbols") != []):
        raise ValueError("request does not match independent full scan")
    snapshot, finish = millis(report["snapshot_utc"]), millis(report["finished_utc"])
    if finish < snapshot or finish - snapshot > 15 * 60_000:
        raise ValueError("invalid scan duration")
    slot = snapshot // STEP * STEP
    if not isinstance(report.get("records"), list):
        raise ValueError("records missing")
    records = report["records"]
    if len(records) != report.get("volume_eligible"):
        raise ValueError("report count mismatch")
    summary = report.get("groups", {})
    if set(summary) != set(GROUPS):
        raise ValueError("six groups missing")
    count = {g: {x: 0 for x in "ABC"} for g in GROUPS}
    indexed = {}
    usable = {}
    for row in records:
        symbol = row.get("instId")
        if (not isinstance(symbol, str) or not symbol.endswith("-USDT-SWAP")
                or symbol in indexed or "|" in symbol):
            raise ValueError("bad or duplicate contract ID")
        indexed[symbol] = row
        grades = row.get("groups", {})
        if set(grades) != set(GROUPS):
            raise ValueError("contract group mismatch")
        details = row.get("multi_timeframe", {})
        fresh = (set(details) == set(BARS) and not row.get("detail_errors")
                 and all(details[b].get("count", 0) >= 200 for b in BARS))
        if fresh:
            fresh = millis(details["15m"]["confirmed_close_utc"]) == slot
        quality = row.get("liquidity_quality", {})
        for group, val in grades.items():
            grade = val.get("grade")
            if grade not in "ABC" or len(grade) != 1:
                raise ValueError("invalid final grade")
            count[group][grade] += 1
            key = symbol + "|" + group
            if grade == "A":
                vol = finite_number(row["volume24"]["quote_usdt"])
                price = finite_number(row["last"])
                quote_age = abs(millis(row["ticker_utc"]) - snapshot)
                if (not fresh or quality.get("liquidity_pass") is not True or vol < 1_000_000
                        or price <= 0 or quote_age > 120_000
                        or quality.get("rule") != report["rule"]):
                    raise ValueError(f"final A failed independent evidence check: {key}")
                if quality.get("tier") == "under_10m":
                    d, h = details["15m"], details["1H"]
                    direction = group.rsplit("_", 1)[1]
                    level = d.get("resistance_20" if direction == "up" else "support_20")
                    if (vol >= 10_000_000 or quality.get("low_tier_entry_reasons")
                            or d.get("quote_volume_ratio_to_prior20_median", 0) < 1.5
                            or h.get("quote_volume_ratio_to_prior20_median", 0) < 1
                            or not level or not d.get("atr14")
                            or abs(d["close"] - level) > d["atr14"]):
                        raise ValueError(f"low liquidity A failed trigger gate: {key}")
                elif quality.get("tier") != "10m_plus" or vol < 10_000_000:
                    raise ValueError(f"inconsistent liquidity tier: {key}")
            # Missing/insufficient detail is unknown rather than a verified non-A baseline.
            if fresh and quality.get("liquidity_pass") is True:
                usable[key] = grade
    if count != summary:
        raise ValueError("summary and individual final grade counts disagree")
    if report.get("target_count", 0) <= 0 or report.get("crypto_count", 0) <= 0:
        raise ValueError("empty universe")
    return slot, snapshot, finish, indexed, usable


def evidence(row, group, slot, finish, run_id):
    horizon, direction = group.split("_")
    key = row["instId"] + "|" + group
    detail = row["multi_timeframe"]
    fields = ("confirmed_close_utc", "close", "structure", "trend", "dif", "dea",
              "histogram_x2", "ema20", "ema50", "quote_volume_ratio_to_prior20_median",
              "breakout_up", "breakout_down", "support_20", "resistance_20", "atr14")
    reference = (finish // STEP + 1) * STEP
    return {"event_id": key + "|" + iso(slot), "key": key, "symbol": row["instId"],
            "group": group, "horizon_hours": HOURS[horizon], "direction": direction,
            "confirmed_close_utc": iso(slot), "observed_complete_utc": iso(finish),
            "reference_open_utc": iso(reference), "due_close_utc": iso(reference + HOURS[horizon] * 3_600_000),
            "run_id": str(run_id), "quote": finite_number(row["last"]), "ticker_utc": row["ticker_utc"],
            "volume24": row["volume24"], "liquidity_quality": row["liquidity_quality"],
            "evidence": {b: {k: detail[b].get(k) for k in fields} for b in BARS},
            "reasons": row["groups"][group].get("reasons", []),
            "status": "pending", "overlap": False,
            "reference_note": "hypothetical first 15m open strictly after scan completion; not an executable quote"}


def apply_report(state, report, run_id, expected_request):
    if state.get("schema") != SCHEMA:
        raise ValueError("state schema mismatch")
    slot, snapshot, finish, indexed, usable = validate_report(report, expected_request)
    previous_slot = state["last_bar"]
    if previous_slot is not None and slot <= previous_slot:
        return {"duplicate_or_stale": True, "new_events": [], "slot": iso(slot)}
    adjacent = previous_slot is not None and slot == previous_slot + STEP
    skipped = 0 if previous_slot is None else max(0, (slot - previous_slot) // STEP - 1)
    previous = state["previous"]
    active = state["active"]
    seen = state["seen"]
    new = []
    suppressed = {"first_or_gap": 0, "no_verified_non_a_baseline": 0, "continuous_a": 0, "same_close": 0}
    for key, grade in sorted(usable.items()):
        if grade != "A":
            active.pop(key, None)
            continue
        symbol, group = key.split("|")
        event_id = key + "|" + iso(slot)
        already_active = key in active
        if event_id in seen:
            suppressed["same_close"] += 1
        elif already_active:
            suppressed["continuous_a"] += 1
        elif not adjacent:
            suppressed["first_or_gap"] += 1
        elif previous.get(key) not in ("B", "C"):
            suppressed["no_verified_non_a_baseline"] += 1
        else:
            event = evidence(indexed[symbol], group, slot, finish, run_id)
            start = millis(event["reference_open_utc"])
            # Do not inflate independent sample counts with overlapping observations.
            event["overlap"] = any(e["key"] == key and not e.get("overlap")
                and millis(e["due_close_utc"]) > start for e in state["events"])
            new.append(event)
            state["events"].append(event)
        seen[event_id] = slot
        active[key] = slot
    # An unobserved key remains active until a valid non-A is seen; never clear on missing data.
    state["seen"] = {key: when for key, when in seen.items() if when >= slot - 7*24*3600_000}
    state["previous"] = usable
    state["last_bar"] = slot
    state["last_run"] = str(run_id)
    cycle = {"slot": iso(slot), "snapshot": iso(snapshot), "finished": iso(finish), "run_id": str(run_id),
             "initial_baseline": previous_slot is None, "missing_slots_since_prior": skipped,
             "final_groups": report["groups"], "eligible": report["volume_eligible"],
             "complete": report.get("four_period_complete"), "unknown_category": report.get("unknown_category"),
             "volume_missing": report.get("volume_missing"), "detail_missing": report.get("detail_missing"),
             "new_count": len(new), "suppressed": suppressed}
    state["cycles"] = (state["cycles"] + [cycle])[-672:]  # one week of 15-minute slots
    return {**cycle, "new_events": new, "duplicate_or_stale": False}


def evaluate_event(event, history_rows):
    """Use exactly the confirmed 15m interval from first future open to horizon close."""
    begin, end = millis(event["reference_open_utc"]), millis(event["due_close_utc"])
    if len(history_rows) != (end-begin)//STEP:
        raise ValueError("incomplete exact forward interval")
    for i, row in enumerate(history_rows):
        if int(row[0]) != begin + i*STEP or row[8] != "1":
            raise ValueError("missing or unconfirmed forward candle")
    entry = finite_number(history_rows[0][1]); close = finite_number(history_rows[-1][4])
    if entry <= 0 or close <= 0:
        raise ValueError("invalid forward price")
    high = max(finite_number(r[2]) for r in history_rows)
    low = min(finite_number(r[3]) for r in history_rows)
    sign = 1 if event["direction"] == "up" else -1
    pct = sign * (close/entry - 1) * 100
    favorable = (high/entry - 1) * 100 if sign == 1 else (1-low/entry) * 100
    adverse = (1-low/entry) * 100 if sign == 1 else (high/entry-1) * 100
    return {"status": "evaluated", "reference_price": entry, "horizon_close_price": close,
            "directional_pct": pct, "direction_hit": "positive" if pct > 0 else "negative" if pct < 0 else "flat",
            "max_favorable_pct": max(0, favorable), "max_adverse_pct": max(0, adverse),
            "evaluated_utc": dt.datetime.now(dt.timezone.utc).isoformat()}


def mature_events(state, now_ms, fetch, max_per_cycle=12):
    attempted = 0
    for e in state["events"]:
        if e["status"] == "evaluated" or e["status"] == "missing_final" or now_ms < millis(e["due_close_utc"]) + 120_000:
            continue
        if e.get("last_attempt_ms", 0) > now_ms - 3600_000:
            continue
        if attempted >= max_per_cycle:
            break
        attempted += 1
        e["last_attempt_ms"] = now_ms
        e["attempts"] = e.get("attempts", 0) + 1
        try:
            rows = fetch(e["symbol"], "15m", millis(e["reference_open_utc"]), millis(e["due_close_utc"]))
            result = evaluate_event(e, rows)
            e.update(result)
            e.pop("error", None)
        except Exception as err:
            e["status"] = "missing_final" if e["attempts"] >= 5 else "missing_retry"
            e["error"] = str(err)[:300]
    return attempted


def performance(state):
    result = {}
    for group in GROUPS:
        all_events = [e for e in state["events"] if e["group"] == group]
        mature = [e for e in all_events if e["status"] == "evaluated" and not e["overlap"]]
        data = [e["directional_pct"] for e in mature]
        hits = sum(x > 0 for x in data)
        result[group] = {"observed": len(all_events), "evaluated_nonoverlap": len(mature), "positive": hits,
            "negative": sum(x < 0 for x in data), "flat": sum(x == 0 for x in data),
            "pending_or_missing": sum(e["status"] != "evaluated" for e in all_events),
            "missing_final": sum(e["status"] == "missing_final" for e in all_events),
            "overlap_excluded": sum(e.get("overlap",False) for e in all_events),
            "direction_fraction_descriptive": hits / len(data) if data else None,
            "median_directional_pct": statistics.median(data) if data else None,
            "median_max_adverse_pct": statistics.median(e["max_adverse_pct"] for e in mature) if data else None,
            "insufficient_sample": len(data) < 30}
    return result


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--prepare", action="store_true")
    cli.add_argument("--run-id", required=True)
    cli.add_argument("--request", default="okx-radar-request.json")
    cli.add_argument("--report", default="radar-result.json")
    cli.add_argument("--state", default="state-repo/state.json")
    cli.add_argument("--cycle", default="lab-cycle.json")
    args = cli.parse_args()
    if args.prepare:
        prepare_request(args.request, args.run_id)
        return
    from okx_radar_engine import historical_rows
    state_path = Path(args.state)
    if not state_path.exists():
        raise SystemExit("state unavailable: refusing to recreate baseline")
    state = json.loads(state_path.read_text())
    report = json.loads(Path(args.report).read_text())
    cycle = apply_report(state, report, args.run_id, "lab-auto-"+args.run_id)
    if not cycle["duplicate_or_stale"]:
        cycle["maturity_checks"] = mature_events(state, millis(report["finished_utc"]), historical_rows)
    cycle["performance"] = performance(state)
    cycle["mode"] = "shadow_research_no_alerts_no_trading"
    cycle["limitations"] = "actual forward public candle movement only; not a trade simulation or future probability; no fees/funding/slippage; related cross-contract events; missed slots and incomplete data remain explicit"
    write_json(state_path, state)
    write_json(args.cycle, cycle)
    print("LAB_SUMMARY", json.dumps({k:v for k,v in cycle.items() if k != "new_events"}, ensure_ascii=False), flush=True)
    for event in cycle["new_events"]:
        print("LAB_NEW_A", json.dumps(event,ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
