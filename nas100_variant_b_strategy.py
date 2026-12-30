"""NAS100 Variant B strategy rules. Paper simulation only; no order placement.

This module intentionally contains strategy logic only. Market-data transport,
SQLite persistence and HTTP presentation live in separate modules.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any

SYMBOL = "NAS100_USDT"
M1_SECONDS = 60
M15_SECONDS = 900
MIN_RANGE_WIDTH = 0.004       # 0.40%
MAX_RANGE_WIDTH = 0.015       # 1.50%
RANGE_TTL_M15_BARS = 16
M15_PIVOT_LEFT = 3
M15_PIVOT_RIGHT = 3
M1_TRAIL_LEFT = 2
M1_TRAIL_RIGHT = 2
BLOCKED_WARSAW_HOURS = (14, 23)
WARSAW = ZoneInfo("Europe/Warsaw")


def utc_iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def pivot_at(candles: list[dict[str, Any]], idx: int, left: int, right: int):
    """Return a strict high/low pivot only after all right-hand bars exist."""
    if idx < left or idx + right >= len(candles):
        return None
    candle = candles[idx]
    neighbours = candles[idx-left:idx] + candles[idx+1:idx+right+1]
    is_high = candle["high"] > max(x["high"] for x in neighbours)
    is_low = candle["low"] < min(x["low"] for x in neighbours)
    if is_high == is_low:
        return None
    return ("H", float(candle["high"])) if is_high else ("L", float(candle["low"]))


def resample_m15(m1: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build only complete, correctly aligned M15 bars from M1 data."""
    groups: dict[int, list[dict[str, Any]]] = {}
    for bar in m1:
        bucket = (int(bar["time"]) // M15_SECONDS) * M15_SECONDS
        groups.setdefault(bucket, []).append(bar)
    out = []
    for start, rows in sorted(groups.items()):
        rows = sorted(rows, key=lambda x: x["time"])
        if len(rows) != 15:
            continue
        if any(int(rows[i]["time"]) != start + i * M1_SECONDS for i in range(15)):
            continue
        out.append({
            "time": start,
            "open": float(rows[0]["open"]),
            "high": max(float(x["high"]) for x in rows),
            "low": min(float(x["low"]) for x in rows),
            "close": float(rows[-1]["close"]),
            "volume": sum(float(x.get("volume", 0.0)) for x in rows),
        })
    return out


def _empty_state() -> dict[str, Any]:
    return {
        "last_m1": None,
        "last_close": None,
        "last_m15": None,
        "last_price": None,
        "m1_group": [],
        "m15_recent": [],
        "last_swing_high": None,
        "last_swing_low": None,
        "last_range_key": None,
        "range": None,
        "oco": None,
        "position": None,
    }


class VariantBStrategy:
    """Stateful, candle-by-candle implementation of the validated B variant."""

    variant = "B"

    def __init__(self, state: dict[str, Any] | None = None):
        self.state = _empty_state()
        if state:
            # Keep only known state keys; this also makes upgrades tolerant of
            # extra diagnostic fields from earlier test builds.
            for key in self.state:
                if key in state:
                    self.state[key] = state[key]

    @classmethod
    def bootstrap(cls, m1_history: list[dict[str, Any]]) -> "VariantBStrategy":
        """Warm up from the latest 500 closed M1 bars without generating trades.

        Complete M15 bars and confirmed 3/3 swings are reconstructed from the
        same M1 source used by the historical replay. No unfinished M15 bar is
        admitted into the strategy context.
        """
        if not m1_history:
            raise ValueError("Cannot bootstrap Variant B without closed M1 candles")
        ordered = sorted(m1_history, key=lambda x: int(x["time"]))[-500:]
        state = _empty_state()
        m15 = resample_m15(ordered)
        for idx in range(M15_PIVOT_LEFT, len(m15) - M15_PIVOT_RIGHT):
            p = pivot_at(m15, idx, M15_PIVOT_LEFT, M15_PIVOT_RIGHT)
            if not p:
                continue
            typ, price = p
            swing = {
                "type": typ,
                "price": price,
                "pivot_time": int(m15[idx]["time"]),
                "confirmed_at": int(m15[idx + M15_PIVOT_RIGHT]["time"]) + M15_SECONDS,
            }
            state["last_swing_high" if typ == "H" else "last_swing_low"] = swing
        state["m15_recent"] = m15[-6:]
        state["last_m15"] = int(m15[-1]["time"]) if m15 else None
        state["last_m1"] = int(ordered[-1]["time"])
        state["last_close"] = float(ordered[-1]["close"])
        state["last_price"] = float(ordered[-1]["close"])
        if ordered:
            current_bucket = (int(ordered[-1]["time"]) // M15_SECONDS) * M15_SECONDS
            trailing_bucket = [x for x in ordered if (int(x["time"]) // M15_SECONDS) * M15_SECONDS == current_bucket]
            # A complete, contiguous trailing bucket is already represented
            # in resampled M15. Otherwise preserve its candles; the next M15
            # boundary will discard it unless all 15 timestamps are present.
            bucket_start = current_bucket
            bucket_complete = (
                len(trailing_bucket) == 15
                and all(int(trailing_bucket[i]["time"]) == bucket_start + i * M1_SECONDS
                        for i in range(15))
            )
            state["m1_group"] = [] if bucket_complete else trailing_bucket
        return cls(state)

    def export_state(self) -> dict[str, Any]:
        return self.state

    def _emit(self, events, ts, name, price=None, **details):
        events.append({"ts": utc_iso(ts), "event": name, "price": price, "details": details})

    def _update_m15_swing(self, candle: dict[str, Any], events: list[dict[str, Any]]):
        recent = list(self.state["m15_recent"])
        recent.append(candle)
        if len(recent) >= 7:
            p = pivot_at(recent, 3, 3, 3)
            if p:
                typ, price = p
                swing = {
                    "type": typ,
                    "price": price,
                    "pivot_time": int(recent[3]["time"]),
                    "confirmed_at": int(recent[6]["time"]) + M15_SECONDS,
                }
                key = "last_swing_high" if typ == "H" else "last_swing_low"
                self.state[key] = swing
                self._emit(events, swing["confirmed_at"], "M15_SWING_CONFIRMED", price,
                           swing_type=typ, pivot_time=swing["pivot_time"])
        self.state["m15_recent"] = recent[-6:]

    def _close_trade(self, pos, exit_price, exit_ts, reason):
        direction = pos["direction"]
        pnl = (exit_price - pos["entry"]) if direction == "LONG" else (pos["entry"] - exit_price)
        risk = abs(pos["entry"] - pos["initial_sl"])
        r_multiple = pnl / risk if risk else 0.0
        return {
            "symbol": SYMBOL,
            "direction": direction,
            "opened_at": utc_iso(pos["entry_ts"]),
            "closed_at": utc_iso(exit_ts),
            "entry": float(pos["entry"]),
            "exit": float(exit_price),
            "initial_sl": float(pos["initial_sl"]),
            "final_sl": float(pos["sl"]),
            "exit_reason": reason,
            "pnl_points": float(pnl),
            "r_multiple": float(r_multiple),
            "range_high": float(pos["range_high"]),
            "range_low": float(pos["range_low"]),
            "details": {
                "range_key": pos["range_key"],
                "risk_points": float(risk),
                "MFE_points": float(pos.get("mfe", 0.0)),
                "MAE_points": float(pos.get("mae", 0.0)),
                "entry_ts": int(pos["entry_ts"]),
                "exit_ts": int(exit_ts),
                "initial_stop_mode": "midpoint",
                "trailing": "M1 2/2 confirmed swing, no loosening",
            },
        }

    def _create_range(self, t: int, events: list[dict[str, Any]]):
        sh = self.state["last_swing_high"]
        sl = self.state["last_swing_low"]
        if not sh or not sl:
            return
        high = float(sh["price"])
        low = float(sl["price"])
        if high <= low:
            return
        mid = (high + low) / 2.0
        width = (high - low) / mid if mid else 0.0
        key = f"swing33:{sh['pivot_time']}:{sl['pivot_time']}"
        formed_at = max(int(sh["confirmed_at"]), int(sl["confirmed_at"]))
        is_new = key != self.state["last_range_key"]
        if is_new and MIN_RANGE_WIDTH <= width <= MAX_RANGE_WIDTH and t >= formed_at:
            rg = {
                "key": key,
                "high": high,
                "low": low,
                "mid": mid,
                "width_pct": width * 100.0,
                "formed_at": formed_at,
                "expires_at": formed_at + RANGE_TTL_M15_BARS * M15_SECONDS,
                "status": "WAIT_MIDPOINT",
            }
            self.state["range"] = rg
            self.state["last_range_key"] = key
            self._emit(events, t, "RANGE_CREATED", mid, range_key=key,
                       high=high, low=low, width_pct=width * 100.0)

    def process_bar(self, bar: dict[str, Any], m1_history: list[dict[str, Any]]):
        """Process one fully closed M1 candle in strict chronological order.

        The M15 context available to this candle is only what completed by the
        candle's open timestamp. A newly confirmed M1 trailing pivot is applied
        only after this candle's active stop has been checked.
        """
        t = int(bar["time"])
        events: list[dict[str, Any]] = []
        trade = None
        previous_t = self.state["last_m1"]

        if previous_t is not None and t <= int(previous_t):
            return events, trade

        if previous_t is not None and t != int(previous_t) + M1_SECONDS:
            pos = self.state["position"]
            if pos is not None and self.state["last_close"] is not None:
                trade = self._close_trade(pos, float(self.state["last_close"]), int(previous_t), "DATA_GAP")
                self._emit(events, t, "FORCED_EXIT_DATA_GAP", self.state["last_close"],
                           pnl_points=trade["pnl_points"], R=trade["r_multiple"])
                self.state["position"] = None
            if self.state["range"] is not None or self.state["oco"] is not None:
                self._emit(events, t, "SETUP_RESET_DATA_GAP")
            self.state["range"] = None
            self.state["oco"] = None
            self.state["m1_group"] = []

        # At time t, a complete M15 bar ending at t is now available. The
        # previous M1 bars have already been accumulated in m1_group.
        if t % M15_SECONDS == 0:
            group = sorted(self.state["m1_group"], key=lambda x: int(x["time"]))
            expected_start = t - M15_SECONDS
            complete = (
                len(group) == 15
                and all(int(group[i]["time"]) == expected_start + i * M1_SECONDS for i in range(15))
            )
            if complete:
                m15_bar = {
                    "time": expected_start,
                    "open": float(group[0]["open"]),
                    "high": max(float(x["high"]) for x in group),
                    "low": min(float(x["low"]) for x in group),
                    "close": float(group[-1]["close"]),
                    "volume": sum(float(x.get("volume", 0.0)) for x in group),
                }
                self.state["last_m15"] = expected_start
                self._update_m15_swing(m15_bar, events)
            self.state["m1_group"] = []

        # A new range can be defined only at an M15 boundary and only while
        # the previous setup/position is completely inactive.
        if (t % M15_SECONDS == 0 and self.state["position"] is None
                and self.state["oco"] is None and self.state["range"] is None):
            self._create_range(t, events)

        rg = self.state["range"]
        if rg and t >= int(rg["expires_at"]) and self.state["position"] is None:
            self._emit(events, t, "RANGE_EXPIRED", float(bar["close"]), range_key=rg["key"])
            if self.state["oco"] is not None:
                self._emit(events, t, "OCO_EXPIRED", float(bar["close"]), range_key=rg["key"])
            self.state["range"] = None
            self.state["oco"] = None
            rg = None

        if (rg and self.state["oco"] is None and self.state["position"] is None
                and rg["status"] == "WAIT_MIDPOINT" and t >= int(rg["formed_at"])):
            if float(bar["low"]) <= float(rg["mid"]) <= float(bar["high"]):
                rg["status"] = "ARMED"
                rg["armed_at"] = t
                self.state["oco"] = {
                    "buy_stop": rg["high"],
                    "sell_stop": rg["low"],
                    "armed_at": t,
                    "expires_at": rg["expires_at"],
                    "range_key": rg["key"],
                }
                self._emit(events, t, "OCO_ARMED", rg["mid"],
                           buy_stop=rg["high"], sell_stop=rg["low"])
            elif float(bar["high"]) >= float(rg["high"]) or float(bar["low"]) <= float(rg["low"]):
                self._emit(events, t, "BREAK_BEFORE_MIDPOINT", float(bar["close"]), range_key=rg["key"])
                self.state["range"] = None
                rg = None

        oco = self.state["oco"]
        if oco and self.state["position"] is None and t > int(oco["armed_at"]):
            hit_long = float(bar["high"]) >= float(oco["buy_stop"])
            hit_short = float(bar["low"]) <= float(oco["sell_stop"])
            if hit_long and hit_short:
                self._emit(events, t, "AMBIGUOUS_DUAL_TRIGGER", float(bar["close"]))
                self.state["oco"] = None
                self.state["range"] = None
            elif hit_long or hit_short:
                direction = "LONG" if hit_long else "SHORT"
                entry = float(oco["buy_stop"] if hit_long else oco["sell_stop"])
                local_hour = datetime.fromtimestamp(t, WARSAW).hour
                if local_hour in BLOCKED_WARSAW_HOURS:
                    self._emit(events, t, "ENTRY_REJECTED_FILTER", entry,
                               direction=direction, hour_warsaw=local_hour,
                               filter="blocked_warsaw_hour", range_key=oco["range_key"])
                    self.state["oco"] = None
                    self.state["range"] = None
                else:
                    current_range = self.state["range"]
                    if current_range is None:
                        # Defensive invariant: OCO cannot exist without its range.
                        self.state["oco"] = None
                    else:
                        initial_sl = float(current_range["mid"])
                        self.state["position"] = {
                            "direction": direction,
                            "entry": entry,
                            "entry_ts": t,
                            "sl": initial_sl,
                            "initial_sl": initial_sl,
                            "last_pivot_time": None,
                            "mfe": 0.0,
                            "mae": 0.0,
                            "range_key": current_range["key"],
                            "range_high": current_range["high"],
                            "range_low": current_range["low"],
                        }
                        self._emit(events, t, "PAPER_ENTRY", entry,
                                   direction=direction, initial_sl=initial_sl,
                                   range_key=current_range["key"], variant="B")
                        self.state["oco"] = None

        pos = self.state["position"]
        if pos and t > int(pos["entry_ts"]):
            # Check the stop already active at this M1 candle before updating
            # MFE/MAE or confirming a new trailing pivot, exactly as replay B.
            stop_hit = (
                float(bar["low"]) <= float(pos["sl"])
                if pos["direction"] == "LONG"
                else float(bar["high"]) >= float(pos["sl"])
            )
            if stop_hit:
                exit_price = float(pos["sl"])
                trade = self._close_trade(pos, exit_price, t, "SL")
                self._emit(events, t, "PAPER_EXIT_SL", exit_price,
                           direction=pos["direction"], pnl_points=trade["pnl_points"],
                           R=trade["r_multiple"], range_key=pos["range_key"])
                self.state["position"] = None
                self.state["range"] = None
                self.state["oco"] = None
            else:
                favorable = (
                    float(bar["high"]) - float(pos["entry"])
                    if pos["direction"] == "LONG"
                    else float(pos["entry"]) - float(bar["low"])
                )
                adverse = (
                    float(pos["entry"]) - float(bar["low"])
                    if pos["direction"] == "LONG"
                    else float(bar["high"]) - float(pos["entry"])
                )
                pos["mfe"] = max(float(pos.get("mfe", 0.0)), favorable)
                pos["mae"] = max(float(pos.get("mae", 0.0)), adverse)

                history = sorted(m1_history, key=lambda x: int(x["time"]))
                pivot_idx = len(history) - 1 - M1_TRAIL_RIGHT
                if pivot_idx >= M1_TRAIL_LEFT:
                    p = pivot_at(history, pivot_idx, M1_TRAIL_LEFT, M1_TRAIL_RIGHT)
                    pivot_time = int(history[pivot_idx]["time"])
                    last_pivot = pos.get("last_pivot_time")
                    if p and (last_pivot is None or pivot_time > int(last_pivot)):
                        typ, price = p
                        if pos["direction"] == "LONG" and typ == "L" and price > float(pos["sl"]):
                            old_sl = float(pos["sl"])
                            pos["sl"] = price
                            pos["last_pivot_time"] = pivot_time
                            self._emit(events, t, "TRAIL_UPDATE", price,
                                       direction="LONG", old_sl=old_sl, new_sl=price,
                                       pivot_time_utc=utc_iso(pivot_time))
                        elif pos["direction"] == "SHORT" and typ == "H" and price < float(pos["sl"]):
                            old_sl = float(pos["sl"])
                            pos["sl"] = price
                            pos["last_pivot_time"] = pivot_time
                            self._emit(events, t, "TRAIL_UPDATE", price,
                                       direction="SHORT", old_sl=old_sl, new_sl=price,
                                       pivot_time_utc=utc_iso(pivot_time))

        # Add the current M1 candle only after decisions for its timestamp.
        bucket = (t // M15_SECONDS) * M15_SECONDS
        group = self.state["m1_group"]
        if group and (int(group[-1]["time"]) // M15_SECONDS) * M15_SECONDS != bucket:
            group = []
        if not group or int(group[-1]["time"]) < t:
            group.append({
                "time": t,
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "volume": float(bar.get("volume", 0.0)),
            })
        self.state["m1_group"] = group[-15:]
        self.state["last_m1"] = t
        self.state["last_close"] = float(bar["close"])
        self.state["last_price"] = float(bar["close"])
        return events, trade
