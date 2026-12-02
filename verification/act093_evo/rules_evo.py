"""Frozen ACT093 D-close universe rotations and arm-specific signal plans."""
from collections import Counter,defaultdict
from math import isfinite
from inspect import getsource
import hashlib
import textwrap

import numpy as np

from native_evo import LEGACY,HORIZONS,act092,rising_cross

ELITE="ELITE-BASE"
HOT="V4.3-HOT-LAGGARD"
FIRST="V4.3-FIRST-TURN"
ALL="V4.3-ALL-WEATHER"
ARMS=(ELITE,HOT,FIRST,ALL)
HIGH=.5546
T07_MASK=1<<act092.TACTICS.index("T07A_VIOLENT_K_GT")
T10_MASK=1<<len(act092.TACTICS)
T03_MASK=1<<act092.TACTICS.index("T03_SUPER_B1")
elite=act092.lineage
legacy_regime=elite.regime_key
shadow=act092.shadow
LEGACY_SHA="59362822edfc800416a5f1dc4949d35e36a00e8966d02c0b541abcdbf91833ed"
BOOK_RETURN="return dict(daily=daily, nominal=nominal,"


def leading(n,p):
    return (n*p+99)//100


def heat_state(prices,facts,mapping,n):
    # Actual positive-volume D and D-20 closes are supplied by the sealed facts.
    groups=defaultdict(list)
    unknown=0
    for code in sorted(prices):
        label=mapping.get(code)
        if label is not None:
            groups[label].append(code)
        else:
            unknown+=1
    records={}
    for g,c in groups.items():
        v=np.array([facts[k]["stock_R20"] for k in c])
        valid=np.isfinite(v)
        nobs=valid.sum(axis=0)
        s=np.where(valid,v,0.).sum(axis=0)
        r=np.divide(s,nobs,out=np.full(n,np.nan),where=nobs>0)
        records[g]=(c,v,valid,nobs,r)
    tops=[];lags=[];hot_details=[];promoted=[]
    for d in range(n):
        groups_d=[g for g,(_,_,_,count,ret) in records.items() if count[d]>0]
        pick=sorted(groups_d,key=lambda g:(-records[g][4][d],g))[:leading(len(groups_d),30)]
        veto=set()
        bottom=set()
        for k in pick:
            cs,vs,valid,num,re=records[k]
            ids=np.flatnonzero(valid[:,d])
            ranked=ids[np.argsort(-vs[ids,d],kind="stable")]
            if len(ranked)!=num[d]:
                raise ValueError("known L2 market momentum observation denominator changed")
            veto.update(cs[i] for i in ranked[:leading(len(ranked),20)])
            bottom.update(cs[i] for i in ranked[leading(len(ranked),40):])
        preferred={c for c in bottom if isfinite(facts[c]["white_distance"][d]) and facts[c]["white_distance"][d]<.15}
        if bottom&veto:
            raise ValueError("bottom60 overlaps known hot highest-return veto")
        tops.append(veto);lags.append(bottom);promoted.append(preferred)
        hot_details.append([[g,int(records[g][3][d]),float(records[g][4][d])] for g in pick])
    summary=dict(
        columns=["label","valid_D_minus20_stock_count","equal_weight_group_R20"],
        hot_L2_daily=hot_details,
        observed_L2_count_daily=[int(sum(r[3][d]>0 for r in records.values())) for d in range(n)],
        hot_leader_veto_count_daily=[len(v) for v in tops],
        hot_bottom60_count_daily=[len(v) for v in lags],
        hot_bottom60_with_signed_distance_count_daily=[len(v) for v in promoted],
        source_stock_unknown_static_L2=unknown,
    )
    return tops,promoted,summary


def ordinary_band(candidate,price):
    d,c,_,_=candidate
    a=price[c]["amplitude"][d]
    # Keep the inherited unqualified low/unknown rows for exact baseline gate logs.
    return not (a>=LEGACY.MIN_AMPLITUDE) or elite.act090.amplitude_band(a)


def detached_t10(records,n):
    horizon=[{} for _ in range(n)]
    raw_t03=[{} for _ in range(n)]
    for code,x in records.items():
        for d,shape in x["T10"]:
            horizon[d][code]=shape
        for d,shape in x["raw_T03"]:
            raw_t03[d][code]=shape
    return horizon,raw_t03


