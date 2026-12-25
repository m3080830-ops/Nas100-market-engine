#!/usr/bin/env python3
"""Download exact MEXC Futures NAS100 candles for an environment-defined UTC window."""
import csv, json, os, time, urllib.parse, urllib.request
from pathlib import Path
from datetime import datetime, timezone

SYMBOL = "NAS100_USDT"
START_ISO = os.environ.get("START_UTC", "2026-12-24T23:00:00Z")
END_ISO = os.environ.get("END_UTC", "2026-12-25T02:00:00Z")

def parse_utc(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)

START = int(parse_utc(START_ISO).timestamp())
END = int(parse_utc(END_ISO).timestamp())
BASE = "https://contract.mexc.com/api/v1/contract/kline"
OUT = Path("backtest_data")
OUT.mkdir(exist_ok=True)

def get(interval, step):
    rows = {}
    cursor = START
    while cursor < END:
        stop = min(END, cursor + step * 1990)
        url = f"{BASE}/{SYMBOL}?" + urllib.parse.urlencode(
            {"interval": interval, "start": cursor, "end": stop}
        )
        req = urllib.request.Request(
            url, headers={"User-Agent": "Neptune-Variant-A-Backtest/1.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as response:
            payload = json.loads(response.read())
        if not payload.get("success") or not isinstance(payload.get("data"), dict):
            raise RuntimeError(f"MEXC API error ({interval}): {str(payload)[:1000]}")
        data = payload["data"]
        lengths = [len(data.get(key, [])) for key in ("time", "open", "high", "low", "close")]
        if len(set(lengths)) != 1:
            raise RuntimeError(f"MEXC returned inconsistent {interval} arrays: {lengths}")
        times = data.get("time", [])
        volumes = data.get("vol", [0] * len(times))
        for i, raw_time in enumerate(times):
            t = int(raw_time)
            if START <= t < END:
                rows[t] = {
                    "timestamp_utc": datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z"),
                    "time": t,
                    "open": float(data["open"][i]),
                    "high": float(data["high"][i]),
                    "low": float(data["low"][i]),
                    "close": float(data["close"][i]),
                    "volume": float(volumes[i]) if i < len(volumes) else 0.0,
                }
        cursor = stop
        time.sleep(0.12)

    result = [rows[k] for k in sorted(rows)]
    path = OUT / f"{interval.lower()}.csv"
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["timestamp_utc", "time", "open", "high", "low", "close", "volume"]
        )
        writer.writeheader()
        writer.writerows(result)
    expected = (END - START) // step
    return {
        "interval": interval,
        "file": str(path),
        "candles": len(result),
        "expected": expected,
        "coverage_pct": round(100 * len(result) / expected, 2) if expected else None,
        "first_utc": result[0]["timestamp_utc"] if result else None,
        "last_utc": result[-1]["timestamp_utc"] if result else None,
    }

if __name__ == "__main__":
    status = {
        "symbol": SYMBOL,
        "period_utc": [START_ISO, END_ISO],
        "start_epoch": START,
        "end_epoch_exclusive": END,
        "results": {},
        "errors": {},
    }
    for interval, step in (("Min1", 60), ("Min5", 300)):
        try:
            status["results"][interval] = get(interval, step)
        except Exception as exc:
            status["errors"][interval] = f"{type(exc).__name__}: {exc}"
            (OUT / f"{interval.lower()}.csv").write_text(
                "timestamp_utc,time,open,high,low,close,volume\n"
            )
    status["status"] = (
        "API_ERROR" if status["errors"] else
        "NO_DATA" if not any(x["candles"] for x in status["results"].values()) else
        "DOWNLOADED"
    )
    (OUT / "download_status.json").write_text(json.dumps(status, indent=2))
    print(json.dumps(status, indent=2))
