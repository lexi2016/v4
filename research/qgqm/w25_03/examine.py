"""Ex post diagnosis only. The dev2 decisions and frozen controls remain immutable."""
from pathlib import Path
import sys
import json
import numpy as np
import pandas as pd
from inputs import frozen,require,CASES,sha,sleeve,dataset
from accounts import summary
from portfolio import index_trades

FOCAL=list(CASES)[:3]
VIEW=list(CASES.items())+[('600770.SH','2015-04-30'),('600355.SH','2014-06-24'),
                         ('002664.SZ','2014-07-15'),('000623.SZ','2015-05-21')]


def trace(f,date):
    i=f.index.get_loc(date)
    a=f.iloc[max(0,i-30):i]
    a=a[a.segment==f.segment.iloc[i]]
    valid=a[a.shock & ~a.damage & a.pressure.eq('')]
    if not len(valid):
        return dict(condition='no_recent_impulse')
    last=valid.index[-1]
    anchor=f.la[last]
    g=f.loc[last:date].iloc[1:]
    breaks=g[g.ca<anchor]
    attacks=g[g.damage]
    condition='lost_low' if len(breaks) else 'held_after_supply' if len(attacks) else 'intact'
    return dict(condition=condition,impulse=last,anchor_low=anchor,impulse_volume=f.vr20[last],
        first_breach=next(iter(breaks.index),''),first_warning=next(iter(attacks.index),''),
        min_close=g.ca.min(),min_low=g.la.min(),close_margin=g.ca.min()/anchor-1,
        first_warning_return=attacks.ret.iloc[0] if len(attacks) else None,
        first_warning_volume=attacks.vr20.iloc[0] if len(attacks) else None,
        recovered=bool(len(attacks) and f.ca[date]>=attacks.ha.iloc[-1]),
        min_relative_vol=g.va.min()/f.va[last],age_sessions=len(g))


def enrich(m,root,out):
    events=pd.read_csv(root/'events.csv')
    later=pd.read_csv(root/'later.csv')
    frame=events.merge(later,on=['date','code'],validate='one_to_one')
    controls=pd.read_csv(root/'accounts.csv')
    signals={'All_Unified':{},'C_match':{}}
    notes=[]
    cards=[]
    holdings=[]
    for c in m.codes:
        obj=dataset(m,c)
        h=obj.hist
        code_rows=frame[frame.code==c].set_index('date')
        for mode,group in signals.items():
            on=code_rows[mode].reindex(m.cal,fill_value=False).to_numpy(bool)
            if mode=='All_Unified':
                np.testing.assert_equal(on,obj.common)
            group[c]=sleeve(obj,on)
        for day,r in code_rows.loc[code_rows.brick].iterrows():
            notes.append(dict(code=c,date=day,unified=r.All_Unified,chosen=r.C_match,reason=r.decision,
                       t5=r.net5,t20=r.net20,broken5=r.broken5,**trace(h,day)))
        for code,day in VIEW:
            if c!=code:
                continue
            row=h.loc[day]
            segment=h[h.segment==row.segment]
            i=segment.index.get_loc(day)
            sl=segment.iloc[max(0,i-55):i+26]
            bars=sl[['oa','ha','la','ca','va','wl','yl']].round(5)
            events_in=sl[['shock','damage','b1_ok','b2_ok','b3_ok','brick']].astype(int)
            cards.append(dict(code=c,date=day,dates=sl.index.tolist(),
                  bars=json.loads(bars.to_json(orient='values')),flags=events_in.values.tolist(),
                  **trace(h,day)))
    pd.DataFrame(notes).to_csv(out/'brick_trace.csv',index=False)
    (out/'cards.json').write_text(json.dumps(cards,ensure_ascii=False,allow_nan=False,default=float))
    rows=[]
    for name,group in signals.items():
        sl=list(group.values())
        for mode in ['NATIVE','FULL','RUNNER','DEFENSIVE']:
            for fee in (30,50):
                r=frozen.account(m,sl,policy=mode,fee=fee)
                if mode=='NATIVE':
                    key='SWING' if fee==30 else 'stress_SWING'
                    target=controls[(controls.arm==name)&(controls.horizon==key)].net.item()
                    require(abs(target-r['total_nav_ret'])<1e-10,'control mismatch')
                ind,wealth=index_trades(m,r,group)
                rows.append(dict(arm=name,policy=mode,fee=fee,**summary(m,r)))
                for c in group:
                    holdings.append(dict(arm=name,policy=mode,fee=fee,code=c,ret=wealth[c]-1))
    pd.DataFrame(rows).to_csv(out/'exit_portfolios.csv',index=False)
    pd.DataFrame(holdings).to_csv(out/'exit_stocks.csv',index=False)
    b=frame.loc[frame.net5.notna()].copy()
    b['width']=(b.entry_px-b.la)/b.atr20
    b['band']=pd.cut(b.width,[-np.inf,.5,1,2,np.inf],right=False)
    comparisons=[]
    for question,pos,neg in [
        ('start',b.new_leg,b.weak_leg),
        ('key',b.key&b.key_loc&b.pressure.isna()&~b.damage&((b.ca-b.oa)>=.5*b.atr20),
         b.key&~(b.key_loc&b.pressure.isna()&~b.damage&((b.ca-b.oa)>=.5*b.atr20))),
        ('selection',b.All_Unified,b.Raw&~b.All_Unified)]:
        for side,mask in [('positive',pos),('negative',neg)]:
            for band,u in b[mask].groupby('band',observed=True):
                comparisons.append(dict(question=question,side=side,band=str(band),n=len(u),
                    break5=u.broken5.mean(),net5=u.net5.mean(),distance=u.width.mean()))
    pd.DataFrame(comparisons).to_csv(out/'risk_distance.csv',index=False)


if __name__=='__main__':
    paths,root,out=map(Path,sys.argv[1:])
    out.mkdir(exist_ok=False)
    m=frozen.bind(paths)
    frozen.snapshots(m)
    enrich(m,root,out)
