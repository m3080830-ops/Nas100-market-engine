#!/usr/bin/env python3
"""Independent historical replay: impulse -> consolidation -> buffered OCO breakout.

Research-only. Does not import or modify oco_engine.py. Uses closed M15 bars
for structure and closed M1 bars for OCO/position management.
"""
import csv, json, os
from pathlib import Path
from datetime import datetime, timezone

SYMBOL = "NAS100_USDT"
START_UTC = os.getenv("START_UTC", "2026-11-27T00:00:00Z")
END_UTC = os.getenv("END_UTC", "2026-12-25T00:00:00Z")
IMPULSE_BARS = int(os.getenv("IMPULSE_BARS", "6"))       # 90 minutes
CONS_BARS = int(os.getenv("CONS_BARS", "8"))             # 2 hours
IMPULSE_EFFICIENCY_MIN = float(os.getenv("IMPULSE_EFFICIENCY_MIN", "0.65"))
IMPULSE_RANGE_MULT_MIN = float(os.getenv("IMPULSE_RANGE_MULT_MIN", "2.5"))
MIN_RANGE_PCT = float(os.getenv("MIN_RANGE_PCT", "0.003"))
MAX_RANGE_PCT = float(os.getenv("MAX_RANGE_PCT", "0.015"))
BUFFERS = (0.0005, 0.0020)
TRAIL_L = TRAIL_R = 2
TRAIL_ACTIVATION_R = 0.5
RANGE_TTL_BARS = 16
OUT = Path("backtest_results"); OUT.mkdir(exist_ok=True)
DATA = Path("backtest_data")

def epoch(s):
    return int(datetime.fromisoformat(s.replace("Z","+00:00")).timestamp())
START, END = epoch(START_UTC), epoch(END_UTC)

def read_csv(path):
    with path.open() as f:
        rows = [{k:(int(r[k]) if k=="time" else float(r[k])) for k in
                 ("time","open","high","low","close","volume")} for r in csv.DictReader(f)]
    rows.sort(key=lambda x:x["time"])
    return rows

def pivots(bars, left=2, right=2):
    out=[]
    for i in range(left,len(bars)-right):
        c=bars[i]; l=bars[i-left:i]; r=bars[i+1:i+right+1]
        hi=c["high"]>max(x["high"] for x in l+r)
        lo=c["low"]<min(x["low"] for x in l+r)
        if hi != lo: out.append(("H" if hi else "L",i,c["high"] if hi else c["low"]))
    return out

