"""D-only taxonomy and separately evaluated observed endpoints."""
from collections import Counter
from math import isfinite

import numpy as np

import cohort097
import native_evo as native
import routes098
from family099 import LEGACY
from qa import reference_series
from rules_evo import shadow

RULE_ID, RULE_VERSION = "TACTIC_B_LINE_D_DAY_PARTITION_V1", "1.0.0-FROZEN"
STRONG,PULL,UNK="STRONG_IGNITION","STANDARD_PULLBACK","UNKNOWN"
GROUPS=(STRONG,PULL,UNK)
FAMILIES=("F1","F2","F3")
HORIZON={"F1":10,"F2":10,"F3":20}
FLAGS=("B1_flag_D","B2_flag_D","T01_flag_D","T02_flag_D")
RAW_COLUMNS={
    "F1":(0,3,None,None),
    "F2":(0,3,None,None),
    "F3":(None,None,0,1),
}
FLAG_MEANINGS={0:"FALSE",1:"TRUE",2:"UNKNOWN",3:"NO_FROZEN_TAPE_ROW"}
REASONS=("NO_D_BAR","INVALID_D_OHLC","D_NOT_TRADED","D_OC_INVALID",
         "VR5_MISSING_OR_NONPOSITIVE","J_MISSING_OR_ZERO_DENOM",
         "B1_FLAG_UNKNOWN","B2_FLAG_UNKNOWN","T01_FLAG_UNKNOWN","T02_FLAG_UNKNOWN","RESIDUAL")
BAR_STATUS=("NO_NATIVE_D_BAR","INVALID_NATIVE_D_OHLC","D_NOT_POSITIVE_VOLUME","EFFECTIVE_NATIVE_D_BAR")
RETURN_STATUS=("NOMINAL_PAIR","D1_BOUNDARY_CENSORED","H_BOUNDARY_CENSORED",
               "D1_OPEN_UNEXECUTABLE","D1_BOTH_DIRECTION_ONE_PRICE","H_CLOSE_UNEXECUTABLE")


def require(condition,message):
    if not condition:
        raise ValueError(message)


def feature(entry,tape,state,cal,offset,prices,raw,quote,eligible,above):
    row=routes098.feature(entry,tape,state,cal,offset,prices,raw,quote,eligible,above)
    close,opening,low,slots,mean=quote
    _,src=native.act092.module_refs()
    bars=np.frombuffer(raw,dtype=src.NATIVE)
    ix=np.searchsorted(cal,bars["date"])
    within=(ix<len(cal))&(cal[np.minimum(ix,len(cal)-1)]==bars["date"])
    well=within&src.price_mask(bars)
    trade=well&(bars["volume"]>0)
    require(np.array_equal(slots,ix[trade]),"ACT102 original observed bar clock differs")
    n=len(state["dates"])
    mark=np.zeros(n,np.uint8)
    for selection,value in ((within,1),(well,2),(trade,3)):
        mark[ix[selection&(ix>=offset)]-offset]=value
    active=slots>=offset
    loc=slots[active]-offset
    bounded=bars[well]
    factor,_=src.adjustments(bounded["date"],bounded["close"]*.01,state["actions"].get(entry["code"],[]))
    positive=bounded["volume"]>0
    high=bounded["high"][positive]*.01*factor[positive]
    require(np.array_equal(bounded["close"][positive]*.01*factor[positive],close)
            and np.array_equal(bounded["low"][positive]*.01*factor[positive],low),
            "ACT102 J causal adjustment does not reproduce native close/low")
    _,_,_,j=reference_series(close,low,high)
    volume=bounded["volume"][positive].astype(float)
    denom=mean(volume,5)
    vr=np.full(len(volume),np.nan)
    np.divide(volume,denom,out=vr,where=np.isfinite(denom)&(denom>0.))
    require(np.array_equal(vr[active],row["vr5"][loc],equal_nan=True),"VR5_D denominator differs from signed native calculation")
    jD=np.full(n,np.nan)
    jD[loc]=j[active]
    return dict(row,J=jD,bar_status=mark,effective=loc,
                tape_d=tape["d"].astype(np.int32),tape_flags=tape["flags"][:,:4].copy())


def collect(state,entries,candidates,workers,*,examples=False):
    horizons=(10,20)
    watch=shadow(cohort097.watch,HORIZONS=horizons,ground_native=feature)
    scanner=shadow(native.collect,HORIZONS=horizons,watch=watch)
    return scanner(state,entries,candidates,workers,examples=examples)


