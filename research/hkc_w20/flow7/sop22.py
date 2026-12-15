"""HKC shadow-only, T-1 close. Does not change the frozen R06 signal."""
import numpy as np
import pandas as pd
import funnel


def liquid(adv20,adv5,close,stock):
    return bool(stock and close>=1 and max(adv20 or 0,adv5 or 0)>=30_000_000)


def b2(o,c,v):
    return bool(len(v)>=7 and v[-2]>=1.68*v[-7:-2].mean() and v[-2]>=v[-7:-2].max()
                and 0<v[-1]<v[-2] and c[-1]>o[-1] and c[-1]>=c[-2]*1.04)


def low_setup(b):
    o,h,l,c,v,_=b
    n=len(c)
    span=min(n,120)
    level=(c[-1]-l[-span:].min())/max(.00001,h[-span:].max()-l[-span:].min())
    a=pd.Series(c).ewm(span=10,adjust=False).mean().ewm(span=10,adjust=False).mean().iloc[-1]
    baseline=(sum(c[-k:].mean() for k in (14,28,57,114))/4 if n>=114
              else c[-60:].mean() if n>=60 else c[-20:].mean())
    vol=v[-1]/v[-6:-1].mean()
    p=funnel.pattern(b,np.ones(n,dtype=bool))
    up=c[-5:]>o[-5:]
    wave=up.sum()>=4 and 1.2<=p['vol5']<=3.5 and v[-5:][up].sum()>v[-5:][~up].sum() and max(c[-5:]/c[-6:-1])<=1.10
    reversal=p['lower_wick'] or p['spring'] or (c[-1]>o[-1] and c[-2]<o[-2] and o[-1]<=c[-2] and c[-1]>=o[-2] and v[-1]>v[-2])
    start=level<=.35 and vol>1 and c[-1]>=min(a,c[-10:].mean()) and (wave or reversal or c[-1]>o[-1])
    return bool(start),float(level),float(baseline),bool(wave),bool(reversal)


def features(b,idx,quote):
    old=funnel.features(b,idx,quote)
    n=old['depth']
    if n<30:return dict(old,shadow_tags=[],proxy='INSUFFICIENT')
    b=b[:,-n:]
    o,h,l,c,v,a=b
    low,level,base,wave,rev=low_setup(b)
    recent=1 if low else 0
    if low and n>30 and low_setup(b[:,:-1])[0]:
        recent=3 if n>31 and low_setup(b[:,:-2])[0] else 2
    tags=[]
    if b2(o,c,v):tags.append('B2')
    if low and recent<=2:tags.append('LOW_START')
    if n>=114:
        trend=old['trend']
    else:
        gains=c[1:]/c[:-1]-1
        impulse=any(gains[k]>=.02 and v[k]>=1.45*v[k-5:k].mean() and l[k:].min()>=l[k] for k in range(-13,-1))
        touch=any(abs(l[-1]/x-1)<=.02 and c[-1]>=x for x in (old['white'],base))
        trend=old['white']>=base and impulse and touch and v[-1]<=min(v[-3:]) and old['volume_ratio']<1
    if trend and old['J']<=80 and c[-1]<=1.15*base:tags.append('TREND')
    return dict(old,shadow_tags=tags,position_pct=round(level*100,5),position_days=min(n,120),
                proxy='Y114' if n>=114 else 'MA60' if n>=60 else 'MA20',
                proxy_value=base,shadow_wave=wave,shadow_reversal=rev,shadow_age=recent)


def decorate(screen,codes,cube,idx,sep):
    mapping={c:i for i,c in enumerate(codes)}
    for item in screen['rows']:
        k=item['code']
        item.update(is_stock=k in mapping,shadow_tags=[],adv5=None)
        if k not in mapping:continue
        b=cube[:,:,mapping[k]]
        a=b[5,-5:]
        if np.isfinite(a).all() and min(a)>0:item['adv5']=float(a.mean())
        item.update(features(b,idx,sep.get(k)))
    return screen


def choices(screen,titles,rx):
    import re
    positives={c for r in titles if re.search(rx,r['title']) for c in r['members']}
    kept=[]
    for row in screen['rows']:
        x=dict(row)
        if not liquid(x.get('adv20'),x.get('adv5'),x.get('close') or 0,x.get('is_stock')):continue
        if x.get('s1') or 'S1' in x.get('reasons',[]):continue
        tags=x['shadow_tags']
        positive=x['code'][3:] in positives
        if not (tags or positive):continue
        x.update(liquid=True,reasons=[],signal='LOW' if 'LOW_START' in tags or not tags else 'TREND',
                 positive_only=not tags,pos_52w_pct=None)
        kept.append(x)
    return sorted(kept,key=lambda x:(x['code'][3:] not in positives,x['rank'])),sum(x.get('depth',0)<252 for x in kept)
