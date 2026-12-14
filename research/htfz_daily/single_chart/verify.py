"""Cross-check one symbol against the archived 038 functions, including all rejected days."""
import ast,json,os,textwrap
from pathlib import Path
import pandas as pd
import numpy as np
from scan import features,ledger,inputs,adjust,CODE,anchors,checked

def original():
    code=checked(Path(os.environ['X'])/'screen_method.txt','26dc04b66908afbc4e3e4b9f0304cebca48fd32ebcb8560eff6031ee2fcf3eee').decode()
    defs={n.name:ast.get_source_segment(code,n) for n in ast.walk(ast.parse(code)) if isinstance(n,ast.FunctionDef) and n.name in ('calc','base','bscreen')}
    ns={'pd':pd,'np':np,'math':__import__('math')}
    exec(defs['calc']+'\n'+defs['base']+'\n'+defs['bscreen'],ns)
    return ns

def test():
    ns=original()
    raw,events,days,audit=inputs()
    z=adjust(raw,events);x=features(z);y=ledger(x,days)
    assert x.i.is_monotonic_increasing and x.i.is_unique
    # Run the actual scalar B screen with date labels mapped onto the same 30 exchange sessions.
    ref=ns['calc'](z.copy())
    for k in ['s1','key','limit','ladder','vr','vr5','amp','ret','m20']:
        np.testing.assert_allclose(x[k],ref[k],equal_nan=True)
    b=pd.DataFrame(dict(live=(z.v>0)&(z.m>0)&(z.st!='ST'),A=True,avgamt=ref.m20,ydev=x.dy,r60=z.r60,vr5=ref.vr5,vr20=ref.vr,amplitude_pct=ref.amp,wide=False,body=x.body,close=z.c,volume=z.v,Y=z.y,W=z.W,wdev=100*(z.qc/z.W-1),name='航天发展'))
    ds=pd.bdate_range(end='2026-12-14',periods=30).strftime('%Y%m%d').tolist()
    check=[]
    for i in b[ns['base'](b)].index:
        u=ref.loc[i-29:i].copy()
        u['day']=[ds[int(j-z.i[i]+29)] if j>=z.i[i]-29 else 'missing' for j in u.i]
        t=b.loc[[i]].rename(index={i:CODE})
        rows,_=ns['bscreen'](t,{CODE:u})
        if len(rows):
            check.append(i)
            assert rows.iloc[0].days==i-x.loc[i,'T']
    assert x.index[x.hit].tolist()==check
    for d in sorted(set(anchors+list(y['日期'])+[str(v['ex_date']) for v in events]+['20261214'])):
        past=raw.loc[:int(d)]
        short=features(adjust(past,events)); n=len(past)
        assert short.hit.tolist()==x.hit.tolist()[:n]
        for k in ('y','r60'):
            np.testing.assert_allclose(short[k],x[k][:n],atol=1e-8,equal_nan=True)
    lookup=x.set_index('i')
    for _,r in y.iterrows():
        k=x.loc[x.day==r['日期'],'i'].item()
        assert lookup.at[k+1,'o']==r['次开原价']
        for n in (20,40,60):
            q=lookup.loc[k+1:k+n]
            if k+n in lookup.index:
                assert abs(r[f'H{n}最高%']-(max(q.qh)/q.qo.iloc[0]-1)*100)<1e-8
                assert abs(r[f'H{n}收盘净%']-(q.qc.iloc[-1]*.997/(q.qo.iloc[0]*1.0045)-1)*100)<1e-8
    assert x.i.iloc[-1]==len(days)-1
    # Sensitivity to published volume disagreements, no replacement of official values.
    import struct
    filename=Path(os.environ['D'])/'runtime/cache/data_layer_daily_formula_increment_update_v1/native_daily_history'/(CODE+'.'+audit['raw']['native']+'.day')
    volume={row[0]:row[6] for row in struct.iter_unpack('<5If2I',checked(filename,audit['raw']['native']))}
    alternative=raw.copy()
    alternative.loc[list(volume),'v']=list(volume.values())
    prior=features(adjust(alternative,events))
    assert list(prior.hit)==list(x.hit) and list(prior.s1)==list(x.s1) and list(prior.key)==list(x.key)
    print('Source parity',audit['overlap'],audit['ohlc_disagree'],audit['volume_disagree'],'disagreements, signal change 0')
    print('Large volume differences',(pd.Series(volume)-raw.loc[list(volume),'v']).abs().loc[lambda v:v>100].to_dict())
    print('Coverage',audit['start'],audit['end'],audit['snapshot_coverage'])
    print('PASS',len(x),'bars',len(check),'038 exact trigger matches',y['异动K'].nunique(),'keys',len(y)*3,'outcomes')
    print('original base',len(b[ns['base'](b)]),'unconfirmed ST',sum(y['ST状态']=='未核'))
if __name__=='__main__':test()
