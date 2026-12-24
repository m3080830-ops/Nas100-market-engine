"""Paper OCO Variant A engine. Public MEXC data only; never submits orders."""

import json
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SYMBOLS = ("NAS100_USDT",)
BASE = "https://contract.mexc.com/api/v1/contract"
DB_PATH = os.environ.get("OCO_DB_PATH", "./data/oco_history.sqlite3")
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "10"))
MIN_RANGE_PCT = 0.003
PIVOT_LEFT = PIVOT_RIGHT = 2
RANGE_BARS = 8
TRAIL_LEFT = int(os.environ.get("TRAIL_LEFT", "2"))
TRAIL_RIGHT = int(os.environ.get("TRAIL_RIGHT", "2"))
TP_R_MULTIPLE = float(os.environ.get("TP_R_MULTIPLE", "0.5"))
ENGINE_VARIANT = os.environ.get("ENGINE_VARIANT", "A")
LOCK = threading.RLock()


def _empty_state():
    return {
        "m1": [],
        "m5": [],
        "range": None,
        "oco": None,
        "position": None,
        "last_m1": None,
        "last_m5": None,
        "last_range_key": None,
        "health": "STARTING",
        "last_error": None,
    }


STATE = {s: _empty_state() for s in SYMBOLS}


def now():
    return datetime.now(timezone.utc).isoformat()


def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=5000;")
    return c


def init_db():
    c = db()
    try:
        c.execute("PRAGMA journal_mode=WAL;")
        c.execute(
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
        c.execute(
            """CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                symbol TEXT NOT NULL,
                event TEXT NOT NULL,
                price REAL,
                details TEXT NOT NULL
            )"""
        )
        c.commit()
    finally:
        c.close()


def log(symbol, event, price=None, **details):
    c = db()
    try:
        c.execute(
            "INSERT INTO events(ts,symbol,event,price,details) VALUES(?,?,?,?,?)",
            (now(), symbol, event, price, json.dumps(details)),
        )
        c.commit()
    finally:
        c.close()


def request_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "OCO-Variant-A-Paper/1.0"})
    with urllib.request.urlopen(req, timeout=12) as r:
        return json.loads(r.read().decode())


def contract(symbol):
    obj = request_json(f"{BASE}/detail?{urllib.parse.urlencode({'symbol': symbol})}")
    d = obj.get("data") if isinstance(obj, dict) else None
    if isinstance(d, list):
        d = next((x for x in d if x.get("symbol") == symbol), None)
    if not isinstance(d, dict) or d.get("symbol") != symbol:
        raise RuntimeError(f"Contract metadata missing or mismatched for {symbol}: {str(obj)[:250]}")
    status = d.get("state")
    if status is None or int(status) != 0:
        raise RuntimeError(f"{symbol} is not enabled (state={status})")
    return d


def fetch(symbol, interval, limit=500):
    q = urllib.parse.urlencode({"interval": interval, "limit": limit})
    obj = request_json(f"{BASE}/kline/{symbol}?{q}")
    d = obj.get("data") if isinstance(obj, dict) else None
    rows = []
    if isinstance(d, dict) and isinstance(d.get("time"), list):
        for i, t in enumerate(d["time"]):
            rows.append(
                {
                    "time": int(t),
                    "open": float(d["open"][i]),
                    "high": float(d["high"][i]),
                    "low": float(d["low"][i]),
                    "close": float(d["close"][i]),
                    "volume": float(d.get("vol", [0] * len(d["time"]))[i]),
                }
            )
    elif isinstance(d, list):
        for x in d:
            if isinstance(x, dict):
                rows.append(
                    {
                        "time": int(x.get("time", x.get("t"))),
                        "open": float(x.get("open", x.get("o"))),
                        "high": float(x.get("high", x.get("h"))),
                        "low": float(x.get("low", x.get("l"))),
                        "close": float(x.get("close", x.get("c"))),
                        "volume": float(x.get("vol", x.get("v", 0))),
                    }
                )
            else:
                rows.append(
                    {
                        "time": int(x[0]),
                        "open": float(x[1]),
                        "high": float(x[2]),
                        "low": float(x[3]),
                        "close": float(x[4]),
                        "volume": float(x[5]) if len(x) > 5 else 0,
                    }
                )
    else:
        raise RuntimeError(f"Unexpected kline payload for {symbol}/{interval}: {str(obj)[:250]}")
    rows.sort(key=lambda x: x["time"])
    duration = 60 if interval == "Min1" else 300
    cutoff = int(time.time())
    return [x for x in rows if x["time"] + duration <= cutoff]


def pivots(candles, left, right):
    out = []
    for i in range(left, len(candles) - right):
        c = candles[i]
        l = candles[i - left : i]
        r = candles[i + 1 : i + right + 1]
        is_high = c["high"] > max(x["high"] for x in l + r)
        is_low = c["low"] < min(x["low"] for x in l + r)
        if is_high == is_low:
            continue
        if is_high:
            out.append(("H", i, c["high"]))
        if is_low:
            out.append(("L", i, c["low"]))
    return out


