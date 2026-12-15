"""QGQM-171 deterministic historical validation. Price path never used to fit."""
from QGQM_171_reader import *
from scipy.stats import spearmanr
from QGQM_171_signals import prepare
rng=np.random.default_rng(171)
def emit(name,a):
    pd.DataFrame(a).to_csv(T/(P+name+'.csv'),index=False,float_format='%.13g')

def settle():
    signal=pd.read_csv(T/'private/signals.csv',dtype={'trade_date':str},float_precision='round_trip')
    assert signal.trade_date.max()<='20261030'
    v=source('ts_code trade_date volume amount open high low close pre_close pct_chg limit_up_price_est is_one_word_limit_up_est is_limit_down_est'.split(),start=signal.trade_date.min())
    dates=np.sort(v.trade_date.unique())
    assert len(dates[dates>'20261030'])==10 and dates[-1]=='20261113'
    days=dates[:-10]
    codes=np.sort(v.ts_code.unique())
    ai=np.searchsorted(dates,v.trade_date.to_numpy())
    aj=np.searchsorted(codes,v.ts_code.to_numpy())
    def matrix(col):
        data=np.full((len(dates),len(codes)),np.nan)
        data[ai,aj]=v[col].values
        return data
    op,h,l,c,pc,vol,amt,pct=map(matrix,'open high low close pre_close volume amount pct_chg'.split())
    lim=np.where(np.char.startswith(codes.astype(str),'30')|np.char.startswith(codes.astype(str),'68'),.2,.1)
    trading=(op>0)&(c>0)&(vol>0)&(amt>0)&(l>0)&(h>=l)
    i=np.searchsorted(dates,signal.trade_date.to_numpy())
    j=np.searchsorted(codes,signal.ts_code.to_numpy())
    assert np.all(codes[j]==signal.ts_code.to_numpy())
    entry=op[i+1,j];prev=pc[i+1,j]
    ref=prev>0
    gap=np.where(ref,entry/prev-1,np.nan)
    # Estimated board limit in QFQ space. No intraday alternative fills.
    up=ref&(gap>=lim[j]-.0015)
    if 'legacy_execution' not in sys.argv:
        # Only compare estimated ceilings on a compatible price scale (half a tick).
        ceiling=matrix('limit_up_price_est')[i+1,j]
        comparable=(ceiling>0)&(abs(ceiling-prev*(1+lim[j]))<=.00500001)
        up|=ref&((comparable&(entry>=ceiling-1e-9))|(matrix('is_one_word_limit_up_est')[i+1,j]==1))
        up|=ref&(h[i+1,j]==l[i+1,j])&(gap>=.045)
    ok=trading[i+1,j]&ref&~up
    signal['gap']=np.where(trading[i+1,j]&ref,gap,np.nan)
    signal['status']=np.select([~trading[i+1,j],~ref,up],['NO_TRADE','NO_REFERENCE','UNBUYABLE_LIMIT_UP'],'FILLED')
    signal['di']=i
    signal['entry_day']=dates[i+1]
    signal['mae']=np.where(ok,np.minimum.reduce([l[i+k,j] for k in range(1,6)])/entry-1,np.nan)
    down=(abs(op-h)<1e-6)&(abs(h-l)<1e-6)&(abs(l-c)<1e-6)&(pct<=-(lim*100-.5))
    if 'legacy_execution' not in sys.argv:
        # On a flat negative bar a stale ST proxy cannot establish sellability.
        down|=(abs(h-l)<1e-6)&((matrix('is_limit_down_est')==1)|(pct<=-4.5))
    sell=trading&~down&np.isfinite(pct)
    for n in [2,5]:
        exit_idx=i+n
        idx=np.flatnonzero(ok)
        while len(idx):
            wait=idx[~sell[exit_idx[idx],j[idx]]]
            exit_idx[wait]+=1
            idx=wait[exit_idx[wait]<len(dates)]
        realized=ok&(exit_idx<len(dates))
        sold=exit_idx.clip(max=len(dates)-1)
        signal['t'+str(n)]=np.where(realized,c[sold,j]*.997/(entry*1.003)-1,np.nan)
        signal['defer'+str(n)]=np.where(ok,exit_idx-i-n,np.nan)
        signal['exit'+str(n)]=np.where(realized,dates[sold],'')
        assert not (realized&(sold<i+n)).any()
    signal['b123']=signal[['B1','B2','B3']].eq(1).any(axis=1)
    signal['A1close']=signal.common.eq(True)
    signal['A2close']=signal.A1close&(signal.r2>=signal.q33)
    signal['A1']=signal.A1close&signal.gap.ge(0)
    signal['A2']=signal.A2close&signal.gap.ge(0)
    signal['A0']=True
    signal['tail']=signal.t5.le(-.10).astype(float).where(signal.t5.notna())
    signal['big']=signal.t5.ge(.10).astype(float).where(signal.t5.notna())
    signal['gaplow']=signal.gap.lt(0).astype(float).where(signal.gap.notna())
    signal['year']=signal.trade_date.str[:4]
    signal.to_csv(T/'private/outcomes.csv',index=False)
    print('settled',len(signal),len(days),flush=True)
    return signal,len(days)