def prepared(candidates,prices,facts,breadth,veto,promoted):
    n=len(candidates)
    t10,raw_t03=detached_t10(facts,n)
    out={k:[] for k in ARMS}
    counts=[]
    tally={a:Counter() for a in ARMS}
    for d,rows in enumerate(candidates):
        normal=[r for r in rows if ordinary_band(r,prices)]
        out[ELITE].append(normal)
        tally[ELITE]["band_pool"]+=len(normal)
        no07={}
        for _,code,mask,shape in normal:
            if mask&T07_MASK:
                for a in (HOT,FIRST,ALL):
                    tally[a]["T07A_bits_removed"]+=1
                    tally[a]["T07A_only_original_dropped"]+=int(mask==T07_MASK)
            clipped=mask&~T07_MASK
            if clipped:
                no07[code]=(d,code,clipped,shape)
        hot={c:r for c,r in no07.items() if c not in veto[d]}
        tally[HOT]["hot_top20_original_veto"]+=len(no07)-len(hot)
        tally[ALL]["hot_top20_original_veto"]+=len(no07)-len(hot)
        fst=dict(no07)
        weather=dict(hot)
        for c,shape in t10[d].items():
            base=fst.get(c,(d,c,0,shape))
            fst[c]=(d,c,base[2]|T10_MASK,base[3])
            if c in veto[d]:
                tally[ALL]["hot_top20_T10_veto"]+=1
            else:
                base=weather.get(c,(d,c,0,shape))
                weather[c]=(d,c,base[2]|T10_MASK,base[3])
        high=isfinite(breadth[d]) and breadth[d]>=HIGH
        if high:
            weather={}
            for c in sorted(promoted[d]&(set(raw_t03[d])|set(t10[d]))):
                bit=(T03_MASK if c in raw_t03[d] else 0)|(T10_MASK if c in t10[d] else 0)
                shape=raw_t03[d][c] if c in raw_t03[d] else t10[d][c]
                weather[c]=(d,c,bit,shape)
                tally[ALL]["HIGH_raw_T03_added"]+=bool(bit&T03_MASK)
                tally[ALL]["HIGH_T10_added"]+=bool(bit&T10_MASK)
        out[HOT].append(list(hot.values()))
        out[FIRST].append(list(fst.values()))
        out[ALL].append(list(weather.values()))
        for a,rows1 in ((HOT,hot),(FIRST,fst),(ALL,weather)):
            tally[a]["candidate_rows_before_portfolio_gate"]+=len(rows1)
            tally[a]["T10_rows_before_portfolio_gate"]+=sum(bool(x[2]&T10_MASK) for x in rows1.values())
            tally[a]["hot_promoted_rows_before_portfolio_gate"]+=sum(c in promoted[d] for c in rows1)
        if any(x[2]&T07_MASK for a in (HOT,FIRST,ALL) for x in out[a][-1]):
            raise ValueError("T07A flag unexpectedly revived")
        if high and any((x[2]&~(T03_MASK|T10_MASK)) or x[1] not in promoted[d] for x in out[ALL][-1]):
            raise ValueError("high-only ALL-WEATHER gate admitted an unspecified stock")
        counts.append([len(t10[d]),len(raw_t03[d]),len(weather) if high else 0,
                       sum(bool(x[2]&T10_MASK) for x in weather.values()) if high else 0])
    return out,tally,counts


def rank_key(arm,price,breadth,promoted):
    prior=legacy_regime(price,breadth)
    if arm not in (HOT,ALL):
        return prior
    return lambda order:(order[1] not in promoted[order[0]],)+prior(order)


def audited_engine(horizon,shortlist):
    if horizon not in HORIZONS:
        raise ValueError("unapproved holding horizon")
    src=textwrap.dedent(getsource(LEGACY.run_book))
    if src.count(BOOK_RETURN)!=1:
        raise ValueError("pinned engine does not have the anticipated exact fill return")
    traced=src.replace(BOOK_RETURN,"return dict(fills=fills, daily=daily, nominal=nominal,")
    scope=dict(LEGACY.run_book.__globals__,HORIZON=horizon,shortlist=shortlist)
    exec(compile(traced,"<ACT088 exact engine plus emitted actual fills>","exec"),scope)
    return scope["run_book"],hashlib.sha256(traced.encode()).hexdigest()


def run_one(arm,h,bp,days,breadth,batch,prices,mapping,promoted):
    shortlist=shadow(LEGACY.shortlist,rank_key=rank_key(arm,prices,breadth,promoted))
    engine,code_hash=audited_engine(h,shortlist)
    actual=np.array(breadth)
    if arm==ALL:
        allow=np.isfinite(actual)&(actual>=HIGH)
        actual[allow]=np.nextafter(LEGACY.R2_HIGH_THRESHOLD,0.)
    x=engine("V4.2-IND",bp,days,actual,batch,prices,mapping)
    original={(d,c):mask for given in batch for d,c,mask,_ in given}
    info=Counter()
    t10=[]
    high=[]
    for d,c,_ in x["fills"]:
        mask=original[(d,c)]
        is_high=breadth[d]>=HIGH
        if is_high:
            if arm!=ALL or c not in promoted[d] or mask&~(T03_MASK|T10_MASK):
                raise ValueError("actual high entry deviated from contractual route")
            high.append((d,c))
            info["visited_HIGH_tactic_T03_primary"]+=bool(mask&T03_MASK)
            info["visited_HIGH_tactic_T10_primary"]+=mask==T10_MASK
        if mask&T10_MASK:
            info["actual_fill_stock_had_T10_flag"]+=1
            if mask==T10_MASK:
                info["actual_T10_primary_fills"]+=1
                t10.append((d,c))
    if len(x["fills"])!=x["attempts"]["BOUGHT"]:
        raise ValueError("actual fill trace does not match cash ledger")
    info["actual_high_fills"]=len(high)
    info["actual_T10_primary_nominal_pairs"]=sum(any(z[0]==c for z in x["nominal"][d]) for d,c in t10)
    return x,dict(info),code_hash


