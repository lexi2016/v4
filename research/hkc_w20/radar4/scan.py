"""D-1 evidence only. No ranking labels or intraday inputs."""
if not __debug__:raise RuntimeError('checks require normal Python mode')
import hashlib,json,sys
from pathlib import Path
from datetime import date
import pandas as pd
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops'))
import radar

FIRST='2026-01-01'
LAST='2026-12-11'
def inputs(root,start_date,end_date):
    if (start_date,end_date)!=(FIRST,LAST):raise ValueError('HK-only frozen window')
    def read(p,key):
        raw=p.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=key:raise ValueError('stale '+p.name)
        return raw
    data=read(root/'eligibility.json','1e91cd2d7b54c68233dc1cfb88de0e78669a0fdd7f85da86e279a1edda460867')
    roster,proof,sf,pages=json.loads(data)
    assert len(roster)==proof['eligible_stocks']==668 and proof['ETF_excluded']==41
    assert len(pages)==36 and proof['asof_date']=='2026-12-14'
    blob=read(root/'d1.htm','25edfc100a151823306f5e57f224d68b9da3a7d43dd8cf58a64927ffa918e471')
    w=radar.v5.window_for(date(2026,12,14))
    assert str(w.previous)==end_date
    pins={}
    # Retain only in-window SFC publication dates for attribution. No SFC veto.
    sf=dict(sf,notices=[x for x in sf["notices"] if start_date<=x["announcement_date"]<=end_date])
    panel,active=radar.panel(w,roster,sf,pins,blob)
    old=json.loads((root/'radar_test.log').read_text().splitlines()[-1])['seals']
    assert pins==old and len(active)==668
    assert sorted(str(x) for x in radar.sessions() if panel.days[0]<=str(x)<=end_date)==list(panel.days)
    assert start_date<=panel.days[0] and panel.days[-1]==end_date
    return panel,active,pins

def liquidity(amount):
    x=amount[-20:]
    return float(x.mean()) if len(x)==20 and np.isfinite(x).all() and min(x)>0 else np.nan

def signals(bars,verified_close_index=None):
    o,h,l,c,v,a=bars
    adv=liquidity(a)
    good=(np.isfinite(bars).all(axis=0)&(v>0)&(a>0)&(l>0)&(h>=np.maximum(o,c))&(l<=np.minimum(o,c)))
    # Quality for historical closes only. The most recent 25 sessions always need whole bars.
    usable=good.copy()
    if verified_close_index is not None:
        assert 0<=verified_close_index<len(c)-25
        usable[verified_close_index]=True
    n=len(c) if usable.all() else len(c)-1-int(np.where(~usable)[0][-1])
    r=dict(adv20_hkd=adv,liquid=bool(adv>=3e7),streak=n,last_close=c[-1],status='PARTIAL',range52='UNKNOWN',
           trend=False,reversal=False,build=False,damage=False,low=False)
    if n<25:return r
    o,h,l,c,v,a=bars[:,-n:]
    vol=v[-5:].mean()/v[-25:-5].mean()
    body=abs(c[-1]-o[-1]);span=h[-1]-l[-1]
    wick=min(c[-1],o[-1])-l[-1]
    highs=h[good[-n:]];lows=l[good[-n:]]
    pos=(c[-1]-lows.min())/(highs.max()-lows.min()) if highs.max()>lows.min() else np.nan
    avg20=c[-20:].mean()
    ema=lambda s:s.ewm(span=10,adjust=False).mean()
    white=ema(ema(pd.Series(c))).iloc[-1]
    y=sum(c[-k:].mean() for k in (14,28,57,114))/4 if n>=114 else np.nan
    upper=span>0 and 2*c[-1]>=h[-1]+l[-1]
    pin=span>0 and wick>=1.8*body and wick>=.52*span
    reclaim=upper and any(l[-1]<x<=c[-1] for x in (min(l[-6:-1]),avg20,y))
    engulf=c[-2]<o[-2] and o[-1]<=c[-2] and c[-1]>=o[-2] and v[-1]>v[-2]
    gains=c[1:]/c[:-1]-1
    up=c[-5:]>o[-5:]
    dominance=v[-5:][up].sum()>v[-5:][~up].sum()
    low=pos<=.30
    # Invalid or absent long windows are never filled with a shorter MA.
    building=(up.sum()>=4 and 1.2<=vol<=3.5 and dominance and max(gains[-5:])<=.10 and c[-1]>=.97*y)
    shrink=v[-1]<v[-6:-1].mean()
    recent=(gains[-13:-1]>=.02)&(v[-13:-1]>=1.45*pd.Series(v).rolling(5).mean().to_numpy()[-13:-1])
    support=any(abs(l[-1]/x-1)<=.02 and c[-1]>=x for x in [white,y])
    damage=any(c[i]<o[i] and gains[i]<=-.05 and v[i]>=1.5*v[i-5:i].mean() and
               c[i]<min(l[i-5:i]) and c[-1]<o[i] for i in (-3,-2,-1))
    trend=pos>.30 and white>=y and shrink and support and recent.any()
    r.update(status='LONG_WINDOW' if n>=114 else 'SHORT_WINDOW',range_proxy=pos,white=white,yellow=y,
        pin=pin,reclaim=reclaim,engulf=engulf,low=low,up5=int(up.sum()),vol5_prev20=vol,dominant=dominance,
        high5_return=max(gains[-5:]),shrink=shrink,impulse=recent.any(),support=support,
        damage=damage,trend=trend,reversal=low and (pin or reclaim or engulf),build=low and building,
        wick_ratio=wick/span if span else None,wick_body=wick/body if body else None,
        close_vs_y=c[-1]/y-1,prior_low5=min(l[-6:-1]),o=o[-1],h=h[-1],l=l[-1],v=v[-1])
    return r

def run(root,out,stage):
    if not __debug__:raise RuntimeError('checks required')
    panel,active,pins=inputs(root,FIRST,LAST)
    rows=[]
    for j,code in enumerate(panel.codes):
        if stage=='canary' and code not in {'HK.00001','HK.03310','HK.02963'}:continue
        r=signals(panel.bars[:,:,j])
        r.update(code=code,name=active[code],sfc=bool(panel.deny[-1,j]))
        legs=[k for k in ('trend','reversal','build') if r[k]]
        r['legs']='|'.join(legs)
        r['technical_pass']=bool(legs and r['liquid'] and not r['damage'])
        rows.append(r)
    df=pd.DataFrame(rows)
    assert len(df)==(3 if stage=='canary' else 668) and df.code.is_unique
    assert not df.loc[df.technical_pass,'adv20_hkd'].lt(3e7).any()
    df.to_csv(out/(stage+'.csv'),index=False)
    (out/'binding.json').write_text(json.dumps(dict(pins=pins,first=str(panel.days[0]),last=LAST,
        sessions=len(panel.days),start_date=FIRST,market='HK',price_basis='HK050_NATIVE_UNCERTIFIED',coverage=len(active)),indent=2))
    print(len(df),df.liquid.sum(),df.technical_pass.sum(),df.legs.value_counts().to_dict())
if __name__=='__main__':run(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
