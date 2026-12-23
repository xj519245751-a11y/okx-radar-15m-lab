"""Fixed, research-only 90-day comparison. No live policy writes or order APIs."""
import bisect
import collections
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import okx_radar_engine as e
from replay90 import START, END, CUTOFF, BOUNDS

PROTOCOL = "replay90-opt-v1"
CANDIDATES = ("relax_background_one", "relax_breakout_volume", *e.RESEARCH_MODELS)
STRATEGIES = ("unconditional", "strict_proxy_A", "aligned_structure", *CANDIDATES)
BACKGROUND_ONLY = {"1H not aligned", "daily background unresolved", "4H background not aligned"}
VOLUME_REASON = "no confirmed 15m breakout with relative notional >=1.2"

def select(base, details, prior, proxy, horizon, direction):
    """Fixed hypotheses; not changed on replay outcome. Preserve all candle liquidity gates."""
    d = details["15m"]
    want = "bullish" if direction == "up" else "bearish"
    opposite = "bearish" if direction == "up" else "bullish"
    strict = e.liquidity_grade(base, proxy, details, direction)["grade"] == "A"
    gate = e.liquidity_grade({"grade":"A", "reasons":[]}, proxy, details, direction)["grade"] == "A"
    reasons = set(base["reasons"])
    main_aligned = all(details[b]["trend"] == want for b in e.V3_GROUPS[horizon])
    no_opposition = all(details[b]["trend"] != opposite for b in e.V3_BARS)
    background = base["grade"] == "B" and len(reasons) == 1 and reasons <= BACKGROUND_ONLY and main_aligned and no_opposition
    ratio = d.get("quote_volume_ratio_to_prior20_median")
    low_volume = (base["grade"] == "B" and reasons == {VOLUME_REASON}
                  and proxy["tier"] == "10m_plus"
                  and d.get("breakout_up" if direction == "up" else "breakout_down")
                  and ratio is not None and 1 <= ratio < 1.2)
    hypotheses = e.model_signals(details, prior, horizon, direction)
    return {
        "unconditional": True,
        "strict_proxy_A": strict,
        "aligned_structure": bool(gate and all(details[b]["trend"] == want for b in e.V3_BARS)),
        "relax_background_one": bool(strict or (gate and background)),
        "relax_breakout_volume": bool(strict or (gate and low_volume)),
        **{k: bool(gate and v) for k,v in hypotheses.items()},
    }

def should_evaluate(t, hours, segment, previous_end):
    return t + hours * 3600000 <= BOUNDS[segment+1] and t >= previous_end

