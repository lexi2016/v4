"""Causal inputs, event responses and uncertainty. Daily observations never exported."""
from pathlib import Path
import hashlib, os, io, json
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.stats import rankdata

P = 'QGQM_166_'
PINS = ['b764ff50ed11803eeef8941529cda6c631566735d36f02602c747aedecc5fab7',
        '9830b735a28867e3dc90c72dc46078b3c8907f455bdc0fe8d1d9d60c28207b57']
ARMS = ['C1','D1','D2']
CTRL = 'mv turn amt tr tick sme gem pc1 pc2 pc3 beta'.split()
def save(name, data):
    pd.DataFrame(data).to_csv(P+name+'.csv',index=False,mode='x',float_format='%.17g')

def load():
    audit, frames = [], []
    for key, pin, cols in zip(['DAILY','EOD'], PINS,[
        'code trade_date open high low close adjusted_pre_close_proxy amount volume',
        'ts_code trade_date circ_mv turnover_rate_checked holding_ret_checked']):
        path=Path(os.environ[key])
        assert path.resolve()==path and path.is_file()
        raw=path.read_bytes()
        sha=hashlib.sha256(raw).hexdigest()
        assert sha==pin
        df=pq.ParquetFile(io.BytesIO(raw)).read(columns=cols.split(),use_threads=False).to_pandas()
        assert len(df)==91271
        audit.append(dict(name=path.name,sha=sha,bytes=len(raw),columns=cols,rows=len(df)))
        frames.append(df.rename(columns={'ts_code':'code'}))
    d=frames[0].merge(frames[1],on=['code','trade_date'],validate='1:1')
    assert len(d)==91271 and d.code.nunique()==60 and (d.trade_date.min(),d.trade_date.max())==('2010-01-04','2016-12-30')
    Path(P+'READ_AUDIT.json').write_text(json.dumps(dict(inputs=audit,joined=len(d),
        scope='process sandbox run.sh + pinned in-memory decode, not system-wide I/O',
        outside_market_bytes={k:0 for k in 'EXTRA287 KB40_SEALED FULL_01_2017_2023 VAL12 VAULT'.split()},
        FIT_ON_RETURNS=0,orders_sent=False,production_allowed=False,buy_gate_updated=False,
        PFT_V4_HK_8873_18874_calls=0),indent=2))
    return d.set_index(['trade_date','code']).sort_index().unstack()

def percentile(s):
    return s.rolling(61,min_periods=31).apply(lambda x:
        np.nan if not np.isfinite(x[-1]) else np.sum(x[:-1]<=x[-1])/np.isfinite(x[:-1]).sum(),raw=True)

def equal(x):
    n=x.count(axis=1)
    return x.rsub(x.sum(axis=1),axis=0).where(x.notna()).div(n-1,axis=0).mean(axis=1).where(n>=30)

def market(d):
    op,h,l,c,pc,a,v,m,t,u=[d[k] for k in 'open high low close adjusted_pre_close_proxy amount volume circ_mv turnover_rate_checked holding_ret_checked'.split()]
    core=((c.shift()-pc).abs()<=1e-4)&(pc>0)&(a>0)&(v>0)&(op>0)&(c>0)&(l>0)&(h>=l)
    r=(c/pc-1).where(core)
    gap=op/pc-1
    turn=t.where(t>0)
    ret=equal(r)
    width=equal((r<0).astype(float).where(core))
    g=equal(gap.where(core))
    dt=np.log(equal(turn.where(core))).diff().abs()
    cal=pd.DataFrame(dict(ret=ret,width=width,gap=g,turn_change=dt,
        pressure=(percentile(-ret)+percentile(width))/2,
        jump=(percentile(g.abs())+percentile(dt))/2))
    return cal

