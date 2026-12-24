#!/usr/bin/env python3
"""Historical OHLC replay for the live Neptune OCO Variant A engine."""
import csv, json, os
from pathlib import Path
import oco_engine as e

DATA=Path("backtest_data")
OUT=Path("backtest_results"); OUT.mkdir(exist_ok=True)
os.environ["OCO_DB_PATH"]=str(OUT/"replay.sqlite3")
e.DB_PATH=str(OUT/"replay.sqlite3")
e.init_db()

def read(name):
    with (DATA/name).open() as f:
        return [{k:(int(r[k]) if k=="time" else float(r[k])) for k in ("time","open","high","low","close","volume")} for r in csv.DictReader(f)]

m1=read("min1.csv"); m5=read("min5.csv")
if not m1 or not m5: raise SystemExit("Missing candles")
s=e.STATE["NAS100_USDT"]
s.update({"m1":[],"m5":[],"range":None,"oco":None,"position":None,
          "last_m1":None,"last_m5":None,"last_range_key":None,"health":"OK","last_error":None})
# Replay in chronological order; each M1 candle is processed only after it closes.
for i,bar in enumerate(m1):
    if i < 10: continue
    hist1=m1[:i+1]
    hist5=[x for x in m5 if x["time"]+300 <= bar["time"]+60]
    if len(hist5)<12: continue
    e.process("NAS100_USDT",hist1[-500:],hist5[-500:])
    s["last_m1"]=bar["time"]
    s["last_m5"]=hist5[-1]["time"]

with e.db() as c:
    trades=[dict(x) for x in c.execute("SELECT * FROM trades ORDER BY id")]
    events=[dict(x) for x in c.execute("SELECT * FROM events ORDER BY id")]
    open_pos=s["position"]
    ambiguous=sum(x["event"]=="AMBIGUOUS_DUAL_BOUNDARY_BAR" for x in events)
    rejected=sum(x["event"]=="REJECT_BEFORE_MIDPOINT" for x in events)
closed=len(trades); wins=sum(t["pnl_points"]>0 for t in trades)
losses=sum(t["pnl_points"]<0 for t in trades)
net=sum(t["pnl_points"] for t in trades)
rs=[t["r_multiple"] or 0 for t in trades]
equity=peak=dd=0.0
for t in trades:
    equity+=t["pnl_points"]; peak=max(peak,equity); dd=max(dd,peak-equity)
report={
 "symbol":"NAS100_USDT","period_utc":["2026-11-01T00:00:00Z","2026-11-15T00:00:00Z"],
 "m1_candles":len(m1),"m5_candles":len(m5),"closed_trades":closed,
 "wins":wins,"losses":losses,"win_rate_pct":round(100*wins/closed,2) if closed else None,
 "net_points":round(net,4),"net_R":round(sum(rs),4),"max_drawdown_points":round(dd,4),
 "ambiguous_dual_boundary_bars":ambiguous,"rejected_before_midpoint":rejected,
 "open_position_at_end":open_pos,"trades":trades,
 "note":"OHLC-only replay; when entry and stop are both touched in one candle, order is unknowable."
}
(OUT/"report.json").write_text(json.dumps(report,indent=2))
with (OUT/"trades.csv").open("w",newline="") as f:
    fields=list(trades[0]) if trades else ["id","symbol","direction","opened_at","closed_at","entry","exit","pnl_points","r_multiple"]
    w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(trades)
print(json.dumps({k:v for k,v in report.items() if k not in ("trades","open_position_at_end")},indent=2))
