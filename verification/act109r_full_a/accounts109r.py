"""Operate the ACT099 candidate/account kernels and read fixed-entry settlements."""
from collections import Counter
from types import SimpleNamespace

import numpy as np

from source109r import native, signed
from market109r import FEES, HORIZONS, evo, legacy, rules095, taxonomy

FAMILIES = ("F1", "F2", "F3", "F4")
ALIASES = dict(zip(FAMILIES,signed.FAMILY4,strict=True))
PP = dict(zip(FAMILIES,HORIZONS,strict=True))
OLD_INPUTS = {"ACT099": signed.FAMILY4, "ACT095": signed.FAMILY4[:2]}


def divide(known,above):
    return np.divide(above,known,out=np.full(len(known),np.nan),where=known>0)


def high_history_unknown(b):
    prior=np.r_[np.full(min(5,len(b)),np.nan),b[:-5]]
    return np.isfinite(b) & (b>=taxonomy.HIGH) & ~np.isfinite(prior)


def temperatures(b):
    b=np.asarray(b,float)
    values=np.select([b<.20,b<.3491,b<taxonomy.HIGH],[1,2,3],default=4).astype(np.int8)
    delta=np.r_[np.full(min(5,len(b)),np.nan),b[5:]-b[:-5]]
    values[(values==4)&(delta<0.)]=5
    values[~np.isfinite(b)|high_history_unknown(b)]=0
    return values


def plans(a,facts,core,b,l2):
    mk=np.digitize(b,[.349120,.554590])
    initial=[[] for _ in b]
    for d,c,lo,mid,shape in core:
        if mk[d] not in (0,1):
            continue
        mask=lo if mk[d]==0 else mid
        if mask:
            initial[d].append((d,c,mask,shape))
    # ACT084's source order is restored before a stable high/medium sort.
    for bucket in initial:
        bucket.sort(key=legacy.rank_key)
    veto,promoted,heat=evo.heat_state(a,facts,l2,len(b))
    parent,_,_=evo.prepared(initial,a,facts,b,veto,promoted)
    f3,f4,f3_blocked=signed.isolated_plans(facts,a,b,promoted,temperatures(b))
    missing=~np.isfinite(b)
    no_high_trend=high_history_unknown(b)
    possible_brakes_blocked=sum(len(parent[evo.ALL][i]) for i in np.flatnonzero(no_high_trend))
    possible_f3_blocked=sum(int(np.sum((f["bits"][no_high_trend] &
                       (taxonomy.CHAR[0]|taxonomy.CHAR[1]))!=0)) for f in facts.values())
    for i in np.flatnonzero(no_high_trend):
        # Without the D-5 observation the K5 slot state is undefined. Fail
        # closed on that one day rather than approve ten orders by default.
        parent[evo.ALL][i]=[]
    for bucket in (parent[evo.FIRST],parent[evo.ALL],f3,f4):
        for k in np.flatnonzero(missing):
            bucket[k]=[]
    return parent,f3,f4,promoted,dict(f3_blocked_D=f3_blocked,missing_breadth=int(missing.sum()),
                                  high_without_D_minus_5_days=int(no_high_trend.sum()),
                                  F2_order_candidates_blocked_unknown_brake=possible_brakes_blocked,
                                  F3_candidate_flags_at_unknown_high_regime=possible_f3_blocked,
                                  known_L2_symbols=len(l2),max_daily_heat_labels=max(heat["observed_L2_count_daily"]))


def filter_plans(source,subset):
    parent,f3,f4,promoted,diag=source
    keep=lambda ds:[[item for item in batch if item[1] in subset] for batch in ds]
    return ({k:keep(d) for k,d in parent.items()},keep(f3),keep(f4),promoted,diag)


def settlement_indices(px):
    n=len(px["good"])
    zi=np.arange(n,dtype=np.int32)
    px["next_sell"]=np.minimum.accumulate(np.where(px["sell"],zi,n)[::-1])[::-1]


def net(gross,bp):
    b,s=FEES[bp]
    return gross * (1.-s)/(1.+b)-1.


