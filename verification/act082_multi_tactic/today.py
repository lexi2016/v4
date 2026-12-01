"""Current close analytics. Accept only a 120-session projection already verified by the owner."""
from datetime import date, timedelta
from collections import Counter, defaultdict
import math

import numpy as np

from rules import FIELDS, NAMES, lane_grammar

TARGET = 20261130
LOWER = 20260605
V01 = 10
TARGET_TACTICS = range(1,10)
BASE_CLS = ("NOT_EVALUABLE", "INELIGIBLE", "ELIGIBLE")
PRICE_FIELDS = {"o":"open","h":"high","l":"low","c":"close","v":"volume","j":"J","w":"zge_white_line",
                "y":"zge_yellow_line","bbi":"BBI","ma5":"ma5","ma10":"ma10","ma20":"ma20","ma60":"ma60"}


def bits(year_n):
    return date.fromisoformat(str(int(year_n)))


def num(v):
    return float(v) if math.isfinite(v) else None


def rolling_volume(v):
    output=np.full(len(v),np.nan)
    if len(v)>=5:
        values=np.lib.stride_tricks.sliding_window_view(v,5).mean(axis=1)
        np.divide(v[4:],values,out=output[4:],where=values>0)
    return output


def features(group):
    b={name:np.full(len(group),np.nan) for name in FIELDS}
    for name,col in PRICE_FIELDS.items():
        b[name]=group[col].to_numpy(dtype=float)
    b["pct"][1:]=(b["c"][1:]/b["c"][:-1]-1.)*100
    b["vr5"]=rolling_volume(b["v"])
    rng=b["h"]-b["l"]
    for name,numerator in (("upper",b["h"]-np.maximum(b["o"],b["c"])),("body",np.abs(b["c"]-b["o"]))):
        b[name][:]=0.
        np.divide(numerator,rng,out=b[name],where=rng>0)
    b["prior25_pit"]=np.zeros(len(group),bool)
    if len(group)>=26:
        best=np.maximum.accumulate(b["h"][-26:-2])
        b["prior25_pit"][-1]=np.any(1.-b["l"][-25:-1]/best>=.15)
    return b


def full_closed_weeks(calendar):
    prior=defaultdict(list)
    today=bits(TARGET)
    for x in calendar:
        d=bits(x)
        monday=d-timedelta(days=d.weekday())
        friday=monday+timedelta(days=4)
        if monday>=bits(LOWER) and friday<=today:
            prior[monday].append(x)
    return list(prior.values())[-26:]


def coverage_record():
    return Counter({"price_or_history_unknown":0,"evaluable":0,"raw_hits_before_V01":0,
                    "known_trap_removed":0,"unknown_trap_removed":0,"qualified_after_V01":0})


