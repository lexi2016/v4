"""Replay frozen fill accounting and construct causal F3 same-entry shadow paths."""
from collections import defaultdict
from dataclasses import dataclass, replace
from math import fsum, nextafter
from inspect import getsource

import numpy as np

import accounts109r as old
from metrics109r import liquidity
import router111 as original_router
from ranking import shadow
from source112 import native


@dataclass
class Trade:
    d:int
    c:str
    entry:float
    h:int
    x:int
    price:float|None
    units:float
    basis:float
    at_open:bool=False
    trigger:int=-1
    unknown:bool=False

    def net(self,sell_fee):
        return None if self.price is None else self.units*self.price*(1-sell_fee)/self.basis-1.


def without_warmup(plans,i):
    p,f3,f4,promoted,info=plans
    trim=lambda seq:[r if d>=i else [] for d,r in enumerate(seq)]
    return {k:trim(v) for k,v in p.items()},trim(f3),trim(f4),promoted,info


def clean_plans(plans,px):
    p,f3,f4,promoted,info=plans
    codes={row[1] for batch in p[old.evo.ALL] for row in batch}
    allowed={c:liquidity(px[c]) for c in codes}
    filtered=[[row for row in batch if allowed[row[1]][i]==1]
              for i,batch in enumerate(p[old.evo.ALL])]
    return p | {old.evo.ALL:filtered},f3,f4,promoted,info


def frozen_arms(days,prices,facts,plans,l2,b,cost):
    books=old.account_books(b,prices,facts,plans,l2,days,cost)
    clean=clean_plans(plans,prices)
    safe=np.where(np.isfinite(b),b,old.legacy.R2_HIGH_THRESHOLD)
    clean_book,trace,engine=old.rules095.simulate_fixed(old.ALIASES["F2"],cost,days,safe,
                                         clean[0],prices,facts,l2,plans[3])
    return books|{"F2_M405_CLEAN":(clean_book,trace["decision_trace"],engine)}


def original_positions(book,prices,horizon,fee):
    """Recover fractional units the unmodified parent book held; check each NAV."""
    tape=old.book_tape(book,prices,horizon,fee)
    by_entry=defaultdict(list)
    for d,c,e,x,p,_ in tape:
        by_entry[d+1].append((d,c,e,x,p))
    cash=old.legacy.INITIAL
    initial=cash
    fb,fs=old.FEES[fee]
    positions={}
    trades=[]
    trace=[]
    for day,native_row in enumerate(book["daily"]):
        entrymarks=fsum(t.units*(prices[c]["open"][day] if prices[c]["good"][day] else mark)
                        for c,(t,mark) in positions.items())
        target=(cash+entrymarks)/old.legacy.SLOTS
        for d,c,e,x,p in by_entry[day]:
            assert c not in positions and cash>1e-8
            gross=min(target,cash/(1+fb))
            if gross+gross*fb>cash:
                gross=nextafter(gross,0.)
            basis=gross+gross*fb
            units=gross/e
            cash-=basis
            entry=Trade(d,c,e,horizon,x,p,units,basis)
            positions[c]=(entry,e)
            trades.append(entry)
        for c,(t,last) in sorted(positions.items()):
            if day==t.x:
                cash+=t.units*t.price*(1-fs)
                del positions[c]
            elif prices[c]["good"][day]:
                positions[c]=(t,float(prices[c]["close"][day]))
        mark=cash+fsum(t.units*x for t,x in positions.values())
        native.require(abs(mark-native_row[0])<3e-6,"non-identical ACT109R native cashbook replay")
        trace.append(mark)
    return trades,np.array(trace),initial


def residual_exit(t,trades,px):
    """One shadow policy, frozen at D and modifying only the committed exit."""
    out=[]
    for tr in trades:
        d,c=tr.d,tr.c
        security=t.ids[c]
        b=t.beta(d)[security]
        modified=tr
        unknown=not np.isfinite(b)
        if np.isfinite(b):
            for j in range(d+11,min(d+20,t.n)):
                desc=slice(j-9,j+1)
                values=t.logret[security,desc]-b*t.logs["cc"][security,desc]
                if not np.isfinite(values).all():
                    unknown=True
                    continue
                blocks=values.reshape(2,5)
                if (blocks.sum(axis=1)<0).all() and ((blocks<0).sum(axis=1)>=3).all():
                    x=int(px[c]["next_sell"][j+1]) if j+1<t.n else t.n
                    price=float(px[c]["open"][x]) if x<t.n else None
                    modified=replace(tr,x=x,price=price,at_open=True,trigger=j)
                    break
        out.append(replace(modified,unknown=unknown))
    return out


