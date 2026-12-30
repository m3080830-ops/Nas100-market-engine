"""NAS100 Variant B paper runtime: MEXC public data + SQLite + app interface."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from nas100_variant_b_strategy import SYMBOL, VariantBStrategy

BASE = "https://contract.mexc.com/api/v1/contract"
DB_PATH = os.environ.get("NAS100_B_DB_PATH", "/tmp/nas100_variant_b.sqlite3")
POLL_SECONDS = max(1, int(os.environ.get("POLL_SECONDS", "10")))
LOCK = threading.RLock()

STRATEGY: VariantBStrategy | None = None
HEALTH = "STARTING"
LAST_ERROR = None


def now():
    return datetime.now(timezone.utc).isoformat()


def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def init_db():
    conn = db()
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS trades(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                opened_at TEXT NOT NULL,
                closed_at TEXT NOT NULL,
                entry REAL NOT NULL,
                exit REAL NOT NULL,
                initial_sl REAL NOT NULL,
                final_sl REAL NOT NULL,
                exit_reason TEXT NOT NULL,
                pnl_points REAL NOT NULL,
                r_multiple REAL,
                range_high REAL,
                range_low REAL,
                details TEXT NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                symbol TEXT NOT NULL,
                event TEXT NOT NULL,
                price REAL,
                details TEXT NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS engine_state(
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )"""
        )
        conn.commit()
    finally:
        conn.close()


def request_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "NAS100-Variant-B-Paper/1.0"})
    with urllib.request.urlopen(req, timeout=12) as response:
        return json.loads(response.read().decode("utf-8"))


def contract(symbol=SYMBOL):
    obj = request_json(f"{BASE}/detail?{urllib.parse.urlencode({'symbol': symbol})}")
    data = obj.get("data") if isinstance(obj, dict) else None
    if isinstance(data, list):
        data = next((x for x in data if x.get("symbol") == symbol), None)
    if not isinstance(data, dict) or data.get("symbol") != symbol:
        raise RuntimeError(f"Contract metadata missing/mismatched for {symbol}: {str(obj)[:250]}")
    if data.get("state") is None or int(data["state"]) != 0:
        raise RuntimeError(f"{symbol} is not enabled (state={data.get('state')})")
    return data


def fetch_m1(symbol=SYMBOL, limit=500):
    query = urllib.parse.urlencode({"interval": "Min1", "limit": limit})
    obj = request_json(f"{BASE}/kline/{symbol}?{query}")
    data = obj.get("data") if isinstance(obj, dict) else None
    rows = []
    if isinstance(data, dict) and isinstance(data.get("time"), list):
        times = data["time"]
        for i, t in enumerate(times):
            rows.append({
                "time": int(t),
                "open": float(data["open"][i]),
                "high": float(data["high"][i]),
                "low": float(data["low"][i]),
                "close": float(data["close"][i]),
                "volume": float(data.get("vol", [0] * len(times))[i]),
            })
    elif isinstance(data, list):
        for row in data:
            if isinstance(row, dict):
                rows.append({
                    "time": int(row.get("time", row.get("t"))),
                    "open": float(row.get("open", row.get("o"))),
                    "high": float(row.get("high", row.get("h"))),
                    "low": float(row.get("low", row.get("l"))),
                    "close": float(row.get("close", row.get("c"))),
                    "volume": float(row.get("vol", row.get("v", 0.0))),
                })
            else:
                rows.append({
                    "time": int(row[0]), "open": float(row[1]), "high": float(row[2]),
                    "low": float(row[3]), "close": float(row[4]),
                    "volume": float(row[5]) if len(row) > 5 else 0.0,
                })
    else:
        raise RuntimeError(f"Unexpected MEXC M1 payload: {str(obj)[:250]}")
    rows.sort(key=lambda x: x["time"])
    cutoff = int(time.time())
    return [x for x in rows if x["time"] + 60 <= cutoff][-limit:]


def _load_strategy():
    conn = db()
    try:
        row = conn.execute("SELECT value FROM engine_state WHERE key=?", (SYMBOL,)).fetchone()
        if row is None:
            return None
        return VariantBStrategy(json.loads(row["value"]))
    finally:
        conn.close()


