"""Unit and common-slot outcomes, with execution failures and right censoring."""
from collections import Counter
import warnings

import numpy as np

import accounts109r as original
from market111 import BOARDS
from signals111 import HORIZONS, peer_controls
from stats111 import avg, scalar_es, val

Q = 4_000_000.
OUTCOME = ("SETTLED", "CANCEL_NO_QUOTE", "CANCEL_RAW_ONLY_FLAT", "RIGHT_CENSORED",
           "NO_CAPACITY_OBSERVATION", "CASH_LOT_TOO_SMALL", "NO_ENTRY_SESSION")
CENSOR = 3
CAPACITY_UNKNOWN = 4
BETA_UNKNOWN = "STRUCTURE_UNKNOWN"


def execution(t, d, end, indices, cost, cutoff, budget=None):
    """Returns strategy slot P&L, exit index and reason for every intended slot."""
    e=d+1
    codes=np.asarray(indices,dtype=np.int32)
    gross=np.zeros(len(codes))
    values=np.zeros(len(codes))
    xs=np.full(len(codes),-1,dtype=np.int32)
    reasons=np.full(len(codes),6,dtype=np.int8)
    if e>cutoff:
        values[:]=np.nan
        return values,xs,reasons
    tradable=t.buy[codes,e]
    reasons[:] = np.where(t.good[codes,e],2,1)
    if budget is not None:
        median=t.amount20[codes,d]
        raw=t.raw_open[codes,e]
        has=np.isfinite(median) & (t.b[codes]<4)
        reasons[tradable&~has]=CAPACITY_UNKNOWN
        values[tradable&~has]=np.nan
        tradable &= has
        buy_fee=original.FEES[cost][0]
        spend=np.minimum(budget/(1.+buy_fee),.001*median)
        size = t.quantity(codes,np.where(raw>0,raw,1.),np.nan_to_num(spend,nan=0.))
        reasons[tradable&(size==0)]=5
        tradable &= size>0
        gross=size*raw*(1.+buy_fee)/budget
    else:
        gross[:]=1.
    if end>cutoff:
        values[tradable]=np.nan
        reasons[tradable]=CENSOR
        return values,xs,reasons
    choice=np.flatnonzero(tradable)
    sell=t.next_sell[codes[choice],end]
    xs[choice]=np.where(sell<=cutoff,sell,-1)
    good=sell<=cutoff
    i=choice[good]
    values[i]=gross[i]*original.net(t.close[codes[i],sell[good]]/t.open[codes[i],e],cost)
    reasons[i]=0
    values[choice[~good]]=np.nan
    reasons[choice[~good]]=CENSOR
    return values,xs,reasons


def window_ends(t):
    year=t.dates//10000
    end0=int(np.flatnonzero(year<=2021)[-1]) if (year<=2021).any() else -1
    return np.where(year<=2021,end0,t.n-1)


def diagnostics(t,d,indices,x,reasons,cost,s,retval,end):
    unfinished=(reasons==CENSOR)
    mark=t.close[indices,:end+1]
    settled=np.flatnonzero(unfinished)
    cutoff=[]
    for j in settled:
        prices=mark[j]
        obs=np.flatnonzero(np.isfinite(prices))
        if not len(obs) or d+1>end:
            continue
        mark_return=float(prices[obs[-1]]/t.open[indices[j],d+1]-1)
        buy=original.FEES[cost][0]
        cutoff.append([str(t.codes[indices[j]]),int(t.dates[obs[-1]]),mark_return,
                       float((mark_return-buy)/(1.+buy)),buy])
    return cutoff