def frozen_router(t,px,facts,plans,l2,b,cost,start):
    """Use unchanged ACT111 allocation mechanics starting on first OOS close."""
    original=getsource(original_router.simulate)
    anchor="        if routed:\n"
    native.require(original.count(anchor)==1,"ACT111 router phase splice is ambiguous")
    wrapped=original.replace(anchor,"        if routed and d>=ACTIVE_FROM:\n")
    ns=dict(original_router.simulate.__globals__,ACTIVE_FROM=start)
    exec(compile(wrapped,"<ACT111 router; limit capital movement to OOS>", "exec"),ns)
    evaluate=shadow(original_router.evaluate,simulate=ns["simulate"])
    result=evaluate(t,px,facts,plans,l2,b,cost)
    quarter=original_router.Q/4
    for arm in ("fixed","routed"):
        for book in result[arm]["family"].values():
            native.require(all(x==[quarter,0.,0.,quarter,0.,0,quarter]
                              for x in book["path"][:start]),"warmup account moved funding")
    return result


def legal_tape(r,px,fee):
    result=[]
    fs=old.FEES[fee][1]
    for family,book in r["family"].items():
        positions={}
        h=old.PP[family]
        for event in book["audit"]:
            if event[1]=="BUY":
                day,_,signal,c,qty,raw,entry,spent=event
                positions[signal,c]=Trade(signal,c,entry,h,len(px[c]["good"]),None,qty*raw/entry,spent)
            elif event[1]=="SELL":
                day,_,signal,c,qty,sale,net=event
                start=positions.pop((signal,c))
                native.require(abs(start.units*sale*(1-fs)-net)<1e-7,"router trade attribution differs")
                result.append(replace(start,x=day,price=sale))
        result.extend(positions.values())
    return result


def contributions(trades,px,n,fee,board,temperature):
    """Mark each realized/rejected-end cohort daily; no transfer counted as P&L."""
    fs=old.FEES[fee][1]
    from market111 import BOARDS
    names=("ALL",*BOARDS,*(f"R{i}" for i in range(1,6)),"TEMPERATURE_UNKNOWN")
    pnl={k:np.zeros(n) for k in names}
    each=defaultdict(list)
    start_cash=np.zeros(n)
    finish_cash=np.zeros(n)
    for t in trades:
        e=t.d+1
        stop=min(t.x,n-1)
        q=px[t.c]
        native.require(e<=stop,"trade begins after final observation")
        marks=q["close"][e:stop+1].copy()
        good=np.isfinite(marks)&q["good"][e:stop+1]
        last=t.entry
        for j,valid in enumerate(good):
            if valid:
                last=marks[j]
            else:
                marks[j]=last
        exposure=marks*t.units
        last_cash=0.
        if t.price is not None:
            last_cash=t.units*t.price*(1.-fs)
            exposure[-1]=last_cash
        change=np.diff(np.r_[t.basis,exposure])
        start_cash[e]+=t.basis
        if t.price is not None:
            finish_cash[t.x]+=last_cash
        keys=["ALL",board[t.c],f"R{temperature[t.d]}" if temperature[t.d]>0 else "TEMPERATURE_UNKNOWN"]
        for k in keys:
            pnl[k][e:stop+1]+=change
            each[k].append(t)
    return pnl,each,start_cash,finish_cash


def shadow_min_cash(trades,initial,n,fee):
    """Verify preserved native quantities could be financed after earlier exits."""
    fs=old.FEES[fee][1]
    buys=np.zeros(n)
    close=np.zeros(n)
    opened=np.zeros(n)
    for t in trades:
        buys[t.d+1]+=t.basis
        if t.price is not None:
            (opened if t.at_open else close)[t.x]+=t.units*t.price*(1-fs)
    cash=initial
    worst=cash
    for b,o,c in zip(buys,opened,close,strict=True):
        cash+=o-b
        worst=min(worst,cash)
        cash+=c
    return worst