def basic(z,weight='trade'):
    x=z[z.status=='FILLED']
    r=dict(n_signal=len(z),fills=len(x),n_day=x.di.nunique(),limit=int(z.status.eq('UNBUYABLE_LIMIT_UP').sum()),
           no_trade=int(z.status.eq('NO_TRADE').sum()),no_reference=int(z.status.eq('NO_REFERENCE').sum()),
           missing_r2=int(x.r2.isna().sum()),sub55=int((x.weeks<55).sum()))
    for n in ('2','5'):
        r['n'+n]=x['t'+n].count()
        r['deferred'+n]=(x['defer'+n]>0).sum()
        r['delay_sessions'+n]=x['defer'+n].sum()
    vals=x[['t2','t5','tail','big','mae','gap']].copy()
    for col in ('t2','t5'):vals[col+'win']=vals[col].gt(0).astype(float).where(vals[col].notna())
    if weight=='day':vals=vals.groupby(x.di).mean()
    r.update(vals.mean().to_dict())
    for col in ('t2','t5'):r[col+'median']=vals[col].median()
    return r

def blocks(z,weight,boot):
    x=z[z.status=='FILLED']
    a=x[['di','t2','t5','tail','big','mae','gap']].copy()
    a['t2win']=a.t2.gt(0).astype(float).where(a.t2.notna())
    a['t5win']=a.t5.gt(0).astype(float).where(a.t5.notna())
    if weight=='day':a=a.groupby('di').mean().reset_index()
    grp=a.groupby(a.di//20)[list(a.columns)[1:]]
    f=lambda b:boot@b.reindex(np.arange(boot.shape[1]),fill_value=0).values
    den=f(grp.count())
    return pd.DataFrame(f(grp.sum())/np.where(den>0,den,np.nan),columns=list(a.columns)[1:])

def random_test(z,weight):
    # Hold day and count fixed, including naturally retained rows.
    num=np.zeros((200,3));den=np.zeros_like(num)
    for _,a in z[z.A1&z.status.eq('FILLED')].groupby('di'):
        keep=np.flatnonzero(a.A2.to_numpy())
        if not len(keep):continue
        v=a[['t2','t5','tail']].to_numpy()
        perm=rng.permuted(np.tile(np.arange(len(a)),(199,1)),axis=1)[:,:len(keep)]
        take=v[np.vstack([keep,perm])]
        d=np.isfinite(take).sum(1);s=np.nansum(take,1)
        if weight=='day':s=s/d.clip(1);d=d>0
        num+=s;den+=d
    return num/np.where(den>0,den,np.nan)

def diagnostic(x,meta):
    out=[]
    for a in ['A0','A1close','A2close']:
        z=x[x[a]]
        out.append(dict(**meta,diag=1,arm=a,n=len(z),valid=z.gap.count(),gap=z.gap.mean(),low_gap=z.gaplow.mean()))
        for tag,cond in [('negative',z.gap<0),('0_to_3.5',z.gap.between(0,.035)),('above_3.5',z.gap>.035),('unknown',z.gap.isna())]:
            out.append(dict(**meta,diag=1,arm=a,bucket=tag,**basic(z[cond])))
    for a in ['A0','A1']:
        for k in ['bp','yy']:
            z=x[x[a]&x.status.eq('FILLED')&x[k].notna()]
            cut=z[k].quantile([1/3,2/3]).values
            for y in ['t2','t5','mae']:
                s=z[[k,y,'di']].dropna()
                raw=spearmanr(s[k],s[y])
                tier=np.select([s[k]<cut[0],s[k]<cut[1]],[0,1],2)
                r=s.groupby(tier)[y].mean().reindex([0,1,2])
                rnk=s.groupby('di')[[k,y]].rank()
                centered=rnk-rnk.groupby(s.di).transform('mean')
                d=centered.groupby(s.di)
                norm=(centered**2).groupby(s.di).sum().prod(axis=1)**.5
                ic=(centered.prod(axis=1).groupby(s.di).sum()/norm.replace(0,np.nan)).where(d.size()>=5).dropna()
                out.append(dict(**meta,diag=2,arm=a,feature=k,target=y,n=len(s),low=r[0],mid=r[1],high=r[2],
                    monotone='UP' if r.is_monotonic_increasing else 'DOWN' if r.is_monotonic_decreasing else 'NO',
                    pooled_ic=raw.statistic,p_iid_descriptive=raw.pvalue,daily_ic=ic.mean(),ic_days=len(ic)))
    for b in ['B1','B2','B3']:
        z=x[x[b].eq(1)]
        for tag,cond in [('Low',z.r2<z.q33),('High',z.r2>=z.q67),('Mid',(z.r2>=z.q33)&(z.r2<z.q67)),('Unknown',z.r2.isna())]:
            out.append(dict(**meta,diag=3,native=b,bucket=tag,**basic(z[cond])))
    return out

def evaluate(signal,nd):
    rows=[];yr=[];effects=[];diag=[];legs=[];null=[]
    nblocks=(nd+19)//20
    boot=rng.multinomial(nblocks,[1/nblocks]*nblocks,size=999)
    for scope,s in signal.groupby('group'):
        for layer,sel in [('Top200',s.rank_amt<=200),('AllMkt_45M',s.rank_amt>0)]:
            u=s[sel];x=u[u.b123]
            meta=dict(scope=scope,layer=layer)
            diag+=diagnostic(x,meta)
            for w in ['trade','day']:
                for leg in ['B1','B2','B3','primary_buy_signal']:
                    legs.append(dict(**meta,weight=w,native=leg,**basic(u[u[leg].eq(1)],w)))
                draws={};obs={}
                for a in ['A0','A1','A2']:
                    z=x[x[a]]
                    obs[a]=basic(z,w)
                    draws[a]=blocks(z,w,boot)
                    ci=draws[a].quantile([.025,.975])
                    rows.append(dict(**meta,weight=w,arm=a,**obs[a],**{k+suffix:ci[k].iloc[l] for k in ci for l,suffix in enumerate(['_lo','_hi'])}))
                    for split in ['year','regime']:
                        for tag,y in z.groupby(split):
                            yr.append(dict(**meta,weight=w,arm=a,split=split,segment=tag,**basic(y,w)))
                perm=random_test(x,w)
                for rep,v in enumerate(perm):null.append(dict(**meta,weight=w,rep=rep,t2=v[0],t5=v[1],tail=v[2]))
                for j,k in enumerate(['t2','t5','tail']):
                    assert np.isclose(perm[0,j],obs['A2'][k])
                    sign=-1 if k=='tail' else 1
                    b=int((perm[1:,j]*sign>=perm[0,j]*sign-1e-14).sum())
                    lo,hi=(draws['A2'][k]-draws['A1'][k]).quantile([.025,.975])
                    effects.append(dict(**meta,weight=w,metric=k,delta=obs['A2'][k]-obs['A1'][k],lo=lo,hi=hi,b=b,p=(1+b)/200,null_mean=perm[1:,j].mean()))
    for k,v in [('oos_arm_summary',rows),('oos_yearly_regime',yr),('oos_diagnostics',diag),('native',legs),('effects',effects),('permutations',null)]:emit(k,v)
    print(pd.DataFrame(effects).to_string(index=False))
if __name__=='__main__':
    if 'all' in sys.argv:prepare()
    assert pd.read_csv(T/(P+'prefix_invariance.csv')).equal.all()
    evaluate(*settle())
