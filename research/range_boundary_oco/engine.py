from __future__ import annotations
import json
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd

MIN_RANGE_PCT = 0.003
SL_BUFFER_PCT = 0.0005
POINT_VALUE = 2.0
TICK_SIZE = 0.25
COMMISSION_SIDE = 0.62
SLIPPAGE_TICKS_SIDE = 1.0

def pivots(df, left, right):
    out=[]
    for c in range(left, len(df)-right):
        w=df.iloc[c-left:c+right+1]
        if df.low.iloc[c] == w.low.min() and (w.low == w.low.min()).sum() == 1:
            out.append((c+right,c,"L",float(df.low.iloc[c])))
        if df.high.iloc[c] == w.high.max() and (w.high == w.high.max()).sum() == 1:
            out.append((c+right,c,"H",float(df.high.iloc[c])))
    return sorted(out)

def make_ranges_b(m1):
    m5=m1.set_index("timestamp_utc").resample("5min",label="right",closed="right").agg(
        open=("open","first"),high=("high","max"),low=("low","min"),
        close=("close","last"),volume=("volume","sum")).dropna().reset_index()
    ps=pivots(m5,2,2); out=[]
    for a,b in zip(ps,ps[1:]):
        if a[2]==b[2]: continue
        start=b[0]; stop=start+8
        if stop>=len(m5): continue
        box=m5.iloc[start:stop]
        lo,hi=float(box.low.min()),float(box.high.max()); mid=(lo+hi)/2
        if hi-lo < mid*MIN_RANGE_PCT: continue
        ts=m5.timestamp_utc.iloc[stop-1]
        ix=int(m1.timestamp_utc.searchsorted(ts,side="right"))
        out.append((ix,lo,hi,"Range B: 8 closed M5 consolidation bars after confirmed alternating M5 pivots 2+2"))
    return sorted(out,key=lambda x:x[0])

def run_one(m1,ranges,dead_hours=False):
    p1=pivots(m1,3,3); piv_by_i={}
    for ai,ci,side,price in p1: piv_by_i.setdefault(ai,[]).append((side,price))
    trades=[]; next_free=0; considered=0; midpoint_setups=0
    ambiguous=0; no_midpoint=0; no_boundary=0; dead_rejected=0
    for start,lo,hi,why in ranges:
        if start<next_free or start>=len(m1): continue
        considered+=1; mid=(lo+hi)/2; setup_i=None; rejected_dead=False
        for i in range(start,len(m1)):
            bar=m1.iloc[i]
            if float(bar.low)<=mid<=float(bar.high):
                local=m1.timestamp_utc.iloc[i].tz_convert(ZoneInfo("Europe/Warsaw"))
                minute=local.hour*60+local.minute
                if dead_hours and minute<450:
                    dead_rejected+=1; rejected_dead=True; break
                setup_i=i; midpoint_setups+=1; break
        if setup_i is None:
            if not rejected_dead: no_midpoint+=1
            continue
        # The midpoint candle must close before both OCO boundary orders are armed.
        ent=None; direction=None
        for i in range(setup_i+1,len(m1)):
            bar=m1.iloc[i]; hit_l=float(bar.high)>=hi; hit_s=float(bar.low)<=lo
            if hit_l and hit_s: ambiguous+=1; break
            if hit_l or hit_s:
                ent=i; direction="LONG" if hit_l else "SHORT"; break
        if ent is None:
            no_boundary+=1; continue
        bar=m1.iloc[ent]; boundary=hi if direction=="LONG" else lo
        if direction=="LONG":
            entry=max(boundary,float(bar.open))+SLIPPAGE_TICKS_SIDE*TICK_SIZE
            sl=lo-mid*SL_BUFFER_PCT; risk=entry-sl
        else:
            entry=min(boundary,float(bar.open))-SLIPPAGE_TICKS_SIDE*TICK_SIZE
            sl=hi+mid*SL_BUFFER_PCT; risk=sl-entry
        if risk<=0: continue
        be=False; trailing=False; exit_price=None; exit_reason=None; end=ent
        for j in range(ent,len(m1)):
            b=m1.iloc[j]; end=j
            if direction=="LONG":
                if float(b.low)<=sl:
                    exit_price=min(sl,float(b.open))-SLIPPAGE_TICKS_SIDE*TICK_SIZE
                    exit_reason="INITIAL_SL" if not be else ("TRAIL" if trailing else "BE"); break
                if not be and float(b.high)>=entry+risk: sl=entry; be=True
                if j+1<len(m1):
                    for side,price in piv_by_i.get(j,[]):
                        if side=="L" and be and price>sl and price<float(b.close):
                            sl=price; trailing=True
            else:
                if float(b.high)>=sl:
                    exit_price=max(sl,float(b.open))+SLIPPAGE_TICKS_SIDE*TICK_SIZE
                    exit_reason="INITIAL_SL" if not be else ("TRAIL" if trailing else "BE"); break
                if not be and float(b.low)<=entry-risk: sl=entry; be=True
                if j+1<len(m1):
                    for side,price in piv_by_i.get(j,[]):
                        if side=="H" and be and price<sl and price>float(b.close):
                            sl=price; trailing=True
        if exit_price is None:
            close=float(m1.close.iloc[end])
            exit_price=close-SLIPPAGE_TICKS_SIDE*TICK_SIZE if direction=="LONG" else close+SLIPPAGE_TICKS_SIDE*TICK_SIZE
            exit_reason="END_OF_DATA"
        gross_points=(exit_price-entry) if direction=="LONG" else (entry-exit_price)
        gross_usd=gross_points*POINT_VALUE
        commission=2*COMMISSION_SIDE
        net=gross_usd-commission
        trades.append({"direction":direction,"midpoint_setup_time":str(m1.timestamp_utc.iloc[setup_i]),
          "entry_time":str(m1.timestamp_utc.iloc[ent]),"entry":entry,"range_low":lo,"range_high":hi,
          "midpoint":mid,"initial_sl":(lo-mid*SL_BUFFER_PCT) if direction=="LONG" else (hi+mid*SL_BUFFER_PCT),
          "initial_r_points":risk,"exit_time":str(m1.timestamp_utc.iloc[end]),"exit":exit_price,
          "exit_reason":exit_reason,"gross_usd":gross_usd,"commission_usd":commission,
          "slippage_usd":2*SLIPPAGE_TICKS_SIDE*TICK_SIZE*POINT_VALUE,"net_usd":net,
          "net_R":net/(risk*POINT_VALUE),"bars_held":end-ent,"be_activated":be,"trailing_activated":trailing})
        next_free=end+1
    eq=peak=dd=0.0
    for t in trades:
        eq+=t["net_usd"]; peak=max(peak,eq); dd=max(dd,peak-eq)
    wins=sum(t["net_usd"]>0 for t in trades)
    return {"range_candidates":len(ranges),"ranges_considered":considered,"midpoint_setup_signals":midpoint_setups,
      "filled_trades":len(trades),"ambiguous_both_boundaries_same_m1_bar":ambiguous,
      "no_midpoint_touch":no_midpoint,"midpoint_touched_but_no_boundary_fill":no_boundary,
      "dead_hour_rejections":dead_rejected,"wins":wins,"losses":len(trades)-wins,
      "win_rate_pct":100*wins/len(trades) if trades else 0,
      "net_dollars":sum(t["net_usd"] for t in trades),"net_R":sum(t["net_R"] for t in trades),
      "max_drawdown_dollars":dd,"details":trades}