def labels(cal,rng):
    ok=cal.pressure.notna()&cal.jump.notna()
    ok.iloc[-3:]=False
    z=np.select([ok&(cal.pressure>=.8)&(cal.ret<0),ok&(cal.jump>=.8)],[1,2],0)
    pool=np.where(ok&(cal.pressure<.7)&(cal.jump<.7))[0]
    calm=np.zeros_like(z)
    calm[rng.choice(pool,np.count_nonzero(z),replace=False)]=rng.permutation(z[z>0])
    fake=z.copy()
    fake[ok]=rng.permutation(z[ok])
    tags=np.array([z,calm,fake]).T
    assert not tags[-3:].any() and not (calm*z).any()
    assert all(np.array_equal(np.bincount(x),np.bincount(z)) for x in tags.T)
    return tags,ok.to_numpy()

def factors(r,z):
    vals=[]
    for t in range(40,len(r),20):
        idx=np.where((z[:t]==0)&(np.isfinite(r[:t]).sum(1)>=30))[0][-60:]
        if len(idx)<30: continue
        x=r[idx]
        n=np.isfinite(x).sum(0)
        y=np.nan_to_num(x-np.nansum(x,axis=0)/n.clip(1))
        y/=np.linalg.norm(y,axis=0).clip(1e-12)
        row=np.full((60,4),np.nan)
        for i in np.where(n>=20)[0]:
            mask=np.arange(60)!=i
            # Temporal Gram equals LOO SVD, avoids fitting target to its own PC.
            U=np.linalg.eigh(y[:,mask]@y[:,mask].T)[1][:,-3:][:,::-1]
            m=np.nanmean(x[:,mask],axis=1)
            ok=np.isfinite(x[:,i])
            b=m[ok]-m[ok].mean()
            if b@b>0:
                row[i]=np.r_[abs(y[:,i]@U),b@x[ok,i]/(b@b)]
        vals.append(row)
    return np.nanmedian(vals,axis=0),np.isfinite(vals).sum(axis=0)[:,0]

def primitives(d,z):
    op,h,l,c,pc,a,v,m,t,u=[d[k] for k in 'open high low close adjusted_pre_close_proxy amount volume circ_mv turnover_rate_checked holding_ret_checked'.split()]
    core=((c.shift()-pc).abs()<=1e-4)&(pc>0)&(a>0)&(v>0)&(op>0)&(c>0)&(l>0)&(h>=l)
    r=(c/pc-1).where(core)
    shape=core&(h-l>1e-6*c)&(r.abs()<.095)
    short=pd.to_datetime(d.index).to_series().diff().dt.days.to_numpy()<6
    time=shape.mul(short,axis=0)
    gap,day=op/pc-1,c/op-1
    tr=pd.DataFrame(np.maximum.reduce([h-l,abs(h-pc),abs(l-pc)])/pc,index=c.index,columns=c.columns).where(core)
    t=t.where(t>0)
    pcs,counts=factors(r.to_numpy(),z)
    X=np.column_stack([np.log(m.where(m>0).median()),np.log(t.median()),np.log(a.where(a>0).median()),
        tr.median(),np.log(c.median()/.01),c.columns.str.startswith('002'),c.columns.str.startswith('300'),pcs])
    g1=np.log((gap.clip(-.22,.22).abs()+1e-4)/(day.abs()+1e-4)).where(time)
    g2=((op+c-h-l)/(h-l)).where(shape)
    B=[g1.sub(g1.median(axis=1),axis=0).values,g2.sub(g2.mean(axis=1),axis=0).values]
    absorb=(((np.minimum(op,c)-l)+((op+c)/2-l))/(2*(h-l))).where(shape)
    repair=((day+gap.clip(upper=0))/(day.abs()+gap.abs()+1e-4)).where(time).shift(-1)
    abnormal=[]
    for x in [((h-l)/pc).where(core),t.where(core)]:
        norm=x.shift().rolling(20,min_periods=10).median().replace(0,np.nan)
        abnormal.append([np.log((x.shift(-k)/norm).clip(lower=1)) for k in (1,2,3)])
    q=[(a1+a2)/2 for a1,a2 in zip(*abnormal)]
    damping=(3*q[0]+2*q[1]+q[2])/6-q[2]
    responses=[]
    for x in [absorb,repair,damping]:
        y=x.sub(x.median(axis=1),axis=0)
        responses.append((y-y.shift(4).rolling(60,min_periods=10).median()).values)
    return X,counts,B,responses,u.shift().values

