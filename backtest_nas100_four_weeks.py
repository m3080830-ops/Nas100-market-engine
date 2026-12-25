#!/usr/bin/env python3
import csv,json,os,sqlite3
from pathlib import Path
from datetime import datetime,timezone
import oco_engine as e

WINDOWS=[
("nov_first","2026-11-01T00:00:00Z","2026-11-08T00:00:00Z"),
("nov_last","2026-11-24T00:00:00Z","2026-12-01T00:00:00Z"),
("dec_first","2026-12-01T00:00:00Z","2026-12-08T00:00:00Z"),
("dec_last","2026-12-18T00:00:00Z","2026-12-25T00:00:00Z"),
]
def epoch(s): return int(datetime.fromisoformat(s.replace("Z","+00:00")).timestamp())
def read(path):
 with open(path) as f:return [{k:(int(r[k]) if k=="time" else float(r[k])) for k in ("time","open","high","low","close","volume")} for r in csv.DictReader(f)]
def stats(trades,events):
 n=len(trades); wins=sum(t["pnl_points"]>0 for t in trades); losses=sum(t["pnl_points"]<0 for t in trades)
 pts=sum(t["pnl_points"] for t in trades); rs=[t["r_multiple"] for t in trades if t["r_multiple"] is not None]
 gp=sum(t["pnl_points"] for t in trades if t["pnl_points"]>0); gl=-sum(t["pnl_points"] for t in trades if t["pnl_points"]<0)
 eq=peak=dd=0
 for t in trades:
  eq+=t["pnl_points"];peak=max(peak,eq);dd=max(dd,peak-eq)
 counts={}
 for x in events: counts[x["event"]]=counts.get(x["event"],0)+1
 return {"trades":n,"wins":wins,"losses":losses,"win_rate_pct":round(wins/n*100,2) if n else None,"net_points":round(pts,4),"net_R":round(sum(rs),4),"avg_R":round(sum(rs)/len(rs),4) if rs else None,"profit_factor":round(gp/gl,4) if gl else None,"max_drawdown_points":round(dd,4),"trail_activated":counts.get("TRAIL_ACTIVATED",0),"trail_updates":counts.get("TRAIL_UPDATE",0),"ranges":counts.get("RANGE_DETECTED",0),"oco_armed":counts.get("OCO_ARMED",0),"rejected_before_midpoint":counts.get("REJECT_BEFORE_MIDPOINT",0),"ambiguous":counts.get("AMBIGUOUS_DUAL_BOUNDARY_BAR",0),"expired":counts.get("RANGE_EXPIRED",0),"open_position":bool(e.STATE["NAS100_USDT"]["position"]),"open_oco":bool(e.STATE["NAS100_USDT"]["oco"]),"event_counts":counts}
def main():
 all_results=[]
 for name,start_s,end_s in WINDOWS:
  start,end=epoch(start_s),epoch(end_s)
  m1=read(f"data/{name}_min1.csv");m15=read(f"data/{name}_min15.csv")
  w1=[x for x in m1 if start<=x["time"]<end];w15=[x for x in m15 if start<=x["time"]<end]
  warm1=[x for x in m1 if x["time"]<start];warm15=[x for x in m15 if x["time"]<start]
  exp1=(end-start)//60;exp15=(end-start)//900
  miss1=exp1-len(w1);miss15=exp15-len(w15)
  if miss1 or miss15 or len(warm1)<500 or len(warm15)<500:
   all_results.append({"window":name,"period_utc":[start_s,end_s],"status":"INCOMPLETE_DATA","m1":len(w1),"expected_m1":exp1,"missing_m1":miss1,"m15":len(w15),"expected_m15":exp15,"missing_m15":miss15,"warmup_m1":len(warm1),"warmup_m15":len(warm15)})
   continue
  dbpath=f"results/{name}.sqlite";Path(dbpath).parent.mkdir(exist_ok=True)
  for suffix in ("","-wal","-shm"):
   try:os.remove(dbpath+suffix)
   except FileNotFoundError:pass
  e.DB_PATH=dbpath;e.STATE={"NAS100_USDT":e._empty_state()};e.init_db()
  s=e.STATE["NAS100_USDT"];s.update({"m1":warm1[-500:],"m15":warm15[-500:],"last_m1":warm1[-1]["time"],"last_m15":warm15[-1]["time"],"health":"OK"})
  for bar in w1:
   close_ts=bar["time"]+60
   h1=[x for x in m1 if x["time"]<=bar["time"]][-500:]
   h15=[x for x in m15 if x["time"]+900<=close_ts][-500:]
   e.now=lambda ts=close_ts:datetime.fromtimestamp(ts,timezone.utc).isoformat().replace("+00:00","Z")
   e.process("NAS100_USDT",h1,h15)
   s["last_m1"]=bar["time"]
   if h15:s["last_m15"]=h15[-1]["time"]
  with e.db() as c:
   trades=[dict(x) for x in c.execute("select * from trades order by id")]
   events=[dict(x) for x in c.execute("select * from events order by id")]
  result={"window":name,"period_utc":[start_s,end_s],"status":"COMPLETED","candles":{"m1":len(w1),"m15":len(w15),"warmup_m1":len(warm1),"warmup_m15":len(warm15)},"configuration":{"variant":e.ENGINE_VARIANT,"range_timeframe":e.RANGE_TIMEFRAME,"range_bars":e.RANGE_BARS,"min_range_pct":e.MIN_RANGE_PCT,"max_range_pct":e.MAX_RANGE_PCT,"ttl_m15_bars":e.RANGE_TTL_BARS,"pivot_left_right":[e.PIVOT_LEFT,e.PIVOT_RIGHT],"trail_activation_R":e.TRAIL_ACTIVATION_R,"trail_left_right":[e.TRAIL_LEFT,e.TRAIL_RIGHT],"tp_R":e.TP_R_MULTIPLE},"metrics":stats(trades,events),"trades":trades,"events":events,"open_position_at_end":s["position"],"open_oco_at_end":s["oco"]}
  all_results.append(result)
  Path(f"results/{name}.json").write_text(json.dumps(result,indent=2))
 Path("results/four_week_report.json").write_text(json.dumps(all_results,indent=2))
 print(json.dumps([{k:v for k,v in x.items() if k not in ("trades","events","open_position_at_end","open_oco_at_end")} for x in all_results],indent=2))
if __name__=="__main__":main()
