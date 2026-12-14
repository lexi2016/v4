"""Pre-registered exposure-management tests. No individual price stops."""
import numpy as np
import pandas as pd

ARMS=("COMBO","CAP","COOL")

def setup(q,choices,out):
    n=len(q.si)
    ranks=np.full((n,len(q.codes)),np.nan)
    for t,i in enumerate(q.si):
        if i>=60:
            valid=(q.flags[i]>0)&(q.streak[i]>=61)
            ranks[t,valid]=pd.Series(q.c[i,valid]/q.c[i-60,valid]-1).rank(pct=True).to_numpy()
    q.rank=ranks
    q.rs={s.signal:bool(ranks[s.t,q.index[s.code]]>=.8)
          for s in choices[(choices.tag=='F1')&(choices.decision=='PASS')].itertuples()}
    assert len(q.rs)==307
    def oscillator(i,j):
        k=d=50.
        if q.streak[i,j]<9:return np.nan
        for u in range(i-int(q.streak[i,j])+9,i+1):
            low=q.l[u-8:u+1,j].min()
            rsv=100*(q.c[u,j]-low)/max(.01,q.h[u-8:u+1,j].max()-low)
            k=(2*k+rsv)/3
            d=(2*d+k)/3
        return 3*k-2*d
    q.osc={key:oscillator(q.si[int(key.split('-')[0])],q.index[key.split('-')[1]])
           for key,passed in q.rs.items() if passed}
    assert len(q.osc)==69
    pd.DataFrame(q.osc.items(),columns=['signal','J']).to_csv(out/'osc.csv',index=False)
    pd.DataFrame([(s,ranks[int(s.split('-')[0]),q.index[s.split('-')[1]]],v) for s,v in q.rs.items()],
                 columns=['signal','rank_pct','pass_rs']).to_csv(out/'rs.csv',index=False)

def exit_reason(q,p,t,i,j,priced):
    if t-p.entry>=39:return 'H40'
    if q.tag in ARMS and q.rank[t,j]<.5:return 'RS_EXIT'
    return ''

def multiplier(history):
    if len(history)<21:return 1.
    a=np.array(history[-21:],float)
    vol=np.std(a[1:]/a[:-1]-1,ddof=1)*np.sqrt(252.)
    return float(np.clip(.15/vol,.3,1.)) if vol>0 else 1.

def holm(out):
    d = pd.read_csv(out/'daily.csv')
    nav = d.pivot(index='t',columns=['tag','ticks'],values='nav')
    x = np.diff(np.log(np.vstack((np.full((1,len(nav.columns)),1e8),nav.values))),axis=0)
    returns = pd.DataFrame(x,columns=nav.columns)
    rng = np.random.default_rng(6901)
    starts = rng.integers(len(x),size=(9999,23))
    results = []
    table = pd.read_csv(out/'master.csv').set_index(['tag','ticks'])
    for tag in ARMS:
        res = dict(tag=tag)
        for k in (5,1):
            dx = (returns[tag,k]-returns['F1',k]).to_numpy()
            centered = dx-dx.mean()
            cs = np.r_[0,np.cumsum(np.tile(centered,2))]
            totals = (cs[starts[:,:22]+40]-cs[starts[:,:22]]).sum(axis=1)
            totals += cs[starts[:,22]+23]-cs[starts[:,22]]
            res['p'+str(k)] = (1+np.sum(totals>=dx.sum()))/10000
            res['target'+str(k)] = bool((k!=5 or table.loc[(tag,k),'mdd']<=.22) and table.loc[(tag,k),'idle']<.9 and table.loc[(tag,k),'total']>table.loc[('BM0',k),'total'])
        res['joint_p'] = max(res['p5'],res['p1'])
        results.append(res)
    prior=0.
    for i,r in enumerate(sorted(results,key=lambda item:item['joint_p'])):
        prior = min(1.,max(prior,(3-i)*r['joint_p']))
        r.update(holm=prior,significant=prior<=.05,both_target=r['target5'] and r['target1'])
    pd.DataFrame(results).to_csv(out/'holm.csv',index=False)
