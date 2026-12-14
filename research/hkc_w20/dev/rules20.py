import numpy as np
import pandas as pd


def setup(q, choices, out):
    pc = np.roll(q.c, 1, axis=0)
    pc[0] = np.nan
    tr = np.maximum(pc, q.h) - np.minimum(pc, q.l)
    q.atr = pd.DataFrame(np.where(q.valid, tr, np.nan)).rolling(14).mean().to_numpy()
    close = pd.DataFrame(np.where(q.valid, q.c, np.nan))
    yellow = sum(close.rolling(k).mean().to_numpy() for k in [14,28,57,114])/4
    q.breach = (q.c < yellow)
    q.double = q.breach & np.roll(q.breach, 1, axis=0)
    q.double[0] = False
    q.rs = {}
    rows = []
    for s in choices[(choices.tag=='F1') & (choices.decision=='PASS')].itertuples():
        i,j = q.si[s.t],q.index[s.code]
        valid = (q.flags[i]>0) & (q.streak[i]>=61)
        assert i>=60 and valid[j]
        values = q.c[i,valid]/q.c[i-60,valid]-1
        mid = np.median(values)
        ret = q.c[i,j]/q.c[i-60,j]-1
        q.rs[s.signal] = bool(ret>mid)
        rows.append((s.signal, s.date, q.l[i,j], ret, mid, len(values), q.rs[s.signal]))
    assert len(rows)==len(q.rs)==307
    pd.DataFrame(rows,columns='signal date floor ret60 median60 universe pass_rs'.split()).to_csv(out/'rs.csv',index=False)


def exit_reason(q,p,t,i,j,priced):
    if q.tag in ('A','B') and priced:
        low = q.l[q.si[p.entry-1],j]
        if q.l[i,j] <= low:
            return 'LOW_T0'
        if q.tag=='B' and q.double[i,j]:
            return 'YELLOW_2'
        if q.tag=='A':
            p.peak = max(getattr(p,'peak',-np.inf),q.c[i,j])
            if np.isfinite(q.atr[i,j]):
                p.trail = max(getattr(p,'trail',-np.inf),p.peak-3*q.atr[i,j])
            if q.c[i,j] <= getattr(p,'trail',-np.inf):
                return 'ATR3'
    return 'H40' if t-p.entry>=39 else ''


def holm(out):
    d = pd.read_csv(out/'daily.csv')
    nav = d.pivot(index='t',columns=['tag','ticks'],values='nav')
    x = np.diff(np.log(np.vstack((np.full((1,len(nav.columns)),1e8),nav.values))),axis=0)
    returns = pd.DataFrame(x,columns=nav.columns)
    rng = np.random.default_rng(6901)
    starts = rng.integers(len(x),size=(9999,23))
    results = []
    table = pd.read_csv(out/'master.csv').set_index(['tag','ticks'])
    for tag in ['A','B','C']:
        res = dict(tag=tag)
        for k in (5,1):
            dx = (returns[tag,k]-returns['F1',k]).to_numpy()
            centered = dx-dx.mean()
            cs = np.r_[0,np.cumsum(np.tile(centered,2))]
            totals = (cs[starts[:,:22]+40]-cs[starts[:,:22]]).sum(axis=1)
            totals += cs[starts[:,22]+23]-cs[starts[:,22]]
            res['p'+str(k)] = (1+np.sum(totals>=dx.sum()))/10000
            res['target'+str(k)] = bool(table.loc[(tag,k),'mdd']<=.22 and table.loc[(tag,k),'total']>table.loc[('BM0',k),'total'])
        res['joint_p'] = max(res['p5'],res['p1'])
        results.append(res)
    prior=0.
    for i,r in enumerate(sorted(results,key=lambda item:item['joint_p'])):
        prior = min(1.,max(prior,(3-i)*r['joint_p']))
        r.update(holm=prior,significant=prior<=.05,both_target=r['target5'] and r['target1'])
    pd.DataFrame(results).to_csv(out/'holm.csv',index=False)