def add(stats, key, outcome, t):
    a = stats.setdefault(key, {"n":0,"positive":0,"negative":0,"flat":0,
        "sum_directional_pct":0.0,"sum_adverse_pct":0.0,"days":set()})
    v = outcome["directional_return_pct"]
    a["n"] += 1
    a["positive" if v>0 else "negative" if v<0 else "flat"] += 1
    a["sum_directional_pct"] += v
    a["sum_adverse_pct"] += outcome["max_adverse_pct"]
    a["days"].add(t//86400000)

def replay(symbol, expected):
    series = {b:e.historical_rows(symbol,b,START-250*e.PERIODS[b]*60000,CUTOFF) for b in e.V3_BARS}
    closes = {b:[int(r[0])+e.PERIODS[b]*60000 for r in series[b]] for b in e.V3_BARS}
    rows = series["15m"]
    cache = {b:{} for b in e.V3_BARS}
    counts = collections.Counter()
    stats = {}
    last = {}
    def get(b,j):
        if j not in cache[b]:
            cache[b][j] = e.indicator(series[b][max(0,j-248):j+1],b)
        return cache[b][j]
    for i,t in enumerate(closes["15m"]):
        if not START <= t < END:
            continue
        counts["windows"] += 1
        seg = bisect.bisect_right(BOUNDS,t)-1
        js = {b:bisect.bisect_right(closes[b],t)-1 for b in e.V3_BARS}
        if i<95 or min(js.values())<199:
            counts["missing_warmup"] += 1
            continue
        window = rows[i-95:i+1]
        vol = sum(float(r[7]) for r in window)
        if vol < 1000000:
            counts["below_volume"] += 1
            continue
        details = {b:get(b,j) for b,j in js.items()}
        prior = {b:get(b,j-1) for b,j in js.items() if j>=200}
        assert all(closes[b][j]<=t for b,j in js.items())
        assert all(closes[b][js[b]-1] < closes[b][js[b]] for b in prior)
        quality = e.liquidity_quality(window,{"quote_usdt":vol},{},0,details)
        missing = {"best bid/ask missing or invalid","ticker timestamp missing"}
        assert missing.issubset(quality["liquidity_reasons"])
        hard = [r for r in quality["liquidity_reasons"] if r not in missing]
        proxy = {**quality,"liquidity_reasons":hard,"liquidity_pass":not hard}
        counts["evaluated"] += 1
        # Audit reason failures only for the original base B grade. One event can have multiple reasons.
        for h,hours in e.BT_HOURS.items():
            for d in ("up","down"):
                base = e.v3_grade(details,h,d)
                if base["grade"] == "B":
                    for reason in base["reasons"]:
                        counts[f"reason:{seg}:{h}:{d}:{reason}"] += 1
                choices = select(base,details,prior,proxy,h,d)
                keys = []
                for strategy,ok in choices.items():
                    key = f"{seg}:{strategy}:{h}:{d}"
                    if not ok: continue
                    counts["raw:"+key] += 1
                    if should_evaluate(t,hours,seg,last.get(key,0)):
                        keys.append(key)
                if keys:
                    outcome = e.future_direction(rows,i,hours,d)
                    if outcome is None: continue
                    for key in keys:
                        last[key] = t+hours*3600000
                        add(stats,key,outcome,t)
    for k in ("windows","evaluated","below_volume","missing_warmup"):
        if counts[k] != expected[k]:
            raise ValueError(f"{symbol} changed baseline coverage: {k}: {counts[k]} != {expected[k]}")
    raw = sum(v for k,v in counts.items() if k.startswith("raw:") and ":strict_proxy_A:" in k)
    n = sum(v["n"] for k,v in stats.items() if ":strict_proxy_A:" in k)
    if (raw,n) != (expected["proxy_A_count"],expected["proxy_A_events"]):
        raise ValueError(f"{symbol} changed strict baseline: {(raw,n)}")
    for a in stats.values():
        a["days"] = sorted(a["days"])
    return {"protocol":PROTOCOL,"symbol":symbol,"counts":dict(counts),"stats":stats,
        "baseline_reproduced":True,"quote_status":"UNVERIFIED","full_v33":False}

def selftest():
    from unittest.mock import patch
    ds = {b:{"trend":"bullish"} for b in e.V3_BARS}
    ds["15m"].update({"quote_volume_ratio_to_prior20_median":1.1,"breakout_up":True})
    proxy={"liquidity_pass":True,"tier":"10m_plus"}
    def execute(base, p=proxy):
        with patch.object(e,"model_signals",return_value={k:False for k in e.RESEARCH_MODELS}):
            return select(base,ds,{},p,"long","up")
    strict=execute({"grade":"A","reasons":[]})
    assert strict["strict_proxy_A"] and strict["relax_background_one"] and strict["relax_breakout_volume"]
    low=execute({"grade":"B","reasons":[VOLUME_REASON]})
    assert low["relax_breakout_volume"] and not low["strict_proxy_A"] and not low["relax_background_one"]
    ds["1H"]["trend"]="mixed"
    bg=execute({"grade":"B","reasons":["1H not aligned"]})
    assert bg["relax_background_one"] and not bg["strict_proxy_A"]
    ds["1H"]["trend"]="bearish"
    assert not execute({"grade":"B","reasons":["1H not aligned"]})["relax_background_one"]
    ds["1H"]["trend"]="mixed"
    assert not execute({"grade":"B","reasons":["1H not aligned","opposing timeframe"]})["relax_background_one"]
    hard={"liquidity_pass":False,"tier":"10m_plus","liquidity_reasons":["synthetic blocked"]}
    assert not execute({"grade":"B","reasons":[VOLUME_REASON]}, hard)["relax_breakout_volume"]
    assert should_evaluate(BOUNDS[1]-21600000,6,0,0)
    assert not should_evaluate(BOUNDS[1]-21600000+1,6,0,0)
    assert not should_evaluate(START+900000,6,0,START+21600000)
    print("OPT90_SELFTEST passed",flush=True)

if __name__=="__main__":
    selftest()
    if sys.argv[1:]==["--selftest"]: sys.exit(0)
    e.selftest(); e.v3_selftest(); e.liquidity_selftest(); e.bt_selftest(); e.research_selftest()
    baseline=json.loads((Path(__file__).parent/"replay90-baseline-summary.json").read_text())
    expected={r["symbol"]:r for r in baseline["coverage"]}
    print("OPT90_MANIFEST",json.dumps({"protocol":PROTOCOL,"start":e.utc(START),"end":e.utc(END),
        "cutoff":e.utc(CUTOFF),"boundaries":[e.utc(x) for x in BOUNDS],"strategies":STRATEGIES,
        "min_quote_usdt":1000000,"quote_status":"UNVERIFIED","full_v33":False,
        "historical_test_previously_seen":True,"source_run":baseline["source_run"],
        "dedup":"per symbol segment strategy horizon direction; across groups correlated"}),flush=True)
    failed=0
    for symbol in sys.argv[1:]:
        try:
            print("OPT90_RESULT",json.dumps(replay(symbol,expected[symbol]),allow_nan=False,separators=(",",":")),flush=True)
        except Exception as exc:
            failed+=1
            print("OPT90_MISSING",json.dumps({"symbol":symbol,"error":str(exc)}),flush=True)
    if failed: sys.exit(1)
