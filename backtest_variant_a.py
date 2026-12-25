#!/usr/bin/env python3
"""Replay the exact branch oco_engine.py against a closed-candle MEXC UTC window."""
import csv, json, math, os
from pathlib import Path
from datetime import datetime, timezone

START_UTC = os.environ.get("START_UTC", "2026-12-24T23:00:00Z")
END_UTC = os.environ.get("END_UTC", "2026-12-25T09:00:00Z")
os.environ.setdefault("TRAIL_LEFT", "2")
os.environ.setdefault("TRAIL_RIGHT", "2")
os.environ.setdefault("TP_R_MULTIPLE", "0.5")
os.environ.setdefault("ENGINE_VARIANT", "A")

import oco_engine as e

DATA = Path("backtest_data")
OUT = Path("backtest_results")
OUT.mkdir(exist_ok=True)
DB_FILE = OUT / "replay.sqlite3"
for suffix in ("", "-wal", "-shm"):
    try:
        Path(str(DB_FILE) + suffix).unlink()
    except FileNotFoundError:
        pass
os.environ["OCO_DB_PATH"] = str(DB_FILE)
e.DB_PATH = str(DB_FILE)

def epoch(value):
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())

START = epoch(START_UTC)
END = epoch(END_UTC)

def read(name):
    path = DATA / name
    if not path.exists():
        return []
    with path.open() as handle:
        return [
            {k: (int(row[k]) if k == "time" else float(row[k]))
             for k in ("time", "open", "high", "low", "close", "volume")}
            for row in csv.DictReader(handle)
        ]

def write_empty_trades():
    with (OUT / "trades.csv").open("w", newline="") as handle:
        csv.DictWriter(handle, fieldnames=[
            "id", "symbol", "direction", "opened_at", "closed_at", "entry", "exit",
            "initial_sl", "final_sl", "exit_reason", "pnl_points", "r_multiple",
            "range_high", "range_low", "details"
        ]).writeheader()

def save_report(report):
    (OUT / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False))
    print(json.dumps({k: v for k, v in report.items() if k not in ("trades", "open_position_at_end", "open_oco_at_end")}, indent=2))

download_status_path = DATA / "download_status.json"
download_status = json.loads(download_status_path.read_text()) if download_status_path.exists() else {}
m1 = read("min1.csv")
m5 = read("min5.csv")
window_m1=[x for x in m1 if START<=x["time"]<END]
window_m5=[x for x in m5 if START<=x["time"]<END]
warm_m1=[x for x in m1 if x["time"]<START]
warm_m5=[x for x in m5 if x["time"]<START]
expected_m1=list(range(START,END,60)); expected_m5=list(range(START,END,300))
actual_m1={x["time"] for x in window_m1}; actual_m5={x["time"] for x in window_m5}
missing_m1=[t for t in expected_m1 if t not in actual_m1]; missing_m5=[t for t in expected_m5 if t not in actual_m5]
extra_m1=sorted(actual_m1-set(expected_m1)); extra_m5=sorted(actual_m5-set(expected_m5))
configuration={"engine_source":"oco_engine.py from research/live-oco-mexc","github_sha":os.environ.get("GITHUB_SHA"),
"engine_variant":e.ENGINE_VARIANT,"trail_left":e.TRAIL_LEFT,"trail_right":e.TRAIL_RIGHT,"tp_r_multiple":e.TP_R_MULTIPLE,
"min_range_pct":e.MIN_RANGE_PCT,"pivot_left":e.PIVOT_LEFT,"pivot_right":e.PIVOT_RIGHT,"range_bars":e.RANGE_BARS,
"poll_seconds":e.POLL_SECONDS,"warmup_m1_candles":len(warm_m1),"warmup_m5_candles":len(warm_m5)}
complete=bool(window_m1 and window_m5 and len(warm_m1)>=500 and len(warm_m5)>=500 and not missing_m1 and not missing_m5 and not extra_m1 and not extra_m5)
if not complete:
    write_empty_trades()
    save_report({"status":"NO_DATA" if not window_m1 and not window_m5 else "INCOMPLETE_DATA","symbol":"NAS100_USDT",
    "period_utc":[START_UTC,END_UTC],"requested_m1_candles":len(expected_m1),"received_m1_candles":len(window_m1),
    "missing_m1_candles":len(missing_m1),"requested_m5_candles":len(expected_m5),"received_m5_candles":len(window_m5),
    "missing_m5_candles":len(missing_m5),"warmup_m1":len(warm_m1),"warmup_m5":len(warm_m5),
    "download_status":download_status,"configuration":configuration,"closed_trades":0,
    "note":"Replay stopped: complete window data and 500 prior closed candles required."})
    raise SystemExit(0)