def groups(X,codes):
    key=lambda i:(X[i,0],X[i,2],X[i,4],codes[i])
    order=sorted(range(60),key=lambda i:(X[i,3],*key(i)))
    g=np.empty(60,int)
    for j,part in enumerate(np.split(np.array(order),3)):
        g[sorted(part,key=key)]=2*j+np.arange(20)//10
    assert np.all(np.bincount(g)==10)
    return g

def huber(y,hold,ev,ref):
    take=np.where(ev|ref)[0]
    h=hold[take]
    missing=~np.isfinite(h)
    a=np.nan_to_num(h-(np.nanmean(h) if (~missing).any() else 0))
    x=np.column_stack([np.ones(len(take)),ev[take],a,missing])
    v=y[take]
    b=np.linalg.lstsq(x,v,rcond=None)[0]
    for _ in range(150):
        e=v-x@b
        cutoff=1.345*max(1e-9,1.4826*np.median(abs(e-np.median(e))))
        w=np.sqrt(np.minimum(1,cutoff/np.maximum(abs(e),1e-15)))
        new=np.linalg.lstsq(w[:,None]*x,v*w,rcond=None)[0]
        if max(abs(new-b))<1e-8:
            b=new
            break
        b=new
    e=v-x@b
    ok=abs(e)<=cutoff
    influence=(np.linalg.pinv(x[ok].T@x[ok])[1]@x.T)*np.clip(e,-cutoff,cutoff)
    block=np.bincount(take//20,weights=influence,minlength=(len(y)+19)//20)
    k=len(np.unique(take//20))
    good=np.linalg.matrix_rank(x[ok])==np.linalg.matrix_rank(x) and _<149
    return b[1],block*np.sqrt(k/max(1,k-1)),(~missing).sum(),good

def shrink(res,se,g,valid):
    tau=np.zeros(60)
    w=np.zeros(60)
    for j in range(6):
        a=(g==j)&valid
        if a.sum()<2: continue
        tau[a]=max(0,res[a].var(ddof=1)-np.mean(se[a]**2))
        if tau[a][0]>0: w[a]=tau[a]/(tau[a]+se[a]**2)
    return tau,w

def residual(y,X,valid):
    Z=np.column_stack([np.ones(60),X])
    M=np.eye(60)-Z@np.linalg.pinv(Z[valid])@np.eye(60)[valid]
    M[~valid]=0
    r=M@np.nan_to_num(y)
    r2=1-r@r/max(1e-20,np.var(y[valid])*valid.sum()) if valid.any() else np.nan
    return M,r,r2

def rnk(y):
    return ((rankdata(y,axis=0)-.5)/len(y)-.5)*np.sqrt(12)

def project(raw,infl,X,g,valid,static=False):
    _,_,base=residual(raw,X[:,:7],valid)
    M,r,full=residual(raw,X[:,:7] if static else X,valid)
    se=np.linalg.norm(M@infl,axis=1)
    tau,w=shrink(r,se,g,valid)
    scale=max(1e-12,r.std())
    coord=rnk(r) if static else r*w/scale
    return dict(raw=raw,resid=r,se=se,tau2=tau,weight=w,post=w*r,coord=coord,
                R2_base=base,R2_full=full,valid=valid,scale=scale)

def window(data,cal,j,strata):
    rng=np.random.default_rng(16600+j)
    start=str(2009+2*j)
    stop=str(2010+2*j)+'-12-31'
    d=data.loc[start:stop]
    c=cal.loc[start:stop].copy()
    tags,eligible=labels(c,rng)
    c[ARMS]=tags
    c['eligible']=eligible
    c['d3']=c.index.to_series().shift(-3)
    save('calendar_W'+str(j),c.reset_index())
    codes=d.close.columns.to_numpy()
    X,counts,B,Y,H=primitives(d,tags[:,0])
    missing=~np.isfinite(X)
    X=np.where(missing,np.nanmedian(X,axis=0),X)
    assert np.isfinite(X).all()
    g=groups(X,codes) if strata is None else strata
    meta=dict(window=j,code=codes,group=g)
    features=pd.DataFrame(dict(**meta,**dict(zip(CTRL,X.T)),n_pc=counts,missing_controls=missing.sum(1)))
    features[['A_'+k for k in CTRL]]=rnk(X)
    details=[]
    nb=(len(c)+19)//20
    blocks=np.arange(len(c))//20
    for k,(a,fn) in enumerate(zip(B,[np.nanmedian,np.nanmean]),1):
        raw=fn(a,axis=0)
        leave=np.array([fn(a[blocks!=b],axis=0) for b in range(nb)])
        infl=(leave-leave.mean(0)).T*np.sqrt((nb-1)/nb)
        assert np.isfinite(infl).all()
        info=project(raw,infl,X,g,np.isfinite(raw),True)
        features['B'+str(k)]=info['coord']
        features['BW'+str(k)]=info['coord']*info['weight']
        details.append(pd.DataFrame(dict(**meta,arm='B',dim=k,n=np.isfinite(a).sum(0),**info)))
    used=[]
    for k,Yk in enumerate(Y,1):
        selected=np.zeros((3,len(c),60),bool)
        available=np.zeros((3,60),int)
        for i in range(60):
            for typ in ([1] if k==1 else [1,2]):
                bags=[np.where((lab==typ)&np.isfinite(Yk[:,i]))[0] for lab in tags.T]
                n=min(map(len,bags))
                for h,bag in enumerate(bags):
                    available[h,i]+=len(bag)
                    selected[h,rng.choice(bag,n,replace=False),i]=True
        assert np.all(selected.sum(1)==selected.sum(1)[0])
        for h,arm in enumerate(ARMS):
            raw=np.full(60,np.nan)
            infl=np.zeros((60,nb))
            ns=selected[h].sum(0)
            counts=np.zeros((60,5),int)
            valid=np.zeros(60,bool)
            for i in range(60):
                ev=selected[h,:,i]
                y=Yk[:,i]
                ref=eligible&~tags.any(1)&np.isfinite(y)
                ii=np.where(ev)[0]
                used.append([j,k,arm,codes[i],' '.join(map(str,ii))])
                counts[i]=[ref.sum(),np.isfinite(H[ev,i]).sum(),0,len(np.unique(ii//20)),sum(tags[ii,h]==1)]
                if ns[i]>=8 and ref.sum()>=20:
                    raw[i],infl[i],counts[i,2],valid[i]=huber(y,H[:,i],ev,ref)
            info=project(raw,infl,X,g,valid)
            features[arm+str(k)]=info['coord']
            details.append(pd.DataFrame(dict(**meta,arm=arm,dim=k,n=ns,available=available[h],
                ref_n=counts[:,0],event_hold=counts[:,1],total_hold=counts[:,2],event_blocks=counts[:,3],
                pressure_n=counts[:,4],**info)))
            if h==0:
                for q in [10,25,50,75,90]:
                    features[f'Q{k}_{q}']=[np.percentile(y[ev],q) if ev.any() else np.nan
                                            for y,ev in zip(Yk.T,selected[h].T)]
    save('selected_W'+str(j),pd.DataFrame(used,columns=['window','dim','arm','code','calendar_index_0based']))
    save('features_W'+str(j),features)
    save('estimates_W'+str(j),pd.concat(details))
    return g
