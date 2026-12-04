"""The six prespecified T-close selectors and their same-clock eligibility slices."""
import numpy as np
from scipy.stats import rankdata
import accounts109r as old
import signals115 as act115

ARMS=("B2_EX_STAR","M1_TOW","M2_SHORT_FIP","M3_SQUEEZE_ANCHOR","M4_POST_LU_ABSORB","M5_WLS_RESILIENCE")
SKIP="M6_SHORT_CGO"


def lag(x,k=1):
    out=np.full(x.shape,np.nan,dtype=float)
    if k<x.shape[1]:
        out[:,k:]=x[:,:-k]
    return out


def roll_sum(x,w):
    n=x.shape[1]
    out=np.full(x.shape,np.nan,dtype=float)
    if w>n:
        return out
    have=np.isfinite(x)
    v=np.pad(np.cumsum(np.where(have,x,0.),axis=1,dtype=float),((0,0),(1,0)))
    count=np.pad(np.cumsum(have,axis=1,dtype=np.int32),((0,0),(1,0)))
    out[:,w-1:]=np.where(count[:,w:]-count[:,:-w]==w,v[:,w:]-v[:,:-w],np.nan)
    return out


def mean(x,w):
    return roll_sum(x,w)/w


def extreme(x,w,kind):
    k,n=x.shape
    out=np.full(x.shape,np.nan,dtype=float)
    if w>n:
        return out
    if kind=="max":
        fun,neutral=np.maximum,-np.inf
    else:
        fun,neutral=np.minimum,np.inf
    good=np.isfinite(x)
    v=np.pad(np.where(good,x,neutral),((0,0),(0,(-n)%w)),constant_values=neutral).reshape(k,-1,w)
    forward=fun.accumulate(v,axis=2).reshape(k,-1)
    reverse=fun.accumulate(v[:,:,::-1],axis=2)[:,:,::-1].reshape(k,-1)
    cum=np.pad(np.cumsum(good,axis=1,dtype=np.int32),((0,0),(1,0)))
    values=fun(reverse[:,:n-w+1],forward[:,w-1:n])
    out[:,w-1:]=np.where(cum[:,w:]-cum[:,:-w]==w,values,np.nan)
    return out


def source_b2(t,px,facts,core,breadth,l2):
    # Exact ACT113/114/115 raw selection and order, with ACT117's signal clock.
    # source113.frozen_candidates hardcodes a 2019 output floor; never use it for this task.
    plan,_,_,promoted,notes=old.plans(px,facts,core,breadth,l2)
    _,qualified=old.signed.raw_signed_pool(old.ALIASES["F2"],plan,px,facts,breadth,promoted)
    return {d:np.array([t.ids[c] for _,c,*_ in rows],dtype=np.int32)
            for d,rows in enumerate(qualified) if rows},notes


def base_groups(t):
    valid=t.valid&(t.age>=60)&~t.locked_down&~t.unknown_one_limit&(t.board[:,None]!=4)
    selected=valid&np.isin(t.board,[0,1,3])[:,None]
    cash=mean(t.amount,20)>=150_000_000
    return {
        "AMOUNT_150M":(valid&cash,selected&cash),
        "NO_AMOUNT":(valid,selected),
    }


def snap_ratio(values,*edges):
    out=np.array(values,dtype=float,copy=True)
    for edge in edges:
        out[np.abs(out-edge)<=4*np.spacing(edge)]=edge
    return out


def anchor_break(close,previous_10_high,anchor_60):
    return (snap_ratio(previous_10_high/anchor_60,1.)<1.)&(snap_ratio(close/anchor_60,1.)>1.)


