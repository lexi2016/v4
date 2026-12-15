"""Recompute identity, uncertainty gates and distribution tests without market files."""
import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist
from scipy.stats import rankdata
from pathlib import Path
import json
from QGQM_166_fit import P,CTRL,ARMS,shrink,rnk

PAIRS=[(0,1),(1,2),(0,2)]
def perms(g):
    rng=np.random.default_rng(166199)
    p=np.broadcast_to(np.arange(60),(200,3,60)).copy()
    for k in range(6):
        a=np.where(g==k)[0]
        assert len(a)==10
        p[1:,:,a]=rng.permuted(p[1:,:,a],axis=2)
    assert np.all(g[p]==g) and np.all(np.sort(p)==np.arange(60))
    return p

def ranks(d):
    d=np.round(d,12)
    x=np.diagonal(d,axis1=-2,axis2=-1)[...,None]
    l=(d<x).sum(-1)
    h=(d<=x).sum(-1)
    den=h-l
    harmonic=np.r_[0,np.cumsum(1/np.arange(1,d.shape[-1]+1))]
    return np.stack([(np.minimum(h,k)-l).clip(0)/den for k in [1,3,5]]+
                    [(harmonic[h]-harmonic[l])/den,(l+1+h)/2,den],-1)

def pval(x):
    return (1+np.count_nonzero(x[1:]>=x[0]-1e-12))/200 if np.isfinite(x).all() else 1.

def holm(p):
    idx=np.argsort(p)
    out=np.zeros(len(p))
    out[idx]=np.minimum(1,np.maximum.accumulate(np.array(p)[idx]*np.arange(len(p),0,-1)))
    return out

def stability(v,g,p):
    # Stock x windows are row-aligned before applying independent within-window permutations.
    values=np.zeros_like(v)
    ranks_in=np.zeros_like(v)
    for k in range(6):
        a=g==k
        values[:,a]=v[:,a]-v[:,a].mean(1,keepdims=True)
        ranks_in[:,a]=rankdata(v[:,a],axis=1)-5.5
    out=[]
    for x,y in [(ranks_in,'rho'),(values,'icc')]:
        mat=x[np.arange(3)[None,:,None],p]
        stats=[]
        for i,j in PAIRS:
            u,w=mat[:,i],mat[:,j]
            a,b=np.sum(u*u,1),np.sum(w*w,1)
            den=np.sqrt(a*b) if y=='rho' else (a+b)/2
            stats.append(np.divide(np.sum(u*w,1),den,out=np.full(200,np.nan),where=(a*b)>0))
        out.append(stats)
    return np.array(out)

def test_stability(t,g,p):
    rows=[]
    for dim in [1,2,3]:
        est=t[t.dim==dim]
        mats={}
        for arm in ARMS:
            s=est[est.arm==arm]
            for col in ['post','resid','raw']:
                arr=s[col].to_numpy().reshape(3,60)
                mats[arm,col]=stability(arr,g,p)
                mats[arm,col,'pool']=rankdata(arr,axis=1)
        for h,metric in enumerate(['rho','icc']):
            for k,(i,j) in enumerate(PAIRS):
                x,a,b=[mats[arm,'post'][h,k] for arm in ARMS]
                sig=[pval(v) for v in (x,x-a,x-b)]
                pool=mats['C1','post','pool']
                rows.append(dict(dim=dim,metric=metric,pair=f'{i+1}{j+1}',C1=x[0],D1=a[0],D2=b[0],
                    pre_EB=mats['C1','resid'][h,k,0],raw=mats['C1','raw'][h,k,0],
                    pool_rho=np.corrcoef(pool[i],pool[j])[0,1] if np.std(pool[i])*np.std(pool[j])>0 else np.nan,
                    p_level=sig[0],p_d1=sig[1],p_d2=sig[2],passed=x[0]>max(0,a[0],b[0]) and max(sig)<.05))
    return pd.DataFrame(rows)

