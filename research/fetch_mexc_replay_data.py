#!/usr/bin/env python3
"""Download complete closed MEXC Futures M1/M15 candles in bounded time chunks."""
import csv, json, time, urllib.parse, urllib.request
from pathlib import Path
from datetime import datetime, timezone

SYMBOL="NAS100_USDT"
START_UTC="2026-11-27T00:00:00Z"
END_UTC="2026-12-25T00:00:00Z"
BASE="https://contract.mexc.com/api/v1/contract/kline/"
OUT=Path("backtest_data"); OUT.mkdir(exist_ok=True)

def epoch(s): return int(datetime.fromisoformat(s.replace("Z","+00:00")).timestamp())
START,END=epoch(START_UTC),epoch(END_UTC)

def fetch(interval,seconds):
    rows={}
    # 480 candles per request, avoiding API range/response limits.
    cursor=START
    while cursor<END:
        stop=min(END,cursor+seconds*480)
        q=urllib.parse.urlencode({"interval":interval,"start":cursor,"end":stop})
        url=BASE+SYMBOL+"?"+q
        req=urllib.request.Request(url,headers={"User-Agent":"Neptune-Research-Replay/1.0"})
        with urllib.request.urlopen(req,timeout=30) as resp: obj=json.loads(resp.read().decode())
        data=obj.get("data") if isinstance(obj,dict) else None
        if not isinstance(data,dict) or not isinstance(data.get("time"),list):
            raise RuntimeError(f"Unexpected MEXC response {interval}: {str(obj)[:500]}")
        for i,t in enumerate(data["time"]):
            t=int(t)
            if START<=t<END and t+seconds<=int(time.time()):
                rows[t]={"time":t,"open":float(data["open"][i]),"high":float(data["high"][i]),
                  "low":float(data["low"][i]),"close":float(data["close"][i]),
                  "volume":float(data.get("vol",[0]*len(data["time"]))[i])}
        cursor=stop
        time.sleep(0.12)
    return [rows[k] for k in sorted(rows)]

def main():
    for interval,sec in (("Min1",60),("Min15",900)):
        rows=fetch(interval,sec)
        path=OUT+Path("min1.csv" if sec==60 else "min15.csv")
        with path.open("w",newline="") as f:
            w=csv.DictWriter(f,fieldnames=["time","open","high","low","close","volume"])
            w.writeheader();w.writerows(rows)
        expected=len(range(START,END,sec))
        print(json.dumps({"interval":interval,"received":len(rows),"expected":expected,
          "complete":len(rows)==expected,"file":str(path)}))
        if len(rows)!=expected: raise SystemExit(f"Incomplete {interval} dataset: {len(rows)}/{expected}")
    # Warmup requirement: prepend 500 M1 and 14 M15 candles.
    # This downloader starts at the replay boundary; the workflow below fetches warmup separately.

if __name__=="__main__": main()
