#!/usr/bin/env python3
"""Download at least one week of Yahoo Finance gold futures 1-minute OHLCV."""
import json
from pathlib import Path

import pandas as pd
import yfinance as yf

TICKER = "GC=F"  # COMEX gold futures continuous front-month
PERIOD = "7d"
INTERVAL = "1m"
OUT = Path("data/yahoo_gold_gc_1m_7d.csv")
META = Path("data/yahoo_gold_gc_1m_7d_meta.json")


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    frame = yf.download(
        TICKER,
        period=PERIOD,
        interval=INTERVAL,
        auto_adjust=False,
        actions=False,
        prepost=False,
        progress=False,
        threads=False,
    )
    if frame is None or frame.empty:
        raise RuntimeError(f"Yahoo returned no rows for {TICKER} {PERIOD}/{INTERVAL}")

    if isinstance(frame.columns, pd.MultiIndex):
        # yfinance may return either (Price, Ticker) or (Ticker, Price).
        if TICKER in frame.columns.get_level_values(-1):
            frame.columns = frame.columns.get_level_values(0)
        elif TICKER in frame.columns.get_level_values(0):
            frame.columns = frame.columns.get_level_values(1)
        else:
            raise RuntimeError(f"Unexpected Yahoo columns: {frame.columns}")

    frame.columns = [str(c).strip().lower().replace(" ", "_") for c in frame.columns]
    required = ["open", "high", "low", "close", "volume"]
    missing = [c for c in required if c not in frame.columns]
    if missing:
        raise RuntimeError(f"Missing OHLCV columns: {missing}; got {list(frame.columns)}")

    idx = pd.DatetimeIndex(frame.index)
    if idx.tz is None:
        # Yahoo intraday indexes should be timezone-aware; do not silently guess.
        raise RuntimeError("Yahoo returned timezone-naive timestamps; refusing ambiguous UTC conversion")
    frame = frame.copy()
    frame.index = idx.tz_convert("UTC")
    frame.index.name = "timestamp_utc"
    frame = frame[required].apply(pd.to_numeric, errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    if frame.empty:
        raise RuntimeError("No valid OHLC rows after normalization")

    frame.reset_index().to_csv(OUT, index=False, date_format="%Y-%m-%dT%H:%M:%S%z")
    first = frame.index.min()
    last = frame.index.max()
    span_days = (last - first).total_seconds() / 86400
    metadata = {
        "source": "Yahoo Finance via yfinance",
        "ticker": TICKER,
        "instrument": "COMEX Gold Futures (continuous front-month)",
        "requested_period": PERIOD,
        "interval": INTERVAL,
        "timezone": "UTC",
        "rows": int(len(frame)),
        "first_timestamp_utc": first.isoformat(),
        "last_timestamp_utc": last.isoformat(),
        "observed_span_days": round(span_days, 4),
        "columns": ["timestamp_utc", *required],
        "note": "Yahoo GC=F is gold futures, not MEXC XAU_USDT spot/contract. Use as a separate strategy research feed; do not mix prices without basis checks.",
    }
    META.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