def evaluate():
    def read(k):
        return pd.read_csv(P+k+'.csv',float_precision='round_trip')
    fs=[read('features_W'+str(j)) for j in (1,2,3)]
    t=pd.concat([read('estimates_W'+str(j)) for j in (1,2,3)],ignore_index=True)
    codes=fs[0].code.to_numpy()
    g=fs[0].group.to_numpy()
    assert len(set(codes))==60 and len(t)==1980
    for f in fs:
        assert np.all(f.code==codes) and np.all(f.group==g)
    def emit(k,d):
        path=Path(P+k+'.csv')
        s=pd.DataFrame(d).to_csv(index=False,float_format='%.12g')
        if path.exists():
            old=read(k)
            pd.testing.assert_frame_equal(old,pd.read_csv(__import__('io').StringIO(s)),rtol=1e-8,atol=1e-10)
        else: path.write_text(s)
    for (j,arm,k),s in t.groupby(['window','arm','dim']):
        assert np.all(s.code==codes)
        tau,w=shrink(s.resid.values,s.se.values,g,s.valid.values)
        assert np.allclose(w,s.weight) and np.allclose(tau,s.tau2)
        coord=rnk(s.resid.values) if arm=='B' else s.resid*w/s.scale
        assert np.allclose(coord,fs[j-1][arm+str(k)])
        if arm=='B': assert np.allclose(coord*w,fs[j-1]['BW'+str(k)])
    p=perms(g)
    emit('permutations',pd.DataFrame(p[1:].reshape(-1,60),columns=codes).assign(
        rep=np.repeat(np.arange(1,200),3),window=np.tile([1,2,3],199)))
    life=test_stability(t,g,p)
    emit('stability',life)
    rows=[]; scores=[]; dist=[]; qrows=[]
    stats={}
    for i,j in PAIRS:
        pair=f'{i+1}{j+1}'
        def matrix(cols):
            return cdist(fs[j][cols],fs[i][cols],'sqeuclidean')
        m={'A':matrix(['A_'+k for k in CTRL]),'B':matrix(['B1','B2'])}
        for arm in ARMS: m[arm]=matrix([arm+str(k) for k in [1,2,3]])
        m['C2']=matrix(['BW1','BW2'])+m['C1']
        m['C3']=m['A']+m['C2']
        same=g[:,None]==g
        ii,jj=p[:,j,:,None],p[:,i,None,:]
        for arm,M in m.items():
            assert np.isfinite(M).all()
            for scope in ['peer','all']:
                D=np.where(same,M,np.inf) if scope=='peer' else M
                if scope=='peer':
                    Dp=m['A']+m['C2'][ii,jj] if arm=='C3' else M[ii,jj]
                    if arm=='A': Dp=np.broadcast_to(M,Dp.shape)
                    stats[pair,arm]=ranks(np.where(same,Dp,np.inf)).mean(1)
                v=ranks(D)
                scores.append([pair,scope,arm,*v.mean(0)])
                for a,code in enumerate(codes):
                    alt=D[a].copy(); alt[a]=np.inf
                    near='|'.join(codes[np.round(alt,12)==np.round(alt.min(),12)])
                    rows.append([pair,scope,arm,code,g[a],*v[a],np.sqrt(M[a,a]),np.sqrt(alt.min()),near])
            for a,b in zip(*np.where(same)):
                dist.append([pair,arm,codes[a],codes[b],M[a,b]])
        for dim in [1,2,3]:
            col=[f'Q{dim}_{q}' for q in [10,25,50,75,90]]
            early=fs[i][col].values
            late=fs[j][col].values
            for a in range(60):
                for arm in ['peer','self','A','C3']:
                    take=same[a]&(np.arange(60)!=a)
                    if arm=='self': take=np.arange(60)==a
                    if arm in ('A','C3'):
                        row=np.round(m[arm][a],12)
                        take=same[a]&(row==min(row[same[a]]))
                    err=early[take].mean(0)-late[a]
                    qrows.append([pair,dim,codes[a],arm,np.mean(err**2),*err])
    names=['pair','scope','arm']
    fields=['top1','top3','top5','mrr','mean_rank','tie_size']
    detail=pd.DataFrame(rows,columns=names+['code','group']+fields+['self_d','other_d','nearest_other'])
    emit('retrieval',detail)
    emit('distances',pd.DataFrame(dist,columns=['pair','arm','query','candidate','d2']))
    sc=pd.DataFrame(scores,columns=names+fields)
    avg=sc.groupby(['scope','arm'])[fields].mean().reset_index().assign(pair='pooled')
    emit('scores',pd.concat([sc,avg]))
    e=pd.DataFrame(qrows,columns=['pair','dim','code','arm','mse','e10','e25','e50','e75','e90'])
    emit('distribution',e)
    rmse=np.sqrt(e.groupby('arm').mse.mean())
    emit('rmse',np.sqrt(e.groupby(['pair','dim','arm']).mse.mean()).rename('rmse').reset_index())
    means={a:np.mean([v for (key,k),v in stats.items() if k==a],0) for a in m}
    null=pd.DataFrame({a:v[:,3] for a,v in means.items()})
    emit('null',null.assign(rep=np.arange(200)))
    tests=[]
    for a,b in [('C1','B'),('C2','B'),('C3','A')]:
        x=means[a][:,3]; delta=x-means[b][:,3]
        tests.append([a,b,delta[0],pval(x),pval(delta),max(pval(x),pval(delta))])
    test=pd.DataFrame(tests,columns=['arm','base','gain','p_id_or_conditional','p_gain','p'])
    test['holm']=holm(test.p.values)
    emit('tests',test)
    ix=[0,1,3]
    pure=any(all(np.all(means[a][0,ix]-means[b][0,ix]>=.01) for b in ['B','D1','D2'])
             and means[a][0,3]>.413115 and test.holm[k]<.05 for k,a in enumerate(['C1','C2']))
    by_dim=e.groupby(['dim','arm']).mse.mean().unstack()
    gates=dict(stability=life.passed.all(),pure=pure,increment=test.gain[2]>0 and test.holm[2]<.05,
               distribution=rmse.C3<rmse.peer and (by_dim.C3<by_dim.peer).all() and e.mse.notna().all(),
               coverage=t.valid.all() and all(f.missing_controls.sum()==0 for f in fs)
               and (t.loc[t.arm!='B','event_hold']>0).all())
    result=dict(gates={k:bool(v) for k,v in gates.items()},rmse=rmse.to_dict(),
        status='PASS' if all(gates.values()) else 'HOLD_NEGATIVE',
        cross_stratum=int((g[p]!=g).sum()),fixed_points=int((p[1:]==np.arange(60)).sum()))
    path=Path(P+'result.json')
    if path.exists(): assert json.loads(path.read_text())==result
    else: path.write_text(json.dumps(result,indent=2))
    print(avg[avg.scope=='peer'].round(5).to_string(index=False),test.to_string(index=False),result,sep='\n')