def cohorts(t, signals, cold, cost):
    results={}
    e=t.dates//10000
    last=window_ends(t)
    for k,days in signals.items():
        arrays={name:np.full(t.n,np.nan) for name in (
            "cand","C0","C1_diff","Z","unit_Z","slot_cand","slot_C0","slot_C1_diff",
            "filled_cand","tail_candidate","tail_peer","D3_candidate","D3_peer")}
        evidence=[]
        cutoff_evidence=[]
        records=[]
        for d,(ii,peer) in days.items():
            if len(ii)==0:
                continue
            stop=int(last[d])
            end=d+HORIZONS[k]
            if end>stop:
                evidence.append(dict(day=d,count=len(ii),status="BEYOND_WINDOW_HORIZON",
                                     pending_buy_observable=d+1<=stop))
                continue
            budget=Q/len(ii)
            all_i=np.flatnonzero(t.listed[:,d])
            values,endpoints,status=execution(t,d,end,all_i,cost,stop)
            slots,slot_exits,slot_status=execution(t,d,end,all_i,cost,stop,budget=budget)
            ids=np.searchsorted(all_i,ii)
            assert np.array_equal(all_i[ids],ii)
            hold=values[ids]
            candidate_status=status[ids]
            arrays["cand"][d]=avg_or_nan(hold)
            arrays["slot_cand"][d]=avg_or_nan(slots[ids])
            primary_status=slot_status[ids]
            primary_net=slots[ids]
            arrays["filled_cand"][d]=avg_or_nan(hold[primary_status==0])
            arrays["C0"][d]=avg_or_nan(values)
            arrays["slot_C0"][d]=avg_or_nan(slots)
            look=np.full(t.size,-1,dtype=np.int32)
            look[all_i]=np.arange(len(all_i))
            lookup=np.where(peer>=0,look[peer],-1)
            paired=(lookup>=0).all(axis=1)
            c1=np.full(len(ii),np.nan)
            slot_c1=np.full(len(ii),np.nan)
            c1[paired]=values[lookup[paired]].mean(axis=1)
            slot_c1[paired]=slots[lookup[paired]].mean(axis=1)
            arrays["C1_diff"][d]=avg_or_nan(hold-c1)
            arrays["slot_C1_diff"][d]=avg_or_nan(slots[ids]-slot_c1)
            beta=t.beta(d)
            z=np.where(np.isfinite(hold)&(candidate_status!=0),0.,np.nan)
            for m in np.flatnonzero(candidate_status==0):
                i=ii[m]
                z[m]=np.log1p(hold[m])-beta[i]*t.market_path(i,d+1,endpoints[ids[m]])
            slot_z=np.where(np.isfinite(primary_net)&(primary_status!=0),0.,np.nan)
            filled=primary_status==0
            assert np.array_equal(slot_exits[ids[filled]],endpoints[ids[filled]])
            slot_z[filled]=z[filled]
            arrays["Z"][d]=avg_or_nan(slot_z)
            arrays["unit_Z"][d]=avg_or_nan(z)
            if k=="2B":
                tail=t.market[d+1:end+1]<=cold[d]["qmarket"]
                if tail.any():
                    future=t.ret[:,d+1:end+1][:,tail].copy()
                    if tail[0]:
                        future[:,0]=t.oc[:,d+1]
                    # Compare only corresponding candidate/peer rows on tail sessions.
                    mates=peer[paired]
                    a=ii[paired]
                    actual=slots[lookup[paired]]
                    cand_cash=(primary_status[paired]!=0)&np.isfinite(primary_net[paired])
                    ctrl_cash=(slot_status[lookup[paired]]!=0)&np.isfinite(actual)
                    ca=np.where(np.isfinite(primary_net[paired,None]),
                                np.where(cand_cash[:,None],0.,future[a]),np.nan)
                    cb=np.where(np.isfinite(actual[:,:,None]),
                                np.where(ctrl_cash[:,:,None],0.,future[mates]),np.nan).mean(axis=1)
                    ok=np.isfinite(ca)&np.isfinite(cb)
                    arrays["tail_candidate"][d]=avg_or_nan(ca[ok])
                    arrays["tail_peer"][d]=avg_or_nan(cb[ok])
                res,_,_=execution(t,d,d+3,all_i,cost,stop,budget=budget)
                arrays["D3_candidate"][d]=avg_or_nan(res[ids[paired]])
                arrays["D3_peer"][d]=avg_or_nan(res[lookup[paired]].mean(axis=1))
            for j,i in enumerate(ii):
                records.append([d,int(i),int(candidate_status[j]),int(endpoints[ids[j]]),val(hold[j]),
                                val(c1[j]),val(z[j]),val(primary_net[j]),val(slot_c1[j]),
                                int(primary_status[j]),int(slot_exits[ids[j]]),val(slot_z[j])])
            quote_unknown=int((~t.good[all_i,d+1]).sum())
            c0c=int((status==CENSOR).sum())
            cc=int((candidate_status==CENSOR).sum())
            if cc or c0c:
                cutoff_evidence.append([d,diagnostics(t,d,all_i,endpoints,status,cost,None,values,stop)])
            evidence.append(dict(day=d,count=len(ii),status="EVALUATED",matched_pre=int(paired.sum()),
                matched_with_outcomes=int(np.isfinite(c1).sum()),benchmark_n=len(all_i),
                c0_no_quote=quote_unknown,slot_capacity_unknown=int((slot_status==CAPACITY_UNKNOWN).sum()),
                candidate_censor=cc,c0_censor=c0c,
                slot_candidate_censor=int((primary_status==CENSOR).sum()),
                slot_C0_censor=int((slot_status==CENSOR).sum()),
                candidate_reason_counts=np.bincount(primary_status,minlength=len(OUTCOME)).tolist(),
                candidate_unit_reason_counts=np.bincount(candidate_status,minlength=len(OUTCOME)).tolist(),
                c0_reason_counts=np.bincount(status,minlength=len(OUTCOME)).tolist(),
                slot_status=np.bincount(slot_status,minlength=len(OUTCOME)).tolist()))
        results[k]=dict(cohorts=arrays,records=records,evidence=evidence,cutoff_inventory=cutoff_evidence)
    return results