def account_books(market,prices,facts,candidates,l2,dates,bp):
    parent,f3,f4,promoted,diagnostics=candidates
    # The frozen account module originally offered only 20 and 40bp. The
    # dispatch's zero-fee companion uses the same model with a local zero rate.
    native.require(legacy.COSTS[40]==FEES[40],"original round-trip cost drift")
    legacy.COSTS.setdefault(0,FEES[0])
    b=np.where(np.isfinite(market),market,legacy.R2_HIGH_THRESHOLD)
    native.require(not np.any(~np.isfinite(market) & np.array([bool(x) for x in parent[evo.ALL]])),
                   "unknown-market date had an approval candidate")
    result={}
    for f in ("F1","F2"):
        book,trace,eng=rules095.simulate_fixed(ALIASES[f],bp,dates,b,parent,prices,facts,l2,promoted)
        result[f]=(book,trace["decision_trace"],eng)
    for f,ds in (("F3",f3),("F4",f4)):
        # Supply the exact new board D+1 eligibility proxy through price.buy.
        # F3's separately frozen same-D direction guard remains in isolated_plans.
        book,trace=signed.schedule_account(bp,dates,b,ds,prices,l2,PP[f])
        result[f]=(book,trace["approvals"],trace["engine_sha256"])
    return result


def book_tape(book,px,horizon,bp):
    rows=[]
    earliest=Counter()
    original=Counter()
    n=len(next(iter(px.values()))["buy"])
    for d,c,entry in book["fills"]:
        q=px[c]
        limit=d+horizon
        valid=limit<n
        x=int(q["next_sell"][limit]) if valid else n
        price=float(q["close"][x]) if x<n else None
        if x<n:
            value=float(net(price/entry,bp))
            earliest[(d,x,round(value,12))]+=1
        rows.append((d,c,float(entry),x,price,valid))
    for d,x,pnl in book["closed"]:
        original[(d,x,round(pnl,12))]+=1
    # Account units can differ from direct net ratio by a floating point ulp.
    # Verify within each same D/x group rather than rounding boundary pairs.
    def group(vals):
        q={}
        for (d,x,v),count in vals.items():
            q.setdefault((d,x),[]).extend([v]*count)
        return q
    left,right=group(earliest),group(original)
    native.require(set(left)==set(right) and all(len(left[k])==len(right[k]) and
                   np.allclose(sorted(left[k]),sorted(right[k]),atol=5e-12,rtol=0.) for k in left),
                   "reconstructed settlement sequence differs from inherited cash account")
    return rows


def benchmark(px,codes,windows,horizons,n):
    out={}
    for h in sorted(set(horizons)):
        for w,ix in windows.items():
            k=ix[np.arange(len(ix))+h<len(ix)]
            b=np.zeros(n)
            count=np.zeros(n,np.int32)
            for c in codes:
                q=px[c]
                chosen=k[q["buy"][k+1] & q["sell"][k+h]]
                b[chosen]+=q["close"][chosen+h]/q["open"][chosen+1]
                count[chosen]+=1
            out[w,h]=(np.divide(b,count,out=np.full(n,np.nan),where=count>0),count)
    return out


def old_signed(dates,masks,anchor95,anchor99):
    native.require(anchor95["dates"]==anchor99["dates"]==dates and
                   anchor99["gates"]["G0"]=="PASS" and
                   tuple(anchor99["declared_four_families"])==signed.FAMILY4 and
                   anchor95["audit_daily_columns"]==["close_NAV","nominal_mean_net","paired_AllA_mean","nominal_count"],
                   "signed original four family/clock identity")
    z={}
    for f,label in ALIASES.items():
        trace=anchor99["qa"]["baseline_exact"]["40"].get(label)
        if f in ("F1","F2"):
            native.require(trace["status"]=="EXACT_EQUAL" and trace["ACT098_exact_daily_and_windows"]=="EXACT_EQUAL"
                           and label in anchor95["account_audits"]["40"],"old F1/F2 repeated account lineage")
            obs=[(i,n,v,b) for i,(_,v,b,n) in enumerate(anchor95["account_audits"]["40"][label]["days"]) if n]
        else:
            ix={d:i for i,d in enumerate(dates)}
            buckets={}
            for d,entered,_,v,b in anchor99["account_traces"]["40"][label]["by_trade_paired"]:
                j=ix[d]
                native.require(dates[j+1]==entered,"signed old F3/F4 entry clock")
                buckets.setdefault(j,[[],[]])
                buckets[j][0].append(v)
                buckets[j][1].append(b)
            obs=[(i,len(pair[0]),float(np.mean(pair[0])),float(np.mean(pair[1]))) for i,pair in buckets.items()]
        z[f]={"method":"signed originals: daily nominal 40bp mean (not per-trade ES for F1/F2)",
              "rows":obs}
    return z