def classify(opening,close,vr5,j,bar_status,flags):
    problems=[]
    if bar_status!=3:
        problems.append(bar_status)
    observed_OC=all(x is not None and isfinite(x) and x>0. for x in (opening,close))
    if not observed_OC:
        problems.append(3)
    if vr5 is None or not isfinite(vr5) or vr5<=0:
        problems.append(4)
    if j is None or not isfinite(j):
        problems.append(5)
    for i,flag in enumerate(flags):
        require(flag in FLAG_MEANINGS,"unrecognized frozen tri-state flag")
        if flag>=2:
            problems.append(6+i)
    bullish=observed_OC and close>opening
    if problems:
        return 2,sum(1<<reason for reason in problems)
    b1,b2,t01,t02=flags
    if bullish and (b2 or t02):
        return 0,0
    if b1 or t01:
        return 1,0
    return 2,1<<10


def flag_tuple(evaluation,family):
    return tuple(0 if field is None else evaluation[field] for field in RAW_COLUMNS[family])


def scalar(value):
    return float(value) if isfinite(value) else None


def event_date(d,code,px,facts):
    q=px[code]; f=facts[code]
    tape=f["tape_d"]
    i=int(np.searchsorted(tape,d))
    flags=tuple(map(int,f["tape_flags"][i])) if i<len(tape) and tape[i]==d else (3,)*4
    return [scalar(q["open"][d]),scalar(q["close"][d]),scalar(f["vr5"][d]),
            scalar(f["J"][d]),int(f["bar_status"][d]),flags]


def no_confirm(d,q,f,close):
    start=int(np.searchsorted(f["effective"],d,side="right"))
    use=[int(x) for x in f["effective"][start:start+3]]
    outcome=[float(q["close"][i]) for i in use]
    require(all(isfinite(c) and c>0 for c in outcome) and all(i>d for i in use),
            "effective follow-up includes invalid or D-or-earlier close")
    if close is None or not q["good"][d]:
        status=3   # D unavailable, so comparison is undefined.
    elif len(use)!=3:
        status=2   # Right-censored by native bounded cutoff.
    else:
        status=int(max(outcome)<=close)
    return use,outcome,status


def endpoint(d,h,q,f,*,both_directions):
    if d+1>=len(q["open"]):
        return 1,None
    if d+h>=len(q["open"]):
        return 2,None
    if both_directions and f["one_direction"][d+1]:
        return 4,None
    if not q["buy"][d+1]:
        return 3,None
    if not q["sell"][d+h]:
        return 5,None
    return 0,float(q["close"][d+h])


def make_partition(pools,px,facts,dates,regimes):
    """First freeze every D-only class; then evaluate the disjoint forward stage."""
    keys=sorted({(d,r[1]) for pool in pools.values() for d,rows in enumerate(pool) for r in rows})
    syms=sorted({c for _,c in keys})
    codes={c:i for i,c in enumerate(syms)}
    pos={key:i for i,key in enumerate(keys)}
    base=[event_date(d,c,px,facts) for d,c in keys]
    occurrence={}; used=[set() for _ in base]
    for k,pool in pools.items():
        out=[]
        for d,ranked in enumerate(pool):
            local=set()
            for rank,(sig,code,mask,_) in enumerate(ranked,1):
                require(d==sig and code not in local,"family pool duplicates or signal index drift")
                local.add(code)
                i=pos[(d,code)]
                opening,close,vr5,j,bar,flags=base[i]
                call=flag_tuple(flags,k)
                subtype,why=classify(opening,close,vr5,j,bar,call)
                out.append([i,rank,int(mask),subtype,why])
                used[i].add(HORIZON[k])
        occurrence[k]=out
    outcomes=[]
    for (d,c),facts_d, horizons in zip(keys,base,used,strict=True):
        q=px[c]; f=facts[c]
        follow_idx,follow_close,no=no_confirm(d,q,f,facts_d[1])
        h10=endpoint(d,10,q,f,both_directions=False) if 10 in horizons else (None,None)
        h20=endpoint(d,20,q,f,both_directions=True) if 20 in horizons else (None,None)
        o=scalar(q["open"][d+1]) if d+1<len(dates) else None
        outcomes.append([d,codes[c],int(regimes[d]),*facts_d,follow_idx,follow_close,no,o,*h10,*h20])
    return dict(tickers=syms,source_date_index="zero-based in trade_dates",
                columns=["D_index","ticker_index","R","O_D","C_D","VR5_D","J_D","D_bar_status",
                         "ACT082_cols_0_to_3","first3_effective_indices","first3_effective_closes",
                         "NO_CONFIRM_status","D1_open","H10_status","H10_close","H20_status","H20_close"],
                family_columns=["event_idx","original_rank","routed_candidate_bitmask","subtype","unknown_reason_bits"],
                events=outcomes,occurrence=occurrence)


def net_outcome(row,h,bp,benchmark):
    stat,exit=(row[13],row[14]) if h==10 else (row[15],row[16])
    if stat:
        return stat,None,None
    require(stat==0 and exit is not None and row[12] is not None,"known endpoint lacks observed trade pair")
    net=float(LEGACY.net_ratio(exit/row[12],LEGACY.COSTS[bp]))
    return stat,net,benchmark[row[0]]
