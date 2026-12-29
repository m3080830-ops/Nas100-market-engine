#!/usr/bin/env python3
"""Download MEXC Futures M1/M15 closed candles plus replay warmup."""
import csv,json,time,urllib.parse,urllib.request
from pathlib import Path
from datetime import datetime
SYMBOL="NAS100_USDT"; START_UTC="2026-11-27T00:00:00Z"; END_UTC="2026-12-25T00:00:00Z"
BASE="https://contract.mexc.com/api/v1/contract/kline/"; OUT=Path("backtest_data"); OUT.mkdir(exist_ok=True)
def epoch(s): return int(datetime.fromisoformat(s.replace("Z","+00:00")).timestamp())
START,END=epoch(START_UTC),epoch(END_UTC)
def fetch(interval,seconds,warmup):
    begin=START-warmup*seconds; rows={}; cursor=begin
    while cursor<END:
        stop=min(END,cursor+seconds*480)
        q=urllib.parse.urlencode({"interval":interval,"start":cursor,"end":stop})
        req=urllib.request.Request(BASE+SYMBOL+"?"+q,headers={"User-Agent":"Neptune-Research-Replay/1.0"})
        with urllib.request.urlopen(req,timeout=30) as resp: obj=json.loads(resp.read().decode())
        d=obj.get("data") if isinstance(obj,dict) else None
        if not isinstance(d,dict) or not isinstance(d.get("time"),list):
            raise RuntimeError(f"Unexpected MEXC response {interval}: {str(obj)[:500]}")
        for i,t in enumerate(d["time"]):
            t=int(t)
            if begin<=t<END and t+seconds<=int(time.time()):
                rows[t]={"time":t,"open":float(d["open"][i]),"high":float(d["high"][i]),
                "low":float(d["low"][i]),"close":float(d["close"][i]),
                "volume":float(d.get("vol",[0]*len(d["time"]))[i])}
        cursor=stop; time.sleep(0.12)
    return [rows[k] for k in sorted(rows)],begin
def main():
    for interval,sec,warm in (("Min1",60,500),):
        rows,begin=fetch(interval,sec,warm); path=OUT/("min1.csv" if sec==60 else "min15.csv")
        with path.open("w",newline="") as f:
            w=csv.DictWriter(f,fieldnames=["time","open","high","low","close","volume"])
            w.writeheader();w.writerows(rows)
        expected=len(range(begin,END,sec))
        print(json.dumps({"interval":interval,"received":len(rows),"expected":expected,
          "warmup_required":warm,"warmup_received":sum(x["time"]<START for x in rows),"file":str(path)}))
        print(json.dumps({"coverage_start_utc":datetime.fromtimestamp(rows[0]["time"]).isoformat()+"Z" if rows else None,
          "coverage_end_utc":datetime.fromtimestamp(rows[-1]["time"]).isoformat()+"Z" if rows else None,
          "missing_expected_timestamps":expected-len(rows),"partial_data_accepted":len(rows)>=501}))
        if sec==60 and len(rows)<501: raise SystemExit(f"Insufficient M1 data: need 501 candles, got {len(rows)}")
if __name__=="__main__":main()
