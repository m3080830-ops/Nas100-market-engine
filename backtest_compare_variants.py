#!/usr/bin/env python3
"""Compare Neptune NAS100 paper range variants using closed MEXC Futures candles.

No orders are sent. All timestamps are UTC candle-open timestamps. At each M1
step, only M5/M15 candles whose close time is <= the current M1 open are visible.
This deliberately prevents a higher-timeframe candle still in progress from
being used to form a range or trigger a setup.
"""
import argparse
import json
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

BASE = "https://contract.mexc.com/api/v1/contract"
SYMBOL = "NAS100_USDT"
MIN_RANGE_PCT_A = 0.003
PIVOT_LEFT_A = PIVOT_RIGHT_A = 2
RANGE_BARS_A = 8
TRAIL_LEFT = TRAIL_RIGHT = 3
B_MIN_WIDTH = 0.003
B_MAX_WIDTH = 0.015
B_TTL_M15 = 16
M1_SECONDS = 60
M5_SECONDS = 300
M15_SECONDS = 900


def utc_ts(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Daty muszą zawierać strefę czasową UTC, np. 2026-09-01T00:00:00Z")
    return int(dt.astimezone(timezone.utc).timestamp())


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def request_json(url, retries=5):
    last_error = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Neptune-Variant-Compare/1.0"})
            with urllib.request.urlopen(req, timeout=25) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("success") is False:
                raise RuntimeError(str(payload))
            return payload
        except Exception as exc:
            last_error = exc
            time.sleep(min(2 ** attempt, 12))
    raise RuntimeError(f"MEXC API request failed: {last_error}")


def parse_kline_payload(payload):
    data = payload.get("data") if isinstance(payload, dict) else None
    out = []
    if isinstance(data, dict) and isinstance(data.get("time"), list):
        times = data["time"]
        for i, ts in enumerate(times):
            out.append({
                "time": int(ts),
                "open": float(data["open"][i]),
                "high": float(data["high"][i]),
                "low": float(data["low"][i]),
                "close": float(data["close"][i]),
                "volume": float(data.get("vol", [0] * len(times))[i]),
            })
    elif isinstance(data, list):
        for row in data:
            if isinstance(row, dict):
                get = row.get
                out.append({
                    "time": int(get("time", get("t"))),
                    "open": float(get("open", get("o"))),
                    "high": float(get("high", get("h"))),
                    "low": float(get("low", get("l"))),
                    "close": float(get("close", get("c"))),
                    "volume": float(get("vol", get("v", 0))),
                })
            else:
                out.append({
                    "time": int(row[0]), "open": float(row[1]),
                    "high": float(row[2]), "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]) if len(row) > 5 else 0.0,
                })
    else:
        raise RuntimeError(f"Unexpected MEXC kline response: {str(payload)[:300]}")
    return out


def fetch_m1(start_ts, end_ts, cache_path=None):
    if cache_path:
        try:
            with open(cache_path, "r", encoding="utf-8") as handle:
                cached = json.load(handle)
            bars = cached.get("bars", [])
            if cached.get("symbol") == SYMBOL and cached.get("start") == start_ts and cached.get("end") == end_ts and bars:
                print(f"Używam cache: {cache_path} ({len(bars)} świec M1)")
                return bars
        except FileNotFoundError:
            pass

    bars_by_time = {}
    cursor = start_ts
    chunk_seconds = 1999 * M1_SECONDS
    while cursor < end_ts:
        batch_end = min(end_ts, cursor + chunk_seconds)
        params = urllib.parse.urlencode({
            "interval": "Min1",
            "start": cursor,
            "end": batch_end,
        })
        url = f"{BASE}/kline/{SYMBOL}?{params}"
        batch = parse_kline_payload(request_json(url))
        if not batch:
            cursor = batch_end
            continue
        for bar in batch:
            ts = bar["time"]
            if start_ts <= ts and ts + M1_SECONDS <= end_ts:
                bars_by_time[ts] = bar
        last_ts = max(x["time"] for x in batch)
        next_cursor = max(batch_end, last_ts + M1_SECONDS)
        if next_cursor <= cursor:
            raise RuntimeError("MEXC pagination did not advance")
        cursor = next_cursor
        print(f"Pobrano do {fmt_ts(min(cursor, end_ts))} ({len(bars_by_time)} świec M1)")
        time.sleep(0.15)

    bars = [bars_by_time[t] for t in sorted(bars_by_time)]
    if not bars:
        raise RuntimeError("MEXC zwrócił zero świec M1 dla podanego zakresu UTC")
    if cache_path:
        with open(cache_path, "w", encoding="utf-8") as handle:
            json.dump({"symbol": SYMBOL, "start": start_ts, "end": end_ts, "bars": bars}, handle)
    return bars


def resample_complete(m1, seconds):
    grouped = defaultdict(list)
    for bar in m1:
        bucket = (bar["time"] // seconds) * seconds
        grouped[bucket].append(bar)
    expected = seconds // M1_SECONDS
    out = []
    for ts in sorted(grouped):
        rows = sorted(grouped[ts], key=lambda x: x["time"])
        if len(rows) != expected:
            continue
        if any(rows[i]["time"] != ts + i * M1_SECONDS for i in range(expected)):
            continue
        out.append({
            "time": ts,
            "open": rows[0]["open"],
            "high": max(x["high"] for x in rows),
            "low": min(x["low"] for x in rows),
            "close": rows[-1]["close"],
            "volume": sum(x["volume"] for x in rows),
        })
    return out


def pivots(candles, left, right):
    found = []
    for i in range(left, len(candles) - right):
        current = candles[i]
        neighbours = candles[i-left:i] + candles[i+1:i+right+1]
        is_high = current["high"] > max(x["high"] for x in neighbours)
        is_low = current["low"] < min(x["low"] for x in neighbours)
        if is_high == is_low:
            continue
        if is_high:
            found.append(("H", i, current["high"]))
        else:
            found.append(("L", i, current["low"]))
    return found


def detect_range_a(m5, points, last_range_key):
    for j in range(len(points) - 1, 0, -1):
        a, b = points[j - 1], points[j]
        if a[0] == b[0] or b[1] < a[1]:
            continue
        confirm_idx = b[1] + PIVOT_RIGHT_A
        start = confirm_idx + 1
        end = start + RANGE_BARS_A
        if end > len(m5):
            continue
        window = m5[start:end]
        high = max(x["high"] for x in window)
        low = min(x["low"] for x in window)
        mid = (high + low) / 2
        width = (high - low) / mid if mid else 0.0
        key = f"{m5[a[1]]['time']}:{m5[b[1]]['time']}:{m5[end-1]['time']}"
        if width < MIN_RANGE_PCT_A or key == last_range_key:
            continue
        return {
            "key": key, "high": high, "low": low, "mid": mid,
            "width_pct": width, "formed_at": m5[end-1]["time"] + M5_SECONDS,
            "status": "WAIT_MIDPOINT",
        }
    return None


def detect_range_b(m15, n, last_range_key):
    if len(m15) < n:
        return None
    window = m15[-n:]
    high = max(x["high"] for x in window)
    low = min(x["low"] for x in window)
    mid = (high + low) / 2
    width = (high - low) / mid if mid else 0.0
    key = f"{n}:{window[0]['time']}:{window[-1]['time']}"
    if not (B_MIN_WIDTH <= width <= B_MAX_WIDTH) or key == last_range_key:
        return None
    formed_at = window[-1]["time"] + M15_SECONDS
    return {
        "key": key, "high": high, "low": low, "mid": mid,
        "width_pct": width, "formed_at": formed_at,
        "expires_at": formed_at + B_TTL_M15 * M15_SECONDS,
        "status": "WAIT_MIDPOINT",
    }


def close_trade(trades, pos, exit_price, exit_ts, reason):
    if pos["direction"] == "LONG":
        pnl = exit_price - pos["entry"]
    else:
        pnl = pos["entry"] - exit_price
    risk = abs(pos["entry"] - pos["initial_sl"])
    trades.append({
        "direction": pos["direction"],
        "entry_ts": pos["entry_ts"],
        "exit_ts": exit_ts,
        "entry": pos["entry"],
        "exit": exit_price,
        "pnl_points": pnl,
        "r_multiple": pnl / risk if risk else 0.0,
        "exit_reason": reason,
    })


def update_trailing(m1, current_index, pos):
    idx = current_index - TRAIL_RIGHT
    if idx < TRAIL_LEFT or idx <= pos["last_swing_idx"]:
        return
    current = m1[idx]
    neighbours = m1[idx-TRAIL_LEFT:idx] + m1[idx+1:current_index+1]
    is_high = current["high"] > max(x["high"] for x in neighbours)
    is_low = current["low"] < min(x["low"] for x in neighbours)
    if is_high == is_low:
        return
    if pos["direction"] == "LONG" and is_low and current["low"] > pos["sl"]:
        pos["sl"] = current["low"]
        pos["last_swing_idx"] = idx
    elif pos["direction"] == "SHORT" and is_high and current["high"] < pos["sl"]:
        pos["sl"] = current["high"]
        pos["last_swing_idx"] = idx


def run_variant(name, m1, m5, m15, kind, n=None):
    range_count = reject_count = ambiguous_count = expired_count = 0
    trades = []
    state = {"range": None, "oco": None, "position": None, "last_range_key": None}
    m5_i = m15_i = 0
    closed_m5, closed_m15 = [], []
    a_pivots = []

    for i, bar in enumerate(m1):
        t = bar["time"]
        new_m5 = new_m15 = False
        while m5_i < len(m5) and m5[m5_i]["time"] + M5_SECONDS <= t:
            closed_m5.append(m5[m5_i])
            m5_i += 1
            new_m5 = True
        while m15_i < len(m15) and m15[m15_i]["time"] + M15_SECONDS <= t:
            closed_m15.append(m15[m15_i])
            m15_i += 1
            new_m15 = True

        if new_m5 and len(closed_m5) >= PIVOT_LEFT_A + PIVOT_RIGHT_A + 1:
            pivot_idx = len(closed_m5) - 1 - PIVOT_RIGHT_A
            pivot = closed_m5[pivot_idx]
            neighbours = closed_m5[pivot_idx-PIVOT_LEFT_A:pivot_idx] + closed_m5[pivot_idx+1:pivot_idx+PIVOT_RIGHT_A+1]
            is_high = pivot["high"] > max(x["high"] for x in neighbours)
            is_low = pivot["low"] < min(x["low"] for x in neighbours)
            if is_high != is_low:
                a_pivots.append(("H" if is_high else "L", pivot_idx, pivot["high"] if is_high else pivot["low"]))

        if state["position"] is None and state["oco"] is None and state["range"] is None:
            if kind == "A" and new_m5:
                candidate = detect_range_a(closed_m5, a_pivots, state["last_range_key"])
            elif kind == "B" and new_m15:
                candidate = detect_range_b(closed_m15, n, state["last_range_key"])
            else:
                candidate = None
            if candidate:
                state["range"] = candidate
                state["last_range_key"] = candidate["key"]
                range_count += 1

        rg = state["range"]
        if rg and kind == "B" and state["position"] is None and t >= rg["expires_at"]:
            expired_count += 1
            state["range"] = None
            state["oco"] = None
            rg = None

        if rg and state["position"] is None and state["oco"] is None:
            if rg["status"] == "WAIT_MIDPOINT" and t >= rg["formed_at"] and bar["low"] <= rg["mid"] <= bar["high"]:
                rg["status"] = "ARMED"
                rg["armed_at"] = t
                state["oco"] = {"buy_stop": rg["high"], "sell_stop": rg["low"], "armed_at": t}
            elif rg["status"] == "WAIT_MIDPOINT" and t >= rg["formed_at"] and (bar["high"] >= rg["high"] or bar["low"] <= rg["low"]):
                reject_count += 1
                state["range"] = None
                rg = None

        if state["oco"] and state["position"] is None and t > state["oco"]["armed_at"]:
            order = state["oco"]
            hit_long = bar["high"] >= order["buy_stop"]
            hit_short = bar["low"] <= order["sell_stop"]
            if hit_long and hit_short:
                ambiguous_count += 1
                state["oco"] = None
                state["range"] = None
            elif hit_long or hit_short:
                direction = "LONG" if hit_long else "SHORT"
                entry = order["buy_stop"] if hit_long else order["sell_stop"]
                state["position"] = {
                    "direction": direction, "entry": entry, "entry_ts": t,
                    "sl": rg["mid"], "initial_sl": rg["mid"],
                    "last_swing_idx": -1,
                }
                state["oco"] = None

        pos = state["position"]
        if pos and t > pos["entry_ts"]:
            stopped = bar["low"] <= pos["sl"] if pos["direction"] == "LONG" else bar["high"] >= pos["sl"]
            if stopped:
                close_trade(trades, pos, pos["sl"], t, "SL")
                state["position"] = None
                state["range"] = None
            else:
                update_trailing(m1, i, pos)

    open_position = state["position"] is not None
    open_range = state["range"] is not None
    metrics = calculate_metrics(trades)
    metrics.update({
        "variant": name,
        "ranges": range_count,
        "REJECT_BEFORE_MIDPOINT": reject_count,
        "AMBIGUOUS": ambiguous_count,
        "EXPIRED": expired_count,
        "trades": len(trades),
        "open_position_at_end": int(open_position),
        "open_range_at_end": int(open_range),
    })
    return metrics, trades


def calculate_metrics(trades):
    count = len(trades)
    wins = sum(1 for x in trades if x["pnl_points"] > 0)
    sum_points = sum(x["pnl_points"] for x in trades)
    sum_r = sum(x["r_multiple"] for x in trades)
    equity_points = peak_points = 0.0
    equity_r = peak_r = 0.0
    max_dd_points = max_dd_r = 0.0
    for trade in trades:
        equity_points += trade["pnl_points"]
        equity_r += trade["r_multiple"]
        peak_points = max(peak_points, equity_points)
        peak_r = max(peak_r, equity_r)
        max_dd_points = max(max_dd_points, peak_points - equity_points)
        max_dd_r = max(max_dd_r, peak_r - equity_r)
    return {
        "win_rate_pct": wins / count * 100 if count else 0.0,
        "avg_R": sum_r / count if count else 0.0,
        "sum_points": sum_points,
        "max_DD_points": max_dd_points,
        "max_DD_R": max_dd_r,
    }


def print_report(start_ts, end_ts, results):
    print("\nRAPORT PORÓWNAWCZY NEPTUNE — NAS100_USDT")
    print(f"Zakres UTC: {fmt_ts(start_ts)} — {fmt_ts(end_ts)}")
    print("| Wariant | Range | REJECT_BEFORE_MIDPOINT | AMBIGUOUS | EXPIRED | Transakcje | Win rate | Śr. R | Suma pkt | Max DD pkt | Max DD R |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for x in results:
        print(
            f"| {x['variant']} | {x['ranges']} | {x['REJECT_BEFORE_MIDPOINT']} | "
            f"{x['AMBIGUOUS']} | {x['EXPIRED']} | {x['trades']} | "
            f"{x['win_rate_pct']:.2f}% | {x['avg_R']:.3f} | {x['sum_points']:.2f} | "
            f"{x['max_DD_points']:.2f} | {x['max_DD_R']:.3f} |"
        )
    print("\nOtwarte pozycje/range na końcu okresu nie są sztucznie zamykane.")
    print("REJECT_BEFORE_MIDPOINT to liczba setupów odrzuconych przed midpointem; mniejsza wartość nie dowodzi sama w sobie, że odrzucenia były fałszywe.")
    if len(results) >= 3:
        a, b8, b12 = results[:3]
        best_b = max((b8, b12), key=lambda x: x["avg_R"])
        fewer = best_b["REJECT_BEFORE_MIDPOINT"] < a["REJECT_BEFORE_MIDPOINT"]
        better_r = best_b["avg_R"] > a["avg_R"]
        print(
            f"Wniosek liczbowy vs A: najlepszy z B ({best_b['variant']}) "
            f"{'zmniejsza' if fewer else 'nie zmniejsza'} REJECT_BEFORE_MIDPOINT "
            f"({a['REJECT_BEFORE_MIDPOINT']} → {best_b['REJECT_BEFORE_MIDPOINT']}) i "
            f"{'poprawia' if better_r else 'nie poprawia'} średnie R "
            f"({a['avg_R']:.3f} → {best_b['avg_R']:.3f})."
        )


def main():
    parser = argparse.ArgumentParser(description="Porównanie Variant A, Variant B N=8 i N=12.")
    parser.add_argument("--start", required=True, help="Początek UTC, np. 2026-09-01T00:00:00Z")
    parser.add_argument("--end", required=True, help="Koniec UTC, np. 2026-12-01T00:00:00Z")
    parser.add_argument("--cache", default="nas100_m1_cache.json", help="Plik cache danych M1")
    parser.add_argument("--report", default="backtest_report.md", help="Plik raportu Markdown")
    args = parser.parse_args()
    start_ts, end_ts = utc_ts(args.start), utc_ts(args.end)
    if start_ts >= end_ts:
        parser.error("--start musi być wcześniejsze niż --end")
    m1 = fetch_m1(start_ts, end_ts, args.cache)
    m5 = resample_complete(m1, M5_SECONDS)
    m15 = resample_complete(m1, M15_SECONDS)
    if not m5 or not m15:
        raise RuntimeError("Za mało kompletnych świec M5/M15 do backtestu")
    print(f"Dane: {len(m1)} M1, {len(m5)} kompletnych M5, {len(m15)} kompletnych M15")
    print(f"Braki M1: {max(0, (end_ts-start_ts)//60-len(m1))}")
    results = [
        run_variant("A: M5 pivots 2/2 + 8", m1, m5, m15, "A")[0],
        run_variant("B: M15 N=8 TTL=16", m1, m5, m15, "B", 8)[0],
        run_variant("B: M15 N=12 TTL=16", m1, m5, m15, "B", 12)[0],
    ]
    print_report(start_ts, end_ts, results)
    lines = [
        "# Neptune — backtest comparison",
        "",
        f"- Symbol: {SYMBOL}",
        f"- Zakres UTC: {fmt_ts(start_ts)} — {fmt_ts(end_ts)}",
        "- Źródło: publiczne MEXC Futures API, świece M1; M5/M15 agregowane wyłącznie z kompletnych świec M1.",
        "- Variant B: range to rolling window ostatnich N zamkniętych świec M15; aktywność wygasa po 16 kolejnych świecach M15 od zamknięcia okna. TTL nie kasuje pozycji już otwartej.",
        "- No-lookahead: w każdym kroku M1 dostępne są tylko świece M5/M15, których czas zamknięcia nie przekracza czasu otwarcia bieżącej świecy M1.",
        "- Egzekucja: paper; midpoint arms OCO, fill najwcześniej na kolejnej świecy M1; SL midpoint; trailing swing M1 L/R=3; bez TP i bez wymuszonego zamykania na końcu zakresu.",
        "",
        "| Wariant | Range | REJECT_BEFORE_MIDPOINT | AMBIGUOUS | EXPIRED | Transakcje | Win rate | Śr. R | Suma pkt | Max DD pkt | Max DD R |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for x in results:
        lines.append(
            f"| {x['variant']} | {x['ranges']} | {x['REJECT_BEFORE_MIDPOINT']} | {x['AMBIGUOUS']} | "
            f"{x['EXPIRED']} | {x['trades']} | {x['win_rate_pct']:.2f}% | {x['avg_R']:.3f} | "
            f"{x['sum_points']:.2f} | {x['max_DD_points']:.2f} | {x['max_DD_R']:.3f} |"
        )
    with open(args.report, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    print(f"\nZapisano raport: {args.report}")


if __name__ == "__main__":
    main()
