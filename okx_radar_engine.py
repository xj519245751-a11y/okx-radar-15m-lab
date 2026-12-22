"""Independent public-market research; no authentication, orders or alerts."""
import datetime as dt
import json
import math
import statistics
import time
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = "https://www.okx.com/api/v5/"
PERIODS = {"5m":5,"15m":15,"30m":30,"1H":60,"2H":120,"4H":240,"6H":360,"12H":720,"1D":1440}
SIGNALS = {"all","top","bottom","gold","dead","red","green","red_shrinking","green_shrinking","breakout_up","breakout_down"}
DEFAULTS = {"bar":"4H","min_quote_volume":1000000,"signal":"all","symbols":[],"mode":"scan","deep_limit":8,"hist_count":3,"volume_bar":"4H"}

def utc(ms):
    return dt.datetime.fromtimestamp(int(ms)/1000,dt.timezone.utc).isoformat()

def api(path,**params):
    url=BASE+path+"?"+urllib.parse.urlencode(params)
    for attempt in range(3):
        try:
            req=urllib.request.Request(url,headers={"User-Agent":"Independent-OKX-Radar/3","Accept":"application/json"})
            with urllib.request.urlopen(req,timeout=12) as res:
                obj=json.load(res)
            if obj.get("code")!="0":
                raise RuntimeError(str(obj.get("code"))+": "+str(obj.get("msg")))
            return obj["data"]
        except Exception:
            if attempt==2: raise
            time.sleep(1+attempt)

def ema(values,n):
    a=2/(n+1)
    out=[values[0]]
    for v in values[1:]: out.append(a*v+(1-a)*out[-1])
    return out

def wilder(values,n):
    if len(values)<n: raise ValueError("insufficient data for Wilder average")
    avg=sum(values[:n])/n
    for v in values[n:]: avg=(avg*(n-1)+v)/n
    return avg

def macd(closes):
    dif=[a-b for a,b in zip(ema(closes,12),ema(closes,26))]
    dea=ema(dif,9)
    return dif,dea,[2*(a-b) for a,b in zip(dif,dea)]

def pivot(xs,high,lookback=60):
    return [i for i in range(max(2,len(xs)-lookback),len(xs)-2)
            if all(xs[i]>xs[j] if high else xs[i]<xs[j] for j in (i-2,i-1,i+1,i+2))]

def div_evidence(rows,dif,high):
    prices=[float(r[2 if high else 3]) for r in rows]
    ix=pivot(prices,high)
    if len(ix)<2: return None
    a,b=ix[-2:]
    ok=(prices[b]>prices[a] and dif[b]<dif[a]) if high else (prices[b]<prices[a] and dif[b]>dif[a])
    if not ok or len(rows)-1-b>10: return None
    return {"type":"bearish" if high else "bullish",
            "first":{"open_utc":utc(rows[a][0]),"price":prices[a],"dif":dif[a]},
            "second":{"open_utc":utc(rows[b][0]),"price":prices[b],"dif":dif[b]},
            "confirmed_by_bar_open_utc":utc(rows[b+2][0]),"bars_since_second_pivot":len(rows)-1-b}

def candles(symbol,bar,limit=250):
    raw=api("market/candles",instId=symbol,bar=bar,limit=limit)
    rows=sorted({int(r[0]):r for r in raw if len(r)>=9 and r[8]=="1"}.values(),key=lambda r:int(r[0]))
    width=PERIODS[bar]*60000
    if len(rows)<35: raise ValueError("insufficient confirmed candles")
    if any(int(b[0])-int(a[0])!=width for a,b in zip(rows,rows[1:])):
        raise ValueError("gap in confirmed K-lines")
    for r in rows:
        vals=list(map(float,r[1:8]))
        if not all(math.isfinite(x) for x in vals) or min(vals[:4])<=0 or vals[1]<max(vals[0],vals[2],vals[3]) or vals[2]>min(vals[0],vals[3]) or min(vals[4:])<0:
            raise ValueError("invalid candle")
    return rows

def indicator(rows,bar):
    c=[float(r[4]) for r in rows]; high=[float(r[2]) for r in rows]; low=[float(r[3]) for r in rows]
    d,s,h=macd(c)
    e20,e50=ema(c,20)[-1],ema(c,50)[-1]
    changes=[b-a for a,b in zip(c,c[1:])]
    gain=wilder([max(x,0) for x in changes],14); loss=wilder([max(-x,0) for x in changes],14)
    rsi=50 if gain==loss==0 else 100 if loss==0 else 100-100/(1+gain/loss)
    tr=[max(hi-lo,abs(hi-prev),abs(lo-prev)) for hi,lo,prev in zip(high[1:],low[1:],c)]
    atr=wilder(tr,14)
    hi,lo=pivot(high,True),pivot(low,False)
    structure="mixed_or_insufficient"
    if len(hi)>=2 and len(lo)>=2:
        if high[hi[-1]]>high[hi[-2]] and low[lo[-1]]>low[lo[-2]]: structure="HH_HL"
        elif high[hi[-1]]<high[hi[-2]] and low[lo[-1]]<low[lo[-2]]: structure="LH_LL"
        else: structure="range_or_transition"
    trend="bullish" if c[-1]>e20>e50 and structure=="HH_HL" else "bearish" if c[-1]<e20<e50 and structure=="LH_LL" else "mixed"
    resistance=max(high[-21:-1]); support=min(low[-21:-1])
    notionals=[float(r[7]) for r in rows]
    baseline=statistics.median(notionals[-21:-1])
    vol_ratio=notionals[-1]/baseline if baseline>0 else None
    top=div_evidence(rows,d,True); bottom=div_evidence(rows,d,False)
    return {"bar":bar,"confirmed_open_utc":utc(rows[-1][0]),
        "confirmed_close_utc":utc(int(rows[-1][0])+PERIODS[bar]*60000),
        "count":len(rows),"history_warning":None if len(rows)>=200 else "EMA warm-up may be insufficient",
        "close":c[-1],"dif":d[-1],"dea":s[-1],"histogram_x2":h[-10:],
        "ema20":e20,"ema50":e50,"rsi14":rsi,"atr14":atr,"atr_pct":100*atr/c[-1],
        "structure":structure,"trend":trend,"support_20":support,"resistance_20":resistance,
        "quote_volume_ratio_to_prior20_median":vol_ratio,
        "top":bool(top),"bottom":bool(bottom),"top_evidence":top,"bottom_evidence":bottom,
        "gold":d[-2]<=s[-2] and d[-1]>s[-1],"dead":d[-2]>=s[-2] and d[-1]<s[-1],
        "red":h[-1]>0,"green":h[-1]<0,
        "breakout_up":c[-1]>resistance,"breakout_down":c[-1]<support,
        "rejected_high":high[-1]>resistance and c[-1]<=resistance,
        "rejected_low":low[-1]<support and c[-1]>=support}

def matches(a,signal,count):
    if signal=="all": return True
    h=a["histogram_x2"][-count:]
    if signal=="red_shrinking": return len(h)==count and all(x>0 for x in h) and all(b<a for a,b in zip(h,h[1:]))
    if signal=="green_shrinking": return len(h)==count and all(x<0 for x in h) and all(abs(b)<abs(a) for a,b in zip(h,h[1:]))
    return a[signal]

def volume24(rows,bar):
    n=1440//PERIODS[bar]
    if len(rows)<n: raise ValueError("incomplete 24h quote-volume window")
    q=rows[-n:]
    return {"quote_usdt":sum(float(r[7]) for r in q),"start_utc":utc(q[0][0]),
            "end_utc":utc(int(q[-1][0])+PERIODS[bar]*60000),"bar":bar,
            "method":"sum of complete contiguous quote-currency candles; not exact rolling-to-now volume"}