def features(t):
    c,o,h,l,v=t.cl,t.op,t.hi,t.low,t.volume
    prev=lag(c)
    with np.errstate(divide="ignore",invalid="ignore"):
        daily=snap_ratio(c/prev,1.,1.05,1.07)
        ret=daily-1.
        on=snap_ratio(o/prev,1.)
        intra=snap_ratio(c/o,.96,1.)
        tr=np.maximum.reduce((h-l,np.abs(h-prev),np.abs(l-prev)))
        v20=mean(v,20)
        vr=snap_ratio(v/lag(v20),.8,1.5,2.5,3.5,4.5)
        vr5=snap_ratio(mean(v,5)/v20,2.)
        atr20=mean(tr,20)
        tow=roll_sum(np.where(np.isfinite(on)&np.isfinite(intra),(on>1.)&(intra<1.),np.nan),20)
        m1=(60.*tow-roll_sum(lag(tow,20),60))/1200.
        newlow=snap_ratio(c/lag(extreme(c,10,"min")),1.)
        m1_veto=(vr5>2.)&(newlow<1.)
        m1_known=np.isfinite(vr5)&np.isfinite(newlow)
        r20=snap_ratio(c/lag(c,20),1.)-1.
        r20[np.isnan(roll_sum(ret,20))]=np.nan
        positive=roll_sum(np.where(np.isfinite(daily),daily>1.,np.nan),20)
        negative=roll_sum(np.where(np.isfinite(daily),daily<1.,np.nan),20)
        identity=np.sign(r20)*(negative-positive)/20.
        cv=np.sqrt(np.maximum(mean(v*v,20)-v20*v20,0.))/v20
        m2=(r20>0)&(positive>=13)&(identity<=-.30)&(extreme(daily,20,"max")<=1.07)&(daily<=1.05)&np.isfinite(cv)
        newest=lag(extreme(c,60,"max"))
        prior10=lag(extreme(c,10,"max"))
        atr_ratio=snap_ratio(lag(mean(tr,5)/mean(tr,60)),.75)
        box=snap_ratio(lag(extreme(h,10,"max")/extreme(l,10,"min")),1.12)
        m3=anchor_break(c,prior10,newest)&(intra>1.)&~t.locked_up&((atr_ratio<=.75)|(box<=1.12))&(vr>=1.5)&(vr<=4.5)
        strength=c/newest-1.
        exact=np.where(t.limit_known&t.valid,t.lu_close_exact,np.nan)
        avoid_chain=np.where(np.isfinite(exact)&np.isfinite(lag(exact)),(exact==1)&(lag(exact)==1),np.nan)
        chain=lag(roll_sum(avoid_chain,9))
        anchor=t.lu_touch&(h>l)&(intra>1.)&(chain==0)&(lag(exact)==0)
        confirm=np.isfinite(vr)&np.isfinite(intra)&~((vr>2.5)&(intra<.96))
        midpoint=(o+c)/2.
        m4=np.full(c.shape,np.nan)
        for back in (3,2):
            middle=lag(midpoint,back)
            relative=snap_ratio(c/middle,1.)
            eligible=(lag(anchor,back)==1)&(lag(confirm,back-1)==1)&(relative>=1.)&(v<lag(v,back-1))
            m4[eligible]=relative[eligible]-1.
        m5=(c-l-h+np.maximum(o,c))/atr20
        r5=snap_ratio(c/lag(c,5),.85)
        r5[np.isnan(roll_sum(ret,5))]=np.nan
        m5_base=(vr>=.8)&(vr<=3.5)&(r5>.85)
    return dict(m1=m1,m1_allowed=~m1_veto&m1_known,r20=r20,id=identity,cv=cv,m2=m2,
        m3=m3,breakout=strength,moderation=-np.abs(vr-3.),m4=m4,m5=m5,ret=ret,m5_base=m5_base)


def quantile(v,p):
    valid=v[np.isfinite(v)]
    return float(np.quantile(valid,p,method="linear")) if len(valid) else np.nan


def rank(ids,s,tie=None):
    key=(ids,-s) if tie is None else (ids,tie,-s)
    return ids[np.lexsort(key)].astype(np.int32,copy=False)


def select(t,f,base_b2,groups,start):
    out={}
    for lane,(full,domain) in groups.items():
        plans={arm:{} for arm in ARMS}
        for d in range(start,t.n):
            effective=np.flatnonzero(domain[:,d])
            if not len(effective):
                continue
            old=base_b2.get(d)
            if old is not None:
                plans[ARMS[0]][d]=old[domain[old,d]]
            d_tow=f["m1"][effective,d]
            q=quantile(d_tow,.85)
            ids=effective[(d_tow>=q)&f["m1_allowed"][effective,d]]
            plans[ARMS[1]][d]=rank(ids,f["m1"][ids,d])
            r20=f["r20"][effective,d]
            lo,hi=quantile(r20,.50),quantile(r20,.95)
            ids=effective[(r20>=lo)&(r20<=hi)&f["m2"][effective,d]]
            plans[ARMS[2]][d]=rank(ids,-f["id"][ids,d],f["cv"][ids,d])
            ids=effective[f["m3"][effective,d]]
            if len(ids):
                score=(rankdata(f["breakout"][ids,d],method="average")+
                       rankdata(f["moderation"][ids,d],method="average"))/(2.*len(ids))
                plans[ARMS[3]][d]=rank(ids,score)
            v4=f["m4"][effective,d]
            ids=effective[np.isfinite(v4)]
            plans[ARMS[4]][d]=rank(ids,f["m4"][ids,d])
            v5=f["m5"][effective,d]
            q=quantile(v5,.90)
            median=quantile(f["ret"][full[:,d],d],.50)
            ids=effective[(v5>=q)&(f["ret"][effective,d]>median)&f["m5_base"][effective,d]]
            plans[ARMS[5]][d]=rank(ids,f["m5"][ids,d])
        out[lane]={arm:{d:ids for d,ids in by_day.items() if len(ids)} for arm,by_day in plans.items()}
    return out