def _save_strategy(strategy):
    conn = db()
    try:
        conn.execute(
            """INSERT INTO engine_state(key,value) VALUES(?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (SYMBOL, json.dumps(strategy.export_state(), separators=(",", ":"))),
        )
        conn.commit()
    finally:
        conn.close()


def _record_event(item):
    conn = db()
    try:
        conn.execute(
            "INSERT INTO events(ts,symbol,event,price,details) VALUES(?,?,?,?,?)",
            (item["ts"], SYMBOL, item["event"], item.get("price"), json.dumps(item.get("details", {}))),
        )
        conn.commit()
    finally:
        conn.close()


def _record_trade(trade):
    conn = db()
    try:
        conn.execute(
            """INSERT INTO trades(
                symbol,direction,opened_at,closed_at,entry,exit,initial_sl,final_sl,
                exit_reason,pnl_points,r_multiple,range_high,range_low,details
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                trade["symbol"], trade["direction"], trade["opened_at"], trade["closed_at"],
                trade["entry"], trade["exit"], trade["initial_sl"], trade["final_sl"],
                trade["exit_reason"], trade["pnl_points"], trade["r_multiple"],
                trade["range_high"], trade["range_low"], json.dumps(trade["details"]),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def snapshot():
    with LOCK:
        st = STRATEGY.export_state() if STRATEGY else {}
        return {
            SYMBOL: {
                "health": HEALTH,
                "last_error": LAST_ERROR,
                "last_m1": st.get("last_m1"),
                "last_m5": None,
                "last_m15": st.get("last_m15"),
                "price": st.get("last_price"),
                "range": st.get("range"),
                "oco": st.get("oco"),
                "position": st.get("position"),
                "variant": "B",
                "paper_only": True,
            }
        }


def run():
    global STRATEGY, HEALTH, LAST_ERROR
    init_db()
    contract_ok = False
    while True:
        try:
            if not contract_ok:
                meta = contract(SYMBOL)
                contract_ok = True
                _record_event({
                    "ts": now(), "event": "CONTRACT_VERIFIED", "price": None,
                    "details": {k: meta.get(k) for k in ("symbol", "state", "contractSize", "priceUnit")},
                })
            m1 = fetch_m1(SYMBOL, 500)
            if not m1:
                raise RuntimeError("No fully closed MEXC M1 candles returned")

            with LOCK:
                if STRATEGY is None:
                    try:
                        STRATEGY = _load_strategy()
                    except Exception as exc:
                        _record_event({
                            "ts": now(), "event": "STATE_RESTORE_FAILED", "price": None,
                            "details": {"error": f"{type(exc).__name__}: {exc}"},
                        })
                        STRATEGY = None
                    if STRATEGY is None:
                        STRATEGY = VariantBStrategy.bootstrap(m1)
                        _record_event({
                            "ts": now(), "event": "DATA_BOOTSTRAP", "price": m1[-1]["close"],
                            "details": {"m1_bars": len(m1), "warmup_m1": 500,
                                        "variant": "B", "paper_only": True},
                        })
                    else:
                        _record_event({
                            "ts": now(), "event": "STATE_RESTORED", "price": STRATEGY.export_state().get("last_price"),
                            "details": {"last_m1": STRATEGY.export_state().get("last_m1"), "variant": "B"},
                        })
                    _save_strategy(STRATEGY)

                previous = STRATEGY.export_state().get("last_m1")
                new_bars = [x for x in m1 if previous is None or int(x["time"]) > int(previous)]
                for bar in new_bars:
                    history = [x for x in m1 if int(x["time"]) <= int(bar["time"])][-500:]
                    events, trade = STRATEGY.process_bar(bar, history)
                    for item in events:
                        _record_event(item)
                    if trade:
                        _record_trade(trade)
                    _save_strategy(STRATEGY)
                HEALTH = "OK"
                LAST_ERROR = None
        except Exception as exc:
            with LOCK:
                HEALTH = "ERROR"
                LAST_ERROR = f"{type(exc).__name__}: {exc}"
            print(f"[{now()}] NAS100 Variant B ERROR: {LAST_ERROR}", flush=True)
        time.sleep(POLL_SECONDS)
