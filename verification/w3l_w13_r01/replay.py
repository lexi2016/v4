from collections import defaultdict
from core import *
D=bundle(one('V4_W12_TODAY_SUMMARY_AND_BUYPOINT_AUDIT_*'),'b738c68814a22ee5dc583fae537147695958b4ebad6a916628714b17fdce9a1b')
windows={'HIST':('2022-01-04','2026-06-30'),'OOS':('2026-07-01','2026-12-11')}
days=read(U('paths.json'))['days']
extract(U('evaluate.py'),['account','schedule','metric','ci'],globals())
keys=['date','code','leg','i']
def inputs():
    f=pd.read_csv(U('signal_audit.csv'),usecols=keys+['kt','held','age']).query("leg in ['B','O']")
    s=pd.read_csv(G('signals.csv')).rename(columns={'held':'wave_held'})
    s=s.merge(f,on=keys,validate='1:1')
    assert len(s)==4440 and (s.seen==s.date).all() and (s.wave_end.fillna('')<s.date).all()
    assert (s.i.map(dict(enumerate(days)))==s.date).all() and not s.duplicated(keys).any()
    assert s.code.str.fullmatch(r'(?:[036]\d{5})\.(?:SH|SZ)').all()
    s['false_floor']=s.wave.eq('建仓波')&s.wave_held.eq(False)&s.kt.gt(0)&s.held.eq(1)
    s['no_shrink']=s.tight.eq(True)&s.shrink.eq(False)
    np.testing.assert_allclose(budget(s),s.budget_SWK.where(s.leg.eq('B'),1.),atol=1e-12)
    x=pd.read_parquet(U('tickets.parquet'),columns=keys+'buy end gross gaps max20 marks'.split(),
        filters=[('leg','in',['B','O']),('date','>=',windows['HIST'][0]),('date','<=',windows['OOS'][1])])
    x=x.merge(s[keys+['S','W','K','false_floor','no_shrink']],on=keys,validate='1:1')
    assert len(x)==4440 and ((x.buy>x.i)|(x.buy<0)).all()
    return x
def compare(w,arm,d):
    base=arm=='Base'
    r=pd.read_csv(G('results.csv' if base else 'attribution.csv'),float_precision='round_trip')
    a=pd.read_csv(G('daily.csv' if base else 'diagnostic_nav.csv'),float_precision='round_trip')
    if base:r=r[r.leg=='BO']
    row=r[(r.arm==arm)&(r.window==w)].iloc[0]
    a=a[(a.arm==arm)&(a.window==w)&(a.leg=='BO')]
    assert d.date.tolist()==a.date.tolist() and len(d)==row.days
    err=dict(nav=abs(a.nav.values-d.nav.values).max(),exposure=abs(d.exposure.mean()-row.exposure))
    err.update({k:abs(row[k]-v) for k,v in zip(['ret','dd','sharpe'],metric(d.ret.values))})
    print(w,arm,err,flush=True)
    assert max(err.values())<=1e-10
    return dict(window=w,arm=arm,**err)
def simulate(x,w,arm):
    x=x.copy()
    x['DNA_tilt']=factors(x,arm)
    assert x.DNA_tilt.gt(0).all() and x.loc[x.leg=='O','DNA_tilt'].eq(1.).all()
    np.testing.assert_allclose(x.groupby(['date','leg']).DNA_tilt.sum(),5,rtol=0,atol=1e-10)
    d,t=account(x,days,w,'Base' if arm=='Base' else 'Tilt','BO')
    d['arm']=arm
    t['seq']=t.groupby(['date','code']).cumcount()
    return d,t.set_index(['date','code','seq'],drop=False)
def main():
    x=inputs()
    print('canary',x.groupby('leg').date.agg(['min','max','size']))
    results={};parity=[]
    for w in windows:
        for arm in ['Base','B_only']:
            d,t=results[w,arm]=simulate(x,w,arm)
            parity.append(compare(w,arm,d))
    pd.DataFrame(parity).to_csv('parity.csv',index=False)
    print('PARITY PASS')
    if '--baseline' in sys.argv:return
    from diagnosis import diagnose
    diagnose(x,D)
    for w in windows:
        for arm in ['A','B','U']:
            results[w,arm]=simulate(x,w,arm)
    from stats_r01 import summarize
    summarize(results,metric,ci)
    dump('replay_pins.json',pins)
if __name__=='__main__':main()