def impulse_ok(bars):
    # All bars are closed. Efficiency rejects choppy net displacement.
    if len(bars)!=IMPULSE_BARS: return None
    first,last=bars[0]["open"],bars[-1]["close"]
    displacement=last-first
    path=sum(abs(b["close"]-b["open"]) for b in bars)
    efficiency=abs(displacement)/max(path,1e-12)
    ranges=[b["high"]-b["low"] for b in bars]
    baseline=sorted(ranges)[len(ranges)//2]
    total=max(b["high"] for b in bars)-min(b["low"] for b in bars)
    multiple=total/max(baseline,1e-12)
    if efficiency < IMPULSE_EFFICIENCY_MIN or multiple < IMPULSE_RANGE_MULT_MIN:
        return None
    if displacement==0: return None
    return {"direction":"UP" if displacement>0 else "DOWN",
            "efficiency":efficiency,"range_multiple":multiple,
            "start":bars[0]["time"],"end":bars[-1]["time"]+900}

def consolidation_info(bars):
    hi=max(b["high"] for b in bars); lo=min(b["low"] for b in bars)
    mid=(hi+lo)/2; width=(hi-lo)/mid if mid else 0
    overlaps=[]
    for a,b in zip(bars,bars[1:]):
        inter=max(0,min(a["high"],b["high"])-max(a["low"],b["low"]))
        denom=max(1e-12,min(a["high"]-a["low"],b["high"]-b["low"]))
        overlaps.append(inter/denom)
    overlap=sum(x>=0.20 for x in overlaps)/max(1,len(overlaps))
    if not (MIN_RANGE_PCT<=width<=MAX_RANGE_PCT) or overlap<0.70: return None
    return {"high":hi,"low":lo,"mid":mid,"width_pct":width*100,
            "overlap_fraction":overlap}

def detect_setups(m15):
    setups=[]; seen=set()
    # Candidate consolidation must begin after the impulse has completed.
    for end in range(IMPULSE_BARS+CONS_BARS,len(m15)+1):
        cons=m15[end-CONS_BARS:end]
        imp=m15[end-CONS_BARS-IMPULSE_BARS:end-CONS_BARS]
        info=impulse_ok(imp)
        levels=consolidation_info(cons)
        if not info or not levels: continue
        # Require consolidation to hold the post-impulse area rather than reverse it.
        impulse_close=imp[-1]["close"]
        if info["direction"]=="UP" and levels["mid"] < impulse_close:
            continue
        if info["direction"]=="DOWN" and levels["mid"] > impulse_close:
            continue
        key=(cons[0]["time"],cons[-1]["time"])
        if key in seen: continue
        seen.add(key)
        setups.append({"key":f"{key[0]}:{key[1]}","impulse":info,
          "formed_at":cons[-1]["time"]+900,"cons_start":cons[0]["time"],
          "cons_end":cons[-1]["time"],**levels})
    return setups

def replay(m1,m15,buffer_pct):
    setups=detect_setups([b for b in m15 if b["time"]+900<=END])
    state="SCAN"; active=None; oco=None; pos=None
    trades=[]; events=[]; used=set(); arm_count=0; reject_pre_mid=0; ambiguous=0
    setup_i=0
    for bar in (x for x in m1 if START<=x["time"]<END):
        t=bar["time"]; close_ts=t+60
        # Add only structures whose final M15 candle is fully closed by this M1 close.
        if state=="SCAN" and pos is None and oco is None:
            while setup_i<len(setups) and setups[setup_i]["formed_at"]<=close_ts:
                cand=setups[setup_i]; setup_i+=1
                if cand["key"] not in used:
                    active=cand; used.add(cand["key"]); state="WAIT_MID"; break
        if active and state=="WAIT_MID":
            if close_ts >= active["formed_at"] + RANGE_TTL_BARS*900:
                events.append({"time":t,"event":"RANGE_EXPIRED_WAIT_MID","key":active["key"]})
                active=None; state="SCAN"
            elif close_ts<=active["formed_at"]:
                continue
            elif bar["low"]<=active["mid"]<=bar["high"]:
                buf=active["mid"]*buffer_pct
                oco={"buy":active["high"]+buf,"sell":active["low"]-buf,
                     "mid":active["mid"],"range":active,"armed":t}
                arm_count+=1; events.append({"time":t,"event":"OCO_ARMED","key":active["key"]})
                state="ARMED"
            elif bar["high"]>=active["high"] or bar["low"]<=active["low"]:
                reject_pre_mid+=1; events.append({"time":t,"event":"BREAK_BEFORE_MIDPOINT","key":active["key"]})
                active=None; state="SCAN"
        if oco and close_ts >= oco["range"]["formed_at"] + RANGE_TTL_BARS*900:
            events.append({"time":t,"event":"OCO_EXPIRED","key":oco["range"]["key"]})
            oco=None; active=None; state="SCAN"
        if oco and t>oco["armed"]:
            up=bar["high"]>=oco["buy"]; down=bar["low"]<=oco["sell"]
            if up and down:
                ambiguous+=1; events.append({"time":t,"event":"AMBIGUOUS_DUAL_TRIGGER"})
                oco=None; active=None; state="SCAN"
            elif up or down:
                direction="LONG" if up else "SHORT"; entry=oco["buy"] if up else oco["sell"]
                risk=abs(entry-oco["mid"])
                if risk>0:
                    pos={"direction":direction,"entry":entry,"sl":oco["mid"],
                      "initial_sl":oco["mid"],"risk":risk,"entry_time":t,
                      "mfe":0.0,"last_pivot_time":None,"range":oco["range"]}
                oco=None; active=None; state="POSITION"
        if pos and t>pos["entry_time"]:
            favorable=bar["high"]-pos["entry"] if pos["direction"]=="LONG" else pos["entry"]-bar["low"]
            pos["mfe"]=max(pos["mfe"],favorable)
            sl_hit=bar["low"]<=pos["sl"] if pos["direction"]=="LONG" else bar["high"]>=pos["sl"]
            if sl_hit:
                exitp=pos["sl"]; points=exitp-pos["entry"] if pos["direction"]=="LONG" else pos["entry"]-exitp
                trades.append({"direction":pos["direction"],"entry":pos["entry"],"exit":exitp,
                  "opened_at":datetime.fromtimestamp(pos["entry_time"]+60,timezone.utc).isoformat(),
                  "closed_at":datetime.fromtimestamp(close_ts,timezone.utc).isoformat(),
                  "exit_reason":"SL","points":points,"R":points/pos["risk"],
                  "range_high":pos["range"]["high"],"range_low":pos["range"]["low"],
                  "buffer_pct":buffer_pct*100})
                pos=None; state="SCAN"
            elif pos["mfe"]>=TRAIL_ACTIVATION_R*pos["risk"]:
                hist=[x for x in m1 if x["time"]<=t]
                ps=pivots(hist,TRAIL_L,TRAIL_R)
                for typ,idx,price in ps:
                    stamp=hist[idx]["time"]
                    if idx+TRAIL_R!=len(hist)-1 or (pos["last_pivot_time"] is not None and stamp<=pos["last_pivot_time"]): continue
                    if pos["direction"]=="LONG" and typ=="L" and price>pos["sl"]:
                        pos["sl"]=price; pos["last_pivot_time"]=stamp
                    elif pos["direction"]=="SHORT" and typ=="H" and price<pos["sl"]:
                        pos["sl"]=price; pos["last_pivot_time"]=stamp
    wins=[x for x in trades if x["points"]>0]; losses=[x for x in trades if x["points"]<0]
    gp=sum(x["points"] for x in wins); gl=abs(sum(x["points"] for x in losses))
    eq=peak=dd=0.0
    for x in trades:
        eq+=x["points"]; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {"buffer_pct":buffer_pct*100,"setups_detected":len(setups),"oco_armed":arm_count,
      "break_before_midpoint":reject_pre_mid,"ambiguous_dual_trigger":ambiguous,
      "trades":len(trades),"wins":len(wins),"losses":len(losses),
      "win_rate_pct":round(100*len(wins)/len(trades),2) if trades else None,
      "net_points":round(sum(x["points"] for x in trades),4),
      "net_R":round(sum(x["R"] for x in trades),4),
      "profit_factor":round(gp/gl,4) if gl else ("Infinity" if gp else None),
      "max_drawdown_points":round(dd,4),"trade_details":trades,
      "setup_details":setups,"open_position_at_end":pos}

def main():
    m1=read_csv(DATA/"min1.csv"); m15=read_csv(DATA/"min15.csv")
    w1=[x for x in m1 if START<=x["time"]<END]
    w15=[x for x in m15 if START<=x["time"]<END]
    warm1=[x for x in m1 if x["time"]<START]; warm15=[x for x in m15 if x["time"]<START]
    exp1=list(range(START,END,60)); exp15=list(range(START,END,900))
    miss1=sorted(set(exp1)-{x["time"] for x in w1}); miss15=sorted(set(exp15)-{x["time"] for x in w15})
    report={"symbol":SYMBOL,"source":"MEXC Futures public candles","period_utc":[START_UTC,END_UTC],
      "data":{"m1":len(w1),"m1_expected":len(exp1),"m15":len(w15),"m15_expected":len(exp15),
      "warmup_m1":len(warm1),"warmup_m15":len(warm15),"missing_m1":len(miss1),"missing_m15":len(miss15)}}
    if len(warm1)<500 or len(warm15)<IMPULSE_BARS+CONS_BARS or miss1 or miss15:
        report.update({"status":"INCOMPLETE_DATA","note":"Replay blocked: missing candles or insufficient warmup."})
    else:
        results=[replay(m1,m15,b) for b in BUFFERS]
        report.update({"status":"COMPLETED","configuration":{"impulse_bars_m15":IMPULSE_BARS,
          "consolidation_bars_m15":CONS_BARS,"impulse_efficiency_min":IMPULSE_EFFICIENCY_MIN,
          "impulse_range_multiple_min":IMPULSE_RANGE_MULT_MIN,"range_width_pct":[MIN_RANGE_PCT*100,MAX_RANGE_PCT*100],
          "min_overlap_pair_fraction":0.70,"oco_midpoint_arm":True,"entry_buffer_pct":[0.05,0.20],
          "initial_sl":"midpoint","trailing_activation_R":TRAIL_ACTIVATION_R,
          "trailing_pivots_m1":"2/2 confirmed","range_ttl_m15_bars":RANGE_TTL_BARS,"fixed_tp":False},
          "results":results,"note":"Closed candles only. No fees, funding or slippage. Stop-first OHLC handling. This is a research replay, not live execution."})
    (OUT/"impulse_consolidation_oco_replay.json").write_text(json.dumps(report,indent=2))
    print(json.dumps({k:v for k,v in report.items() if k!="results"} | ({"results":[{k:v for k,v in r.items() if k not in ("trade_details","setup_details","open_position_at_end")} for r in report["results"]]} if report.get("status")=="COMPLETED" else {}),indent=2))

if __name__=="__main__": main()
