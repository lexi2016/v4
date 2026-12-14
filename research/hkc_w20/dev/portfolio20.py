"""HK-069, integer cents. Signals run after marking; execution reads only the next open and permissions."""
from collections import defaultdict
from dataclasses import dataclass
import datetime
import numpy as np
import pandas as pd
from market import gross, charges, holding_fee, slide, UNIT
from data import OUT
from rules20 import exit_reason, multiplier, ARMS, month_end

START=100_000_000
CUSHION=10_000

@dataclass
class Lot:
    entry:int
    ch:int
    mark:float
    shares:int=0
    cost:int=0
    sale:int=0
    carry:int=0
    exit_at:int=-1
    why:str=''
    sell:int=0

def target(cash,close,date,ticks):
    px=slide(close,ticks,date,'HIST')
    if not px:return 0
    n=int(cash//gross(UNIT,px))*UNIT
    while n:
        v=gross(n,px)
        if v+sum(charges(date,v,'HIST'))<=cash:break
        n-=UNIT
    return n

def account(q,p0,bm,ticks,stop,log,*,monthly_plan=None):
    cash=nav=START
    pos={}; due=defaultdict(int); pending={}; blocked={}
    managed=monthly_plan is None and q.tag in ARMS
    completed=0
    history=[START]
    def record(k,*row):log[k].append((bm,ticks,*row))
    def request(t,j,n,ch):
        pending[j]=(t,n,ch)
    def sell_order(p,t,n,why):
        p.exit_at=t;p.sell=n;p.why=why
    def end_lot(j,p,t,status):
        pnl=p.sale-p.cost-p.carry
        record('positions',q.codes[j],p.entry,t,status,p.cost,p.sale,p.carry,pnl if status=='SETTLED' else None,
               0 if t>=0 else gross(p.shares,p.mark),p.why)
        return pnl
    for t in range(stop+1):
        i=q.si[t]; date=str(q.dates[t])
        cash+=due.pop(t,0)
        blocked={j:d for j,d in blocked.items() if d>t}
        def fill(j,n,px,side,issued,reason,ch):
            assert issued<t and n>0 and n%UNIT==0
            v=gross(n,px); tax=charges(date,v,'HIST')
            net=(v if side=='S' else -v)-sum(tax)
            record('fills',t,q.codes[j],side,issued,t+2 if side=='S' else t,n,q.o[i,j],px,v,*tax,net,reason,ch)
            return net
        for j,p in list(pos.items()):
            if not p.sell or not (int(q.sell[i,j])&p.ch):continue
            px=slide(q.o[i,j],-ticks,date,'HIST')
            if px is None:continue
            net=fill(j,p.sell,px,'S',p.exit_at,p.why,p.ch)
            due[t+2]+=net; blocked[j]=t+2
            p.sale+=net;p.shares-=p.sell;p.sell=0
            assert p.shares>=0
            if not p.shares:
                completed+=end_lot(j,p,t,'SETTLED' if t+2<=stop else 'UNSETTLED')
                del pos[j]
            else:
                p.why='';p.exit_at=-1
                if bm:blocked.pop(j,None)
        if monthly_plan is not None:
            opening_nav=cash+sum(due.values())+sum(
                gross(p.shares,q.o[i,j] if q.good[i,j] else p.mark) for j,p in pos.items())
        for j,(issued,n,ch) in pending.items():
            assert issued==t-1 and j not in blocked
            channel=ch&int(q.flags[i,j])
            px=slide(q.o[i,j],ticks,date,'HIST')
            if monthly_plan is not None and px is not None:
                held=pos[j].shares if j in pos else 0
                cap=target(opening_nav//8,px,date,0)
                n=min(n,max(0,cap-held),target(max(0,cash-CUSHION),px,date,0))
                if j not in pos and len(pos)>=10:n=0
            if not n:why='CAP_CASH_OR_SLOTS'
            elif not channel:why='PERMISSION'
            elif px is None:why='OPEN'
            else:
                v=gross(n,px)
                if v+sum(charges(date,v,'HIST'))>cash-CUSHION:why='CASH'
                else:
                    why='BUY'
                    cost=-fill(j,n,px,'B',issued,'MONTH' if bm==0 else 'S1',channel)
                    cash-=cost
                    if j not in pos:pos[j]=Lot(t,channel,q.o[i,j])
                    p=pos[j]
                    assert not p.sell and p.ch&channel and (not bm or p.shares==0)
                    p.ch&=channel;p.cost+=cost;p.shares+=n
            record('requests',issued,q.codes[j],n,why)
        pending={}
        marks={};pocket=0
        for j,p in pos.items():
            priced=bool(int(q.sell[i,j])&p.ch) and q.good[i,j] and slide(q.o[i,j],0,date,'HIST') is not None
            if priced:p.mark=q.c[i,j]
            mv=gross(p.shares,p.mark)
            if not priced:pocket+=mv
            marks[j]=mv
            if bm and not p.sell:
                why=exit_reason(q,p,t,i,j,priced)
                if why:sell_order(p,t,p.shares,why)
            p.frozen=int(not priced)
        mv=sum(marks.values())
        nights=(datetime.date.fromisoformat(str(q.dates[t+1]))-datetime.date.fromisoformat(date)).days if t<stop else 1
        carry=holding_fee(mv,nights,'HIST')
        left=carry
        for k,(j,v) in enumerate(marks.items()):
            part=left if k+1==len(marks) else carry*v//mv
            pos[j].carry+=part; left-=part
        cash-=carry;rec=sum(due.values());nav=cash+rec+mv
        residual=nav-START-completed-mv-sum(p.sale-p.cost-p.carry for p in pos.values())
        assert not residual and not left and cash>=0 and nav>0
        record('daily',t,date,cash,rec,mv,pocket,nav,carry,len(pos),residual)
        history.append(nav)
        scale=multiplier(history,q.tag) if managed else 1.
        remaining=sum(marks[j] for j,p in pos.items() if not p.sell)
        room=max(0,int(scale*nav)-remaining)
        if managed and t<stop and (q.tag!='MONTH' or month_end(q,t)):
            for j,p in pos.items():
                if p.sell:continue
                retain=p.shares
                why='VOL_CAP'
                if remaining>int(scale*nav):
                    retain=p.shares*int(scale*nav)//remaining//UNIT*UNIT
                if retain<p.shares:sell_order(p,t,p.shares-retain,why)
        for j,p in pos.items():
            record('marks',t,q.codes[j],p.shares,p.mark,p.frozen,-1,p.exit_at,p.sell)
        if bm:record('risk',t,scale,remaining,room)
        if t==stop:continue
        if bm==0 and ((monthly_plan is None and (t==0 or date[:7]!=q.dates[t+1][:7])) or
                      (monthly_plan is not None and t in monthly_plan)):
            ordered=monthly_plan[t] if monthly_plan is not None else sorted(np.flatnonzero(q.flags[i]))
            pool=set(ordered)
            budget=nav//10 if monthly_plan is not None else nav//len(pool)
            for j in [*ordered,*sorted(set(pos)-pool)]:
                p=pos.get(j); held=p.shares if p else 0
                ch=int(q.flags[i,j])
                if p:ch&=p.ch
                if j not in pool:n=0;state='REMOVED'
                elif not q.good[i,j]:n=held;state='NO_CLOSE'
                elif slide(q.c[i,j],0,date,'HIST') is None:n=held;state='OFF_TICK'
                else:
                    n=target(budget,q.c[i,j],date,ticks)
                    state='TARGET' if n else 'NO_UNIT'
                record('targets',t,q.codes[j],int(j in pool),budget,held,n,state)
                if p and n<held:sell_order(p,t,held-n,'MONTH')
                elif p:sell_order(p,-1,0,'')
                if n>held and ch and j not in blocked:request(t,j,n-held,ch)
        if bm:
            slots=10-len(pos)-len(blocked)
            assert slots>=0
            budget=int(nav*scale)//(4 if managed else 10)
            for s in q.orders.get(t,[]):
                if not s.s:continue
                j=q.index[s.code]
                if not scale:why='OFF'
                elif bm>=2 and p0[q.si[q.original[t,s.code]] if q.tag=='MONTH' else i,j] not in (0,1):why='P0'
                elif j in pos or j in blocked:why='BUSY'
                elif not slots:why='SLOTS'
                else:
                    allocated=min(budget,room) if managed else budget
                    n=target(allocated,s.close,date,ticks)
                    if n:
                        request(t,j,n,s.ch);slots-=1;room-=allocated;continue
                    why='NO_ROOM' if managed and room<budget else 'NO_UNIT'
                record('requests',t,s.code,0,why)
    for j,p in pos.items():end_lot(j,p,-1,'OPEN')

HEAD={'risk':'t multiplier nonexit room','daily':'t date cash rec mv pocket nav carry held residual',
      'marks':'t code shares mark frozen color issued selling',
      'fills':'t code side issued due shares op px gross stamp sfc af trade tariff settlement commission flat net reason channel',
      'requests':'t code shares reason','targets':'t code eligible budget held target state',
      'positions':'code entry end status cost sale carry pnl mv reason'}