def research_backtest(rows,bar,signal):
    # Signal only on confirmed close; reference next bar open, no trade simulation.
    horizons=[24*60//PERIODS[bar],48*60//PERIODS[bar]]
    if signal not in {"top","bottom","gold","dead"}: raise ValueError("backtest signal must be top,bottom,gold,dead")
    direction=1 if signal in ("bottom","gold") else -1
    events=[]; last=-100000
    for i in range(99,len(rows)-1-max(horizons)):
        if i-last<max(horizons): continue
        a=indicator(rows[:i+1],bar)
        if not a[signal]: continue
        if signal in ("top","bottom") and a[signal+"_evidence"]["bars_since_second_pivot"]!=2: continue
        entry=float(rows[i+1][1])
        returns=[direction*(float(rows[i+n][4])/entry-1) for n in horizons]
        events.append({"signal_close_utc":a["confirmed_close_utc"],"reference_open":entry,"directional_return_24h":returns[0],"directional_return_48h":returns[1]})
        last=i
    return {"sample":len(events),"events":events,
            "direction_accuracy_24h":sum(e["directional_return_24h"]>0 for e in events)/len(events) if events else None,
            "direction_accuracy_48h":sum(e["directional_return_48h"]>0 for e in events)/len(events) if events else None,
            "limits":"direction study only; limited recent history, non-overlapping samples, no fee/funding/slippage, not profitability or predictive proof"}

def selftest():
    assert all(abs(x)<1e-9 for series in macd([5.0]*100) for x in series)
    assert pivot([0,1,4,1,0],True)==[2]
    assert pivot([4,3,0,3,4],False)==[2]
    assert matches({"histogram_x2":[3,2,1]},"red_shrinking",3)
    assert not matches({"histogram_x2":[3,-2,1]},"red_shrinking",3)
    assert matches({"histogram_x2":[-3,-2,-1]},"green_shrinking",3)
    rows=[[str(i*14400000),"5","5","5","5","1","1","5","1"] for i in range(100)]
    flat=indicator(rows,"4H")
    assert flat["rsi14"]==50 and flat["atr14"]==0 and flat["trend"]=="mixed"
    assert volume24(rows,"4H")["quote_usdt"]==30
    assert not research_backtest(rows,"4H","top")["events"]
    print("SELFTEST PASS 9 assertions",flush=True)

# V3 market-wide four-timeframe research. Legacy modes remain unchanged.
V3_BARS = ("1D", "4H", "1H", "15m")
V3_GROUPS = {"long": ("1D","4H"), "medium": ("4H","1H"), "short": ("1H","15m")}
V3_RULE = "strict-v3.0"
def category(i):
    c=str(i.get("instCategory") or "")
    return "crypto" if c=="1" else "non_crypto" if c in {"3","4","5","6"} else "unknown"

def asof_rows(symbol,bar,cutoff):
    rows=[r for r in candles(symbol,bar) if int(r[0])+PERIODS[bar]*60000<=cutoff]
    if len(rows)<35: raise ValueError("insufficient confirmed candles at snapshot")
    close=int(rows[-1][0])+PERIODS[bar]*60000
    if cutoff-close>=PERIODS[bar]*60000+120000: raise ValueError("stale confirmed candles at snapshot")
    return rows

def v3_grade(details, horizon, direction):
    """Conservative deterministic research grade; not a probability or trade signal."""
    want="bullish" if direction=="up" else "bearish"
    opposite="bearish" if direction=="up" else "bullish"
    main=V3_GROUPS[horizon]
    missing=[b for b in V3_BARS if b not in details or details[b].get("count",0)<200]
    a={b:details.get(b,{}) for b in V3_BARS}
    trends={b:a[b].get("trend","unknown") for b in V3_BARS}
    relevant=any(trends[b]==want for b in main)
    if not relevant:
        return {"grade":"C","reasons":["no requested-direction structure in principal periods"]}
    if missing:
        return {"grade":"B","reasons":["missing or insufficient warm-up: "+",".join(missing)]}
    reasons=[]
    if any(trends[b]!=want for b in main): reasons.append("principal periods not aligned")
    # Require explicit 4H background for short, daily non-opposition for medium/short.
    if horizon=="short" and trends["4H"]!=want: reasons.append("4H background not aligned")
    if horizon in ("medium","short") and trends["1D"]==opposite: reasons.append("daily background opposes")
    if horizon=="long" and trends["1H"]!=want: reasons.append("1H not aligned")
    if horizon=="medium" and trends["1D"]=="mixed": reasons.append("daily background unresolved")
    if horizon=="short" and trends["1D"]=="mixed": reasons.append("daily background unresolved")
    if trends["15m"]!=want: reasons.append("15m trigger structure not aligned")
    if any(trends[b]==opposite for b in V3_BARS): reasons.append("opposing timeframe")
    for b in set(main+("15m",)):
        h=a[b].get("histogram_x2",[])
        if not h or (h[-1]<=0 if direction=="up" else h[-1]>=0): reasons.append(b+" MACD does not support direction")
        if a[b].get("top" if direction=="up" else "bottom"): reasons.append(b+" opposing divergence")
    trigger=a["15m"]
    ratio=trigger.get("quote_volume_ratio_to_prior20_median")
    if not trigger.get("breakout_up" if direction=="up" else "breakout_down") or ratio is None or ratio<1.2:
        reasons.append("no confirmed 15m breakout with relative notional >=1.2")
    atr=trigger.get("atr14",0)
    level=trigger.get("resistance_20" if direction=="up" else "support_20")
    close=trigger.get("close")
    if not atr or not level or close is None or abs(close-level)>1.5*atr: reasons.append("trigger risk/extension unresolved")
    return {"grade":"B" if reasons else "A","reasons":sorted(set(reasons)),
            "trigger_level":level,"opposite_range_level":trigger.get("support_20" if direction=="up" else "resistance_20"),
            "trigger_close_utc":trigger.get("confirmed_close_utc"),"relative_notional":ratio,
            "note":"research watch only; range levels are not orders or guaranteed stops"}

def v3_selftest():
    assert category({"instCategory":"1"})=="crypto"
    assert category({"instCategory":"3"})=="non_crypto"
    assert category({})=="unknown"
    def fixture(trend):
        up=trend=="bullish"
        return {"trend":trend,"count":249,"histogram_x2":[1.0,2.0] if up else [-1.0,-2.0],
                "breakout_up":up,"breakout_down":not up,"quote_volume_ratio_to_prior20_median":1.5,
                "atr14":2.0,"close":101 if up else 99,"support_20":100 if not up else 95,"resistance_20":100 if up else 105}
    bull={b:fixture("bullish") for b in V3_BARS}
    bear={b:fixture("bearish") for b in V3_BARS}
    assert all(v3_grade(bull,h,"up")["grade"]=="A" for h in V3_GROUPS)
    assert all(v3_grade(bear,h,"down")["grade"]=="A" for h in V3_GROUPS)
    assert v3_grade(bull,"short","down")["grade"]=="C"
    conflict={**bull,"15m":fixture("bearish")}
    assert v3_grade(conflict,"long","up")["grade"]=="B"
    assert v3_grade(conflict,"short","down")["grade"]=="B"
    assert v3_grade({b:v for b,v in bull.items() if b!="1D"},"short","up")["grade"]=="B"
    weak={**bull,"15m":{**bull["15m"],"quote_volume_ratio_to_prior20_median":0.8}}
    assert v3_grade(weak,"long","up")["grade"]=="B"
    caution={**bear,"4H":{**bear["4H"],"bottom":True}}
    assert v3_grade(caution,"long","down")["grade"]=="B"
    no_trigger={**bear,"15m":{**bear["15m"],"breakout_down":False}}
    assert v3_grade(no_trigger,"short","down")["grade"]=="B"
    print("V3_SELFTEST PASS 12 assertions",flush=True)

def optional_data(symbol, oi_map):
    row=oi_map.get(symbol)
    oi={k:row.get(k) for k in ("oi","oiCcy","oiUsd","ts")} if row else None
    try:
        funding=api("public/funding-rate",instId=symbol)
        f=funding[0] if funding else {}
        rate={k:f.get(k) for k in ("fundingRate","fundingTime","nextFundingTime","ts","settState")} if f.get("fundingRate") not in (None,"") else None
        return {"open_interest":oi,"funding":rate,"funding_error":None if rate else "missing rate"}
    except Exception as e:
        return {"open_interest":oi,"funding":None,"funding_error":str(e)}

# V3.3 liquidity-sensitive live research overlay; no change to historical V3.0 grades.
LIVE_RULE="strict-v3.3-liquidity"
def liquidity_quality(rows,volume,ticker,cutoff,details):
    low=volume["quote_usdt"]<10000000
    tier="under_10m" if low else "10m_plus"
    max_spread=15 if low else 30 # bps; research thresholds, not validated
    hard=[]; entry=[]
    spread=None; age=None
    try:
        bid=float(ticker.get("bidPx"));ask=float(ticker.get("askPx"))
        if not (math.isfinite(bid) and math.isfinite(ask) and 0<bid<=ask): raise ValueError("invalid quote")
        spread=(ask-bid)/((bid+ask)/2)*10000
        if spread>max_spread:hard.append("spread exceeds tier threshold")
    except (TypeError,ValueError,ZeroDivisionError):hard.append("best bid/ask missing or invalid")
    try:
        age=abs(cutoff-int(ticker["ts"]))/1000
        if age>120:hard.append("ticker snapshot stale relative to analysis start")
    except (KeyError,ValueError,TypeError):hard.append("ticker timestamp missing")
    notional=[float(r[7]) for r in rows[-96:]]
    active=sum(x>0 for x in notional)
    total=sum(notional)
    concentration=max(notional)/total if total>0 and len(notional)==96 else None
    if low:
        if len(notional)!=96 or active<90:hard.append("fewer than 90 active 15m candles in 24h")
        if concentration is None or concentration>0.25:hard.append("24h turnover unusually concentrated or missing")
        d=details.get("15m",{});h=details.get("1H",{})
        ratio=d.get("quote_volume_ratio_to_prior20_median")
        hr=h.get("quote_volume_ratio_to_prior20_median")
        if ratio is None or ratio<1.5:entry.append("low-liquidity 15m confirmation volume below 1.5x")
        if hr is None or hr<1.0:entry.append("low-liquidity 1H confirmation volume below 1.0x")
    return {"rule":LIVE_RULE,"tier":tier,"quote_spread_bps":spread,"maximum_spread_bps":max_spread,
            "ticker_age_seconds":age,"active_15m_candles":active,"largest_15m_turnover_share":concentration,
            "liquidity_pass":not hard,"liquidity_reasons":hard,"low_tier_entry_reasons":entry,
            "limitations":"best bid/ask is a snapshot, not market depth or guaranteed fill; rules uncalibrated"}

def liquidity_grade(base,quality,details,direction):
    reasons=list(base["reasons"])
    if base["grade"]=="C":return {**base,"base_grade":"C"}
    if not quality["liquidity_pass"]:
        return {**base,"base_grade":base["grade"],"grade":"C","reasons":reasons+quality["liquidity_reasons"]}
    if base["grade"]=="A" and quality["tier"]=="under_10m":
        extra=list(quality["low_tier_entry_reasons"])
        d=details.get("15m",{});level=d.get("resistance_20" if direction=="up" else "support_20")
        atr=d.get("atr14");close=d.get("close")
        if not atr or not level or close is None or abs(close-level)>atr:extra.append("low-liquidity breakout extension exceeds 1 ATR or unknown")
        if extra:return {**base,"base_grade":"A","grade":"B","reasons":reasons+extra}
    return {**base,"base_grade":base["grade"]}

def liquidity_selftest():
    rows=[[str(i*900000),"100","101","99","100","1","1","20000","1"] for i in range(96)]
    cutoff=1000000; t={"bidPx":"100","askPx":"100.10","ts":str(cutoff)}
    details={"15m":{"quote_volume_ratio_to_prior20_median":1.6,"close":101,"atr14":2,"resistance_20":100},"1H":{"quote_volume_ratio_to_prior20_median":1.1}}
    vol={"quote_usdt":1920000}; quality=liquidity_quality(rows,vol,t,cutoff,details)
    assert quality["tier"]=="under_10m" and quality["liquidity_pass"]
    assert liquidity_grade({"grade":"A","reasons":[]},quality,details,"up")["grade"]=="A"
    wide=liquidity_quality(rows,vol,{**t,"askPx":"100.5"},cutoff,details)
    assert not wide["liquidity_pass"] and liquidity_grade({"grade":"B","reasons":[]},wide,details,"up")["grade"]=="C"
    assert not liquidity_quality(rows,vol,{**t,"bidPx":""},cutoff,details)["liquidity_pass"]
    stale=liquidity_quality(rows,vol,{**t,"ts":"0"},cutoff,details)
    assert not stale["liquidity_pass"]
    spike=[r[:] for r in rows];spike[0][7]="10000000"
    assert not liquidity_quality(spike,vol,t,cutoff,details)["liquidity_pass"]
    weak={**details,"15m":{**details["15m"],"quote_volume_ratio_to_prior20_median":1.3}}
    assert liquidity_grade({"grade":"A","reasons":[]},liquidity_quality(rows,vol,t,cutoff,weak),weak,"up")["grade"]=="B"
    extended={**details,"15m":{**details["15m"],"close":102.5}}
    assert liquidity_grade({"grade":"A","reasons":[]},liquidity_quality(rows,vol,t,cutoff,extended),extended,"up")["grade"]=="B"
    high=liquidity_quality(rows,{"quote_usdt":10000000},{**t,"askPx":"100.2"},cutoff,details)
    assert high["tier"]=="10m_plus" and high["liquidity_pass"]
    assert liquidity_grade({"grade":"C","reasons":[]},quality,details,"up")["grade"]=="C"
    print("LIQUIDITY_SELFTEST PASS 10 assertions",flush=True)


# V3.5 bounded autonomous A-grade quality overlay. This can only downgrade A;
# it cannot add an A, relax the underlying V3.3 rule, or place orders.
EVO_FILTERS=("volume_1_5","volume_2","atr_1","rsi_balanced","hour_volume_1_2")
EVO_POLICY_PATH=Path("okx-radar-policy.json")
EVO_SCHEMA="bounded-a-filter-v1"
EVO_COHORT=set("BTC ETH SOL HOME ASTER DOOD BCH ZEC XRP ADA LINK DOGE".split())
EVO_COHORT={x+"-USDT-SWAP" for x in EVO_COHORT}
def read_evo_policy():
    p=json.loads(EVO_POLICY_PATH.read_text()) if EVO_POLICY_PATH.exists() else {"schema":EVO_SCHEMA,"revision":0,"groups":{},"last_epoch_end":None}
    if set(p)!={"schema","revision","groups","last_epoch_end"} or p["schema"]!=EVO_SCHEMA or type(p["revision"]) is not int or p["revision"]<0:raise ValueError("invalid bounded research policy")
    if p["last_epoch_end"] is not None:dt.datetime.fromisoformat(p["last_epoch_end"])
    if not isinstance(p["groups"],dict):raise ValueError("invalid groups")
    for g,v in p["groups"].items():
        if g not in BT_GROUPS or not isinstance(v,list) or len(v)!=len(set(v)) or any(x not in EVO_FILTERS for x in v):raise ValueError("unknown or invalid bounded filter")
    return p

def evo_features(details,direction):
    d=details.get("15m",{});h=details.get("1H",{})
    ratio=d.get("quote_volume_ratio_to_prior20_median")
    hr=h.get("quote_volume_ratio_to_prior20_median")
    atr=d.get("atr14");level=d.get("resistance_20" if direction=="up" else "support_20");close=d.get("close")
    rsi=d.get("rsi14")
    return {"volume_1_5":ratio is not None and ratio>=1.5,"volume_2":ratio is not None and ratio>=2,
        "atr_1":bool(atr and level and close is not None and abs(close-level)<=atr),
        "rsi_balanced":rsi is not None and (45<=rsi<=70 if direction=="up" else 30<=rsi<=55),
        "hour_volume_1_2":hr is not None and hr>=1.2}

def evo_grade(base,details,direction,filters):
    if base["grade"]!="A" or not filters:return base
    f=evo_features(details,direction); failed=[k for k in filters if not f[k]]
    return {**base,"grade":"B","reasons":base["reasons"]+["bounded research filter not met: "+k for k in failed]} if failed else base

def run_v3(cfg):
    v3_selftest();liquidity_selftest()
    policy=read_evo_policy()
    cutoff=int(time.time()*1000)
    instruments=api("public/instruments",instType="SWAP")
    live={i["instId"]:i for i in instruments if i.get("settleCcy")=="USDT" and i.get("state")=="live" and i["instId"].endswith("-USDT-SWAP")}
    tickers={t["instId"]:t for t in api("market/tickers",instType="SWAP") if t["instId"] in live}
    targets=sorted(set(cfg["symbols"]) if cfg["symbols"] else live)
    states={s:category(live.get(s,{})) for s in targets}
    # Official positive crypto classification only. Missing category is unknown, never guessed.
    unknown=[s for s in targets if states[s]=="unknown"]
    excluded=[s for s in targets if states[s]=="non_crypto"]
    # Optional official GLP categories may resolve explicitly B-Crypto or B-TradFi only.
    if unknown:
        try:
            pair_types={i["instId"]:i.get("pairType") for i in api("public/mm-instrument-types",instType="SWAP")}
            for s in unknown:
                if pair_types.get(s)=="B-Crypto": states[s]="crypto"
                if pair_types.get(s)=="B-TradFi": states[s]="non_crypto"
        except Exception as e: print("V3_CATEGORY_FALLBACK_UNAVAILABLE",str(e),flush=True)
    unknown=[s for s in targets if states[s]=="unknown"]
    excluded=[s for s in targets if states[s]=="non_crypto"]
    crypto=[s for s in targets if states[s]=="crypto"]
    print("V3_UNIVERSE",json.dumps({"live":len(live),"target":len(targets),"crypto":len(crypto),"non_crypto":len(excluded),"unknown":len(unknown),"snapshot_utc":utc(cutoff)}),flush=True)
    def stage1(s):
        try:
            if s not in tickers: raise ValueError("active ticker missing")
            r=asof_rows(s,"15m",cutoff); v=volume24(r,"15m")
            return s,(r,v),None
        except Exception as e: return s,None,str(e)
    def batches(fn,seq):
        with ThreadPoolExecutor(max_workers=4) as pool:
            for i in range(0,len(seq),4):
                yield from pool.map(fn,seq[i:i+4])
                time.sleep(0.55)
    eligible=[]; errors=[]; below=0
    for s,result,error in batches(stage1,crypto):
        if error: errors.append({"instId":s,"phase":"volume","error":error})
        elif result[1]["quote_usdt"]>=float(cfg["min_quote_volume"]): eligible.append((s,result))
        else: below+=1
    print("V3_VOLUME",json.dumps({"eligible":len(eligible),"below":below,"missing":len(errors)}),flush=True)
    oi_map={}; oi_error=None
    try: oi_map={r["instId"]:r for r in api("public/open-interest",instType="SWAP")}
    except Exception as e: oi_error=str(e)
    def stage2(item):
        s,(rows,v)=item
        details={}; detail_errors={}
        for b in V3_BARS:
            try: details[b]=indicator(rows if b=="15m" else asof_rows(s,b,cutoff),b)
            except Exception as e: detail_errors[b]=str(e)
            time.sleep(.15)
        t=tickers[s]
        quality=liquidity_quality(rows,v,t,cutoff,details)
        groups={h+"_"+d:liquidity_grade(v3_grade(details,h,d),quality,details,d) for h in V3_GROUPS for d in ("up","down")}
        pre_evo={g:v["grade"] for g,v in groups.items()}
        groups={g:evo_grade(v,details,g.rsplit("_",1)[1],policy["groups"].get(g,[])) for g,v in groups.items()}
        optional=optional_data(s,oi_map)
        return s,{"instId":s,"policy_revision":policy["revision"],"before_evo_grades":pre_evo,"last":t["last"],"ticker_utc":utc(t["ts"]),"volume24":v,
                  "multi_timeframe":details,"detail_errors":detail_errors,"groups":groups,"liquidity_quality":quality,
                  "derivatives_context":optional},None
    records=[]
    for s,a,e in batches(stage2,eligible):
        records.append(a)
        if a["detail_errors"]: errors.append({"instId":s,"phase":"detail","error":a["detail_errors"]})
    groups={h+"_"+d:{"A":[],"B":[],"C":[]} for h in V3_GROUPS for d in ("up","down")}
    for a in records:
        for g,v in a["groups"].items(): groups[g][v["grade"]].append(a["instId"])
    counts={g:{k:len(v) for k,v in x.items()} for g,x in groups.items()}
    full=sum(len(a["multi_timeframe"])==4 for a in records)
    warmed=sum(len(a["multi_timeframe"])==4 and all(b["count"]>=200 for b in a["multi_timeframe"].values()) for a in records)
    base_counts={g:{k:sum(a["groups"][g]["base_grade"]==k for a in records) for k in ("A","B","C")} for g in groups}
    quality_stats={tier:{"count":sum(a["liquidity_quality"]["tier"]==tier for a in records),"pass":sum(a["liquidity_quality"]["tier"]==tier and a["liquidity_quality"]["liquidity_pass"] for a in records),"fail":sum(a["liquidity_quality"]["tier"]==tier and not a["liquidity_quality"]["liquidity_pass"] for a in records)} for tier in ("under_10m","10m_plus")}
    summary={"engine":"V3.3","rule":LIVE_RULE,"source":BASE,"config":cfg,"snapshot_utc":utc(cutoff),
       "finished_utc":dt.datetime.now(dt.timezone.utc).isoformat(),"policy_revision":policy["revision"],"policy_groups":policy["groups"],"live_contracts":len(live),"ticker_count":len(tickers),
       "target_count":len(targets),"crypto_count":len(crypto),"excluded_non_crypto":len(excluded),"unknown_category":len(unknown),
       "volume_eligible":len(eligible),"volume_below":below,"volume_missing":sum(e["phase"]=="volume" for e in errors),
       "four_period_complete":full,"four_period_warmed":warmed,"detail_missing":len(records)-full,
       "funding_available":sum(a["derivatives_context"]["funding"] is not None for a in records),
       "open_interest_available":sum(a["derivatives_context"]["open_interest"] is not None for a in records),
       "open_interest_error":oi_error,"groups":counts,"before_liquidity_groups":base_counts,"liquidity_tiers":quality_stats,"classification_limit":"A/B/C are rule grades, not probabilities; derivatives data contextual only; no trading or strategy validation"}
    report={**summary,"records":records,"groups_symbols":groups,"errors":errors,"excluded":excluded,"unknown":unknown}
    Path("radar-result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False))
    print("V3_SUMMARY",json.dumps(summary),flush=True)
    for a in records:
        print("V3_RESULT",json.dumps(a,allow_nan=False),flush=True)
    for e in errors: print("V3_MISSING",json.dumps(e),flush=True)
    print("V3_EXCLUDED",json.dumps({"non_crypto":excluded,"unknown":unknown}),flush=True)
    if not crypto: raise SystemExit("No confirmed crypto category records; cannot claim full coverage")
    if crypto and len(eligible)==0 and below==0: raise SystemExit("No usable volume records")


# V3.1 point-in-time combined-rule evaluation; no trades or return guarantees.
BT_HOURS = {"long":72,"medium":24,"short":6}
BT_GROUPS = tuple(h+"_"+d for h in BT_HOURS for d in ("up","down"))
def historical_rows(symbol,bar,begin,end):
    width=PERIODS[bar]*60000
    cursor=end+1
    data={}
    max_pages=math.ceil((end-begin)/width/100)+10
    for _ in range(max_pages):
        raw=api("market/history-candles",instId=symbol,bar=bar,after=str(cursor),limit=100)
        if not raw: break
        stamps=[int(r[0]) for r in raw if len(r)>=9]
        if not stamps or min(stamps)>=cursor: raise ValueError("history pagination failed to advance")
        for r in raw:
            if len(r)<9 or r[8]!="1": continue
            t=int(r[0])
            if t<begin or t+width>end: continue
            vals=list(map(float,r[1:8]))
            if not all(math.isfinite(x) for x in vals) or min(vals[:4])<=0 or vals[1]<max(vals[0],vals[2],vals[3]) or vals[2]>min(vals[0],vals[3]) or min(vals[4:])<0:
                raise ValueError("invalid historical candle")
            if t in data and data[t]!=r: raise ValueError("conflicting duplicate historical candles")
            data[t]=r
        cursor=min(stamps)
        if cursor<=begin: break
        time.sleep(.16)
    else: raise ValueError("history pagination exhausted")
    rows=[data[k] for k in sorted(data)]
    if not rows: raise ValueError("no confirmed historical candles")
    if any(int(b[0])-int(a[0])!=width for a,b in zip(rows,rows[1:])): raise ValueError("gap in historical confirmed candles")
    if end-(int(rows[-1][0])+width)>=width+120000: raise ValueError("stale historical candles")
    return rows

def future_direction(rows,i,hours,direction):
    # Signal on close of i. Reference next candle open; exit at chosen future candle close.
    n=hours*4
    forward=rows[i+1:i+n+1]
    if len(forward)!=n: return None
    ref=float(forward[0][1]); close=float(forward[-1][4])
    direction_num=1 if direction=="up" else -1
    high=max(float(r[2]) for r in forward); low=min(float(r[3]) for r in forward)
    return {"reference_open":ref,"exit_close":close,"directional_return_pct":100*direction_num*(close/ref-1),
        "max_favorable_pct":100*(high/ref-1) if direction_num==1 else 100*(1-low/ref),
        "max_adverse_pct":100*(low/ref-1) if direction_num==1 else 100*(1-high/ref),
        "reference_utc":utc(forward[0][0]),"exit_utc":utc(int(forward[-1][0])+900000)}

def event_stats(events):
    n=len(events)
    if not n:return {"sample":0,"positive":0,"negative":0,"flat":0,"direction_accuracy":None,"median_directional_pct":None,"mean_directional_pct":None,"median_max_adverse_pct":None}
    ret=[e["directional_return_pct"] for e in events]
    return {"sample":n,"positive":sum(x>0 for x in ret),"negative":sum(x<0 for x in ret),"flat":sum(x==0 for x in ret),
       "direction_accuracy":sum(x>0 for x in ret)/n,"median_directional_pct":statistics.median(ret),
       "mean_directional_pct":statistics.mean(ret),"median_max_adverse_pct":statistics.median(e["max_adverse_pct"] for e in events)}

# V3.2 pre-specified research hypotheses, not live grades.
RESEARCH_MODELS=("continuation","pullback_recovery","divergence_reversal")
RESEARCH_RULE="models-v3.2-fixed"
def model_signals(details,prior,h,d):
    want="bullish" if d=="up" else "bearish"
    opposite="bearish" if d=="up" else "bullish"
    s=1 if d=="up" else -1
    short=details["15m"];prev=prior.get("15m")
    result={k:False for k in RESEARCH_MODELS}
    if not prev or any(details[b].get("count",0)<200 for b in V3_BARS):return result
    htf=("1D","4H") if h=="long" else ("4H","1H")
    background=all(details[b]["trend"]==want for b in htf) and details["1D"]["trend"]!=opposite
    if h=="long": background=background and details["1H"]["trend"]!=opposite
    hist=short.get("histogram_x2",[])
    volume=short.get("quote_volume_ratio_to_prior20_median")
    macd_ok=bool(hist and s*hist[-1]>0)
    ratio_ok=volume is not None and volume>=1.0
    structure=short["trend"]==want
    breakout=short["breakout_up" if d=="up" else "breakout_down"]
    level=short["resistance_20" if d=="up" else "support_20"]
    atr=short.get("atr14",0)
    extension_ok=bool(atr and level and abs(short["close"]-level)<=1.5*atr)
    opposed=short["top" if d=="up" else "bottom"]
    # Continuation: close-confirmed breakout with higher trend, same-direction momentum and no excessive extension.
    result["continuation"]=bool(background and structure and macd_ok and ratio_ok and breakout and extension_ok and not opposed)
    # Pullback: prior short close at/beyond EMA20 against the main direction, now reclaim or MACD cross.
    cross=s*(prev["close"]-prev["ema20"])<=0 and s*(short["close"]-short["ema20"])>0
    momentum_cross=short["gold" if d=="up" else "dead"]
    prior_pullback=prev["trend"]!=want or s*(prev["close"]-prev["ema20"])<=0
    not_extended=bool(atr and abs(short["close"]-short["ema20"])<=2*atr)
    result["pullback_recovery"]=bool(background and prior_pullback and structure and (cross or momentum_cross) and macd_ok and ratio_ok and not_extended and not opposed)
    # Reversal: confirmed relevant-timeframe divergence, prior opposite/mixed structure,
    # primary not still directional against candidate, and 1H / 15m structure confirmation.
    primary={"long":"1D","medium":"4H","short":"1H"}[h]
    p=details[primary];before=prior.get(primary)
    div=p.get("bottom" if d=="up" else "top")
    opposing_div=p.get("top" if d=="up" else "bottom")
    result["divergence_reversal"]=bool(before and div and not opposing_div and before["trend"]!=want and p["trend"]!=opposite and
        details["1H"]["trend"]==want and structure and macd_ok and ratio_ok and (breakout or cross or momentum_cross) and not opposed and
        (extension_ok if breakout else not_extended))
    return result

def research_selftest():
    def fixture(up):
        return {"trend":"bullish" if up else "bearish","count":249,"close":101 if up else 99,"ema20":100,
           "histogram_x2":[0.5,1] if up else [-0.5,-1],"quote_volume_ratio_to_prior20_median":1.5,
           "breakout_up":up,"breakout_down":not up,"resistance_20":100 if up else 105,"support_20":95 if up else 100,
           "atr14":2,"gold":up,"dead":not up,"top":False,"bottom":False}
    up={b:fixture(True) for b in V3_BARS};down={b:fixture(False) for b in V3_BARS}
    assert model_signals(up,up,"medium","up")["continuation"]
    assert model_signals(down,down,"short","down")["continuation"]
    assert not model_signals(down,down,"short","up")["continuation"]
    prior={**up,"15m":fixture(False)}
    assert model_signals(up,prior,"short","up")["pullback_recovery"]
    assert not model_signals(up,up,"short","up")["pullback_recovery"]
    r={**up,"4H":{**up["4H"],"trend":"mixed","bottom":True}}
    prior={**up,"4H":fixture(False)}
    assert model_signals(r,prior,"medium","up")["divergence_reversal"]
    r["4H"]["trend"]="bearish"
    assert not model_signals(r,prior,"medium","up")["divergence_reversal"]
    low={**up,"15m":{**up["15m"],"quote_volume_ratio_to_prior20_median":0.5}}
    assert not any(model_signals(low,prior,"medium","up").values())
    print("MODEL_SELFTEST PASS 8 assertions",flush=True)


# V3.4 research only: replay the candle-verifiable subset of the V3.3 gate.
# No fabricated ticker, inferred spread, or quote timestamp.
LIQ_BT_RULE="v3.3-candle-gate-only"
def historical_candle_gate(rows,volume,details,direction):
    quality=liquidity_quality(rows,{"quote_usdt":volume},{},0,details)
    # Missing quotes are explicitly omitted from this *research* subset.
    # All other live hard and entry requirements are preserved.
    quote_reasons={"best bid/ask missing or invalid","ticker timestamp missing"}
    assert quote_reasons.issubset(quality["liquidity_reasons"])
    hard=[r for r in quality["liquidity_reasons"] if r not in quote_reasons]
    proxy={**quality,"liquidity_reasons":hard,"liquidity_pass":not hard}
    result=liquidity_grade({"grade":"A","reasons":[]},proxy,details,direction)
    return {"pass":result["grade"]=="A","tier":quality["tier"],"reasons":result["reasons"],
            "quote_status":"UNVERIFIED","full_live_pass":None}

def liq_bt_stats(events):
    values=[e["directional_return_pct"] for e in events]
    wins=[v for v in values if v>0];losses=[-v for v in values if v<0]
    return {**event_stats(events),
            "mean_positive_directional_pct":statistics.mean(wins) if wins else None,
            "mean_negative_magnitude_pct":statistics.mean(losses) if losses else None,
            "directional_payoff_ratio":statistics.mean(wins)/statistics.mean(losses) if wins and losses else None,
            "worst_observed_adverse_pct":min((e["max_adverse_pct"] for e in events),default=None)}

def liquidity_backtest_selftest():
    rows=[[str(i*900000),"100","102","99","101","1","1","20000","1"] for i in range(96)]
    details={"15m":{"quote_volume_ratio_to_prior20_median":1.5,"atr14":1,"close":101,
                    "resistance_20":100,"support_20":102},"1H":{"quote_volume_ratio_to_prior20_median":1}}
    gate=historical_candle_gate(rows,1920000,details,"up")
    assert gate["pass"] and gate["quote_status"]=="UNVERIFIED" and gate["full_live_pass"] is None
    assert historical_candle_gate(rows,1920000,details,"down")["pass"]
    low={**details,"15m":{**details["15m"],"quote_volume_ratio_to_prior20_median":1.49}}
    assert not historical_candle_gate(rows,1920000,low,"up")["pass"]
    assert historical_candle_gate(rows,10000000,low,"up")["pass"]
    inactive=[r.copy() for r in rows]
    for r in inactive[:7]:r[7]="0"
    assert not historical_candle_gate(inactive,1780000,details,"up")["pass"]
    concentrated=[r.copy() for r in rows];concentrated[0][7]="1000000"
    assert not historical_candle_gate(concentrated,2900000,details,"up")["pass"]
    extended={**details,"15m":{**details["15m"],"close":101.01}}
    assert not historical_candle_gate(rows,1920000,extended,"up")["pass"]
    assert liq_bt_stats([])["directional_payoff_ratio"] is None
    print("LIQ_BT_SELFTEST PASS 8 assertions",flush=True)

def replay_multi(series,start,split,end,min_volume,models=False,liquidity_research=False,evo_research=False):
    from bisect import bisect_right
    bar_closes={b:[int(r[0])+PERIODS[b]*60000 for r in series[b]] for b in V3_BARS}
    rows=series["15m"]
    # Recalculate rolling 249-candle indicators only from bars closed by the simulated timestamp.
    cache={b:{} for b in V3_BARS}
    strategies=("strict_A","structure_baseline")+ (RESEARCH_MODELS if models else ())+(("strict_A_candle_gate",) if liquidity_research else ())
    events={k:{g:[] for g in BT_GROUPS} for k in strategies}
    model_counts={k:{g:0 for g in BT_GROUPS} for k in RESEARCH_MODELS} if models else {}
    last_exit={}; eval_count=0; missing_history=0; below_volume=0
    signal_counts={g:0 for g in BT_GROUPS}
    base_counts={g:0 for g in BT_GROUPS}
    gate_counts={g:{"under_10m":{"pass":0,"reject":0},"10m_plus":{"pass":0,"reject":0}} for g in BT_GROUPS}
    for i,ts in enumerate(bar_closes["15m"]):
        if not start<=ts<end: continue
        indices={b:bisect_right(bar_closes[b],ts)-1 for b in V3_BARS}
        if i<95 or any(j<199 for j in indices.values()): missing_history+=1; continue
        window=rows[i-95:i+1]
        volume=sum(float(r[7]) for r in window)
        if volume<min_volume: below_volume+=1; continue
        details={}
        for b,j in indices.items():
            if j not in cache[b]:
                cache[b][j]=indicator(series[b][max(0,j-248):j+1],b)
            details[b]=cache[b][j]
            assert bar_closes[b][j]<=ts
        prior={}
        if models:
            for b,j in indices.items():
                k=j-1
                if k<199: continue
                if k not in cache[b]: cache[b][k]=indicator(series[b][max(0,k-248):k+1],b)
                prior[b]=cache[b][k]
                assert bar_closes[b][k]<bar_closes[b][j]<=ts
        eval_count+=1
        segment="earlier" if ts<split else "later_holdout"
        for h,hours in BT_HOURS.items():
            exit_ts=ts+hours*3600000
            # Do not let an earlier event overlap the holdout or run past available data.
            for d in ("up","down"):
                g=h+"_"+d; want="bullish" if d=="up" else "bearish"
                strict=v3_grade(details,h,d)["grade"]=="A"
                baseline=all(details[b]["trend"]==want for b in V3_BARS)
                hypotheses=model_signals(details,prior,h,d) if models else {}
                for name,ok in hypotheses.items():
                    if ok: model_counts[name][g]+=1
                gate=None
                if strict and liquidity_research:
                    gate=historical_candle_gate(window,volume,details,d)
                    gate_counts[g][gate["tier"]]["pass" if gate["pass"] else "reject"]+=1
                if strict: signal_counts[g]+=1
                if baseline: base_counts[g]+=1
                if (segment=="earlier" and exit_ts>split) or exit_ts>bar_closes["15m"][-1]: continue
                candidates=(("strict_A",strict),("structure_baseline",baseline),*hypotheses.items())
                if liquidity_research: candidates+=(("strict_A_candle_gate",bool(gate and gate["pass"])),)
                for strategy,ok in candidates:
                    # One open observation per strategy, horizon and symbol, regardless of direction.
                    key=(strategy,h,segment)
                    if not ok or ts<last_exit.get(key,0): continue
                    e=future_direction(rows,i,hours,d)
                    if e is None: continue
                    event={**e,"signal_close_utc":utc(ts),"segment":segment,"direction":d,"horizon_hours":hours,
                       "evidence_close_utc":{b:details[b]["confirmed_close_utc"] for b in V3_BARS}}
                    if evo_research and strategy=="strict_A_candle_gate":event["evo_features"]=evo_features(details,d)
                    if liquidity_research:
                        event.update({"quote_volume_24h":volume,"tier":"under_10m" if volume<10000000 else "10m_plus",
                                      "historical_candle_gate":gate if strategy!="structure_baseline" else None})
                    events[strategy][g].append(event);last_exit[key]=exit_ts
    return {"evaluated":eval_count,"missing_history":missing_history,"below_volume":below_volume,"raw_A_signals":signal_counts,"raw_baseline_signals":base_counts,"raw_model_signals":model_counts,"events":events,**({"raw_gate_counts":gate_counts} if liquidity_research else {})}

def bt_selftest():
    test=[[str(i*900000),"100","102","99","101","1","1","100","1"] for i in range(30)]
    e=future_direction(test,2,6,"up")
    assert e["reference_utc"]==utc(3*900000) and e["exit_utc"]==utc(27*900000)
    assert abs(e["directional_return_pct"]-1)<1e-8
    assert future_direction(test,2,6,"down")["directional_return_pct"]<0
    assert future_direction(test,10,6,"up") is None
    assert event_stats([])["direction_accuracy"] is None
    assert event_stats([e])["sample"]==1 and event_stats([e])["positive"]==1
    from bisect import bisect_right
    assert bisect_right([900000,1800000,2700000],1800000)-1==1
    print("BT_SELFTEST PASS 7 assertions",flush=True)

# Candidate selection is restricted to fixed additional filters. Two held-out
# partitions are frozen, never used to choose the candidate, and cannot overlap
# a prior approved/attempted validation epoch. Comparisons are paired subsets.
def evo_stats(es, filters):
    chosen=[e for e in es if all(e["evo_features"].get(k,False) for k in filters)]
    return liq_bt_stats(chosen)

def evo_gate(base,candidate):
    # Descriptive risk controls, not statistically independent probability evidence.
    n=base["sample"];m=candidate["sample"]
    return bool(n>=40 and m>=30 and m/n>=0.60 and
        candidate["direction_accuracy"]>=base["direction_accuracy"]+0.10 and
        candidate["median_directional_pct"]>0 and
        candidate["median_directional_pct"]>=base["median_directional_pct"] and
        candidate["median_max_adverse_pct"]>=base["median_max_adverse_pct"])

def evo_decision(records,policy,start,split1,split2,end,complete):
    iso=lambda e,k: int(dt.datetime.fromisoformat(e[k]).timestamp()*1000)
    segments=((start,split1),(split1,split2),(split2,end))
    results={}; new_groups={g:list(v) for g,v in policy["groups"].items()}
    # A decision is allowed only on a fresh non-overlapping validation epoch.
    fresh=(policy["last_epoch_end"] is None or dt.datetime.fromisoformat(policy["last_epoch_end"])<=dt.datetime.fromtimestamp(split1/1000,dt.timezone.utc))
    for g in BT_GROUPS:
        es=[e for r in records for e in r["events"]["strict_A_candle_gate"][g]]
        p=[ [e for e in es if lo<=iso(e,"signal_close_utc")<hi and iso(e,"exit_utc")<=hi] for lo,hi in segments]
        base_filter=policy["groups"].get(g,[])
        bases=[evo_stats(x,base_filter) for x in p]
        options=[]
        for k in EVO_FILTERS:
            if k in base_filter:continue
            f=base_filter+[k]; st=evo_stats(p[0],f)
            if evo_gate(bases[0],st):options.append((st["direction_accuracy"],st["median_directional_pct"],k,f))
        # Deterministic training-only selection; never search holdout for an alternative.
        selected=max(options,default=None)
        result={"champion_filters":base_filter,"champion":bases,"selected":None,"checks":[],"promote":False}
        if selected:
            f=selected[3];stats=[evo_stats(x,f) for x in p]
            checks=[evo_gate(b,c) for b,c in zip(bases,stats)]
            result.update({"selected":f,"challenger":stats,"checks":checks,"promote":bool(complete and fresh and all(checks))})
            if result["promote"]:new_groups[g]=f
        results[g]=result
    promotion=bool(complete and fresh and any(g["promote"] for g in results.values()))
    # Record completed fresh evaluation even without promotion to prevent repeat selection.
    decision={"schema":EVO_SCHEMA,"revision":policy["revision"]+int(promotion),"groups":new_groups,"last_epoch_end":utc(end)} if complete and fresh else policy
    return {"groups":results,"fresh_epoch":fresh,"complete":complete,"promotion":promotion,"checkpoint_changed":decision!=policy,"before_policy":policy,"next_policy":decision,
        "limitations":"Only candle-reconstructable V3.3 A subsets; actual historical bid/ask and timestamps unverified. Filters never broaden A. Three chronological partitions, no exit crossing boundary; correlated events and fixed cohort, no fill/cost/portfolio simulation. Not a forecast probability."}

def evo_selftest():
    b={"sample":50,"direction_accuracy":0.5,"median_directional_pct":0.1,"median_max_adverse_pct":-2}
    c={"sample":35,"direction_accuracy":0.7,"median_directional_pct":0.3,"median_max_adverse_pct":-1}
    assert evo_gate(b,c)
    assert not evo_gate(b,{**c,"sample":29})
    assert not evo_gate(b,{**c,"direction_accuracy":0.55})
    assert not evo_gate(b,{**c,"median_max_adverse_pct":-3})
    assert not evo_gate(b,{**c,"median_directional_pct":-0.1})
    base={"grade":"A","reasons":[]}
    assert evo_grade(base,{},"up",["volume_2"])["grade"]=="B"
    assert evo_grade({"grade":"C","reasons":[]},{},"up",[])["grade"]=="C"
    assert evo_grade(base,{},"up",[])==base
    print("EVO_SELFTEST PASS 8 assertions",flush=True)

def run_multi_backtest(cfg):
    v3_selftest();bt_selftest()
    models=cfg["mode"]=="model_backtest"
    evo_research=cfg["mode"]=="evolution_backtest"
    liquidity_research=cfg["mode"]=="liquidity_backtest" or evo_research
    if evo_research:evo_selftest()
    if liquidity_research: liquidity_backtest_selftest()
    if models: research_selftest()
    symbols=sorted(set(cfg["symbols"]))
    if not 1<=len(symbols)<=(12 if evo_research else 6):raise ValueError("backtest symbol count outside supported bounds")
    days=int(cfg.get("backtest_days",30))
    if not 14<=days<=60:raise ValueError("backtest_days 14–60")
    cutoff=int(time.time()*1000)//900000*900000
    day=86400000
    # Common signal window ends 72h before the latest available close, to allow all horizons.
    end=cutoff-3*day;start=end-days*day;split=start+int(days*2/3)*day
    if evo_research:
        if days!=60 or float(cfg["min_quote_volume"])!=1000000:raise ValueError("evolution requires fixed 60 days and 1m turnover")
        # Fixed 28-day UTC epochs avoid repeatedly trying overlapping holdouts.
        end=((cutoff-3*day)//(28*day))*(28*day)
        start=end-60*day;split=end-28*day;split2=end-14*day
        policy=read_evo_policy()
    available={i["instId"]:i for i in api("public/instruments",instType="SWAP") if i.get("settleCcy")=="USDT" and i.get("state")=="live"}
    records=[];errors=[]
    for symbol in symbols:
        try:
            if category(available.get(symbol,{}))!="crypto":raise ValueError("not a verified currently active crypto perpetual")
            series={b:historical_rows(symbol,b,start-250*PERIODS[b]*60000,cutoff) for b in V3_BARS}
            result=replay_multi(series,start,split,end,float(cfg["min_quote_volume"]),models=models,liquidity_research=liquidity_research,evo_research=evo_research)
            result["instId"]=symbol
            result["history"]={b:{"count":len(r),"first_open_utc":utc(r[0][0]),"last_close_utc":utc(int(r[-1][0])+PERIODS[b]*60000)} for b,r in series.items()}
            records.append(result)
            print("BT_SYMBOL",json.dumps({k:v for k,v in result.items() if k!="events"}),flush=True)
        except Exception as e:
            errors.append({"instId":symbol,"error":str(e)})
            print("BT_MISSING",json.dumps(errors[-1]),flush=True)
    stats={}
    statfn=liq_bt_stats if liquidity_research else event_stats
    for strategy in ("strict_A","structure_baseline")+(RESEARCH_MODELS if models else ())+(("strict_A_candle_gate",) if liquidity_research else ()) :
        stats[strategy]={}
        for g in BT_GROUPS:
            es=[e for r in records for e in r["events"][strategy][g]]
            stats[strategy][g]={"all":statfn(es),"earlier":statfn([e for e in es if e["segment"]=="earlier"]),
                "later_holdout":statfn([e for e in es if e["segment"]=="later_holdout"])}
    summary={"engine":"V3.2" if models else "V3.1","rule":RESEARCH_RULE if models else V3_RULE,"source":BASE,"config":cfg,"signal_start_utc":utc(start),"holdout_start_utc":utc(split),
       "signal_end_utc":utc(end),"history_cutoff_utc":utc(cutoff),"horizon_hours":BT_HOURS,"requested_symbols":symbols,
       "successful_symbols":len(records),"failed_symbols":len(errors),"evaluated_windows":sum(r["evaluated"] for r in records),
       "missing_history_windows":sum(r["missing_history"] for r in records),"below_volume_windows":sum(r["below_volume"] for r in records),
       "statistics":stats,"limitations":"fixed current-active named cohort, survivorship/selection and market-regime bias; 249-bar rolling windows; no fees, slippage, funding, liquidation, fills, capital, or return simulation; overlapping cross-symbol events are correlated; direction statistics are not profit or probabilities; chronological holdout is not external validation; no tuned thresholds"}
    if liquidity_research:
        summary.update({"engine":"V3.4-research","rule":LIQ_BT_RULE,
           "quote_status":"UNVERIFIED: historical best bid/ask and ticker timestamp not acquired",
           "full_live_v33_validation":False,
           "raw_gate_counts":{g:{tier:{k:sum(r["raw_gate_counts"][g][tier][k] for r in records) for k in ("pass","reject")}
                                  for tier in ("under_10m","10m_plus")} for g in BT_GROUPS},
           "paired_holdout":{g:{tier:{k:liq_bt_stats([e for r in records for e in r["events"]["strict_A"][g]
                 if e["segment"]=="later_holdout" and e["tier"]==tier and e["historical_candle_gate"]["pass"]==(k=="pass")])
                 for k in ("pass","reject")} for tier in ("under_10m","10m_plus")} for g in BT_GROUPS},
           "additional_limits":"candle-only policy comparison; separate strategy clocks select different observations; paired_holdout partitions the same baseline observations and is descriptive; payoff ratio uses theoretical directional changes, adverse excursion is not account drawdown; never a trade simulation; full quote gate untested"})
    if evo_research:
        complete=set(symbols)==EVO_COHORT and len(records)==len(symbols) and not errors and all(r["missing_history"]==0 for r in records)
        decision=evo_decision(records,policy,start,split,split2,end,complete)
        decision.update({"engine":"V3.5-evolution","config":cfg,"window_start_utc":utc(start),"validation1_start_utc":utc(split),"validation2_start_utc":utc(split2),"epoch_end_utc":utc(end),"history_cutoff_utc":utc(cutoff),"successful_symbols":len(records),"failed_symbols":len(errors),"required_cohort":sorted(EVO_COHORT),"quote_status":"UNVERIFIED","full_live_v33_validation":False})
        summary["evolution"]=decision
        print("EVO_SUMMARY",json.dumps(decision,allow_nan=False),flush=True)
    Path("radar-result.json").write_text(json.dumps({**summary,"records":records,"errors":errors},ensure_ascii=False,indent=2,allow_nan=False))
    print("BT_SUMMARY",json.dumps(summary,allow_nan=False),flush=True)
    if not records: raise SystemExit("No usable historical cohort records")


def main():
    selftest()
    cfg=DEFAULTS.copy()
    p=Path("okx-radar-request.json")
    if p.exists(): cfg.update(json.loads(p.read_text()))
    if cfg["bar"] not in PERIODS or cfg["signal"] not in SIGNALS or cfg["mode"] not in {"scan","deep","train","backtest","multi","multi_backtest","model_backtest","liquidity_backtest","evolution_backtest"} or cfg["volume_bar"] not in {"4H","15m"}: raise ValueError("invalid query")
    if not isinstance(cfg["symbols"],list) or not 2<=int(cfg["hist_count"])<=10 or not 0<=int(cfg["deep_limit"])<=20: raise ValueError("invalid query limits")
    if not math.isfinite(float(cfg["min_quote_volume"])) or float(cfg["min_quote_volume"])<0: raise ValueError("invalid volume threshold")
    if cfg["mode"] in ("multi_backtest","model_backtest","liquidity_backtest","evolution_backtest"):
        run_multi_backtest(cfg)
        return
    if cfg["mode"]=="multi":
        run_v3(cfg)
        return
    instruments=api("public/instruments",instType="SWAP")
    live={i["instId"] for i in instruments if i.get("settleCcy")=="USDT" and i.get("state")=="live" and i["instId"].endswith("-USDT-SWAP")}
    tickers={t["instId"]:t for t in api("market/tickers",instType="SWAP") if t["instId"] in live}
    targets=sorted(set(cfg["symbols"]) if cfg["symbols"] else live)
    if cfg["mode"] in ("deep","train","backtest") and (not cfg["symbols"] or len(targets)>10): raise ValueError("deep/train/backtest requires 1-10 named symbols")
    def calc(symbol):
        try:
            if symbol not in tickers: raise ValueError("not active or ticker unavailable")
            t=tickers[symbol]
            rows=candles(symbol,cfg["bar"])
            a=indicator(rows,cfg["bar"])
            vb=cfg["volume_bar"]; vrows=rows if cfg["bar"]==vb else candles(symbol,vb)
            a.update({"instId":symbol,"last":t["last"],"ticker_utc":utc(t["ts"]),"volume24":volume24(vrows,vb),
                      "volume_base_rolling24h":t.get("volCcy24h"),"bid":t.get("bidPx"),"ask":t.get("askPx")})
            if cfg["mode"]=="backtest": a["backtest"]=research_backtest(rows,cfg["bar"],cfg["signal"])
            if cfg["mode"]!="scan": a["last_candles"]=rows[-30:]
            return a,None
        except Exception as e: return None,{"instId":symbol,"error":str(e)}
    records=[]; errors=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i in range(0,len(targets),4):
            for a,e in pool.map(calc,targets[i:i+4]):
                if e: errors.append(e)
                else: records.append(a)
            time.sleep(.45)
    hits=sorted([a for a in records if a["volume24"]["quote_usdt"]>=float(cfg["min_quote_volume"]) and matches(a,cfg["signal"],int(cfg["hist_count"]))],key=lambda a:a["volume24"]["quote_usdt"],reverse=True)
    detail_targets=records if cfg["mode"] in ("deep","train") else hits[:int(cfg["deep_limit"])] if cfg["mode"]=="scan" else []
    for a in detail_targets:
        details={}; detail_errors={}
        for bar in ("1D","4H","1H","15m"):
            try:
                details[bar]=indicator(candles(a["instId"],bar),bar) if bar!=cfg["bar"] else {k:v for k,v in a.items() if k not in ("last_candles","backtest","volume24")}
            except Exception as e: detail_errors[bar]=str(e)
            time.sleep(.2)
        a["multi_timeframe"]=details
        a["detail_errors"]=detail_errors
        trends=[details.get(b,{}).get("trend") for b in ("1D","4H","1H","15m")]
        a["alignment"]="unanimous_bullish" if all(t=="bullish" for t in trends) else "unanimous_bearish" if all(t=="bearish" for t in trends) else "mixed_or_missing"
        a["risk_notes"]=["divergence is not a reversal confirmation","ATR measures volatility, not a stop recommendation","support/resistance can fail","risk/reward requires independently specified entry, invalidation and target"]
        if cfg["mode"]=="train": a["training_questions"]=["Identify higher-timeframe trend and structure independently.","Is lower-timeframe movement pullback, reversal or unresolved? What confirms or invalidates it?","Compare price, MACD, relative volume and ATR.","Propose hypothetical entry, invalidation and target; calculate R/R. Do not reveal answer until learner responds."]
    report={"source":BASE,"finished_utc":dt.datetime.now(dt.timezone.utc).isoformat(),"config":cfg,"live_contracts":len(live),"ticker_count":len(tickers),
            "target_count":len(targets),"scanned":len(records),"error_count":len(errors),"errors":errors,"hits":hits,"records":records,"market_symbols":sorted(live)}
    Path("radar-result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False))
    print("RADAR_SUMMARY",json.dumps({k:v for k,v in report.items() if k not in ("records","hits","market_symbols","errors")}|{"hits":len(hits)}),flush=True)
    for a in (records if cfg["mode"]!="scan" else hits):
        clean={k:v for k,v in a.items() if k!="last_candles"}
        print("RADAR_RESULT",json.dumps(clean,allow_nan=False),flush=True)
    for e in errors: print("RADAR_MISSING",json.dumps(e),flush=True)
    if not records: raise SystemExit("No usable records")
    if errors: print("PARTIAL_COVERAGE: missing records explicitly excluded",flush=True)
    if any(a.get("detail_errors") for a in detail_targets): print("PARTIAL_DETAILS: see detail_errors",flush=True)

if __name__=="__main__": main()
