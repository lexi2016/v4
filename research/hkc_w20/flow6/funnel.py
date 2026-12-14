"""HK-only causal technical screen. No outcome/announcement imports."""
import sys,os,hashlib,json
from datetime import date,datetime,timedelta
from pathlib import Path
import pandas as pd
import numpy as np
if not __debug__:raise RuntimeError('checks required')
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'radar4'))
from scan import FIRST,LAST,radar
from review import repair
v5=radar.v5
HK=v5.HKT
def sha(data):return hashlib.sha256(data).hexdigest()
def now():return datetime.now(HK)
def dump(path,obj):
    raw=json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False).encode()
    with path.open('xb') as f:f.write(raw)
    return sha(raw)
def load(p):
    if p.is_symlink() or p.resolve()!=p:raise ValueError('untrusted path')
    return json.loads(p.read_bytes())
def window(day):
    if day.year!=2026 or day<date(2026,12,14):raise ValueError('outside HK 2026 research window')
    w=v5.window_for(day)
    if not w:return None
    from dataclasses import replace
    return replace(w,cutoff=w.cutoff.replace(minute=20))
def source(base,w):
    # The live rolling cache advances. Freeze a bounded projection, never a future row.
    import pyarrow.parquet as pq
    path=base/'eligibility.json'
    raw=path.read_bytes()
    assert sha(raw)=='1e91cd2d7b54c68233dc1cfb88de0e78669a0fdd7f85da86e279a1edda460867'
    roster=json.loads(raw)[0]
    codes=sorted('HK.'+c for c in roster)
    assert len(codes)==668 and not radar.CACHE.is_symlink()
    pf=pq.ParquetFile(radar.CACHE)
    col=pf.schema_arrow.names.index('date')
    for i in range(pf.num_row_groups):
        stats=pf.metadata.row_group(i).column(col).statistics
        if not (stats and stats.has_min_max and not stats.null_count and FIRST<=stats.min<=stats.max<='2026-12-31'):
            raise ValueError('unbounded cache')
    cols=['open','high','low','close','volume','amount_hkd']
    df=pq.read_table(radar.CACHE,columns=['date','code']+cols,filters=[
        ('date','>=',FIRST),('date','<=','2026-12-08'),('code','in',codes)]).to_pandas()
    days=sorted(df.date.unique())
    if days!=[str(t) for t in radar.sessions() if '2026-04-01'<=str(t)<='2026-12-08']:raise ValueError('calendar')
    if df.duplicated(['date','code']).any():raise ValueError('duplicate bar')
    pin=sha(pd.util.hash_pandas_object(df.sort_values(['date','code']),index=False).values.tobytes())
    if pin!='82953bbf640936d5b1448d5e0b5e1f1089d31f1c489abcfcc5bfdf20535fccf1':raise ValueError('historical projection drift')
    pins=dict(hk050_projection=pin,roster_seed=sha(raw))
    cube=np.stack([df.pivot(index='date',columns='code',values=k).reindex(index=days,columns=codes)
                   .to_numpy(dtype=np.float32) for k in cols])
    bars,_=radar.f.normalize_bars(cube)
    sep=radar.snapshot(date(2026,9,4),True,pins)
    assert pins['20260904.json']=='f25e1d0bc2f0c041d9cf245bb0c159c929fb37f8e9447de3442a88f56360826b'
    parts=[bars]
    current={}
    for d in radar.sessions():
        if not date(2026,12,8)<d<=w.previous:continue
        rows=radar.snapshot(d,False,pins)
        closes=radar.snapshot(d,True,pins)
        a=np.full((6,1,len(codes)),np.nan)
        current={}
        for j,k in enumerate(codes):
            if k not in rows or k not in closes:continue
            r,b=rows[k],closes[k]
            if r['close']!=b['close'] or abs(r['turnover']-b['amount'])>max(2,b['amount']*1e-6):continue
            a[:,0,j]=[r[x] for x in ('open','high','low','close','volume','turnover')]
            current[k]=b['name']
        if len(current)<.95*len(codes):raise ValueError('partial daily snapshot '+str(d))
        parts.append(radar.f.normalize_bars(a.astype(np.float32))[0])
    if len(current)<.95*len(codes):raise ValueError('insufficient D-1 receipts')
    return codes,np.concatenate(parts,axis=1),days.index('2026-09-04'),sep,pins,current

def osc(high,low,close):
    lo=pd.Series(low).rolling(9).min()
    hi=pd.Series(high).rolling(9).max()
    z=(100*(close-lo)/(hi-lo).clip(lower=.01)).iloc[8:]
    k=pd.Series([50.,*z]).ewm(alpha=1/3,adjust=False).mean()
    return float((3*k-2*k.ewm(alpha=1/3,adjust=False).mean()).iloc[-1])

