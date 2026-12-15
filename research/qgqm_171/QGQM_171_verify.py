"""Reconciliation across every arm, plus calendar and physical-prefix tests."""
from QGQM_171_main import basic,emit
from QGQM_171_signals import cutoff
from QGQM_171_reader import *
from datetime import datetime
def table(k):
    return pd.read_csv(T/(P+k+'.csv'),float_precision='round_trip')
def test():
    for v in [np.arange(3.),np.array([1.,1.,np.nan,0.,2.]),np.linspace(-1,3,73)]:
        ref=np.array([np.nanquantile(np.delete(v,j),[1/3,2/3]) if np.isfinite(x) else [np.nan]*2 for j,x in enumerate(v)])
        assert np.allclose(cutoff(v).T,ref,equal_nan=True,atol=1e-12)
    f=pd.read_csv(T/'private/outcomes.csv',float_precision='round_trip')
    assert not f.duplicated(['group','ts_code','trade_date']).any()
    assert not (f.A2&~f.A1).any()
    assert f.trade_date.max()<=20261030
    excluded=json.loads(Path(P+'exclusions.json').read_text())
    assert not set(f[f.group=='CLEAN'].ts_code)&set(excluded['kb']+excluded['val'])
    filled=f[f.status=='FILLED']
    for n in ['2','5']:
        assert filled['exit'+n].le(20261113).all() and filled['t'+n].notna().all()
    def date_range(z):
        return {k:[int(z[k].min()),int(z[k].max())] for k in ['trade_date','entry_day','exit2','exit5']}
    day=[]
    for scope,s in f[f.b123].groupby('group'):
        for layer,z in [('Top200',s[s.rank_amt<=200]),('AllMkt_45M',s)]:
            for a in ['A0','A1close','A2close']:
                b=z[z[a]]
                d=b.groupby('di').gaplow.mean()
                day.append(dict(scope=scope,layer=layer,arm=a,diag=1,bucket='all',weight='day',low_gap=d.mean(),n_valid_days=d.count()))
                for tag,mask in [('negative',b.gap<0),('0_to_3.5',b.gap.between(0,.035)),('above_3.5',b.gap>.035),('unknown',b.gap.isna())]:
                    day.append(dict(scope=scope,layer=layer,arm=a,diag=1,bucket=tag,weight='day',**basic(b[mask],'day')))
            for a in ['B1','B2','B3']:
                b=z[z[a]==1]
                for tag,mask in [('Low',b.r2<b.q33),('High',b.r2>=b.q67),('Mid',(b.r2>=b.q33)&(b.r2<b.q67)),('Unknown',b.r2.isna()|b.q33.isna())]:
                    day.append(dict(scope=scope,layer=layer,arm=a,diag=3,bucket=tag,weight='day',**basic(b[mask],'day')))
    emit('diagnostics_day',day)
    a=table('oos_arm_summary')
    p=table('permutations')
    e=table('effects')
    assert (len(a),len(p),len(e),len(table('oos_yearly_regime')))==(24,1600,24,120)
    keys=['scope','layer','weight']
    for row in a.itertuples():
        s=f[f.b123&f.group.eq(row.scope)&f[row.arm]&f.status.eq('FILLED')]
        if row.layer=='Top200':s=s[s.rank_amt<=200]
        assert len(s)==row.fills==row.n2==row.n5
        z=s[['t2','t5','tail','big','gap','mae']]
        if row.weight=='day':z=z.groupby(s.di).mean()
        assert all(np.isclose(getattr(row,k),z[k].mean(),atol=1e-11,rtol=0) for k in z)
    for _,r in e.iterrows():
        q=p[p[keys].eq(r[keys]).all(axis=1)].sort_values('rep')
        assert list(q.rep)==list(range(200))
        v=q[r.metric].to_numpy()*(-1 if r.metric=='tail' else 1)
        assert np.isfinite(v).all() and (v[1:]>=v[0]-1e-13).sum()==r.b and (1+r.b)/200==r.p
    assert len(table('gold_inventory'))==220 and len(table('report_index'))==739
    for name,n in [('prefix_invariance',9),('raw_prefix_check',75)]:
        z=table(name)
        assert len(z)==n and z.equal.all() and z.max_abs_err.eq(0).all()
    x=table('limit_check')
    assert x.query("key!='entry_day'").flat_negative.sum()==x.query("key=='entry_day'").one_up.sum()==0
    assert (e.p>=.05).all() and ((e.lo<=0)&(e.hi>=0)).all()
    audit=dict(n_rows_including_overlapping_scopes=len(f),statuses=f.status.value_counts().to_dict(),
        b123=date_range(f[f.b123]),including_pbs=date_range(f),no_open_exit=int(len(filled)-filled.exit5.count()),
        missing_mae_all=int(filled[filled.group.eq('ALL')&filled.b123].mae.isna().sum()),
        overlap_after_1113=int(f.exit5.gt(20261113).sum()),arm_parity=24,p_parity=24,min_p=e.p.min(),
        hash={k:digest(T/'private'/k) for k in ['signals.csv','outcomes.csv']})
    print(audit)
    (T/(P+'checks.json')).write_text(json.dumps(audit,indent=2))
if __name__=='__main__':test()
