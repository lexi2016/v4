"""Eight fixed selection arms. Outcome quotes never enter the D rank."""
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import accounts109r as old
from market113 import lag

ARMS=("B1_F1_SHORT","B2_F2_SHORT","B3_F3_SHORT","B4_F4_SHORT",
      "U1_OICS_RESONANCE","U2_VES_IGNITION","U3_PULLBACK_REBOUND","U4_PANIC_EXHAUSTION")


def frozen_candidates(t,px,facts,core,breadth,l2):
    plan,f3,f4,promoted,notes=old.plans(px,facts,core,breadth,l2)
    _,f1=old.signed.raw_signed_pool(old.ALIASES["F1"],plan,px,facts,breadth,promoted)
    _,f2=old.signed.raw_signed_pool(old.ALIASES["F2"],plan,px,facts,breadth,promoted)
    result={}
    for arm,batch in zip(ARMS,(f1,f2,f3,f4)):
        result[arm]={d:(np.array([t.ids[c] for _,c,*_ in rows],dtype=np.int32),
                          -1.-np.arange(len(rows),dtype=float)) for d,rows in enumerate(batch)
                      if rows and t.dates[d]>=20190102}
    return result,notes


def running(x,w):
    valid=np.isfinite(x)
    counts=np.pad(np.cumsum(valid,axis=1,dtype=np.int32),((0,0),(1,0)))
    accum=np.pad(np.cumsum(np.where(valid,x,0.),axis=1),((0,0),(1,0)))
    good=counts[:,w:]-counts[:,:-w]==w
    paired=np.where(good,accum[:,w:]-accum[:,:-w],np.nan)
    return np.pad(paired,((0,0),(w-1,0)),constant_values=np.nan)


def zscore(x):
    n=np.isfinite(x).sum(axis=0)
    total=np.nansum(x,axis=0)
    mean=np.divide(total,n,out=np.zeros_like(total),where=n>0)
    delta=x-mean
    ss=np.nansum(delta*delta,axis=0)
    s=np.sqrt(np.divide(ss,n,out=np.zeros_like(total),where=n>0))
    return np.divide(delta,s,out=np.where(np.isfinite(x),0.,np.nan),where=(s>0))


def cross_gate(x,fraction,*,low=False):
    output=np.zeros(x.shape,bool)
    for d in range(x.shape[1]):
        v=x[:,d]
        values=v[np.isfinite(v)]
        if not len(values):
            continue
        k=int(np.ceil(fraction*len(values)))
        pos=k-1 if low else len(values)-k
        cutoff=np.partition(values,pos)[pos]
        output[:,d]=v<=cutoff if low else v>=cutoff
    return output


def volume_percentile(vol):
    pct=np.full(vol.shape,np.nan)
    for j in range(60,vol.shape[1]):
        v=vol[:,j-60:j]
        key=v[:,-1,None]
        complete=np.isfinite(v).all(axis=1)
        pct[complete,j]=((v<key).sum(axis=1)+.5*(v==key).sum(axis=1))[complete]/60.
    return pct


def ordered(t,mask,score):
    out={}
    for d in np.flatnonzero((t.dates>=20190102)&mask.any(axis=0)):
        x=np.flatnonzero(mask[:,d]&np.isfinite(score[:,d]))
        if len(x):
            ids=x[np.lexsort((x,-score[x,d]))]
            out[int(d)]=(ids,score[ids,d])
    return out


def new_candidates(t):
    previous_close=lag(t.cl,1)
    previous_amt=lag(running(t.amount,20)/20,1)
    with np.errstate(invalid="ignore",divide="ignore"):
        height=np.maximum(t.hi-t.low,1e-6)
        clv=(t.cl-t.low)/height
        shadow=(np.minimum(t.op,t.cl)-t.low)/height
        bullish=t.cl>t.op
        ratio=t.amount/previous_amt
        base=(t.age>=60)&(t.amount>=5e7)&~cross_gate(running(t.amount,20)/20,.10,low=True)&(
             np.isfinite(previous_amt))
        oics=running(np.log(t.op/previous_close)-np.log(t.cl/t.op),20)
        s1=base&cross_gate(oics,.15)&bullish&(clv>=.60)&(ratio>=1.2)&(ratio<=3.5)&t.not_limit
        signals={ARMS[4]:ordered(t,s1,zscore(oics)+.5*zscore(ratio))}
        # Volatility percentile at D-1, complete rolling log returns only.
        logret=np.log1p(t.ret)
        mean=running(logret,20)/20.
        vol=np.sqrt(np.maximum(0.,running(logret*logret,20)/20.-mean*mean))
        pct=volume_percentile(vol)
        high=np.pad(sliding_window_view(t.cl,20,axis=1).max(axis=2)[:,:-1],((0,0),(20,0)),
                    constant_values=np.nan)
        breakout=t.cl/high-1.
        s2=base&(pct<=.30)&(breakout>0)&(ratio>=1.5)&bullish&t.not_limit
        signals[ARMS[5]]=ordered(t,s2,zscore(breakout)+.5*zscore(ratio)-.5*zscore(pct))
        # A broad 28-session search and 1–3 session pullback leave ages
        # 1,2,3. Keep the newest structurally valid ignition/pullback pair.
        ign=bullish&(t.ret>0)&cross_gate(t.ret,.10)&(ratio>=1.8)
        inside=np.zeros(ign.shape,bool)
        strength=np.full(t.ret.shape,np.nan)
        pull=np.full(t.ret.shape,np.nan)
        for j in range(min(28,3),0,-1):
            trigger=np.pad(ign[:,:-j],((0,0),(j,0)),constant_values=False)
            shrink=t.amount/lag(t.amount,j)
            pair=trigger&(shrink<=.65)&(t.low>=lag(t.low,j))
            strength[pair]=lag(t.ret,j)[pair]
            pull[pair]=shrink[pair]
            inside|=pair
        s3=base&inside&((clv>=.55)|bullish)
        signals[ARMS[6]]=ordered(t,s3,zscore(strength)-.5*zscore(pull))
        five=np.expm1(running(logret,5))
        deviation=t.cl/(running(t.cl,20)/20.)-1.
        s4=base&cross_gate(five,.10,low=True)&(five<=-.08)&(deviation<=-.10)&(
            (shadow>=.35)|bullish)&(running(t.amount,5)/5>=8e7)
        signals[ARMS[7]]=ordered(t,s4,-zscore(five)+.5*zscore(shadow))
    return signals
