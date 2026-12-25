#!/usr/bin/env python3
"""MEXC NAS100 consolidation -> breakout -> retest research backtest.

Uses only closed M15 bars to confirm/freeze ranges and closed M1 bars for
breakout, retest, entries, exits and confirmed 2/2 swing trailing.
"""
import csv, json, math, os
from pathlib import Path
from datetime import datetime, timezone

SYMBOL = "NAS100_USDT"
START_UTC = os.getenv("START_UTC", "2026-12-11T00:00:00Z")
END_UTC = os.getenv("END_UTC", "2026-12-18T00:00:00Z")
MIN_CONS_BARS = 8
MIN_WIDTH_PCT = 0.005
RANGE_TF = "M15"
RANGE_SECONDS = 900
ENTRY_TF = "M1"
TRAIL_LEFT = TRAIL_RIGHT = 2
BREAK_BUFFER_PCT = float(os.getenv("RANGE_BREAK_BUFFER_PCT", "0.0005"))
RETEST_TOL_PCT = float(os.getenv("RETEST_TOL_PCT", "0.0005"))
MIN_PAIR_OVERLAP = 0.20
MIN_OVERLAP_PAIR_FRACTION = 0.70
MAX_DIRECTIONAL_RUN = 4
OUT = Path("backtest_results")
OUT.mkdir(exist_ok=True)

def epoch(s):
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
START, END = epoch(START_UTC), epoch(END_UTC)

def read_csv(path):
    with path.open() as f:
        return [{k: (int(r[k]) if k == "time" else float(r[k]))
                 for k in ("time", "open", "high", "low", "close", "volume")}
                for r in csv.DictReader(f)]

def overlap_quality(bars):
    pairs = []
    for a, b in zip(bars, bars[1:]):
        inter = max(0.0, min(a["high"], b["high"]) - max(a["low"], b["low"]))
        denom = max(1e-12, min(a["high"] - a["low"], b["high"] - b["low"]))
        pairs.append(inter / denom)
    good = sum(x >= MIN_PAIR_OVERLAP for x in pairs)
    # Reject sustained staircase trends: consecutive higher highs AND higher lows,
    # or consecutive lower highs AND lower lows.
    up = down = max_run = 0
    for a, b in zip(bars, bars[1:]):
        if b["high"] > a["high"] and b["low"] > a["low"]:
            up += 1
        else:
            up = 0
        if b["high"] < a["high"] and b["low"] < a["low"]:
            down += 1
        else:
            down = 0
        max_run = max(max_run, up, down)
    return (good / max(1, len(pairs))), max_run

def valid_consolidation(bars):
    if len(bars) < MIN_CONS_BARS:
        return False, {}
    hi = max(x["high"] for x in bars)
    lo = min(x["low"] for x in bars)
    mid = (hi + lo) / 2
    width = (hi - lo) / mid if mid else 0
    overlap, trend_run = overlap_quality(bars)
    ok = width >= MIN_WIDTH_PCT and overlap >= MIN_OVERLAP_PAIR_FRACTION and trend_run < MAX_DIRECTIONAL_RUN
    return ok, {"high": hi, "low": lo, "mid": mid, "width_pct": width * 100,
                "overlap_pair_fraction": overlap, "max_directional_run": trend_run}

def pivots(bars, left=2, right=2):
    # Return only pivots whose right-hand confirmation bars have closed.
    out = []
    for i in range(left, len(bars) - right):
        c = bars[i]
        others = bars[i-left:i] + bars[i+1:i+right+1]
        is_hi = c["high"] > max(x["high"] for x in others)
        is_lo = c["low"] < min(x["low"] for x in others)
        if is_hi != is_lo:
            out.append(("H" if is_hi else "L", i, c["high"] if is_hi else c["low"]))
    return out

