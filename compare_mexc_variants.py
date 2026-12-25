#!/usr/bin/env python3
"""Side-by-side MEXC NAS100 replay: deployed M5 engine vs research M15/N12 variant."""
import csv, json, os, sqlite3, sys
from pathlib import Path
from datetime import datetime, timezone
import oco_engine as engine

START_UTC=os.environ.get("START_UTC","2026-12-11T00:00:00Z")
END_UTC=os.environ.get("END_UTC","2026-12-18T00:00:00Z")
START=int(datetime.fromisoformat(START_UTC.replace("Z","+00:00")).timestamp())
END=int(datetime.fromisoformat(END_UTC.replace("Z","+00:00")).timestamp())
DATA=Path("backtest_data"); OUT=Path("backtest_results"); OUT.mkdir(exist_ok=True)
def read_csv(name):
    with (DATA/name).open() as f:
        return [{k:(int(r[k]) if k=="time" else float(r[k])) for k in ("time","open","high","low","close","volume")} for r in csv.DictReader(f)]
m1=read_csv("min1.csv"); m5=read_csv("min5.csv")
win1=[x for x in m1 if START<=x["time"]<END]
win5=[x for x in m5 if START<=x["time"]<END]
warm1=[x for x in m1 if x["time"]<START]; warm5=[x for x in m5 if x["time"]<START]
expected1=list(range(START,END,60)); expected5=list(range(START,END,300))
missing1=sorted(set(expected1)-{x["time"] for x in win1})
missing5=sorted(set(expected5)-{x["time"] for x in win5})
if len(warm1)<500 or len(warm5)<500 or missing1 or missing5:
    report={"status":"INCOMPLETE_DATA","symbol":"NAS100_USDT","period_utc":[START_UTC,END_UTC],
      "m1_received":len(win1),"m1_expected":len(expected1),"m1_missing":len(missing1),
      "m5_received":len(win5),"m5_expected":len(expected5),"m5_missing":len(missing5),
      "warmup_m1":len(warm1),"warmup_m5":len(warm5)}
    (OUT/"comparison.json").write_text(json.dumps(report,indent=2)); print(json.dumps(report,indent=2)); sys.exit(0)

def stats(trades):
    eq=peak=dd=0.0
    for t in trades:
        eq+=t["pnl_points"]; peak=max(peak,eq); dd=max(dd,peak-eq)
    wins=[t for t in trades if t["pnl_points"]>0]; losses=[t for t in trades if t["pnl_points"]<0]
    gp=sum(t["pnl_points"] for t in wins); gl=abs(sum(t["pnl_points"] for t in losses))
    rs=[t["r_multiple"] for t in trades if t.get("r_multiple") is not None]
    return {"trades":len(trades),"wins":len(wins),"losses":len(losses),
      "win_rate_pct":round(100*len(wins)/len(trades),2) if trades else None,
      "net_points":round(sum(t["pnl_points"] for t in trades),4),
      "net_R":round(sum(rs),4),"average_R":round(sum(rs)/len(rs),4) if rs else None,
      "profit_factor":round(gp/gl,4) if gl else (None if not gp else "Infinity"),
      "max_drawdown_points":round(dd,4)}

