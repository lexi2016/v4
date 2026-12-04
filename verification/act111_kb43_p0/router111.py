"""Sequential four-ledger research simulation with no F3 shared dependencies."""
from collections import Counter
from dataclasses import dataclass
from math import fsum
import numpy as np

import accounts109r as old
from metrics109r import liquidity
from source111 import native
from stats111 import avg, val
from trades111 import Q


@dataclass
class Holding:
    d: int
    code: str
    units: float
    qty: int
    cost: float
    mark: float
    pre_beta: float


class FrozenChooser:
    def __init__(self, plans, px, breadth, l2):
        parent, f3, f4, promoted, _ = plans
        self.l2=l2
        self.b=breadth
        self.px=px
        self.n=len(breadth)
        self.plans={"F1":parent[old.evo.FIRST], "F2":parent[old.evo.ALL], "F3":f3,"F4":f4}
        self.liq={}
        for batch in self.plans["F2"]:
            for _,c,*_ in batch:
                if c not in self.liq:
                    self.liq[c]=liquidity(px[c])
        b=np.where(np.isfinite(breadth),breadth,old.legacy.R2_HIGH_THRESHOLD)
        r=old.rules095
        self.chooser={}
        for f,base in (("F1",old.evo.FIRST),("F2",old.evo.ALL)):
            rank=r.legacy.rank_key(base,px,b,promoted)
            self.chooser[f]=r.decorate(rank,l2,{},old.ALIASES[f],base,{},r.brake_days(b)) if f=="F2" else None
        # F1 FIP decorates its trace rank with the frozen id20 field, attached below.
        self._setup=(b,promoted)

    def bind_f1(self,facts):
        b,promoted=self._setup
        r=old.rules095
        rank=r.legacy.rank_key(old.evo.FIRST,self.px,b,promoted)
        self.chooser["F1"]=r.decorate(rank,self.l2,{},old.ALIASES["F1"],old.evo.FIRST,
                                        facts,r.brake_days(b))
        return self

    def shortlist(self,book,d):
        f=book.family
        b=self.b[d]
        if d==self.n-1 or not np.isfinite(b):
            return []
        batch=self.plans[f][d]
        if f=="F1" and b>=old.legacy.R2_HIGH_THRESHOLD:
            return []
        if f=="F2":
            if old.legacy.R2_HIGH_THRESHOLD<=b<old.evo.HIGH:
                return []
            batch=[r for r in batch if self.liq[r[1]][d]==1]
        if f in ("F1","F2"):
            chosen=self.chooser[f](batch,d,book.positions,self.px,self.l2,book.last,
                                   True,False,book.reject)
        else:
            chosen=[]
            counts=Counter(self.l2.get(c,old.legacy.UNKNOWN) for c in book.positions)
            for order in batch:
                c=order[1]
                tag=self.l2.get(c,old.legacy.UNKNOWN)
                if len(chosen)+len(book.positions)>=10:
                    break
                if c in book.positions or d-book.last.get(c,-100)<=5 or counts[tag]>=3:
                    continue
                chosen.append(order)
                counts[tag]+=1
        for _,c,*_ in chosen:
            book.last[c]=d
        return chosen


class Ledger:
    def __init__(self, family, t, px, cost):
        self.family=family
        self.t=t
        self.px=px
        self.h=old.PP[family]
        self.feeb,self.fees=old.FEES[cost]
        self.cash=Q/4
        self.receivable=0.
        self.capital=Q/4
        self.realized=0.
        self.positions={}
        self.last={}
        self.reject=Counter()
        self.audit=[]
        self.path=[]
        self.orders=[]
        self.worst=0.

    def open(self,d):
        t=self.t
        for signal,c,slot in self.orders:
            q=self.px[c]
            i=t.ids[c]
            assert signal+1==d and c not in self.positions and slot>=0
            if not q["buy"][d]:
                self.audit.append([d,"CANCEL_OPEN",signal,c,slot])
                continue
            raw=t.raw_open[i,d]
            if t.b[i]>=4 or raw<=0:
                self.audit.append([d,"CANCEL_LOT_RULE_UNKNOWN",signal,c,slot])
                continue
            qty=int(t.quantity(np.array([i]),np.array([raw]),
                               np.array([slot/(1+self.feeb)]))[0])
            gross=qty*raw
            invested=gross*(1+self.feeb)
            if qty==0:
                self.audit.append([d,"CANCEL_ZERO_LEGAL_LOT",signal,c,slot])
                continue
            native.require(invested<=slot+1e-8 and invested<=self.cash+1e-8,
                           "legal lot exceeds reserved/spendable cash")
            mark=float(q["open"][d])
            self.cash-=invested
            beta=float(t.beta(signal)[i])
            self.positions[c]=Holding(signal,c,gross/mark,qty,invested,mark,beta)
            self.audit.append([d,"BUY",signal,c,qty,raw,mark,invested])
        self.orders=[]

    def close(self,d):
        self.cash+=self.receivable
        self.receivable=0.
        for c,p in sorted(tuple(self.positions.items())):
            q=self.px[c]
            if d>=p.d+self.h:
                if not q["sell"][d]:
                    self.audit.append([d,"SELL_DEFER",p.d,c])
                else:
                    price=float(q["close"][d])
                    proceeds=p.units*price*(1.-self.fees)
                    self.receivable+=proceeds
                    self.realized+=proceeds-p.cost
                    self.audit.append([d,"SELL",p.d,c,p.qty,price,proceeds])
                    del self.positions[c]
                    continue
            if q["good"][d]:
                p.mark=float(q["close"][d])

    def reserve(self,d,picked):
        if picked:
            slot=self.cash/len(picked)
            self.orders=[(d,c,slot) for _,c,*_ in picked]
            self.audit.append([d,"RESERVE",len(picked),self.cash,[c for _,c,*_ in picked]])

    def mark(self):
        positions=list(self.positions.values())
        market=fsum(p.units*p.mark for p in positions)
        basis=fsum(p.cost for p in positions)
        nav=fsum([self.cash,self.receivable,market])
        err=abs(nav-(self.capital+self.realized+market-basis))
        self.worst=max(self.worst,err)
        native.require(nav>0 and self.cash>=-1e-7 and self.receivable>=0 and err<1e-6,
                       "daily family NAV identity")
        beta=None if any(not np.isfinite(p.pre_beta) for p in positions) else fsum(
                    p.units*p.mark*p.pre_beta/nav for p in positions)
        self.path.append([self.cash,self.receivable,market,nav,beta,len(positions),self.capital])
        return nav


