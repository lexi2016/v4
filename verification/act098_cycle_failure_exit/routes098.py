"""The pre-registered H1 tactic and temperature router."""
from collections import Counter

import numpy as np

import cohort097 as taxonomy
import native_evo as native
import rules_evo as inherited
import rules095
from apex_rules import AW, FT, FT_FIP, K5

CYCLE, FLAT = "H1A-TAXO-CYCLE", "H1B-TAXO-FLAT10"
H2 = {
    "H2A-FT": (FT_FIP,"FAIL_LOW"), "H2B-FT": (FT_FIP,"FAIL_Y_VOL"),
    "H2A-K5": (K5,"FAIL_LOW"), "H2B-K5": (K5,"FAIL_Y_VOL"),
}
PAIRED_HORIZON = {"T06":10,"T03":10,"T02":20,"T01":20,"T10":10,"HOT":10,"FB":2}
BIT = dict(zip(taxonomy.TACTICS,map(int,taxonomy.CHAR),strict=True))
OLD_MASK = {x:int(1 << next(i for i,t in enumerate(inherited.act092.TACTICS) if t.startswith(x+"_")))
            for x in ("T06","T03","T01")}
OLD_MASK.update(T02=OLD_MASK["T01"],T10=inherited.T10_MASK)


def feature(entry,tape,state,cal,offset,prices,raw,quote,eligible,above):
    out=taxonomy.ground_native(entry,tape,state,cal,offset,prices,raw,quote,eligible,above)
    close,_,_,slots,_=quote
    live=slots>=offset
    loc=slots[live]-offset
    out["id20"]=np.full(len(state["dates"]),np.nan)
    out["id20"][loc]=rules095.path_id(close,slots)[live]
    _,out["shape"]=native.act092.aligned_amount_shape(raw,state,cal,offset)
    return out


def collect(state,entries,candidates,workers,examples=False):
    watch=inherited.shadow(taxonomy.watch,ground_native=feature)
    all_h=inherited.shadow(native.collect,HORIZONS=taxonomy.HORIZONS,watch=watch)
    return all_h(state,entries,candidates,workers,examples=examples)


def routes(planned,px,facts,breadth,promoted,temperature):
    base=inherited.rank_key(inherited.ELITE,px,breadth,promoted)
    hot=inherited.rank_key(inherited.ALL,px,breadth,promoted)
    tagged=[{} for _ in temperature]
    options={1:("FB",),2:("T06","T03","T02","T01","T10"),
             3:("T06","T03","T02","T01","T10"),4:(),5:("T06","T03","T02")}
    for d,t in enumerate(temperature):
        if t>=4 and breadth[d]>=inherited.HIGH:
            for row in planned[AW][d]:
                tagged[d][row[1]]=("HOT",row)
    for code,q in facts.items():
        bits=q["bits"]
        for d in np.flatnonzero(bits):
            t=temperature[d]
            if code in tagged[d]:
                continue
            b=int(bits[d])
            if t in (2,3) and not .022<=px[code]["amplitude"][d]<=.065:
                continue
            for tag in options[t]:
                if b&BIT["FAILED_BREAKDOWN" if tag=="FB" else tag]:
                    order=(int(d),code,OLD_MASK[tag] if tag!="FB" else 1,float(q["shape"][d]))
                    if not np.isfinite(order[3]):
                        raise ValueError("selected H1 tactic lacks observed D candle shape")
                    tagged[d][code]=(tag,order)
                    break
    return rank_plans(tagged,base,hot)


def rank_plans(tagged,base,hot):
    orders, primary=[],[]
    for row in tagged:
        def order_key(item):
            tag,o=item
            if tag=="HOT":
                return (0,*hot(o))
            if tag=="FB":
                return (1,o[3],o[1])
            left,*remaining=base(o)
            return (1,left,0 if tag=="T02" else 1,*remaining)
        sorted_row=sorted(row.values(),key=order_key)
        orders.append([o for tag,o in sorted_row])
        primary.append({o[1]:tag for tag,o in sorted_row})
    return orders,primary


def route_days(primary,temperature):
    return [[int(t),dict(Counter(row.values()))] for t,row in zip(temperature,primary,strict=True)]


def signed_parent_recipe(base,cohorts):
    keys={FT_FIP:FT,K5:AW}
    if base not in keys:
        raise ValueError("no frozen H2 candidate recipe for control")
    return cohorts[keys[base]]