def avg_or_nan(x):
    a=avg(x)
    return np.nan if a is None else a


def trade_breakdown(t, result, ix, cost, *, held=False):
    period=np.zeros(t.n,bool)
    period[ix]=True
    records=result["records"]
    cohort = result["cohorts"]
    keys=list(BOARDS)+["ALL"]
    new=result["name"]!="4C"
    status_i,exit_i,net_i,c1_i,z_i=(9,10,7,8,11) if new else (2,3,4,5,6)
    out={}
    for name in keys:
        th=None if name=="ALL" else BOARDS.index(name)
        rows=[r for r in records if period[r[0]] and (th is None or t.b[r[1]]==th)]
        unit_net=np.array([r[4] if r[4] is not None else np.nan for r in rows])
        completed=np.array([r[status_i]==0 for r in rows],dtype=bool)
        candidate_daily=np.full(t.n,np.nan)
        matched_daily=np.full(t.n,np.nan)
        dailys={}
        pairs={}
        for row in rows:
            dailys.setdefault(row[0],[]).append(row[net_i] if row[net_i] is not None else np.nan)
            if row[net_i] is not None and row[c1_i] is not None:
                pairs.setdefault(row[0],[]).append(row[net_i]-row[c1_i])
        for d,vals in dailys.items():
            candidate_daily[d]=avg_or_nan(vals)
        for d,vals in pairs.items():
            matched_daily[d]=avg_or_nan(vals)
        bench=cohort["slot_C0" if new else "C0"][ix]
        distinct=np.isfinite(candidate_daily[ix])
        out[name]=dict(intents=len(rows),completed_n=int(completed.sum()),unique_completed=int(len({
                r[1] for r in rows if r[status_i]==0})),unique_candidates=int(len({r[1] for r in rows})),
            unit_completed_n=sum(r[2]==0 for r in rows),
            signal_days=int(len(dailys)),valid_return_cohorts=int(distinct.sum()),
            gross_exposure_trade_fraction=float(completed.sum()/len(rows)) if rows else None,
            intent_net=avg(candidate_daily[ix]),filled_trade_net=avg(unit_net[completed]),
            excess_C0=avg(candidate_daily[ix]-bench),excess_C1=avg(matched_daily[ix]),
            ES05_cohort=scalar_es(candidate_daily[ix])[0],ES05_completed_trade=scalar_es(unit_net[completed])[0],
            Z=avg([r[z_i] if r[z_i] is not None else np.nan for r in rows]),
            unit_Z=avg([r[6] if r[6] is not None else np.nan for r in rows]),
            delay_n=sum(r[status_i]==0 and r[exit_i]>r[0]+HORIZONS.get(result.get("name"),20)
                        for r in rows))
    return out


def validate_f3(t, original_fills, signed_book, fee, px):
    tape=original.book_tape(signed_book,px,20,fee)
    native={}
    for d,code,entry,x,price,_ in tape:
        native[d,code]=(entry,x,price)
    assert len(tape)==len(native)
    for window in ("discovery","validation"):
        signed=original_fills["paired_tape"][f"{window}_{fee}"]["F3"]["nominal_full"]
        for d,code,net,_ in signed:
            entry,x,price=native[d,code]
            assert x==d+20 and np.isclose(original.net(price/entry,fee),net,rtol=0.,atol=5e-12), (d,code,x,net)
    return tape


