"""Chronological cash account, one day at a time. No rank field sees outcome quotes."""
from collections import Counter
from dataclasses import dataclass
from math import fsum,isfinite,nextafter

from acct_inputs import BUY, INITIAL,POLS,SELL,SLOTS,names

LIMIT_UP="ONE_PRICE_UP_BUY_BLOCK"
LIMIT_DOWN="ONE_PRICE_DOWN_SELL_BLOCK"
LIMIT_UNKNOWN="ONE_PRICE_DIRECTION_UNKNOWN"
NO_TRADE="NO_POSITIVE_VOLUME_OR_SUSPENDED"


@dataclass
class Pending:
    reason:str
    due:int
    kind:str
    observed:int


@dataclass
class Position:
    code:str
    signal:int
    bought:int
    tactic:str
    all_tactics:list
    shares:float
    entry_price:float
    entry_raw:float
    invested:float
    buy_fee:float
    mark:float
    below_yellow:int=0
    pending:Pending|None=None


def check_fill(q,day,side,kind):
    if not q["active"][day]:
        return NO_TRADE
    if q["corporate"][day]:
        return "CORPORATE_ACTION_UNRESOLVED"
    x=q[kind][day]
    if not isfinite(x) or x<=0:
        return "MISSING_EXACT_EXECUTION_PRICE"
    if q["one"][day]:
        prev=q["prior_close"][day]
        if not isfinite(prev) or prev<=0:
            return LIMIT_UNKNOWN
        if side=="BUY" and x>prev:
            return LIMIT_UP
        if side=="SELL" and x<prev:
            return LIMIT_DOWN
    return None