def run_current():
    dbfile=OUT/"current.sqlite3"
    for suffix in ("","-wal","-shm"):
        try: Path(str(dbfile)+suffix).unlink()
        except FileNotFoundError: pass
    engine.DB_PATH=str(dbfile); engine.TP_R_MULTIPLE=0.5; engine.TRAIL_LEFT=2; engine.TRAIL_RIGHT=2
    engine.STATE={s:engine._empty_state() for s in engine.SYMBOLS}
    engine.init_db()
    s=engine.STATE["NAS100_USDT"]
    s.update({"m1":warm1[-500:],"m5":warm5[-500:],"last_m1":warm1[-1]["time"],"last_m5":warm5[-1]["time"],"health":"OK"})
    for bar in win1:
        close_ts=bar["time"]+60
        h1=[x for x in m1 if x["time"]<=bar["time"]]
        h5=[x for x in m5 if x["time"]+300<=close_ts]
        engine.now=lambda ts=close_ts:datetime.fromtimestamp(ts,timezone.utc).isoformat()
        engine.process("NAS100_USDT",h1[-500:],h5[-500:])
        s["last_m1"]=bar["time"]
        if h5:s["last_m5"]=h5[-1]["time"]
    c=sqlite3.connect(dbfile); c.row_factory=sqlite3.Row
    trades=[dict(x) for x in c.execute("SELECT * FROM trades ORDER BY id")]
    events=[dict(x) for x in c.execute("SELECT * FROM events ORDER BY id")]
    c.close()
    return {"config":{"range_tf":"M5","range_bars":8,"min_range_pct":0.003,"max_range_pct":None,
      "trail_activation":"immediate (engine swing trailing)","swing_m1":"2/2","tp_R":0.5},
      "metrics":stats(trades),"trades":trades,
      "events":{k:sum(1 for x in events if x["event"]==k) for k in sorted({x["event"] for x in events})},
      "open_position_at_end":s["position"],"open_oco_at_end":s["oco"]}