def shadow_f3(t,tape,px,fee,original_plans):
    cutoff=window_ends(t)
    daily={c:np.full(t.n,np.nan) for c in ("cand","native","C0","C1_diff","Z")}
    groups={}
    ledger=[]
    pending=[]
    for d,c,entry,x,base_close,nominal_inside in tape:
        i=t.ids[c]
        stop=int(cutoff[d])
        state="NATIVE_HOLD"
        trigger=-1
        beta=t.beta(d)[i]
        y=x
        at_open=False
        if d+20>stop:
            pending.append([d,int(i),"BEYOND_WINDOW_HORIZON",int(x) if x<=stop else -1])
            continue
        if np.isfinite(beta):
            for j in range(d+11,d+20):
                idx=slice(j-9,j+1)
                residual=t.logret[i,idx]-beta*t.logs["cc"][i,idx]
                if not np.isfinite(residual).all():
                    state=BETA_UNKNOWN
                    continue
                blocks=residual.reshape(2,5)
                if (blocks.sum(axis=1)<0).all() and ((blocks<0).sum(axis=1)>=3).all():
                    trigger=j
                    found=np.flatnonzero(px[c]["sell"][j+1:stop+1])
                    y=j+1+int(found[0]) if len(found) else t.n
                    at_open=True
                    state="STRUCTURE_FAILED"
                    break
        else:
            state=BETA_UNKNOWN
        endpoint=max(x,y,d+20)
        if endpoint>stop:
            pending.append([d,int(i),"RIGHT_CENSORED",int(x) if x<=stop else -1,
                            int(y) if y<=stop else -1,trigger,state])
            continue
        native=float(original.net(base_close/entry,fee))
        price=t.open[i,y] if at_open else base_close
        policy=float(original.net(price/entry,fee))
        z=np.log1p(policy)-beta*t.market_path(i,d+1,y,at_open=at_open)
        groups.setdefault(d,[]).append((i,endpoint,policy,native,z,x,y,trigger,state))
    trade_rows=[]
    benchmark_censor=0
    for d, rows in groups.items():
        selected=np.array([r[0] for r in rows])
        excluded=np.array([t.ids[c] for _,c,*_ in original_plans[d]],dtype=int)
        peers=peer_controls(t,d,selected,exclude=excluded)
        members=np.flatnonzero(t.listed[:,d])
        comparisons={}
        for endpoint in sorted({r[1] for r in rows}):
            all_val,_,status=execution(t,d,endpoint,members,fee,int(cutoff[d]))
            benchmark_censor+=int((status==CENSOR).sum())
            lookup=np.full(t.size,np.nan)
            lookup[members]=all_val
            comparisons[endpoint]=(avg_or_nan(all_val),lookup)
        data=[]
        for row, matches in zip(rows,peers,strict=True):
            i,endpoint,policy,baseline,z,x,y,trigger,state=row
            c0,lookup=comparisons[endpoint]
            c1=np.mean(lookup[matches]) if (matches>=0).all() else np.nan
            data.append([policy,baseline,c0,policy-c1,z])
            ledger.append([d,int(i),int(x),int(y),int(trigger),int(endpoint),state,policy,
                           baseline,val(c0),val(c1),val(z)])
            trade_rows.append([d,int(i),0,int(y),policy,val(c1),val(z),None,None])
        a=np.array(data)
        for column,name in enumerate(daily):
            daily[name][d]=avg_or_nan(a[:,column])
    return dict(name="4C",cohorts=daily,records=trade_rows,ledger=ledger,pending=pending,
                comparator_right_censored_opportunities=benchmark_censor)


def standalone_nav(t, events, cost, horizon):
    """Capital and mark paths for legal-lot diagnostic; cohorts remain primary."""
    buy_fee,sell_fee=original.FEES[cost]
    cash=Q
    payable=0.
    ledger={}
    marked=[]
    active=[]
    fills=[]
    misses=Counter()
    for d in range(t.n):
        orders=events.get(d-1)
        if orders is not None:
            cohort=orders[0]
            if len(cohort):
                cap=min(cash,Q)/len(cohort)
                values=np.minimum(cap/(1.+buy_fee),.001*t.amount20[cohort,d-1])
                raw=t.raw_open[cohort,d]
                shares=t.quantity(cohort,np.where(raw>0,raw,1.),np.nan_to_num(values,nan=0.))
                for i,qty,rp in zip(cohort,shares,raw,strict=True):
                    if qty==0 or not t.buy[i,d]:
                        misses["ZERO_OR_CENSORED_CAPACITY_OR_BLOCKED_ENTRY"]+=1
                        continue
                    cost_basis=float(qty*rp*(1+buy_fee))
                    cash-=cost_basis
                    if cash < -1e-7:
                        raise ValueError("standalone budget crossed zero cash")
                    e=float(t.open[i,d])
                    ledger[(d-1,int(i))]=[qty*rp/e, e]
                    fills.append([d-1,int(i),int(qty),cost_basis])
        cash+=payable
        payable=0.
        for (signal,i),(units,price) in tuple(ledger.items()):
            if d>=signal+horizon and t.sell[i,d]:
                payable+=units*t.close[i,d]*(1-sell_fee)
                del ledger[(signal,i)]
            elif t.good[i,d]:
                ledger[(signal,i)][1]=float(t.close[i,d])
        active.append(bool(ledger) or payable>0. or (bool(fills) and fills[-1][0]+1==d))
        marked.append(float(cash+payable+sum(units*price for units,price in ledger.values())))
    return dict(NAV=marked,active=active,fills=fills,terminal_holding_n=len(ledger),
                terminal_receivable=float(payable),cancellations=misses)