def detect_range(m5, last_range_key=None):
    ps = pivots(m5, PIVOT_LEFT, PIVOT_RIGHT)
    for j in range(len(ps) - 1, 0, -1):
        a, b = ps[j - 1], ps[j]
        if a[0] == b[0] or b[1] < a[1]:
            continue
        confirm_idx = b[1] + PIVOT_RIGHT
        start = confirm_idx + 1
        end = start + RANGE_BARS
        if end > len(m5):
            continue
        window = m5[start:end]
        hi = max(x["high"] for x in window)
        lo = min(x["low"] for x in window)
        mid = (hi + lo) / 2
        width = (hi - lo) / mid if mid else 0
        key = f"{m5[a[1]]['time']}:{m5[b[1]]['time']}:{m5[end - 1]['time']}"
        if width < MIN_RANGE_PCT:
            continue
        if key == last_range_key:
            return None
        return {
            "key": key,
            "high": hi,
            "low": lo,
            "mid": mid,
            "width_pct": width * 100,
            "formed_at": m5[end - 1]["time"] + 300,
            "status": "WAIT_MIDPOINT",
        }
    return None


def swing_trailing(m1, pos):
    ps = pivots(m1, TRAIL_LEFT, TRAIL_RIGHT)
    if not ps:
        return
    newest_confirmed = len(m1) - 1
    for typ, idx, price in ps:
        if idx + TRAIL_RIGHT != newest_confirmed or idx <= pos.get("last_swing_idx", -1):
            continue
        if pos["direction"] == "LONG" and typ == "L" and price > pos["sl"]:
            pos["sl"] = price
            pos["last_swing_idx"] = idx
            log(pos["symbol"], "TRAIL_UPDATE", price, direction="LONG", swing_time=m1[idx]["time"])
        elif pos["direction"] == "SHORT" and typ == "H" and price < pos["sl"]:
            pos["sl"] = price
            pos["last_swing_idx"] = idx
            log(pos["symbol"], "TRAIL_UPDATE", price, direction="SHORT", swing_time=m1[idx]["time"])