class Book:
    def __init__(self,mode,label,candidates,dates,breadth,quotes):
        self.mode,self.label=mode,label
        self.kind,self.horizon=POLS[label]
        self.candidates,self.dates,self.breadth,self.quotes=candidates,dates,breadth,quotes
        self.cash=INITIAL
        self.positions={}
        self.events=[]
        self.closed=[]
        self.daily=[]
        self.last_orders=[]
        self.counter=Counter()
        self.deferred=Counter()
        self.skip=Counter()
        self.queue_reasons=Counter()
        self.sale_reasons=Counter()
        self.realized_cumulative=0.
        self.worst_identity=0.

    def defer(self,c,day,kind,problem):
        self.deferred[problem]+=1
        self.deferred["BY_"+self.positions[c].pending.reason]+=1
        self.events.append(dict(op="DEFER_SELL",code=c,day=day,phase=kind,problem=problem,
                                reason=self.positions[c].pending.reason))

    def sell(self,c,day,kind):
        p=self.positions[c]
        q=self.quotes[c]
        problem=check_fill(q,day,"SELL",kind)
        if problem is not None:
            self.defer(c,day,kind,problem)
            return
        x=float(q[kind][day])
        proceeds=p.shares*x
        fee=proceeds*SELL
        net=proceeds-fee
        self.cash+=net
        pnl=net-p.invested-p.buy_fee
        self.realized_cumulative+=pnl
        self.sale_reasons[p.pending.reason]+=1
        self.counter["sell_executions"]+=1
        self.events.append(dict(op="SELL",code=c,day=day,phase=kind,price=x,qty=p.shares,gross=proceeds,fee=fee,
                                cash_after=self.cash,reason=p.pending.reason,due=p.pending.due,observed=p.pending.observed))
        self.closed.append(dict(code=c,D=self.dates[p.signal],entry_day=self.dates[p.bought],exit_day=self.dates[day],
                                all_tactics=p.all_tactics,primary_tactic=p.tactic,exposure_units=p.shares,
                                entry_adjusted_price=p.entry_price,exit_adjusted_price=x,
                                entry_raw_price=p.entry_raw,exit_raw_price=float(q["raw_"+kind][day]),
                                gross_buy_cost=p.invested,buy_fee=p.buy_fee,sell_fee=fee,proceeds_net=net,
                                realized_pnl_cny=pnl,realized_net_return=net/(p.invested+p.buy_fee)-1.,
                                exit_reason=p.pending.reason,exit_phase=kind,decision_day=self.dates[p.pending.observed],
                                original_due_day=self.dates[p.pending.due],days_deferred=day-p.pending.due))
        del self.positions[c]

    def queue(self,c,day,kind,reason,due):
        old=self.positions[c].pending
        self.positions[c].pending=Pending(reason,due,kind,day)
        self.queue_reasons[reason]+=1
        self.events.append(dict(op="QUEUE",day=day,code=c,phase=kind,reason=reason,due=due,
                                previous_reason=old.reason if old else None))

    def opening_mark_nav(self,day):
        marks=[]
        for c,p in self.positions.items():
            q=self.quotes[c]
            o=q["open"][day]
            marks.append(p.shares*(o if q["active"][day] and isfinite(o) and o>0 else p.mark))
        return self.cash+fsum(marks)

    def buy(self,order,day,nav):
        d,code,mask,_=order
        if d!=day-1 or code in self.positions or len(self.positions)>=SLOTS:
            raise ValueError("opening short list violated frozen D or pending-position invariants")
        q=self.quotes[code]
        problem=check_fill(q,day,"BUY","open")
        if problem is None and self.cash<=1e-8:
            problem="NO_SPENDABLE_CASH"
        if problem:
            self.skip[problem]+=1
            self.events.append(dict(op="SKIP_BUY",code=code,day=day,phase="open",problem=problem))
            return
        p=float(q["open"][day])
        gross=min(nav/SLOTS,self.cash/(1.+BUY))
        while gross+gross*BUY>self.cash:
            gross=nextafter(gross,0.)
        qty=gross/p
        fee=gross*BUY
        if not isfinite(qty) or qty<=0:
            raise ValueError("invalid sized position")
        self.cash-=gross+fee
        selected=names(mask)
        self.positions[code]=Position(code,d,day,selected[0],selected,qty,p,float(q["raw_open"][day]),gross,fee,p)
        self.events.append(dict(op="BUY",code=code,day=day,phase="open",price=p,qty=qty,gross=gross,fee=fee,
                                cash_after=self.cash,signal=d,target_notional=nav/SLOTS,mask=mask))
        self.counter["buy_executions"]+=1

    def reason_at_close(self,c,day):
        p=self.positions[c]
        age=day-p.signal
        q=self.quotes[c]
        active=q["active"][day] and isfinite(q["close"][day])
        if self.kind==2 and age<=self.horizon:
            s,y=(int(q["facts"][name][day]) for name in ("s1","yellow_below"))
            if not active and (s!=2 or y!=2):
                raise ValueError("nonobservable quote has a frozen exit trigger")
            p.below_yellow=p.below_yellow+1 if active and y==1 else 0
            self.counter["yellow_unknown_sessions"]+=y==2 or not active
            self.counter["s1_unknown_sessions"]+=s==2 or not active
            if active and s==1:
                self.counter["simultaneous_S1_Y"]+=p.below_yellow>=2
                return "S1_ESCAPE"
            if p.below_yellow>=2:
                return "YELLOW_TWO_CLOSES"
        elif self.kind==3 and age<=self.horizon:
            if active:
                if isfinite(q["prior_low"][day]) and q["close"][day]<q["prior_low"][day]:
                    self.counter["simultaneous_R4_BREAK_DAY3"]+=age==3 and q["close"][day]<=p.entry_price
                    return "R4_BREAK_PREV_LOW"
                if age==3 and q["close"][day]<=p.entry_price:
                    return "R4_DAY3_NONPROFIT"
            else:
                self.counter["r4_unobservable_close_sessions"]+=1
        return None

    def settle_close(self,day):
        for c in sorted(tuple(self.positions)):
            p=self.positions[c]
            if p.pending is not None:
                if p.pending.kind=="close" and p.pending.due<=day:
                    self.sell(c,day,"close")
                continue
            reason=self.reason_at_close(c,day)
            if reason:
                self.queue(c,day,"open",reason,day+1)
            elif day==p.signal+self.horizon:
                self.queue(c,day,"close","NOMINAL_EXPIRY_CLOSE",day)
                self.sell(c,day,"close")
            elif day>p.signal+self.horizon:
                raise ValueError("expired position without pending order")

    def step(self,day):
        event_idx=len(self.events)
        for c in sorted(tuple(self.positions)):
            p=self.positions[c]
            if p.pending is not None and p.pending.kind=="open" and p.pending.due<=day:
                self.sell(c,day,"open")
        opening_nav=self.opening_mark_nav(day)
        if any(p.pending and p.pending.reason=="R2_HIGH_FORCE_EXIT" for p in self.positions.values()) and self.last_orders:
            raise ValueError("buy orders crossed a still-pending R2 forced exit")
        self.counter["open_list_orders_attempted"]+=len(self.last_orders)
        for c in self.last_orders:
            self.buy(c,day,opening_nav)
        self.settle_close(day)
        high=self.breadth[day]>=.554590
        if high:
            self.counter["HIGH_dates"]+=1
            for c,p in self.positions.items():
                if p.pending is None or p.pending.reason!="R2_HIGH_FORCE_EXIT":
                    self.queue(c,day,"open","R2_HIGH_FORCE_EXIT",day+1)
        after_force=any(p.pending and p.pending.reason=="R2_HIGH_FORCE_EXIT" for p in self.positions.values())
        for c,p in self.positions.items():
            q=self.quotes[c]
            if q["active"][day] and isfinite(q["close"][day]) and q["close"][day]>0:
                p.mark=float(q["close"][day])
        self.last_orders=([] if high or after_force else
                          [a for a in self.candidates[day] if a[1] not in self.positions][:SLOTS-len(self.positions)])
        if after_force:
            self.counter["forced_exposure_dates"]+=1
        self.counter["signals_frozen_orders"]+=len(self.last_orders)
        valuation=fsum(p.shares*p.mark for p in self.positions.values())
        profit_unclosed=fsum(p.shares*p.mark-p.invested-p.buy_fee for p in self.positions.values())
        nav=self.cash+valuation
        discrepancy=max(abs(nav-(INITIAL+self.realized_cumulative+profit_unclosed)),
                        abs(nav-self.cash-valuation))
        self.worst_identity=max(self.worst_identity,discrepancy)
        if not self.cash>=0 or not isfinite(nav) or len(self.positions)>SLOTS or discrepancy>=1e-6:
            raise ValueError("daily account accounting invariant failed")
        snapshot={c:dict(qty=p.shares,mark=p.mark,entry=p.entry_price,signal=p.signal,bought=p.bought,
                         basis=p.invested+p.buy_fee,below_yellow=p.below_yellow,
                         pending=(dict(reason=p.pending.reason,due=p.pending.due,phase=p.pending.kind,observed=p.pending.observed)
                                  if p.pending else None)) for c,p in self.positions.items()}
        self.daily.append(dict(idx=day,date=self.dates[day],cash=self.cash,position_value=valuation,NAV=nav,positions=snapshot,
                               target_opening_NAV=opening_nav,book_error=discrepancy,
                               portfolio_upper_limit_locks=after_force,high=high,
                               orders_for_next_open=self.last_orders,events_begin=event_idx,events_end=len(self.events)))

    def run(self):
        for d in range(len(self.dates)):
            self.step(d)
        return self