def main():
    data_path=Path("research/range_boundary_oco/data/nq_1m_7d.csv")
    df=pd.read_csv(data_path)
    df["timestamp_utc"]=pd.to_datetime(df.timestamp_utc,utc=True)
    df=df.sort_values("timestamp_utc").drop_duplicates("timestamp_utc").reset_index(drop=True)
    ranges=make_ranges_b(df)
    report={"model":"Range B; original midpoint setup trigger, then OCO orders at range boundaries; one filled direction",
      "data":{"bars":len(df),"from_utc":str(df.timestamp_utc.min()),"to_utc":str(df.timestamp_utc.max()),
        "source":"fixed NQ=F M1 sample from BTC Market Engine workflow artifact 17522865354"},
      "baseline_reference":{"trades":14,"net_dollars":1028.048125,"net_R":7.327282678377288,
        "max_drawdown_dollars":152.851625},
      "assumptions":{"range_detection":"unchanged Range B: confirmed alternating M5 pivots 2+2, then 8 fully closed M5 bars; min range 0.3%",
        "setup_trigger":"same midpoint touch as original model; OCO orders armed after midpoint candle closes",
        "orders":"buy-stop at range high and sell-stop at range low; first fill cancels the other",
        "initial_sl":"opposite range boundary with original midpoint-based 0.05% buffer",
        "break_even":"same +1R rule","trailing":"same confirmed M1 swing 3 left + 3 right, after BE",
        "execution":"one MNQ contract approximation; stop-market trigger/gap fill, one adverse tick per side",
        "costs":"$0.62 commission per side; $2/point; 0.25 tick; one tick slippage per side",
        "ambiguity":"if one M1 bar touches both OCO boundaries, count ambiguous and do not invent fill order",
        "warning":"NQ=F feed with MNQ multiplier/cost approximation, not broker execution data"},
      "results":{"no_dead_hours_filter":run_one(df,ranges,False),
        "dead_hours_0000_0730_europe_warsaw":run_one(df,ranges,True)}}
    out=Path("research/range_boundary_oco/report.json")
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report,indent=2,default=str))
    for name,r in report["results"].items():
        print(name,{k:r[k] for k in ("range_candidates","ranges_considered","midpoint_setup_signals","filled_trades",
          "ambiguous_both_boundaries_same_m1_bar","no_midpoint_touch","midpoint_touched_but_no_boundary_fill",
          "dead_hour_rejections","net_dollars","net_R","max_drawdown_dollars")})
if __name__=="__main__": main()