def process(symbol, m1, m5):
    s = STATE[symbol]
    with LOCK:
        s["m1"], s["m5"] = m1, m5
        if not m1 or not m5:
            return
        last = m1[-1]

        if s["position"] is None and s["oco"] is None:
            nr = detect_range(m5, s.get("last_range_key"))
            if nr:
                s["range"] = nr
                s["last_range_key"] = nr["key"]
                log(symbol, "RANGE_DETECTED", nr["mid"], **nr)

        rg = s["range"]
        if rg and rg.get("status") in ("REJECTED", "AMBIGUOUS") and s["position"] is None and s["oco"] is None:
            s["range"] = None
            rg = None

        if rg and s["position"] is None and s["oco"] is None:
            if rg["status"] == "WAIT_MIDPOINT" and last["time"] >= rg["formed_at"] and last["low"] <= rg["mid"] <= last["high"]:
                rg["status"] = "ARMED"
                rg["armed_at"] = last["time"]
                s["oco"] = {"buy_stop": rg["high"], "sell_stop": rg["low"], "armed_at": last["time"]}
                log(symbol, "OCO_ARMED", rg["mid"], buy_stop=rg["high"], sell_stop=rg["low"])
            elif rg["status"] == "WAIT_MIDPOINT" and last["time"] >= rg["formed_at"] and (
                last["high"] >= rg["high"] or last["low"] <= rg["low"]
            ):
                rg["status"] = "REJECTED"
                log(symbol, "REJECT_BEFORE_MIDPOINT", last["close"])
                s["range"] = None

        if s["oco"] and s["position"] is None and last["time"] > s["oco"]["armed_at"]:
            o = s["oco"]
            direction = None
            fill = None
            hit_long = last["high"] >= o["buy_stop"]
            hit_short = last["low"] <= o["sell_stop"]
            if hit_long and hit_short:
                log(symbol, "AMBIGUOUS_DUAL_BOUNDARY_BAR", last["close"])
                s["oco"] = None
                if rg:
                    rg["status"] = "AMBIGUOUS"
                s["range"] = None
            elif hit_long:
                direction, fill = "LONG", o["buy_stop"]
            elif hit_short:
                direction, fill = "SHORT", o["sell_stop"]

            if direction:
                s["position"] = {
                    "symbol": symbol,
                    "direction": direction,
                    "entry": fill,
                    "sl": rg["mid"],
                    "initial_sl": rg["mid"],
                    "opened_at": now(),
                    "range_high": rg["high"],
                    "range_low": rg["low"],
                    "last_swing_idx": -1,
                    "entry_bar_time": last["time"],
                }
                log(symbol, "PAPER_ENTRY", fill, direction=direction, initial_sl=rg["mid"], variant=ENGINE_VARIANT)
                s["oco"] = None

        pos = s["position"]
        if pos and last["time"] > pos["entry_bar_time"]:
            # SL has priority if the same candle also reaches the R-based TP.
            hit_sl = (last["low"] <= pos["sl"]) if pos["direction"] == "LONG" else (last["high"] >= pos["sl"])
            exit_reason = "SL" if hit_sl else None
            exit_price = pos["sl"] if hit_sl else None

            risk = abs(pos["entry"] - pos["initial_sl"])
            if not hit_sl and TP_R_MULTIPLE > 0 and risk > 0:
                tp_price = (
                    pos["entry"] + risk * TP_R_MULTIPLE
                    if pos["direction"] == "LONG"
                    else pos["entry"] - risk * TP_R_MULTIPLE
                )
                hit_tp = (last["high"] >= tp_price) if pos["direction"] == "LONG" else (last["low"] <= tp_price)
                if hit_tp:
                    exit_price = tp_price
                    exit_reason = "TP_05R" if TP_R_MULTIPLE == 0.5 else f"TP_{TP_R_MULTIPLE}"

            if exit_reason:
                pnl = (exit_price - pos["entry"]) if pos["direction"] == "LONG" else (pos["entry"] - exit_price)
                rr = pnl / risk if risk else None
                c = db()
                try:
                    c.execute(
                        """INSERT INTO trades(
                            symbol,direction,opened_at,closed_at,entry,exit,initial_sl,final_sl,
                            exit_reason,pnl_points,r_multiple,range_high,range_low,details
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            symbol,
                            pos["direction"],
                            pos["opened_at"],
                            now(),
                            pos["entry"],
                            exit_price,
                            pos["initial_sl"],
                            pos["sl"],
                            exit_reason,
                            pnl,
                            rr,
                            pos["range_high"],
                            pos["range_low"],
                            json.dumps(pos),
                        ),
                    )
                    c.commit()
                finally:
                    c.close()
                if exit_reason == "SL":
                    log(symbol, "PAPER_EXIT_SL", exit_price, direction=pos["direction"], pnl_points=pnl, r_multiple=rr)
                else:
                    log(symbol, "PAPER_EXIT_TP", exit_price, direction=pos["direction"], pnl_points=pnl, r_multiple=rr, exit_reason=exit_reason)
                s["position"] = None
                s["range"] = None
            else:
                swing_trailing(m1, pos)


def snapshot():
    with LOCK:
        out = {}
        for sym, s in STATE.items():
            out[sym] = {
                "health": s["health"],
                "last_error": s["last_error"],
                "last_m1": s["last_m1"],
                "last_m5": s["last_m5"],
                "price": s["m1"][-1]["close"] if s["m1"] else None,
                "range": s["range"],
                "oco": s["oco"],
                "position": s["position"],
            }
        return out


def run():
    init_db()
    for sym in SYMBOLS:
        try:
            meta = contract(sym)
            log(sym, "CONTRACT_VERIFIED", None, metadata={k: meta.get(k) for k in ("symbol", "state", "status", "contractSize", "priceUnit")})
            with LOCK:
                STATE[sym]["health"] = "CONNECTING"
        except Exception as e:
            with LOCK:
                STATE[sym]["health"] = "CONTRACT_ERROR"
                STATE[sym]["last_error"] = str(e)
            log(sym, "CONTRACT_ERROR", None, error=str(e))

    while True:
        for sym in SYMBOLS:
            try:
                m1 = fetch(sym, "Min1", 500)
                m5 = fetch(sym, "Min5", 500)
                if not m1 or not m5:
                    raise RuntimeError("No closed candles returned")
                with LOCK:
                    s = STATE[sym]
                    previous = s["last_m1"]
                    if previous is None:
                        s["m1"], s["m5"] = m1, m5
                        s["last_m1"] = m1[-1]["time"]
                        s["last_m5"] = m5[-1]["time"]
                        s["health"] = "OK"
                        s["last_error"] = None
                        log(sym, "DATA_BOOTSTRAP", m1[-1]["close"], m1_bars=len(m1), m5_bars=len(m5))
                    else:
                        new = [x for x in m1 if x["time"] > previous]
                        for bar in new:
                            hist = [x for x in m1 if x["time"] <= bar["time"]]
                            hist5 = [x for x in m5 if x["time"] + 300 <= bar["time"] + 60]
                            process(sym, hist[-500:], hist5[-500:])
                            s["last_m1"] = bar["time"]
                            if hist5:
                                s["last_m5"] = hist5[-1]["time"]
                        s["health"] = "OK"
                        s["last_error"] = None
            except Exception as e:
                with LOCK:
                    STATE[sym]["health"] = "ERROR"
                    STATE[sym]["last_error"] = str(e)
                log(sym, "DATA_ERROR", None, error=str(e))
        time.sleep(POLL_SECONDS)
