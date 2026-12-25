#!/usr/bin/env python3
"""Replay the actual M15/N12 oco_engine.py against MEXC NAS100 closed candles."""
import csv, json, os, sqlite3
from pathlib import Path
from datetime import datetime, timezone
import oco_engine as e

START_UTC=os.environ.get("START_UTC","2026-12-11T00:00:00Z")
END_UTC=os.environ.get("END_UTC","2026-12-18T00:00:00Z")
START=int(datetime.fromisoformat(START_UTC.replace("Z","+00:00")).timestamp())
END=int(datetime.fromisoformat(END_UTC.replace("Z","+00:00")).timestamp())
DATA=Path("backtest_data"); OUT=Path("backtest_results"); OUT.mkdir(exist_ok=True)
def read(name):
    with (DATA/name).open() as f:
        return [{k:(int(r[k]) if k=="time" else float(r[k])) for k in ("time","open","high","low","close","volume")} for r in csv.DictReader(f)]
m1=read("min1.csv"); m15=read("min15.csv")
win1=[x for x in m1 if START<=x["time"]<END]
win15=[x for x in m15 if START<=x["time"]<END]
warm1=[x for x in m1 if x["time"]<START]; warm15=[x for x in m15 if x["time"]<START]
expected1=list(range(START,END,60)); expected15=list(range(START,END,900))
missing1=sorted(set(expected1)-{x["time"] for x in win1})
missing15=sorted(set(expected15)-{x["time"] for x in win15})
report={"symbol":"NAS100_USDT","source":"MEXC Futures public API","period_utc":[START_UTC,END_UTC],
 "data":{"m1":len(win1),"m15":len(win15),"warmup_m1":len(warm1),"warmup_m15":len(warm15),
 "expected_m1":len(expected1),"expected_m15":len(expected15),"missing_m1":len(missing1),"missing_m15":len(missing15)}}
if len(warm1)<500 or len(warm15)<12 or missing1 or missing15:
    report.update({"status":"INCOMPLETE_DATA","note":"No replay: complete MEXC data and warmup required."})
    (OUT/"m15_live_replay.json").write_text(json.dumps(report,indent=2)); print(json.dumps(report,indent=2)); raise SystemExit(0)

dbfile=OUT/"m15_live_replay.sqlite3"
for suffix in ("","-wal","-shm"):
    try: Path(str(dbfile)+suffix).unlink()
    except FileNotFoundError: pass
e.DB_PATH=str(dbfile); e.init_db()
e.STATE={sym:e._empty_state() for sym in e.SYMBOLS}
s=e.STATE["NAS100_USDT"]
s.update({"m1":warm1[-500:],"m15":warm15[-500:],"last_m1":warm1[-1]["time"],
 "last_m15":warm15[-1]["time"],"health":"OK"})
for bar in win1:
    close_ts=bar["time"]+60
    hist1=[x for x in m1 if x["time"]<=bar["time"]]
    hist15=[x for x in m15 if x["time"]+900<=close_ts]
    e.now=lambda ts=close_ts:datetime.fromtimestamp(ts,timezone.utc).isoformat()
    e.process("NAS100_USDT",hist1[-500:],hist15[-500:])
    s["last_m1"]=bar["time"]
    if hist15:s["last_m15"]=hist15[-1]["time"]
with e.db() as conn:
    trades=[dict(x) for x in conn.execute("SELECT * FROM trades ORDER BY id")]
    events=[dict(x) for x in conn.execute("SELECT * FROM events ORDER BY id")]
wins=[t for t in trades if t["pnl_points"]>0]; losses=[t for t in trades if t["pnl_points"]<0]
gp=sum(t["pnl_points"] for t in wins); gl=abs(sum(t["pnl_points"] for t in losses))
equity=peak=dd=0.0
for t in trades:
    equity+=t["pnl_points"]; peak=max(peak,equity); dd=max(dd,peak-equity)
rs=[t["r_multiple"] for t in trades if t["r_multiple"] is not None]
event_counts={}
for x in events:event_counts[x["event"]]=event_counts.get(x["event"],0)+1
report.update({"status":"COMPLETED","configuration":{"range_tf":"M15","range_bars":12,
 "min_range_pct":0.005,"max_range_pct":0.015,"ttl_m15":16,"pivot_left_right":"2/2",
 "swing_selection":"highest confirmed pivot high + lowest confirmed pivot low in last 12 closed M15 bars",
 "trailing_activation_R":0.5,"trailing_swing_m1":"2/2","fixed_tp":False},
 "metrics":{"trades":len(trades),"wins":len(wins),"losses":len(losses),
 "win_rate_pct":round(100*len(wins)/len(trades),2) if trades else None,
 "net_points":round(sum(t["pnl_points"] for t in trades),4),
 "net_R":round(sum(rs),4),"average_R":round(sum(rs)/len(rs),4) if rs else None,
 "profit_factor":round(gp/gl,4) if gl else (None if not gp else "Infinity"),
 "max_drawdown_points":round(dd,4)},
 "events":event_counts,"open_position_at_end":s["position"],"open_oco_at_end":s["oco"],
 "open_range_at_end":s["range"],"trades":trades,
 "note":"Actual current oco_engine.py replay; MEXC closed M1/M15 candles only, seeded with prior closed history. No fixed TP. No fees, funding or slippage. If both SL and a favorable extreme occur in one OHLC candle, stop-first handling is conservative."})
(OUT/"m15_live_replay.json").write_text(json.dumps(report,indent=2))
with (OUT/"m15_live_trades.csv").open("w",newline="") as f:
    fields=list(trades[0]) if trades else ["id","symbol","direction","opened_at","closed_at","entry","exit","exit_reason","pnl_points","r_multiple"]
    w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(trades)
print(json.dumps({k:v for k,v in report.items() if k!="trades"},indent=2))
