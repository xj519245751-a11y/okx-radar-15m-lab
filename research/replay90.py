"""Historical candle-only research; never live ratings or trading."""
import sys, json, collections, datetime, bisect
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import okx_radar_engine as e

DAY=86400000
CUTOFF=int(datetime.datetime.fromisoformat("2026-12-22T11:45:00+00:00").timestamp()*1000)
START=CUTOFF-93*DAY
END=CUTOFF-3*DAY
BOUNDS=[START,START+45*DAY,START+67*DAY,END]
def replay(symbol):
    series={b:e.historical_rows(symbol,b,START-250*e.PERIODS[b]*60000,CUTOFF) for b in e.V3_BARS}
    closes={b:[int(r[0])+e.PERIODS[b]*60000 for r in series[b]] for b in e.V3_BARS}
    rows=series["15m"]
    cache={b:{} for b in e.V3_BARS}
    counts=collections.Counter(); stats={}; last={}
    for i,t in enumerate(closes["15m"]):
        if not START<=t<END: continue
        counts["windows"]+=1
        seg=bisect.bisect_right(BOUNDS,t)-1
        js={b:bisect.bisect_right(closes[b],t)-1 for b in e.V3_BARS}
        if i<95 or min(js.values())<199:
            counts["missing_warmup"]+=1; continue
        window=rows[i-95:i+1]; vol=sum(float(r[7]) for r in window)
        if vol<1000000:
            counts["below_volume"]+=1; continue
        details={}
        for b,j in js.items():
            assert closes[b][j]<=t
            if j not in cache[b]:
                cache[b][j]=e.indicator(series[b][max(0,j-248):j+1],b)
            details[b]=cache[b][j]
        quality=e.liquidity_quality(window,{"quote_usdt":vol},{},0,details)
        missing={"best bid/ask missing or invalid","ticker timestamp missing"}
        assert missing.issubset(quality["liquidity_reasons"])
        hard=[r for r in quality["liquidity_reasons"] if r not in missing]
        proxy={**quality,"liquidity_reasons":hard,"liquidity_pass":not hard}
        counts["evaluated"]+=1
        for h,hours in e.BT_HOURS.items():
            for d in ("up","down"):
                base=e.v3_grade(details,h,d)
                grade=e.liquidity_grade(base,proxy,details,d)["grade"]
                for model,g in (("technical",base["grade"]),("candle_proxy",grade)):
                    key=(seg,model,h,d,g)
                    counts["raw:"+":".join(map(str,key))]+=1
                    if t+hours*3600000>BOUNDS[seg+1] or t<last.get(key,0): continue
                    f=e.future_direction(rows,i,hours,d)
                    if f is None: continue
                    last[key]=t+hours*3600000
                    a=stats.setdefault(":".join(map(str,key)),{"n":0,"positive":0,"negative":0,"flat":0,"sum_directional_pct":0,"sum_adverse_pct":0})
                    v=f["directional_return_pct"]
                    a["n"]+=1; a["positive" if v>0 else "negative" if v<0 else "flat"]+=1
                    a["sum_directional_pct"]+=v; a["sum_adverse_pct"]+=f["max_adverse_pct"]
    return {"symbol":symbol,"counts":dict(counts),"stats":stats,"history":{b:{"n":len(closes[b]),"first":e.utc(closes[b][0]),"last":e.utc(closes[b][-1])} for b in e.V3_BARS}}
if __name__=="__main__":
    e.selftest(); e.v3_selftest(); e.liquidity_selftest(); e.bt_selftest()
    print("REPLAY90_MANIFEST",json.dumps({"start":e.utc(START),"end":e.utc(END),"cutoff":e.utc(CUTOFF),"boundaries":[e.utc(x) for x in BOUNDS],"quote_status":"UNVERIFIED","full_v33":False,"selection":"fixed current-active pilot cohort; survivorship bias","dedup":"nonoverlap per symbol, segment, model, horizon, direction, grade; across groups correlated"}),flush=True)
    failed=0
    for symbol in sys.argv[1:]:
        try:
            print("REPLAY90_RESULT",json.dumps(replay(symbol),allow_nan=False),flush=True)
        except Exception as exc:
            failed+=1
            print("REPLAY90_MISSING",json.dumps({"symbol":symbol,"error":str(exc)}),flush=True)
    if failed: sys.exit(1)