def pattern(b,ok):
    o,h,l,c,v,a=b
    spans=h[-1]-l[-1]; body=abs(o[-1]-c[-1]);up=c[-1]>o[-1]
    prev=min(l[-6:-1]);lower=min(o[-1],c[-1])-l[-1]
    pos=(c[-1]-l[ok].min())/max(1e-9,h[ok].max()-l[ok].min())
    white=pd.Series(c).ewm(span=10,adjust=False).mean().ewm(span=10,adjust=False).mean().iloc[-1]
    yellow=sum(c[-k:].mean() for k in (14,28,57,114))/4 if len(c)>=114 else None
    vol=v[-1]/v[-6:-1].mean()
    wick=spans>0 and lower>=1.8*body and lower>=.52*spans and vol>=1
    spring=l[-1]<prev<c[-1] and (up or 2*c[-1]>=l[-1]+h[-1])
    engulf=up and c[-2]<o[-2] and o[-1]<=c[-2] and c[-1]>=o[-2] and v[-1]>v[-2]
    rev=pos<=.30 and (wick or spring or engulf)
    red=c[-5:]>o[-5:]; vv=v[-5:]
    ratio=vv.mean()/v[-25:-5].mean()
    gains=c[1:]/c[:-1]-1
    build=pos<=.30 and red.sum()>=4 and 1.2<=ratio<=3.5 and vv[red].sum()>vv[~red].sum() and max(gains[-5:])<=.10
    s1=not up and c[-1]<o[-1] and vol>=3.5 and v[-1]>=max(v[-20:])
    trend=False
    if yellow is not None:
        impulse=any(gains[k]>=.02 and v[k]>=1.45*v[k-5:k].mean() and min(l[k:])>=l[k] for k in range(-13,-1))
        touch=any(abs(l[-1]/x-1)<=.02 and c[-1]>=x for x in (white,yellow))
        trend=white>=yellow and impulse and touch and v[-1]<=min(v[-3:]) and vol<1
    return dict(lower_wick=bool(wick),spring=bool(spring),reversal=bool(rev),build=bool(build),trend=bool(trend),s1=bool(s1),range_proxy=float(pos),
                vol5=float(ratio),volume_ratio=float(vol),up5=int(red.sum()),prior_low=float(prev),
                yellow=float(yellow) if yellow is not None else None,white=float(white))
def features(b,idx,quote):
    o,h,l,c,v,a=b
    ok=np.isfinite(b).all(axis=0)&(l>0)&(v>0)&(a>0)&(h>=np.maximum(o,c))&(l<=np.minimum(o,c))
    use=ok.copy()
    if repair(b,idx,quote):use[idx]=True
    n=len(c) if use.all() else len(c)-1-int(np.where(~use)[0][-1])
    if n<27:return dict(depth=n,signal='NONE',reasons=['SHORT_HISTORY'])
    b=b[:,-n:]; ok=ok[-n:]
    f,prior,older=[pattern(b[:,:n-j],ok[:n-j]) for j in range(3)]
    low=lambda x:x['reversal'] or x['build']
    age=1+int(low(prior))+int(low(prior) and low(older)) if low(f) else 0
    signal='LOW' if age else 'TREND' if f['trend'] else 'NONE'
    j=osc(*b[1:4,-min(n,len(c)-idx-1):])
    reasons=[]
    if f['yellow'] is None:reasons.append('NO_114')
    elif c[-1]>1.15*f['yellow']:reasons.append('EXTENDED')
    if j>80:reasons.append('J80')
    if any(x['s1'] for x in [f,prior,older]):reasons.append('S1')
    if age>2:reasons.append('STALE')
    if signal=='NONE':reasons.append('NO_PATTERN')
    return dict(**f,signal=signal,J=j,age=age,depth=n,reasons=reasons)
def liquid(rank,amount,price):return rank<=150 and amount>=30000000 and price>=1

def screen(base,w,roster,universe_date):
    codes,cube,idx,sep,pins,current=source(base,w)
    members=set('HK.'+c for c in roster)
    if any(not k.startswith('HK.') for k in members):raise ValueError('market')
    result=[]
    for j,k in enumerate(codes):
        if k not in members:continue
        b=cube[:,:,j]
        a=b[5,-20:]
        adv=float(a.mean()) if np.isfinite(a).all() and min(a)>0 else 0.
        close=float(b[3,-1]) if np.isfinite(b[3,-1]) else None
        f=features(b,idx,sep.get(k))
        result.append(dict(code=k,name=current.get(k,''),adv20=adv or None,close=close,**f))
    for k in sorted(members-set(codes)):
        result.append(dict(code=k,name='',adv20=None,close=None,signal='NONE',reasons=['NO_HISTORY']))
    result.sort(key=lambda x:(-(x['adv20'] or 0),x['code']))
    selected=[]
    for i,r in enumerate(result,1):
        r.update(rank=i,liquid=liquid(i,r['adv20'] or 0,r['close'] or 0))
        if not r['liquid']:r['reasons'].insert(0,'LIQUIDITY')
        if r['reasons']:continue
        if len(selected)==35:r['reasons'].append('CAP35')
        else:selected.append(r['code'])
    return dict(day=str(w.target),previous=str(w.previous),start_date=FIRST,universe_date=universe_date,
        basis='HK_NATIVE_UNCERTIFIED',price_pins=pins,rows=result,selected=selected)
