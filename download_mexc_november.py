#!/usr/bin/env python3
"""Download MEXC Futures NAS100 candles for a fixed UTC window."""
import csv, json, time, urllib.parse, urllib.request
from pathlib import Path
from datetime import datetime, timezone

SYMBOL="NAS100_USDT"
START=int(datetime(2026,11,1,tzinfo=timezone.utc).timestamp())
END=int(datetime(2026,11,15,tzinfo=timezone.utc).timestamp())
BASE="https://contract.mexc.com/api/v1/contract/kline"
OUT=Path("backtest_data"); OUT.mkdir(exist_ok=True)

def get(interval, step):
    rows={}
    cursor=START
    while cursor < END:
        stop=min(END, cursor+step*1990)
        url=f"{BASE}/{SYMBOL}?"+urllib.parse.urlencode({"interval":interval,"start":cursor,"end":stop})
        req=urllib.request.Request(url,headers={"User-Agent":"Neptune-Variant-A-Backtest/1.0"})
        with urllib.request.urlopen(req,timeout=30) as response:
            payload=json.loads(response.read())
        if not payload.get("success") or not isinstance(payload.get("data"),dict):
            raise RuntimeError(f"MEXC API error ({interval}): {payload}")
        d=payload["data"]
        for i,t in enumerate(d.get("time",[])):
            t=int(t)
            if START <= t < END:
                rows[t]={"timestamp_utc":datetime.fromtimestamp(t,timezone.utc).isoformat(),
                         "time":t,"open":float(d["open"][i]),"high":float(d["high"][i]),
                         "low":float(d["low"][i]),"close":float(d["close"][i]),
                         "volume":float(d.get("vol",[0]*len(d["time"]))[i])}
        cursor=stop
        time.sleep(0.12)
    result=[rows[k] for k in sorted(rows)]
    path=OUT/f"{interval.lower()}.csv"
    with path.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=["timestamp_utc","time","open","high","low","close","volume"])
        w.writeheader(); w.writerows(result)
    expected=(END-START)//step
    if len(result) < expected*0.98:
        raise RuntimeError(f"Incomplete {interval} data: got {len(result)}, expected about {expected}")
    print(f"{interval}: {len(result)} candles, {result[0]['timestamp_utc']} -> {result[-1]['timestamp_utc']}")
    return result

if __name__=="__main__":
    get("Min1",60)
    get("Min5",300)