def make_m15():
    buckets={}
    for b in m1:
        close=b["time"]+60
        bucket=(b["time"]//900)*900
        z=buckets.setdefault(bucket,{"time":bucket,"open":b["open"],"high":b["high"],"low":b["low"],"close":b["close"],"volume":0.0,"n":0})
        z["high"]=max(z["high"],b["high"]);z["low"]=min(z["low"],b["low"]);z["close"]=b["close"];z["volume"]+=b["volume"];z["n"]+=1
    return [v for k,v in sorted(buckets.items()) if v["n"]==15 and k+900<=END]

def confirmed_pivots(candles,left=2,right=2):
    out=[]
    i=len(candles)-1-right
    if i<left:return out
    c=candles[i]; l=candles[i-left:i]; r=candles[i+1:i+right+1]
    hi=c["high"]>max(x["high"] for x in l+r)
    lo=c["low"]<min(x["low"] for x in l+r)
    if hi != lo:out.append(("H" if hi else "L",i,c["high"] if hi else c["low"]))
    return out

def run_better():
    m15=make_m15()
    trades=[]; events={}; active=None; armed=None; pos=None
    last_m15_time=None; last_swing_idx=-1
    def ev(name):events[name]=events.get(name,0)+1
    for i,bar in enumerate(win1):
        close_ts=bar["time"]+60
        hist1=[x for x in m1 if x["time"]<=bar["time"]]
        # Range candidates become available only after a complete M15 close.
        closed15=[x for x in m15 if x["time"]+900<=close_ts]
        if closed15 and closed15[-1]["time"]!=last_m15_time:
            last_m15_time=closed15[-1]["time"]
            if active is None and armed is None and pos is None and len(closed15)>=12:
                w=closed15[-12:]; hi=max(x["high"] for x in w); lo=min(x["low"] for x in w)
                mid=(hi+lo)/2; width=(hi-lo)/mid if mid else 0
                if 0.005<=width<=0.015:
                    active={"high":hi,"low":lo,"mid":mid,"formed_at":last_m15_time+900,
                      "expires_at":last_m15_time+900+16*900,"width_pct":width*100}
                    ev("RANGE_DETECTED")
        if active and close_ts>active["formed_at"] and close_ts>=active["expires_at"]:
            active=None;ev("EXPIRED")
        if active and close_ts>active["formed_at"]:
            if bar["low"]<=active["mid"]<=bar["high"]:
                armed={"high":active["high"],"low":active["low"],"mid":active["mid"],"armed_at":bar["time"]}
                ev("OCO_ARMED")
            elif bar["high"]>=active["high"] or bar["low"]<=active["low"]:
                active=None;ev("REJECT_BEFORE_MIDPOINT")
        if armed and bar["time"]>armed["armed_at"]:
            hitL=bar["high"]>=armed["high"];hitS=bar["low"]<=armed["low"]
            if hitL and hitS:
                ev("AMBIGUOUS_DUAL_BOUNDARY_BAR");armed=None;active=None
            elif hitL or hitS:
                direction="LONG" if hitL else "SHORT"; entry=armed["high"] if hitL else armed["low"]
                pos={"direction":direction,"entry":entry,"sl":armed["mid"],"initial_sl":armed["mid"],
                  "entry_time":bar["time"],"range_high":armed["high"],"range_low":armed["low"],"mfe":0.0}
                armed=None;active=None;last_swing_idx=-1;ev("PAPER_ENTRY")
        if pos and bar["time"]>pos["entry_time"]:
            risk=abs(pos["entry"]-pos["initial_sl"])
            favorable=(bar["high"]-pos["entry"]) if pos["direction"]=="LONG" else (pos["entry"]-bar["low"])
            pos["mfe"]=max(pos["mfe"],favorable)
            hit=(bar["low"]<=pos["sl"]) if pos["direction"]=="LONG" else (bar["high"]>=pos["sl"])
            if hit:
                exitp=pos["sl"]; pnl=(exitp-pos["entry"]) if pos["direction"]=="LONG" else (pos["entry"]-exitp)
                trades.append({"direction":pos["direction"],"opened_at":datetime.fromtimestamp(pos["entry_time"]+60,timezone.utc).isoformat(),
                  "closed_at":datetime.fromtimestamp(close_ts,timezone.utc).isoformat(),"entry":pos["entry"],"exit":exitp,
                  "exit_reason":"SL","pnl_points":pnl,"r_multiple":pnl/risk if risk else None,
                  "initial_sl":pos["initial_sl"],"final_sl":pos["sl"],"range_high":pos["range_high"],"range_low":pos["range_low"]})
                pos=None;ev("PAPER_EXIT_SL")
            elif risk>0 and pos["mfe"]>=0.5*risk:
                # A confirmed M1 pivot is usable only at the close of its second right-hand candle.
                ps=confirmed_pivots(hist1,2,2)
                for typ,idx,price in ps:
                    if idx<=last_swing_idx:continue
                    if pos["direction"]=="LONG" and typ=="L" and price>pos["sl"]:
                        pos["sl"]=price;last_swing_idx=idx;ev("TRAIL_UPDATE")
                    elif pos["direction"]=="SHORT" and typ=="H" and price<pos["sl"]:
                        pos["sl"]=price;last_swing_idx=idx;ev("TRAIL_UPDATE")
    return {"config":{"range_tf":"M15","range_bars":12,"min_range_pct":0.005,"max_range_pct":0.015,
      "ttl_m15":16,"trail_activation_R":0.5,"swing_m1":"2/2","tp_R":None},
      "metrics":stats(trades),"trades":trades,"events":events,
      "open_position_at_end":pos,"open_oco_at_end":armed,"open_range_at_end":active}

current=run_current(); better=run_better()
report={"status":"COMPLETED","symbol":"NAS100_USDT","source":"MEXC Futures public contract kline API",
 "period_utc":[START_UTC,END_UTC],"data":{"m1":len(win1),"m5":len(win5),"warmup_m1":len(warm1),"warmup_m5":len(warm5),
 "expected_m1":len(expected1),"expected_m5":len(expected5),"missing_m1":len(missing1),"missing_m5":len(missing5)},
 "current_deployed_logic":current,"better_research_variant":better,
 "method_note":"Closed M1/M5/M15 candles only; 500 prior M1/M5 candles seeded. Better variant M15 windows use fully closed bars; trailing updates only on confirmed M1 pivots and become active on following candle. OHLC cannot determine intrabar ordering if both boundaries are touched. No fees, funding or slippage."}
(OUT/"comparison.json").write_text(json.dumps(report,indent=2))
for name,obj in (("current",current),("better",better)):
    with (OUT/f"{name}_trades.csv").open("w",newline="") as f:
        rows=obj["trades"]; fields=list(rows[0]) if rows else ["direction","opened_at","closed_at","entry","exit","exit_reason","pnl_points","r_multiple","initial_sl","final_sl","range_high","range_low"]
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
print(json.dumps({"status":report["status"],"data":report["data"],"current":current["metrics"],"better":better["metrics"],
 "current_events":current["events"],"better_events":better["events"]},indent=2))
