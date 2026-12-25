#!/usr/bin/env python3
"""Download MEXC NAS100 candles plus 500-bar live-style warmup."""
import csv, json, os, time, urllib.parse, urllib.request
from pathlib import Path
from datetime import datetime, timezone
SYMBOL="NAS100_USDT"
START_ISO=os.environ.get("START_UTC","2026-12-24T23:00:00Z")
END_ISO=os.environ.get("END_UTC","2026-12-25T09:00:00Z")
def epoch(s): return int(datetime.fromisoformat(s.replace("Z","+00:00")).astimezone(timezone.utc).timestamp())
START,END=epoch(START_ISO),epoch(END_ISO)
BASE="https://contract.mexc.com/api/v1/contract/kline"
OUT=Path("backtest_data"); OUT.mkdir(exist_ok=True)
def get(interval,step):
    warm_start=START-500*step
    rows={}; cursor=warm_start
    while cursor<END:
        stop=min(END,cursor+step*1900)
        url=f"{BASE}/{SYMBOL}?"+urllib.parse.urlencode({"interval":interval,"start":cursor,"end":stop})
        req=urllib.request.Request(url,headers={"User-Agent":"Neptune-Variant-A-Backtest/1.0"})
        with urllib.request.urlopen(req,timeout=30) as response: payload=json.loads(response.read())
        if not payload.get("success") or not isinstance(payload.get("data"),dict):
            raise RuntimeError(f"MEXC API error {interval}: {str(payload)[:800]}")
        d=payload["data"]; keys=("time","open","high","low","close")
        lengths=[len(d.get(k,[])) for k in keys]
        if len(set(lengths))!=1: raise RuntimeError(f"Inconsistent arrays {interval}: {lengths}")
        ts=d.get("time",[]); vol=d.get("vol",[0]*len(ts))
        for i,v in enumerate(ts):
            t=int(v)
            if warm_start<=t<END:
                rows[t]={"timestamp_utc":datetime.fromtimestamp(t,timezone.utc).isoformat().replace("+00:00","Z"),"time":t,
                    "open":float(d["open"][i]),"high":float(d["high"][i]),"low":float(d["low"][i]),"close":float(d["close"][i]),
                    "volume":float(vol[i]) if i<len(vol) else 0.0}
        cursor=stop; time.sleep(.12)
    result=[rows[k] for k in sorted(rows)]
    path=OUT / f"{interval.lower()}.csv"
    with path.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=["timestamp_utc","time","open","high","low","close","volume"]); w.writeheader(); w.writerows(result)
    window=[x for x in result if START<=x["time"]<END]
    expected=(END-START)//step
    warm=[x for x in result if x["time"]<START]
    return {"interval":interval,"file":str(path),"all_candles":len(result),"warmup_candles":len(warm),
        "window_candles":len(window),"expected_window":expected,"coverage_pct":round(100*len(window)/expected,2) if expected else None,
        "first_utc":result[0]["timestamp_utc"] if result else None,"last_utc":result[-1]["timestamp_utc"] if result else None}
if __name__=="__main__":
    status={"symbol":SYMBOL,"period_utc":[START_ISO,END_ISO],"warmup_bars":500,"results":{},"errors":{}}
    for interval,step in (("Min1",60),("Min5",300),("Min15",900)):
        try: status["results"][interval]=get(interval,step)
        except Exception as exc:
            status["errors"][interval]=f"{type(exc).__name__}: {exc}"
            (OUT/f"{interval.lower()}.csv").write_text("timestamp_utc,time,open,high,low,close,volume\n")
    status["status"]="API_ERROR" if status["errors"] else ("NO_DATA" if not any(x["window_candles"] for x in status["results"].values()) else "DOWNLOADED")
    (OUT/"download_status.json").write_text(json.dumps(status,indent=2)); print(json.dumps(status,indent=2))
