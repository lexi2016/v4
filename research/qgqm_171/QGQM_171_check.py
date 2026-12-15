"""Separate G2 reconciliation, and re-run the three dates from physically truncated bars."""
from QGQM_171_signals import *
from QGQM_171_main import diagnostic,emit
cuts=['20241231','20250630','20260930']
roster=json.loads(Path('QGQM_171_exclusions.json').read_text())
omit=set(roster['kb']+roster['val'])
cols='ts_code trade_date open high low close pre_close volume amount pct_chg turnover_rate_pct float_share_10k is_st_snapshot is_limit_down_est J'.split()+native
keys=['trade_date','ts_code','group']
def body167(x,ds,c):
    d=matrices(x,ds,c)
    ii=np.searchsorted(ds,x.trade_date.values)
    jj=np.searchsorted(c,x.ts_code.values)
    m=np.full_like(d['body'],np.nan)
    m[ii,jj]=((x.open+x.close-x.high-x.low)/(x.high-x.low)).where(x['shape'])
    d['body']=m-np.nanmean(m,axis=1,keepdims=True)
    return d

def run():
    test()
    f=pd.read_csv(T/'private/outcomes.csv',float_precision='round_trip',dtype={'trade_date':str})
    assert not set(f[f.group=='CLEAN'].ts_code)&omit
    v=source(cols,start='20230101',stop='20261030')
    ds=np.sort(v.trade_date.unique())
    x=market(v)
    c=np.sort(x.ts_code.unique())
    start=np.searchsorted(ds,f.trade_date.min())
    d=body167(x,ds,c)
    del x
    with ThreadPoolExecutor(4) as pool:
        g=np.array(list(pool.map(lambda k:bp(d,k,c),range(start,len(ds)))))
    del d
    f['g2_167']=g[np.searchsorted(ds,f.trade_date.values)-start,np.searchsorted(c,f.ts_code.values)]
    print('G2',g.shape,np.isfinite(g).sum(),flush=True)
    diag=[]
    for scope,s in f[f.b123].groupby('group'):
        for layer,z in [('Top200',s[s.rank_amt<=200]),('AllMkt_45M',s)]:
            tmp=z.drop(columns='bp').rename(columns={'g2_167':'bp'})
            for r in diagnostic(tmp,dict(scope=scope,layer=layer)):
                if r.get('feature')=='bp':
                    r['feature']='G2_167_on_171_controls'
                    diag.append(r)
    emit('G2_diagnostic',diag)
    w=source('ts_code trade_date volume close'.split(),start='20190101',stop=cuts[-1])
    proof=[]
    for day in cuts:
        bars=v.loc[v.trade_date<=day].copy()
        weeks=weekly(w.loc[w.trade_date<=day].copy())
        x=market(bars)
        dates=np.sort(bars.trade_date.unique())
        assert dates[-1]==day
        a,r,b,n=calc(x,dates,c,2,True)
        g2=bp(body167(x,dates,c),a,c)
        def check(field,left,right):
            u=np.asarray(left,dtype=float);z=np.asarray(right,dtype=float)
            ok=np.array_equal(u,z,equal_nan=True)
            proof.append(dict(date=day,feature=field,compared=len(z),valid=int(np.isfinite(z).sum()),max_abs_err=np.nanmax(abs(u-z)),equal=ok))
        check('G2_167',g2,g[a-start])
        q=x[x.eligible&x.trade_date.eq(day)].merge(weeks[weeks.trade_date.eq(day)],on=['trade_date','ts_code'],validate='1:1')
        assert q.weeks.notna().all()
        for scope in ['ALL','CLEAN']:
            ok=~np.isin(c,list(omit)) if scope=='CLEAN' else np.ones(len(c),bool)
            u=q[q.ts_code.isin(c[ok])].sort_values(['amount','ts_code'],ascending=[False,True]).copy()
            u['rank_amt']=np.arange(1,len(u)+1)
            u=u[u[native[:4]].eq(1).any(axis=1)].copy().sort_values('ts_code')
            y=f[(f.group==scope)&(f.trade_date==day)].sort_values('ts_code')
            assert len(y)>0 and u.ts_code.tolist()==y.ts_code.tolist()
            j=np.searchsorted(c,u.ts_code.values)
            u['q33'],u['q67']=cutoff(np.where(ok,r[0],np.nan))[:,j]
            u['r2']=r[0,j];u['bp']=b[0,j]
            u['common']=u.common0&~u.bear&(u.cent<n[0])
            for k in ['weeks','rank_amt','q33','q67','r2','bp','yy','common']+native[:4]:
                check(scope+'_'+k,u[k],y[k])
        print(day,len(proof),[p for p in proof if not p['equal']][:3],flush=True)
        emit('raw_prefix_check',proof)
    assert all(row['equal'] for row in proof)
if __name__=='__main__':run()
