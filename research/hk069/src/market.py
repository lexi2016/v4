"""Trade-date costs. Price ticks in mills, cash ledgers in HKD cents."""
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING
from functools import lru_cache
from math import isfinite
D=Decimal
def cents(x):
    return int((D(str(x))*100).to_integral_value(rounding=ROUND_HALF_UP))
def gross(qty,px):
    return cents(D(int(qty))*D(str(px)))
@lru_cache(maxsize=40000)
def charges(day,value,fee):
    if fee=='STRESS':
        return (0,0,0,0,0,0,0,int((D(value)*D('0.001127')).to_integral_value(ROUND_HALF_UP)))
    assert '2018-01-01'<=day<='2025-12-31' and fee=='HIST'
    rate='0.0013' if '2021-08-01'<=day<'2023-11-17' else '0.001'
    stamp=100*int((D(value)*D(rate)/100).to_integral_value(ROUND_CEILING))
    levy=lambda r:int((D(value)*D(r)).to_integral_value(ROUND_HALF_UP))
    sfc=levy('0.000027')
    af=levy('0.0000015') if day>='2022-01-01' else 0
    trade=levy('0.0000565' if day>='2023-01-01' else '0.00005')
    tariff=50 if day<'2023-01-01' else 0
    sett=levy('0.000042') if day>='2025-06-30' else max(200,min(10000,levy('0.00002')))
    commission=max(1500,levy('0.0003'))
    return (stamp,sfc,af,trade,tariff,sett,commission,0)

def holding_fee(mv,n,fee):
    return ((int(mv)*8+36500000-1)//36500000)*n if fee=='HIST' else 0

def phase(day,fee):
    # Same historically effective spread table for both fee regimes.
    return int(day>='2025-08-04')
def step(m,p):
    for hi,tick in ((250,1),(500,5),(10000,10),(20000,10 if p else 20),
        (50000,20 if p else 50),(100000,50),(200000,100),(500000,200),
        (1000000,500),(2000000,1000),(5000000,2000),(9995001,5000)):
        if m<hi:return tick
    raise ValueError('price out of range')
def slide(px,ticks,day,fee):
    if not isfinite(px) or not .01<=px<=9995:return None
    m=round(px*1000)
    p=phase(day,fee)
    if abs(px*1000-m)>1e-6 or m%step(m,p):return None
    for _ in range(abs(ticks)):
        m+=step(m,p) if ticks>0 else -step(m-1,p)
        if not 10<=m<=9995000:return None
    return m/1000


UNIT=100
def floor_tick(raw,date,fee):
    if not isfinite(raw) or not .01<=raw<=9995:return None
    n=int(raw*1000+1e-7)
    q=step(n,phase(date,fee))
    return (n//q*q)/1000

def price_cap(s,close,day,fee,e,donor=False):
    g,z,_=s.profile(donor)
    if g is None:return None
    d=min(.5,max(0.,.25+.30*(g-.5)-.20*(z-.5))) if e else .25
    return floor_tick(min(close*(1+d*s.a),1.05*s.close,.92*s.high),day,fee)

def width(s,x,donor=False):
    b=s.profile(donor)[2]
    if b is None:return None
    return min(.12,max(.04,s.a+b if x else 2*s.a))

def preallocate(budget,price,day,ticks,fee):
    if price is None:return 0,0,None
    limit=slide(price,ticks,day,fee)
    if limit is None:return 0,0,None
    n=int(budget*10//(round(limit*1000)*UNIT))
    while n>=1:
        value=gross(n*UNIT,limit)
        cost=value+sum(charges(day,value,fee))
        if cost<=budget:return n*UNIT,cost,limit
        n-=1
    return 0,0,limit

def screen(op,previous,permission,minimum,cap,day,fee,ticks,qty,reserve):
    if not isfinite(op) or op<=0:return 'UNKNOWN','NO_OPEN',None
    band='OVER' if op>cap+1e-9 else ('LOW' if op<previous else ('FLAT' if op==previous else 'MICRO_UP'))
    if not permission:return band,'PERMISSION',None
    if slide(op,0,day,'HIST') is None:return band,'OFF_TICK',None
    if op<minimum-1e-9 or op<=.70*previous+1e-9:return band,'SUPPORT',None
    if band=='OVER':return band,'OVER_LIMIT',None
    px=slide(op,ticks,day,fee)
    if px is None:return band,'NO_TICK',None
    v=gross(qty,px)
    if v+sum(charges(day,v,fee))>reserve:return band,'BUDGET',None
    return band,'BUY',px

def stress_mark(value,days):
    return value if days<5 else (value*75//100 if days<20 else (value//2 if days<60 else 0))
