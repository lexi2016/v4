"""HK-only independent recurrences plus chart formula branch comparison."""
import numpy as np
import pandas as pd

def reference(o,h,l,c,v):
    def lag(z,k=1):return np.r_[np.full(k,np.nan),z[:-k]]
    def rol(z,k,f='mean'):return getattr(pd.Series(z).rolling(k),f)().to_numpy()
    def ema(x,a):
        result=x.copy()
        for i in range(1,len(x)):result[i]=a*x[i]+(1-a)*result[i-1]
        return result
    w=ema(ema(c,2/11),2/11)
    y=np.array([np.nan if i<113 else sum(sum(c[i+1-k:i+1])/k for k in (14,28,57,114))/4 for i in range(len(c))])
    m=rol(c,5);m20=rol(c,20);m60=rol(c,60)
    lo=rol(l,9,'min')
    rsv=100*(c-lo)/np.maximum(rol(h,9,'max')-lo,.01)
    # Compatible neutral seed; original terminal initialization is not certified.
    k=ema(np.r_[50.,rsv[8:]],1/3)
    d=ema(k,1/3)
    j=np.r_[np.full(8,np.nan),3*k[1:]-2*d[1:]]
    v5=rol(v,5);vr=v/np.maximum(1,v5);vp=v/np.maximum(1,lag(v))
    gain=c/lag(c)-1
    span=np.maximum(h-l,.01);body=np.abs(c-o);up=h-np.maximum(o,c);dn=np.minimum(c,o)-l
    yang=(c>o)|((c==o)&(gain>0))
    violent=(gain>=.06)&(body/span>=.65)&((vr>=1.5)|(vp>=1.6))
    breakout=yang&(gain>=.032)&(body/span>=.55)&((vr>=1.35)|(vp>=1.5))&(
        (c>lag(rol(h,20,'max')))|((c>lag(rol(c,15,'max')))&(c>y)))
    loc=(l<=rol(l,7,'min')*1.03)|(l<=y*1.02)|(l<=m20*1.02)
    pin=loc&(dn>=1.8*body)&(dn/span>=.52)&((h-l)/lag(c)>=.032)&(c>=l+.6*span)&(vr>=1.1)
    engulf=loc&(lag(c)<lag(o))&yang&(gain>=.03)&(c>=lag(o))&(o<=lag(c)*1.005)&((vp>=1.25)|(vr>=1.25))
    sup=np.minimum(y,m20);prior=lag(rol(l,10,'min'))
    rev=pin|engulf|((l<sup*.992)&(c>sup)&yang&(gain>=.02)&(vr>=1.15))|((l<prior)&(c>prior)&yang&(gain>=.022))
    near=(l<=w*1.03)|(l<=y*1.04)|(l<=m20*1.03)|(l<=m60*1.04)|(l<=rol(l,15,'min')*1.08)
    pile=(rol(yang&(v>lag(v)),3,'sum')>=2)&(vr>=1.35)
    fund=yang&(gain>=.02)&(c>=l+.55*span)&near&((vp>=1.68)|((vr>=1.45)&(v==rol(v,5,'max')))|pile)
    anykey=fund|violent|rev|breakout
    last=np.maximum.accumulate(np.where(anykey,np.arange(len(c)),-1000))
    age=np.arange(len(c))-last
    a=np.maximum(0,last)
    mid=(c[a]+o[a])/2
    low=np.array([min(l[z+1:i+1]) if 0<=z<i else np.nan for i,z in enumerate(last)])
    trend=(w>=y)|((c>y)&(w>=lag(w)))
    shrink=(vp<=.82)|(v<=v[a]*.58)|((vr<=.75)&(v==rol(v,3,'min')))
    small=(gain>=-.028)&(gain<=.022)&(body/span<=.65)&(c>=l+span*.3)
    touch=(l<=w*1.025)|(l<=y*1.025)|(l<=mid*1.025)|(l<=m*1.015)
    b1=(age>=1)&(age<=12)&(low>=l[a]*.985)&trend&shrink&small&(j<=38)&touch
    sb=b1&(j<=13)
    b3=(age>=1)&(age<=6)&(w>y)&(w>lag(w))&(m>=w*.99)&(l>=mid*.98)&(c>=w*.995)&(l<=m*1.02)&(v<=v[a]*.65)&(vr<=.85)&(gain>=-.025)&(gain<=.028)&~b1
    pos=yang&(gain>=.04)&(up<=body*.45)
    b2=((rol(b1|b3,5,'sum')>=1)&pos&(vp>=1.2)&(lag(j)<55)&(c>lag(h)))|((lag(violent|fund,2)==1)&(lag(vp)<.75)&pos&(vp>=1.3))|((lag(l)<=lag(y)*1.015)&(w>=y*.98)&pos&(vp>=1.3))
    s1=(h==rol(h,20,'max'))&((c<o)|(up>body*1.2))&(vr>=2.8)&(v==rol(v,20,'max'))
    return dict(white=w,yellow=y,j=j,fund=fund,reverse=rev,violent=violent,breakout=breakout,
                super_b1=sb&(lag(sb)==0),b1=b1&~sb&(lag(b1)==0),b2=b2&(lag(b2)==0),b3=b3&(lag(b3)==0),s1=s1)

def compare(bars,rules):
    old=rules.calculate(bars)
    new=reference(*bars)
    results=[]
    for key,arr in new.items():
        if key in ('white','yellow','j'):
            mask=np.isfinite(arr)&np.isfinite(old[key])
            delta=abs(arr[mask]-old[key][mask])
            results.append([key,int(mask.sum()),int(sum(delta>1e-8)),float(max(delta,default=0))])
        else:
            results.append([key,len(arr[113:]),int(np.sum(arr[113:]!=old[key][113:])),None])
    return old,new,results