def fixture_tests():
    w=np.array([1.,2.,float("nan"),2.1,2.1,2.1,2.]); y=np.full(7,2.)
    days=np.array([0,1,2,5,13,14,15])
    found,prior=rising_cross(w,y,days)
    if found.tolist()!=[False,False,False,True,False,False,False] or prior.tolist()!=[False,False,False,True,True,True,False]:
        raise ValueError("exact crossing and 10-market-session expiry fixture failed")
    # Expert fixture for observed group ordinals and tied stock R20 by ticker.
    z={}
    codes={}
    for l,g in enumerate(("A","B","C","D","E")):
        for i in range(5):
            code=f"600{l}{i}0.SH"
            codes[code]=g
            z[code]=dict(stock_R20=np.array([.2 if l<2 else .1]),
                         white_distance=np.array([.15 if i==2 else -.25]),T10=(),raw_T03=())
    names=sorted(codes)
    veto,preferred,s=heat_state(z,z,codes,1)
    if ([j[0] for j in s["hot_L2_daily"][0]]!=["A","B"] or names[0] not in veto[0]
            or names[2] in preferred[0] or names[3] not in preferred[0] or names[4] not in preferred[0]):
        raise ValueError("hot group cutoff, stock sector ties or signed white distance failed")
    a,b=names[0],names[3]
    # Base inherited rank may include a T07A+old overlap. Hot and first clear
    # the unwanted bit while high raw T03 or first-turn remains possible.
    fake={c:dict(amplitude=np.array([.03]),mature60=np.array([0]),big_yang20=np.array([0]),stabilized60=np.array([0])) for c in z}
    z[b]["T10"]=((0,.05),)
    z[b]["raw_T03"]=((0,.05),)
    plan,_,_=prepared([[(0,a,1|T07_MASK,.06),(0,b,T07_MASK,.04)]],fake,z,np.array([HIGH]),veto,preferred)
    if plan[HOT][0] or len(plan[FIRST][0])!=2 or plan[FIRST][0][0][2]!=1 or plan[ALL][0]!=[(0,b,T03_MASK|T10_MASK,.05)]:
        raise ValueError("clear-bit plus high-only hot bottom60 candidate fixture failed")
    k=rank_key(ALL,fake,np.array([.34]),preferred)
    if not k((0,b,T10_MASK,.05))<k((0,a,1,.04)):
        raise ValueError("combined HOT priority did not compose before in-tier tactic precedence")
    no_hot=rank_key(FIRST,fake,np.array([.34]),preferred)
    if not no_hot((0,a,1,.04))<no_hot((0,b,T10_MASK,.05)):
        raise ValueError("T10 cannot promote ahead of old tactics outside hot priority")
    ones=dict(good=np.ones(40,bool),buy=np.ones(40,bool),sell=np.ones(40,bool),
              open=np.full(40,10.),close=np.full(40,11.),one_price_up=np.zeros(40,bool),
              amplitude=np.full(40,.03),mature60=np.zeros(40),big_yang20=np.zeros(40),stabilized60=np.zeros(40))
    only=[[(0,a,T10_MASK,.04)]]+[[] for _ in range(39)]
    data,n,_=run_one(FIRST,30,40,list(range(40)),np.full(40,.40),only,{a:ones},codes,[set() for _ in range(40)])
    if data["closed"][0][1]!=30 or n["actual_T10_primary_fills"]!=1 or n["actual_T10_primary_nominal_pairs"]!=1:
        raise ValueError("exact 30-session engine or actual first-turn trace fixture failed")
    return ["W<=Y cross onto W>Y sampled by market D-D9 and prior valid ticker", "top30/top20/bottom60 and tie codes",
            "strict signed high white-distance rule", "T07A bit only removal", "only hot bottom60 raw T03/T10 at high",
            "combined HOT priority and in-tier T10 order","H30 actual fill and exact D30 observed exit"]