e.init_db()
state = e.STATE["NAS100_USDT"]
state.update({"m1":warm_m1[-500:],"m5":warm_m5[-500:],"range":None,"oco":None,"position":None,
"last_m1":warm_m1[-1]["time"],"last_m5":warm_m5[-1]["time"],"last_range_key":None,"health":"OK","last_error":None})
# Cloud Run bootstrap equivalent: seed with prior closed candles; process only new bars in requested window.
for bar in window_m1:
    close_ts=bar["time"]+60
    history1=[x for x in m1 if x["time"]<=bar["time"]]
    history5=[x for x in m5 if x["time"]+300<=close_ts]
    e.now=lambda ts=close_ts: datetime.fromtimestamp(ts,timezone.utc).isoformat().replace("+00:00","Z")
    e.process("NAS100_USDT",history1[-500:],history5[-500:])
    state["last_m1"]=bar["time"]
    if history5: state["last_m5"]=history5[-1]["time"]

with e.db() as connection:
    trades=[dict(x) for x in connection.execute("SELECT * FROM trades ORDER BY id")]
    events=[dict(x) for x in connection.execute("SELECT * FROM events ORDER BY id")]
    open_position=state["position"]; open_oco=state["oco"]


closed = len(trades)
wins = sum(t["pnl_points"] > 0 for t in trades)
losses = sum(t["pnl_points"] < 0 for t in trades)
net_points = sum(t["pnl_points"] for t in trades)
r_values = [t["r_multiple"] for t in trades if t["r_multiple"] is not None]
gross_profit = sum(t["pnl_points"] for t in trades if t["pnl_points"] > 0)
gross_loss = abs(sum(t["pnl_points"] for t in trades if t["pnl_points"] < 0))
equity = peak = max_dd = 0.0
for trade in trades:
    equity += trade["pnl_points"]
    peak = max(peak, equity)
    max_dd = max(max_dd, peak - equity)

event_counts = {}
for item in events:
    event_counts[item["event"]] = event_counts.get(item["event"], 0) + 1

report = {
    "status": "COMPLETED",
    "symbol": "NAS100_USDT",
    "period_utc": [START_UTC, END_UTC],
    "period_end_exclusive": True,
    "m1_candles": len(m1),
    "m5_candles": len(m5),
    "closed_trades": closed,
    "wins": wins,
    "losses": losses,
    "win_rate_pct": round(100 * wins / closed, 2) if closed else None,
    "net_points": round(net_points, 4),
    "net_R": round(sum(r_values), 4),
    "average_R": round(sum(r_values) / len(r_values), 4) if r_values else None,
    "gross_profit_points": round(gross_profit, 4),
    "gross_loss_points": round(gross_loss, 4),
    "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (None if not gross_profit else "Infinity"),
    "max_drawdown_points": round(max_dd, 4),
    "tp_exits": sum(t["exit_reason"].startswith("TP_") for t in trades),
    "sl_exits": sum(t["exit_reason"] == "SL" for t in trades),
    "rejected_before_midpoint": event_counts.get("REJECT_BEFORE_MIDPOINT", 0),
    "ambiguous_dual_boundary_bars": event_counts.get("AMBIGUOUS_DUAL_BOUNDARY_BAR", 0),
    "trail_updates": event_counts.get("TRAIL_UPDATE", 0),
    "event_counts": event_counts,
    "open_position_at_end": open_position,
    "open_oco_at_end": open_oco,
    "configuration": configuration,
    "download_status": download_status,
    "trades": trades,
    "note": "Exact replay of branch oco_engine.py; closed M1/M5 candles only. Trade timestamps are candle-close timestamps. OHLC cannot resolve intrabar ordering where both stop and target/boundaries are touched. No slippage, fees, or funding are applied."
}
save_report(report)
with (OUT / "trades.csv").open("w", newline="") as handle:
    fields = list(trades[0]) if trades else [
        "id", "symbol", "direction", "opened_at", "closed_at", "entry", "exit",
        "initial_sl", "final_sl", "exit_reason", "pnl_points", "r_multiple",
        "range_high", "range_low", "details"
    ]
    writer = csv.DictWriter(handle, fieldnames=fields)
    writer.writeheader()
    writer.writerows(trades)
