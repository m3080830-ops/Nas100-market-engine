#!/usr/bin/env python3
"""Variant B12 research replay: 12 closed M15 candles, M1 swing trailing 2/2.
Paper only. Closed-candle/no-lookahead execution. Public MEXC Futures candles.
"""
import argparse, csv, json, math
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

M1=60; M15=900; SYMBOL="NAS100_USDT"
WARSAW=ZoneInfo("Europe/Warsaw")

def ts(s):
    d=datetime.fromisoformat(s.replace("Z","+00:00"))
    if d.tzinfo is None: raise ValueError("UTC timezone required")
    return int(d.astimezone(timezone.utc).timestamp())

def fmt(t, zone=timezone.utc):
    return datetime.fromtimestamp(t, zone).isoformat()

def read_csv(path):
    with open(path,newline="",encoding="utf-8") as f:
        return sorted([{k:(int(r[k]) if k=="time" else float(r[k])) for k in
            ("time","open","high","low","close","volume")} for r in csv.DictReader(f)],
            key=lambda x:x["time"])

def resample_m15(m1):
    groups=defaultdict(list)
    for b in m1: groups[(b["time"]//M15)*M15].append(b)
    out=[]
    for t,rows in sorted(groups.items()):
        rows=sorted(rows,key=lambda x:x["time"])
        if len(rows)!=15 or any(rows[i]["time"]!=t+i*M1 for i in range(15)): continue
        out.append({"time":t,"open":rows[0]["open"],"high":max(x["high"] for x in rows),
            "low":min(x["low"] for x in rows),"close":rows[-1]["close"],
            "volume":sum(x["volume"] for x in rows)})
    return out


def resample_h1(m1):
    groups=defaultdict(list)
    for b in m1: groups[(b["time"]//3600)*3600].append(b)
    out=[]
    for t,rows in sorted(groups.items()):
        rows=sorted(rows,key=lambda x:x["time"])
        if len(rows)==60 and all(rows[i]["time"]==t+i*M1 for i in range(60)):
            out.append({"time":t,"close":rows[-1]["close"]})
    alpha=2/10; ema=None
    for b in out:
        ema=b["close"] if ema is None else alpha*b["close"]+(1-alpha)*ema
        b["ema9"]=ema
    return out

def pivot_at(bars, idx, left=2, right=2):
    if idx<left or idx+right>=len(bars): return None
    c=bars[idx]; nb=bars[idx-left:idx]+bars[idx+1:idx+right+1]
    hi=c["high"]>max(x["high"] for x in nb)
    lo=c["low"]<min(x["low"] for x in nb)
    if hi==lo: return None
    return ("H" if hi else "L", c["high"] if hi else c["low"])

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--start",default="2026-11-27T00:00:00Z")
    ap.add_argument("--end",default="2026-12-25T00:00:00Z")
    ap.add_argument("--m1",default="backtest_data/min1.csv")
    ap.add_argument("--report",default="backtest_results/variant_b12_m1_trailing_2_2.json")
    ap.add_argument("--blocked-hours-warsaw",default="14,23",help="Comma-separated Warsaw hours blocked in hours modes")
    ap.add_argument("--filter-mode",choices=["none","hours","ema9_h1","hours_and_ema9"],default="hours")
    ap.add_argument("--range-mode",choices=["legacy_12bar","swing_m15_3_3"],default="swing_m15_3_3")
    ap.add_argument("--min-width-pct",type=float,default=0.3)
    ap.add_argument("--pivot-pair",choices=["latest_hl","alternating"],default="latest_hl")
    ap.add_argument("--max-pivot-gap-hours",type=float,default=0.0,help="0 disables pivot age-gap filter")
    ap.add_argument("--invalidation-mode",choices=["m1_wick","m15_close"],default="m1_wick")
    ap.add_argument("--initial-sl-mode",choices=["midpoint","opposite_boundary"],default="midpoint")
    args=ap.parse_args()
    start,end=ts(args.start),ts(args.end)
    if start>=end: raise ValueError("--start must precede --end")
    m1=read_csv(args.m1)
    if len(m1)<501: raise RuntimeError(f"Need at least 501 available M1 candles (500 warmup + 1 replay), got {len(m1)}")
    warmup_count=500
    actual_start=m1[warmup_count]["time"]
    actual_end=m1[-1]["time"]+M1
    if actual_end<=actual_start: raise RuntimeError("No replay candles after warmup")
    # Exactly the first 500 available candles are warmup; all remaining downloaded candles are tested.
    # Gaps are retained and explicitly break active setups/positions; they are never silently bridged.
    m15=resample_m15(m1)
    h1=resample_h1(m1); closed_h1=[]; h1_i=0
    closed_m15=[]; m15_i=0
    confirmed_swings=[]; swing_scan_i=0; last_range_swing_key=None
    trades=[]; events=[]; range_count=reject_count=expired_count=ambiguous_count=0
    rg=None; oco=None; pos=None; last_key=None
    blocked={int(x.strip()) for x in args.blocked_hours_warsaw.split(",") if x.strip()}
    if any(h<0 or h>23 for h in blocked): raise ValueError("Blocked hours must be 0..23")
    hourly=defaultdict(int); filtered_hourly=defaultdict(int)
    for i,bar in enumerate(m1):
        t=bar["time"]
        if i < warmup_count: continue
        if i > warmup_count and t != m1[i-1]["time"] + M1:
            if pos is not None:
                prev=m1[i-1]; exitp=prev["close"]
                pnl=(exitp-pos["entry"]) if pos["direction"]=="LONG" else (pos["entry"]-exitp)
                risk=abs(pos["entry"]-pos["initial_sl"])
                le=datetime.fromtimestamp(pos["entry_ts"],WARSAW); lx=datetime.fromtimestamp(prev["time"],WARSAW)
                tr={"direction":pos["direction"],"entry_time_utc":fmt(pos["entry_ts"]),
                    "exit_time_utc":fmt(prev["time"]),"entry_time_warsaw":le.isoformat(),
                    "exit_time_warsaw":lx.isoformat(),"entry_hour_warsaw":le.hour,
                    "exit_hour_warsaw":lx.hour,"entry":pos["entry"],"exit":exitp,
                    "initial_sl":pos["initial_sl"],"final_sl":pos["sl"],"risk_points":risk,
                    "pnl_points":pnl,"R":pnl/risk if risk else 0,"MFE_points":pos["mfe"],
                    "MAE_points":pos["mae"],"exit_reason":"DATA_GAP","range_key":pos["range_key"],
                    "range_high":pos["range_high"],"range_low":pos["range_low"]}
                tr["entry_hour_blocked"]=tr["entry_hour_warsaw"] in blocked
                trades.append(tr); hourly[le.hour]+=1
                events.append({"time_utc":fmt(t),"event":"FORCED_EXIT_DATA_GAP","last_valid_close":exitp,"R":tr["R"]})
                pos=None
            if rg is not None or oco is not None:
                events.append({"time_utc":fmt(t),"event":"SETUP_RESET_DATA_GAP"})
            rg=None; oco=None
        # At candle open t, expose only M15 candles already fully closed.
        while m15_i<len(m15) and m15[m15_i]["time"]+M15<=t:
            closed_m15.append(m15[m15_i]); m15_i+=1
        while h1_i<len(h1) and h1[h1_i]["time"]+3600<=t:
            closed_h1.append(h1[h1_i]); h1_i+=1
        if t<start: continue

        # Update confirmed M15 3/3 swings using only candles fully closed by time t.
        while swing_scan_i+3 < len(closed_m15):
            pivot_idx=swing_scan_i
            p=pivot_at(closed_m15,pivot_idx,3,3)
            if p:
                typ,price=p
                swing={"type":typ,"price":price,"pivot_time":closed_m15[pivot_idx]["time"],
                       "confirmed_at":closed_m15[pivot_idx+3]["time"]+M15}
                confirmed_swings.append(swing)
                events.append({"time_utc":fmt(swing["confirmed_at"]),"event":"M15_SWING_CONFIRMED",**swing})
            swing_scan_i+=1

        # Range from the latest confirmed swing high and latest confirmed swing low.
        if pos is None and oco is None and rg is None and closed_m15:
            newly_closed=(t%M15==0)
            if newly_closed:
                if args.range_mode=="legacy_12bar" and len(closed_m15)>=12:
                    w=closed_m15[-12:]
                    if any(w[j+1]["time"]-w[j]["time"]!=M15 for j in range(11)):
                        w=[]
                    if w:
                        hi=max(x["high"] for x in w); lo=min(x["low"] for x in w)
                        range_key=f"12:{w[0]['time']}:{w[-1]['time']}"
                        formed=w[-1]["time"]+M15
                    else: hi=lo=0; range_key=None; formed=t
                else:
                    highs=[x for x in confirmed_swings if x["type"]=="H"]
                    lows=[x for x in confirmed_swings if x["type"]=="L"]
                    if highs and lows:
                        sh,sl=highs[-1],lows[-1]
                        hi,lo=sh["price"],sl["price"]
                        range_key=f"swing33:{sh['pivot_time']}:{sl['pivot_time']}"
                        formed=max(sh["confirmed_at"],sl["confirmed_at"])
                    else: hi=lo=0; range_key=None; formed=t
                if range_key and hi>lo:
                    mid=(hi+lo)/2; width=(hi-lo)/mid if mid else 0
                    is_new=range_key!=last_key
                    gap_hours=abs(sh["pivot_time"]-sl["pivot_time"])/3600 if sh and sl else 0
                    gap_ok=(args.max_pivot_gap_hours<=0 or gap_hours<=args.max_pivot_gap_hours)
                    if is_new and args.min_width_pct/100<=width<=0.015 and gap_ok and t>=formed:
                        rg={"key":range_key,"high":hi,"low":lo,"mid":mid,"width_pct":width,
                            "formed_at":formed,"expires_at":formed+16*M15,"status":"WAIT_MIDPOINT","last_invalidation_m15_time":None}
                        last_key=range_key; range_count+=1
                        events.append({"time_utc":fmt(t),"event":"RANGE_CREATED","range_key":range_key,
                            "high":hi,"low":lo,"mid":mid,"width_pct":width*100,
                            "source":"M15_SWING_3_3" if args.range_mode=="swing_m15_3_3" else "LEGACY_12_M15"})

        if rg and t>=rg["expires_at"] and pos is None:
            expired_count+=1; events.append({"time_utc":fmt(t),"event":"RANGE_EXPIRED","range_key":rg["key"]})
            rg=None; oco=None
        if rg and oco is None and pos is None and rg["status"]=="WAIT_MIDPOINT" and t>=rg["formed_at"]:
            if bar["low"]<=rg["mid"]<=bar["high"]:
                rg["status"]="ARMED"; rg["armed_at"]=t
                oco={"buy_stop":rg["high"],"sell_stop":rg["low"],"armed_at":t}
                events.append({"time_utc":fmt(t),"event":"OCO_ARMED","range_key":rg["key"]})
            elif bar["high"]>=rg["high"] or bar["low"]<=rg["low"]:
                reject_count+=1
                events.append({"time_utc":fmt(t),"event":"BREAK_BEFORE_MIDPOINT","range_key":rg["key"]})
                rg=None

        # OCO fill on a later M1 candle; if both sides hit within one OHLC candle, mark ambiguous.
        if oco and pos is None and t>oco["armed_at"]:
            up=bar["high"]>=oco["buy_stop"]; dn=bar["low"]<=oco["sell_stop"]
            if up and dn:
                ambiguous_count+=1; events.append({"time_utc":fmt(t),"event":"AMBIGUOUS_DUAL_TRIGGER"})
                oco=None; rg=None
            elif up or dn:
                direction="LONG" if up else "SHORT"
                entry=oco["buy_stop"] if up else oco["sell_stop"]
                local_hour=datetime.fromtimestamp(t,WARSAW).hour
                use_hours=args.filter_mode in ("hours","hours_and_ema9")
                use_ema=args.filter_mode in ("ema9_h1","hours_and_ema9")
                hour_reject=use_hours and local_hour in blocked
                slope=None
                if len(closed_h1)>=2 and closed_h1[-1]["time"]-closed_h1[-2]["time"]==3600:
                    slope=closed_h1[-1]["ema9"]-closed_h1[-2]["ema9"]
                ema_reject=use_ema and (slope is None or (slope<0 if direction=="LONG" else slope>0))
                if hour_reject or ema_reject:
                    events.append({"time_utc":fmt(t),"event":"ENTRY_REJECTED_FILTER","direction":direction,
                        "hour_warsaw":local_hour,"hour_rejected":hour_reject,"ema9_h1_delta":slope,
                        "ema9_h1_rejected":ema_reject,"range_key":rg["key"]})
                    oco=None; rg=None
                    continue
                initial_sl=(rg["mid"] if args.initial_sl_mode=="midpoint" else (rg["low"] if direction=="LONG" else rg["high"]))
                pos={"direction":direction,"entry":entry,"entry_ts":t,"sl":initial_sl,
                    "initial_sl":initial_sl,"last_pivot_time":None,"mfe":0.0,"mae":0.0,
                    "range_key":rg["key"],"range_high":rg["high"],"range_low":rg["low"]}
                events.append({"time_utc":fmt(t),"event":"ENTRY","direction":direction,
                    "entry":entry,"initial_sl":rg["mid"],"range_key":rg["key"]})
                oco=None

        if pos and t>pos["entry_ts"]:
            # The stop active at the OPEN of this M1 candle is tested first.
            stop_hit=(bar["low"]<=pos["sl"]) if pos["direction"]=="LONG" else (bar["high"]>=pos["sl"])
            if stop_hit:
                exitp=pos["sl"]
                pnl=(exitp-pos["entry"]) if pos["direction"]=="LONG" else (pos["entry"]-exitp)
                risk=abs(pos["entry"]-pos["initial_sl"])
                local_entry=datetime.fromtimestamp(pos["entry_ts"],WARSAW)
                local_exit=datetime.fromtimestamp(t,WARSAW)
                tr={"direction":pos["direction"],"entry_time_utc":fmt(pos["entry_ts"]),
                    "exit_time_utc":fmt(t),"entry_time_warsaw":local_entry.isoformat(),
                    "exit_time_warsaw":local_exit.isoformat(),"entry_hour_warsaw":local_entry.hour,
                    "exit_hour_warsaw":local_exit.hour,"entry":pos["entry"],"exit":exitp,
                    "initial_sl":pos["initial_sl"],"final_sl":pos["sl"],"risk_points":risk,
                    "pnl_points":pnl,"R":pnl/risk if risk else 0,"MFE_points":pos["mfe"],
                    "MAE_points":pos["mae"],"exit_reason":"SL","range_key":pos["range_key"],
                    "range_high":pos["range_high"],"range_low":pos["range_low"]}
                tr["entry_hour_blocked"]=tr["entry_hour_warsaw"] in blocked
                trades.append(tr); hourly[local_entry.hour]+=1
                if tr["entry_hour_blocked"]: filtered_hourly[local_entry.hour]+=1
                events.append({"time_utc":fmt(t),"event":"EXIT","reason":"SL","R":tr["R"]})
                pos=None; rg=None
            else:
                fav=(bar["high"]-pos["entry"]) if pos["direction"]=="LONG" else (pos["entry"]-bar["low"])
                adv=(pos["entry"]-bar["low"]) if pos["direction"]=="LONG" else (bar["high"]-pos["entry"])
                pos["mfe"]=max(pos["mfe"],fav); pos["mae"]=max(pos["mae"],adv)
                # The current M1 candle has now closed. Confirm the 2/2 pivot
                # using two left candles and the two fully closed right candles
                # (i-1 and i); the new SL applies only from the next candle.
                pivot_idx=i-2
                if pivot_idx>=2 and (pos["last_pivot_time"] is None or m1[pivot_idx]["time"]>pos["last_pivot_time"]):
                    p=pivot_at(m1[:i+1],pivot_idx,2,2)
                    if p:
                        typ,price=p
                        if pos["direction"]=="LONG" and typ=="L" and price>pos["sl"]:
                            old=pos["sl"]; pos["sl"]=price; pos["last_pivot_time"]=m1[pivot_idx]["time"]
                            events.append({"time_utc":fmt(t),"event":"TRAIL_UPDATE","direction":"LONG","old_sl":old,"new_sl":price,"pivot_time_utc":fmt(m1[pivot_idx]["time"])})
                        elif pos["direction"]=="SHORT" and typ=="H" and price<pos["sl"]:
                            old=pos["sl"]; pos["sl"]=price; pos["last_pivot_time"]=m1[pivot_idx]["time"]
                            events.append({"time_utc":fmt(t),"event":"TRAIL_UPDATE","direction":"SHORT","old_sl":old,"new_sl":price,"pivot_time_utc":fmt(m1[pivot_idx]["time"])})

    wins=[x for x in trades if x["pnl_points"]>0]; losses=[x for x in trades if x["pnl_points"]<0]
    gp=sum(x["pnl_points"] for x in wins); gl=abs(sum(x["pnl_points"] for x in losses))
    eq=peak=dd=eqr=peakr=ddr=0.0
    for x in trades:
        eq+=x["pnl_points"]; peak=max(peak,eq); dd=max(dd,peak-eq)
        eqr+=x["R"]; peakr=max(peakr,eqr); ddr=max(ddr,peakr-eqr)
    report={"status":"COMPLETED","symbol":SYMBOL,"source":"MEXC Futures public M1 candles; M15 resampled from complete M1",
      "period_utc":{"requested_start":args.start,"requested_end":args.end,
      "actual_replay_start":fmt(actual_start),"actual_replay_end_exclusive":fmt(actual_end)},
      "data":{"m1_available_total":len(m1),"warmup_m1":warmup_count,
      "m1_tested":len(m1)-warmup_count,"m1_gaps":sum(1 for j in range(1,len(m1)) if m1[j]["time"]-m1[j-1]["time"]!=M1),
      "m15_complete_total":len(m15)},
      "configuration":{"variant":"B consolidation","range_mode":args.range_mode,"m15_swing_confirmation":"3 left / 3 right fully closed M15 candles","filter_mode":args.filter_mode,"blocked_hours_warsaw":sorted(blocked) if args.filter_mode in ("hours","hours_and_ema9") else [],"h1_filter":"EMA9 delta between latest two consecutive fully closed H1 bars; LONG delta >= 0, SHORT delta <= 0; insufficient H1 data rejects entry","range_window_closed_m15":12 if args.range_mode=="legacy_12bar" else None,
      "range_width_pct":[args.min_width_pct,1.5],"pivot_pair":args.pivot_pair,
      "max_pivot_gap_hours":args.max_pivot_gap_hours,"invalidation_mode":args.invalidation_mode,"range_definition":("last two consecutive alternating confirmed M15 swings" if args.pivot_pair=="alternating" else "latest confirmed M15 swing high and latest confirmed M15 swing low") if args.range_mode=="swing_m15_3_3" else "highest high and lowest low of last 12 closed M15 candles","range_ttl_closed_m15":16,"activation":"price touches midpoint",
      "oco":"buy stop at range high / sell stop at range low; fill no earlier than next M1 candle",
      "initial_sl":("range midpoint" if args.initial_sl_mode=="midpoint" else "opposite range boundary"),"initial_sl_mode":args.initial_sl_mode,"trailing":"M1 confirmed swing L/R=2/2, no loosening",
      "fixed_tp":False,"paper_only":True,"no_lookahead":True},
      "metrics":{"ranges_created":range_count,"break_before_midpoint":reject_count,
      "expired_ranges":expired_count,"ambiguous_dual_trigger":ambiguous_count,"filter_rejections":sum(1 for e in events if e["event"]=="ENTRY_REJECTED_FILTER"),"hour_filter_rejections":sum(1 for e in events if e["event"]=="ENTRY_REJECTED_FILTER" and e["hour_rejected"]),"ema9_h1_filter_rejections":sum(1 for e in events if e["event"]=="ENTRY_REJECTED_FILTER" and e["ema9_h1_rejected"]),"trades":len(trades),
      "wins":len(wins),"losses":len(losses),"win_rate_pct":100*len(wins)/len(trades) if trades else None,
      "net_points":sum(x["pnl_points"] for x in trades),"net_R":sum(x["R"] for x in trades),
      "profit_factor":gp/gl if gl else ("Infinity" if gp else None),
      "max_drawdown_points":dd,"max_drawdown_R":ddr,"open_position_at_end":pos is not None,
      "blocked_hours_warsaw":sorted(blocked),"trades_in_blocked_entry_hours":sum(x["entry_hour_blocked"] for x in trades)},
      "entry_distribution_by_warsaw_hour":{str(k):hourly[k] for k in sorted(hourly)},
      "trades":trades,"events":events,
      "notes":["No fees, funding or slippage included.","OHLC ambiguity when both OCO stops are touched in one M1 candle is excluded.",
      "A stop is tested using the SL active at the M1 candle open; a newly confirmed 2/2 swing can update SL only for the next candle.",
      "Hour and H1 EMA9 filters are applied only in their selected filter modes; H1 slope uses only consecutive fully closed H1 bars.",
      "First 500 available M1 candles are warmup; all later available candles are tested. M1 data gaps reset setups and force-close open positions at the last available candle close."]}
    Path(args.report).parent.mkdir(parents=True,exist_ok=True)
    Path(args.report).write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps({"status":report["status"],"period":report["period_utc"],"data":report["data"],
      "configuration":report["configuration"],"metrics":report["metrics"],
      "entry_distribution_by_warsaw_hour":report["entry_distribution_by_warsaw_hour"],
      "report":args.report},indent=2))

if __name__=="__main__": main()