def stats(trades):
    rs = [t["R"] for t in trades]
    wins = [t for t in trades if t["points"] > 0]
    losses = [t for t in trades if t["points"] < 0]
    gp = sum(t["R"] for t in wins)
    gl = abs(sum(t["R"] for t in losses))
    eqp = peakp = ddp = 0.0
    eqr = peakr = ddr = 0.0
    for t in trades:
        eqp += t["points"]; peakp = max(peakp, eqp); ddp = max(ddp, peakp-eqp)
        eqr += t["R"]; peakr = max(peakr, eqr); ddr = max(ddr, peakr-eqr)
    return {"trades":len(trades), "wins":len(wins), "losses":len(losses),
      "win_rate_pct":round(100*len(wins)/len(trades),2) if trades else None,
      "net_R":round(sum(rs),4), "average_R":round(sum(rs)/len(rs),4) if rs else None,
      "profit_factor_R":round(gp/gl,4) if gl else ("Infinity" if gp else None),
      "points":round(sum(t["points"] for t in trades),4),
      "max_dd_points":round(ddp,4), "max_dd_R":round(ddr,4)}

def run_variant(m1, m15, sl_mode, tp_r):
    # Range candidates are examined only when an M15 candle has fully closed.
    ranges=[]; active=None; state="SCANNING"; breakout_count=success=failed=ambiguous=0
    trades=[]; pos=None; pending_entry=None; last_m15_seen=None; cons_durations=[]
    range_start_idx=0; last_pivot_idx=-1
    def finalize_range(reason):
        nonlocal active, state
        if active is not None:
            active["final_state"] = reason
            for saved in reversed(ranges):
                if saved["key"] == active["key"]:
                    saved["duration_bars"] = active["duration_bars"]
                    saved["final_state"] = reason
                    break
            active = None
        state = "SCANNING"
    for bar in (x for x in m1 if START <= x["time"] < END):
        t=bar["time"]; close_ts=t+60
        # Confirm range from the last eight fully closed M15 bars, no current partial bar.
        closed_count = 0
        while closed_count < len(m15) and m15[closed_count]["time"] + RANGE_SECONDS <= close_ts:
            closed_count += 1
        if active is None and pos is None and pending_entry is None and closed_count >= MIN_CONS_BARS:
            candidate = m15[closed_count-MIN_CONS_BARS:closed_count]
            ok, info = valid_consolidation(candidate)
            key = candidate[0]["time"]
            if ok and (not ranges or ranges[-1]["key"] != key):
                active = {"key":key, **info, "formed_at":candidate[-1]["time"]+RANGE_SECONDS,
                          "duration_bars":MIN_CONS_BARS, "state":"CONSOLIDATION_CONFIRMED"}
                range_start_idx = closed_count-MIN_CONS_BARS
                ranges.append(active.copy())
                state = "CONSOLIDATION_CONFIRMED"
        # Keep frozen levels; track duration until breakout/failure. No rolling overwrite.
        if active is not None and close_ts > active["formed_at"]:
            if closed_count > 0:
                active["duration_bars"] = max(active["duration_bars"], closed_count-range_start_idx)
            buf = active["mid"] * BREAK_BUFFER_PCT
            hit_hi = bar["high"] >= active["high"] + buf
            hit_lo = bar["low"] <= active["low"] - buf
            if hit_hi and hit_lo:
                ambiguous += 1; finalize_range("AMBIGUOUS")
            elif state == "CONSOLIDATION_CONFIRMED":
                if hit_hi:
                    breakout_count += 1; active["breakout"]="HIGH"; active["breakout_at"]=t
                    active["state"]="WAITING_RETEST_HIGH"; state="WAITING_RETEST_HIGH"
                elif hit_lo:
                    breakout_count += 1; active["breakout"]="LOW"; active["breakout_at"]=t
                    active["state"]="WAITING_RETEST_LOW"; state="WAITING_RETEST_LOW"
            elif state in ("WAITING_RETEST_HIGH","WAITING_RETEST_LOW"):
                tol = active["mid"] * RETEST_TOL_PCT
                if state == "WAITING_RETEST_HIGH":
                    if bar["low"] <= active["mid"]:
                        failed += 1; finalize_range("FAILED_RETEST")
                    elif bar["low"] <= active["high"] + tol and bar["close"] > active["high"]:
                        pending_entry = {"direction":"LONG","range":active.copy(),"confirm_bar":t}
                        success += 1; finalize_range("RETEST_CONFIRMED"); state="ENTRY_NEXT_BAR"
                else:
                    if bar["high"] >= active["mid"]:
                        failed += 1; active["final_state"]="FAILED_RETEST"; active=None; state="SCANNING"
                    elif bar["high"] >= active["low"] - tol and bar["close"] < active["low"]:
                        pending_entry = {"direction":"SHORT","range":active.copy(),"confirm_bar":t}
                        success += 1; finalize_range("RETEST_CONFIRMED"); state="ENTRY_NEXT_BAR"
        # Entry is on the next M1 candle, never the retest confirmation candle.
        if pending_entry and t > pending_entry["confirm_bar"] and pos is None:
            r = pending_entry["range"]; direction = pending_entry["direction"]
            entry = bar["open"]
            sl = r["mid"] if sl_mode == "MID" else (r["high"] if direction=="LONG" else r["low"])
            risk = abs(entry-sl)
            if risk > 0:
                pos={"direction":direction,"entry":entry,"sl":sl,"initial_sl":sl,"risk":risk,
                     "entry_time":t,"mfe":0.0,"range":r,"last_pivot_idx":-1}
            pending_entry=None; active=None; state="IN_POSITION"
        # No SL/TP evaluation on entry bar; first eligible check is following M1 bar.
        elif pos and t > pos["entry_time"]:
            risk=pos["risk"]
            favorable=(bar["high"]-pos["entry"]) if pos["direction"]=="LONG" else (pos["entry"]-bar["low"])
            pos["mfe"]=max(pos["mfe"],favorable)
            sl_hit=(bar["low"]<=pos["sl"]) if pos["direction"]=="LONG" else (bar["high"]>=pos["sl"])
            tp_price=pos["entry"] + (tp_r*risk if pos["direction"]=="LONG" else -tp_r*risk) if tp_r is not None else None
            tp_hit = False if tp_price is None else ((bar["high"] >= tp_price) if pos["direction"]=="LONG" else (bar["low"] <= tp_price))
            # Conservative OHLC ordering: stop takes priority if SL and TP touched in same candle.
            reason=None; exitp=None
            if sl_hit: reason="SL"; exitp=pos["sl"]
            elif tp_hit: reason="TP"; exitp=tp_price
            if reason:
                points=(exitp-pos["entry"]) if pos["direction"]=="LONG" else (pos["entry"]-exitp)
                trades.append({"direction":pos["direction"],"entry":pos["entry"],"exit":exitp,
                    "opened_at":datetime.fromtimestamp(pos["entry_time"]+60,timezone.utc).isoformat(),
                    "closed_at":datetime.fromtimestamp(close_ts,timezone.utc).isoformat(),
                    "reason":reason,"points":points,"R":points/risk,"sl_mode":sl_mode,
                    "tp_R":tp_r,"range_high":pos["range"]["high"],"range_low":pos["range"]["low"]})
                pos=None; state="SCANNING"; last_pivot_idx=-1
            else:
                # A pivot is actionable only after its second right-hand candle closes.
                history=[x for x in m1 if x["time"]<=t]
                ps=pivots(history,TRAIL_LEFT,TRAIL_RIGHT)
                if pos["mfe"] >= 0.5*risk:
                    for typ,idx,price in ps:
                        if idx <= pos["last_pivot_idx"] or idx+TRAIL_RIGHT != len(history)-1:
                            continue
                        if pos["direction"]=="LONG" and typ=="L" and price>pos["sl"]:
                            pos["sl"]=price; pos["last_pivot_idx"]=idx
                        elif pos["direction"]=="SHORT" and typ=="H" and price<pos["sl"]:
                            pos["sl"]=price; pos["last_pivot_idx"]=idx
    return {"sl_mode":sl_mode,"tp_R":tp_r,"metrics":stats(trades),"trades":trades,
      "open_position_at_end":pos,"consolidations":len(ranges),"breakouts":breakout_count,
      "successful_retests":success,"failed_retests":failed,"ambiguous":ambiguous,
      "range_duration_avg_bars":round(sum(x["duration_bars"] for x in ranges)/len(ranges),2) if ranges else None,
      "range_duration_max_bars":max((x["duration_bars"] for x in ranges),default=0),
      "ranges":ranges}