def weights(b):
    return np.array([1+int(b<.75),1+int(b>=.75),1+int(b<.2)] if np.isfinite(b) else [1,1,1])


def simulate(t, px, facts, plans, l2, b, cost, *, routed):
    r=FrozenChooser(plans,px,b,l2).bind_f1(facts)
    books={f:Ledger(f,t,px,cost) for f in old.FAMILIES}
    daily=[]
    top_err=0.
    transfer_err=0.
    cash_policy=("F1","F2","F4")
    for d in range(t.n):
        for book in books.values():
            book.open(d)
            book.close(d)
        if routed:
            v=weights(b[d])
            group=[books[f] for f in cash_policy]
            cash=fsum(g.cash for g in group)
            budget=cash*v/v.sum()
            # Tie the final floating point residual to the last routed ledger.
            budget[-1]=cash-fsum(float(x) for x in budget[:-1])
            flows=[]
            for alt,book in zip(budget,group,strict=True):
                flow=float(alt-book.cash)
                book.cash=float(alt)
                book.capital+=flow
                flows.append(flow)
            transfer_err=max(transfer_err,abs(fsum(flows)))
            native.require(abs(fsum(flows))<1e-6,"router transfer is not zero sum")
        for book in books.values():
            picked=r.shortlist(book,d)
            book.reserve(d,picked)
            book.mark()
        row=[x.path[-1] for x in books.values()]
        nv=fsum(x[3] for x in row)
        cash=fsum(x[0]+x[1] for x in row)
        market=fsum(x[2] for x in row)
        identity=abs(nv-fsum([cash,market]))
        # Independent accounting reconstruction from original Q, realized P&L and open basis.
        pnl=fsum(book.realized+fsum(p.units*p.mark-p.cost for p in book.positions.values())
                 for book in books.values())
        top_err=max(top_err,identity,abs(nv-(Q+pnl)))
        native.require(top_err<1e-6,"portfolio cash + holdings identity")
        beta=None if any(x[4] is None for x in row) else fsum(x[4]*x[3] for x in row)/nv
        daily.append([nv,cash,market,beta,int(sum(x[5] for x in row))])
    return dict(daily=daily,portfolio_nav_error=top_err,transfer_error=transfer_err,
                family={f:dict(path=book.path,audit=book.audit,nav_error=book.worst,
                   terminal_holdings=[[p.code,p.d,p.qty,p.mark,p.cost] for p in book.positions.values()],
                   terminal_unsettled_cash=book.receivable,shortlist_reject=dict(book.reject))
                        for f,book in books.items()})


def evaluate(t,px,facts,plans,l2,b,cost):
    fixed=simulate(t,px,facts,plans,l2,b,cost,routed=False)
    routed=simulate(t,px,facts,plans,l2,b,cost,routed=True)
    left=fixed["family"]["F3"]
    right=routed["family"]["F3"]
    native.require(left==right,"F3 physical isolation violated")
    a=np.array(fixed["daily"],dtype=float)
    c=np.array(routed["daily"],dtype=float)
    va=np.r_[a[0,0]/Q-1.,a[1:,0]/a[:-1,0]-1.]
    vc=np.r_[c[0,0]/Q-1.,c[1:,0]/c[:-1,0]-1.]
    risky_a=np.r_[0.,a[:-1,2]/a[:-1,0]]
    risky_c=np.r_[0.,c[:-1,2]/c[:-1,0]]
    beta_a=np.r_[0.,a[:-1,3]]
    beta_c=np.r_[0.,c[:-1,3]]
    defined=(risky_a>0) | (risky_c==0)
    ratio=np.divide(risky_c,risky_a,out=np.zeros(t.n),where=risky_a>0)
    match=ratio*va+(beta_c-ratio*beta_a)*t.market
    both_cash=(risky_a==0)&(risky_c==0)
    match[both_cash & (beta_a==0.) & (beta_c==0.)]=va[both_cash & (beta_a==0.) & (beta_c==0.)]
    match[~defined]=np.nan
    return dict(fixed=fixed,routed=routed,F3_daily_order_fill_exit_cash_NAV_equal=True,
                F3_ledger_sha256=native.digest(native.json_bytes(left)),
                data=dict(cand=vc,native=va,C0_matched=match),risk=dict(
                    fixed_equity=risky_a,router_equity=risky_c,fixed_beta=beta_a,router_beta=beta_c),
                exposure_diff=(risky_a!=risky_c)|(va!=vc),
                match_coverage=dict(both_prior_cash=int(both_cash.sum()),
                      matchable_actual_fixed_same_cash=int((both_cash & np.isfinite(match)).sum()),
                      fixed_prior_cash_router_invested=int((~defined).sum()),
                      finite_matched_days=int(np.isfinite(match).sum())),
                Q=Q,fee_bp=cost)