def evaluate(frame, sessions, provenance):
    if len(sessions)!=120 or sessions[0]!=LOWER or sessions[-1]!=TARGET or sorted(set(sessions))!=list(sessions):
        raise ValueError("current 120-session contract not satisfied")
    frame=frame.copy()
    frame["trade_date"]=frame["trade_date"].astype(int)
    if not (frame.trade_date.isin(sessions).all() and frame.exchange.isin(["SH","SZ"]).all()
            and (frame.market_type=="A_SHARE").all() and not frame.duplicated(["ts_code","trade_date"]).any()):
        raise ValueError("current-close projection scope/cardinality failed")
    d=frame[frame["trade_date"]==TARGET]
    if d.ts_code.nunique()!=5221 or d.exchange.value_counts().to_dict()!={"SH":2317,"SZ":2904}:
        raise ValueError("current-close verified universe counts changed")
    market_price_valid=np.isfinite(d["close"])&(d["close"]>0)&np.isfinite(d["ma60"])&(d["ma60"]>0)
    market_denom=int(market_price_valid.sum())
    market_above=int(np.count_nonzero(market_price_valid&(d["close"]>d["ma60"])))
    fraction=market_above/market_denom if market_denom else None
    weeks=full_closed_weeks(sessions)
    checked=Counter({name:0 for name in BASE_CLS})
    strategy={name:coverage_record() for name in (NAMES[i] for i in TARGET_TACTICS)}
    hit_assets={}
    passed=defaultdict(list)
    union_raw=set()
    qualified_all=set()
    close_symbols=set(d.ts_code)
    weekly_completeness=Counter()
    vol_veto=Counter({"TRAP":0,"CLEAR":0,"UNKNOWN":0})
    for code,stock in frame.groupby("ts_code",sort=False):
        if code not in close_symbols:
            continue
        stock=stock.sort_values("trade_date")
        px=stock[["open","high","low","close"]].to_numpy(dtype=float)
        v=stock["volume"].to_numpy(dtype=float)
        ok=(np.isfinite(px).all(axis=1)&(px[:,2]>0)&(px[:,2]<=np.minimum(px[:,0],px[:,3]))
            &(px[:,1]>=np.maximum(px[:,0],px[:,3]))&np.isfinite(v)&(v>0))
        admitted=stock[ok]
        current=stock.iloc[-1]
        dates=admitted["trade_date"].tolist()
        trailing=admitted["amount"].to_numpy(dtype=float)[-20:]
        if dates[-20:]!=list(sessions[-20:]) or not np.all(np.isfinite(trailing)&(trailing>0)):
            checked["NOT_EVALUABLE"]+=1
            continue
        if float(np.mean(trailing))<50_000_000:
            checked["INELIGIBLE"]+=1
            continue
        checked["ELIGIBLE"]+=1
        found_dates=set(dates)
        nweek=sum(all(i in found_dates for i in week) for week in weeks)
        weekly_completeness[nweek]+=1
        b=features(admitted)
        flags=lane_grammar(b,len(admitted)-1,0)
        vol_veto[("CLEAR","TRAP","UNKNOWN")[flags[V01]]]+=1
        eligible_tactics=[]
        daily_a, daily_b=b["w"][-1],b["y"][-1]
        rel="UNKNOWN" if not np.isfinite([daily_a,daily_b]).all() else "GT" if daily_a>daily_b else "LT" if daily_a<daily_b else "EQ"
        for i in TARGET_TACTICS:
            name=NAMES[i]
            c=strategy[name]
            if flags[i]==2:
                c["price_or_history_unknown"]+=1
                continue
            c["evaluable"]+=1
            if flags[i]!=1:
                continue
            c["raw_hits_before_V01"]+=1
            union_raw.add(code)
            if flags[V01]:
                c["known_trap_removed" if flags[V01]==1 else "unknown_trap_removed"]+=1
                continue
            c["qualified_after_V01"]+=1
            qualified_all.add(code)
            eligible_tactics.append(name)
            passed[name].append((float(b["pct"][-1]),float(b["vr5"][-1]),code))
        if eligible_tactics:
            slices=[]
            for k in range(max(0,len(admitted)-60),len(admitted)):
                slices.append({"date":dates[k],"open":num(b["o"][k]),"high":num(b["h"][k]),"low":num(b["l"][k]),
                               "close":num(b["c"][k]),"volume":num(b["v"][k]),"W":num(b["w"][k]),
                               "Y":num(b["y"][k]),"J":num(b["j"][k])})
            hit_assets[code]={"code":code,"name":str(current["name"]) if isinstance(current["name"],str) else None,
                              "hit_tactics":eligible_tactics,"pct_chg":num(b["pct"][-1]),"VR5":num(b["vr5"][-1]),
                              "recent_60_daily_OHLCV_W_Y_J":slices,"available_closed_weeks":nweek,
                              "daily_wy_relation":rel,"weekly_wy_relation":"UNKNOWN",
                              "individual_750_rank":None,"individual_750_rank_status":"CANNOT_CONFIRM_WITHIN_120_DAILY_LIMIT"}
    if sum(checked.values())!=len(close_symbols) or sum(vol_veto.values())!=checked["ELIGIBLE"]:
        raise ValueError("current-close BASE/V01 classification did not close")
    chosen={}
    top_count=0
    for tactic,c in strategy.items():
        if not (c["evaluable"]+c["price_or_history_unknown"]==checked["ELIGIBLE"]
                and c["qualified_after_V01"]+c["known_trap_removed"]+c["unknown_trap_removed"]==c["raw_hits_before_V01"]):
            raise ValueError("current-close tactic accounting did not close")
        codes=[code for _,_,code in sorted(passed[tactic],key=lambda t:(-t[0],-t[1],t[2]))[:5]]
        c["top5_count"]=len(codes)
        top_count+=len(codes)
        chosen[tactic]=codes
    shortlist=set().union(*map(set,chosen.values()))
    if not shortlist<=qualified_all:
        raise ValueError("current shortlist exceeds passed V01 names")
    return dict(task="ACT082",lane="CURRENT_CLOSE_ONLY",status="PARTIAL_CURRENT_OBSERVATION",market="SH_SZ_A_SHARE",
        asof_date=TARGET,first_allowed_trade_date=LOWER,actual_exchange_window_count=120,source=provenance,
        admitted_symbols=len(close_symbols),scope_rows=len(frame),today_historical_forward_outcomes_computed=0,
        BASE_50M_classification=dict(checked),market_breadth={"above_ma60":market_above,"valid_close_ma60":market_denom,"fraction":fraction,
            "bucket":"UNKNOWN" if fraction is None else "LOW" if fraction<.349120 else "MID" if fraction<.554590 else "HIGH",
            "scope":"all observed SH/SZ close rows with valid current close and MA60, before BASE_50M qualification"},
        V01_status_totals=dict(vol_veto),by_tactic={
            k: ({**dict(v), "status":"EVALUABLE_WITHIN_DOCUMENTED_COVERAGE"} if k!=NAMES[5] else {
                "status":"NOT_EVALUABLE","evaluable":0,"price_or_history_unknown":checked["ELIGIBLE"],
                "raw_hits_before_V01":None,"known_trap_removed":None,"unknown_trap_removed":None,
                "qualified_after_V01":None,"top5_count":None}) for k,v in strategy.items()},
        raw_tactic_hits_unique_symbols=len(union_raw),
        qualified_unique_symbols=len(qualified_all),top5_slots=top_count,top5_union_symbols=len(shortlist),
        top5_by_tactic=chosen,candidates={k:hit_assets[k] for k in sorted(shortlist)},
        left_watch_tactics=["T07B_VIOLENT_K_LT"],closed_week_counts_BASE_50M=dict(sorted(weekly_completeness.items())),
        limitations={"T06_weekly_wy":"CANNOT_CONFIRM_114W_Y_NOT_AVAILABLE_WITHIN_26_CLOSED_WEEK_SCOPE",
                     "750_day_midrank":"CANNOT_CONFIRM_NO_COMPATIBLE_PINNED_750_VALUE_AND_ONLY_120_DAILY_SESSIONS_ALLOWED",
                     "closed_weeks":"Only full scheduled weeks within 120-session input. The first truncated week and current unfinished week are ignored.",
                     "date_available_20261130":True})