def main():
    m1=read_csv(Path("backtest_data/min1.csv"))
    m15=read_csv(Path("backtest_data/min15.csv"))
    w1=[x for x in m1 if START<=x["time"]<END]
    w15=[x for x in m15 if START<=x["time"]<END]
    warm1=[x for x in m1 if x["time"]<START]
    warm15=[x for x in m15 if x["time"]<START]
    exp1=list(range(START,END,60)); exp15=list(range(START,END,900))
    miss1=sorted(set(exp1)-{x["time"] for x in w1})
    miss15=sorted(set(exp15)-{x["time"] for x in w15})
    if len(warm1)<500 or len(warm15)<MIN_CONS_BARS or miss1 or miss15:
        report={"status":"INCOMPLETE_DATA","symbol":SYMBOL,"period_utc":[START_UTC,END_UTC],
          "range_tf":RANGE_TF,"m1_received":len(w1),"m1_expected":len(exp1),"m1_missing":len(miss1),
          "m15_received":len(w15),"m15_expected":len(exp15),"m15_missing":len(miss15),
          "warmup_m1":len(warm1),"warmup_m15":len(warm15)}
        (OUT/"consolidation_retest_report.json").write_text(json.dumps(report,indent=2))
        print(json.dumps(report,indent=2)); return
    results=[]
    for sl in ("MID","RETEST_BOUNDARY"):
        for tp in (0.5,None):
            results.append(run_variant(m1,m15,sl,tp))
    report={"status":"COMPLETED","symbol":SYMBOL,"source":"MEXC Futures public API",
      "period_utc":[START_UTC,END_UTC],"period_end_exclusive":True,
      "data":{"range_tf":RANGE_TF,"entry_tf":ENTRY_TF,"m1":len(w1),"m15":len(w15),
        "warmup_m1":len(warm1),"warmup_m15":len(warm15),"missing_m1":0,"missing_m15":0},
      "configuration":{"min_cons_bars":MIN_CONS_BARS,"min_width_pct":MIN_WIDTH_PCT*100,
        "break_buffer_pct":BREAK_BUFFER_PCT*100,"retest_tolerance_pct":RETEST_TOL_PCT*100,
        "overlap_pair_fraction_min":MIN_OVERLAP_PAIR_FRACTION,"pair_overlap_min":MIN_PAIR_OVERLAP,
        "max_directional_run":MAX_DIRECTIONAL_RUN,"range_levels":"frozen after confirmation",
        "trail_m1":"2/2 confirmed pivots; activation after MFE >= 0.5R",
        "tp_variants":[0.5,None],"sl_variants":["MID","RETEST_BOUNDARY"]},
      "results":results,
      "method_note":"Closed M15 bars only for range formation; closed M1 bars for breakout/retest/entry/exit. Entry at next M1 open after retest confirmation. SL/TP first evaluated on candle after entry. Stop-first when SL and TP both touched. Trailing only uses a pivot after two right-hand M1 candles close. No fees, funding or slippage."}
    (OUT/"consolidation_retest_report.json").write_text(json.dumps(report,indent=2))
    with (OUT/"consolidation_retest_trades.csv").open("w",newline="") as f:
        rows=[t for r in results for t in r["trades"]]
        fields=list(rows[0]) if rows else ["direction","entry","exit","opened_at","closed_at","reason","points","R","sl_mode","tp_R","range_high","range_low"]
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
    print(json.dumps({"status":report["status"],"data":report["data"],"configuration":report["configuration"],
      "results":[{k:v for k,v in r.items() if k not in ("trades","ranges","open_position_at_end")} for r in results]},indent=2))

if __name__=="__main__":
    main()
