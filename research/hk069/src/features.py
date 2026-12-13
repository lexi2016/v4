"""D0-only features, independent of subsequent path classification."""
import numpy as np
import pandas as pd

def lag(a,k=1):
    b=np.full(a.shape,np.nan)
    b[k:]=a[:-k]
    return b

def roll(a,w,f='median',min_n=None):
    return getattr(pd.DataFrame(a).rolling(w,min_periods=min_n),f)().to_numpy()

def ratio(x,y):
    return np.divide(x,y,out=np.full(x.shape,np.nan),where=y>0)

def prepare(q):
    o,h,l,c,v,a=q.o,q.h,q.l,q.c,q.v,q.a
    pc=lag(c)
    q.good=((l>0)&(l<=o)&(l<=c)&(h>=c)&(h>=o)&(v>0)&(a>0)&np.isfinite(o+h+l+c+v+a))
    q.ret=ratio(c,pc)-1
    q.jump=q.good&((np.abs(ratio(o,pc)-1)>=.30-1e-10)|(np.abs(q.ret)>=.30-1e-10))
    q.valid=q.good&~q.jump
    q.streak=np.zeros_like(q.good,dtype=np.int16)
    for k in range(len(c)):q.streak[k]=np.where(q.valid[k],q.streak[k-1]+1,0)
    q.safe_age=np.isfinite(q.age)&(q.age>=0)&~(((q.age>=150)&(q.age<=210))|((q.age>=335)&(q.age<=395)))
    q.adv=roll(lag(a),20)
    q.rng=ratio(h-l,pc)
    q.r20=roll(lag(q.rng),20)
    q.r60=roll(lag(q.rng),60)
    q.vr=ratio(v,roll(lag(v),20))
    q.loc=ratio(c-l,h-l)
    tr=np.maximum(pc,h)-np.minimum(pc,l)
    q.gap=ratio(np.abs(o-pc),tr)
    q.wick=ratio(h-l-np.abs(c-o),h-l)
    q.big=(np.abs(q.ret)>=q.r20).astype(float)
    q.cohort=(q.flags>0)&q.safe_age&(q.streak>=60)&(c>=2)&(q.adv>=20e6)
    return q

def pre_event(q):
    base=q.cohort&(q.streak>=115)&(q.r60>=.015)
    strength=ratio(q.c,roll(lag(q.h),100,'max'))
    floor=roll(lag(q.l),5,'min')
    line=roll(lag(q.c),8,'max')
    mask=(base&(strength>=.52)&(strength<=.90)&(q.c>line)&(q.loc>=.5)&
          (ratio(lag(q.c),lag(q.c,6))>=.90)&(q.ret<=.08000000001)&(q.c<=1.18*floor))
    # No future observation can participate in either selection or cooldown.
    last={}
    rows=[]
    for t,i in enumerate(q.si):
        for j in np.flatnonzero(mask[i]):
            if t-last.get(j,-20)<20:continue
            last[j]=t
            prev=slice(i-15,i)
            vr=q.vr[prev,j]
            location=q.loc[prev,j]
            red=q.c[prev,j]<q.o[prev,j]
            vol=q.v[prev,j]
            push=(vr>=1.5)&(location>=2/3)&(q.c[prev,j]>q.o[prev,j])
            test=(1-q.l[prev,j]/q.c[i-16:i-1,j]>=.5*q.r20[prev,j])&np.isfinite(location)
            rows.append([t,i,j,str(q.dates[t]),q.codes[j],int(q.flags[i,j]),int(q.age[i,j]),q.adv[i,j],
                q.r60[i,j],strength[i,j],q.c[i,j],line[i,j],int(push.sum()),
                int(test.sum()),location[test].mean() if test.any() else np.nan,
                np.median(vr[red]) if red.any() else np.nan,vol.max()/vol.sum(),q.vr[i,j]])
    df=pd.DataFrame(rows,columns='t day_id code_id d0 code channel_mask ipo_age adv20 range60 position ref_close line8 pushes tests recovery red_vr concentration d0_vr'.split())
    assert len(df)>0 and not df.duplicated(['d0','code']).any()
    assert (df.groupby('code').t.diff().dropna()>=20).all()
    return df
