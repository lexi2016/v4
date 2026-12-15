"""Add an equal second lot from pooled idle cash. No proceeds from the next open fund today's orders."""
from types import SimpleNamespace
import numpy as np
import pandas as pd
from mechanism import a, one, old, reconcile

N = 199


def lot(m,k,r,high,tilt,picks=None):
    nav = r['daily_nav']/1e5
    hold = r['daily_holdings']/1e5
    qualified = high & m.in_band[k] & m.on
    excess = np.zeros_like(nav)
    used = np.zeros_like(nav)
    reserve = np.zeros_like(nav)
    bought = []
    orders = []
    for t in old.records(r):
        i = t['entry_bar']-1
        j = t.get('exit_bar',len(nav)-1)
        assert all(b['sig_bar']<b['exec_bar'] for b in t['actions'])
        assert t['actions'][0]['sig_bar']==i and (not tilt or m.on[i])
        add = bool(tilt and (qualified[i] if picks is None else (k,i) in picks))
        orders.append((i,add))
        # A strong-day trim in the old E book can be restored on a later FULL day.
        # Reserve the remaining cash of this trade, even if the restore is rejected.
        restores = [z['sig_bar'] for z in t['actions'] if z['action']=='RESTORE']
        restores += [z['sig_bar'] for z in r['expired_restores'] if i<z['sig_bar']<j]
        for d in restores:
            assert reserve[d]==0 and nav[d]>hold[d]>0
            reserve[d] = (nav[d]-hold[d])*(1+int(add))
        if add:
            assert m.in_band[k,i] and nav[i]>0 and hold[i]==0
            bought.append(i)
            excess[i+1:j+1] = np.diff(nav[i:j+1])
            used[i+1:j+1] = hold[i+1:j+1]
    for t in r['rejected_entries']:
        assert t['kind']=='ENTRY'
        i = t['sig_bar']
        orders.append((i,bool(tilt and qualified[i])))
    for i,add in orders:
        assert reserve[i]==0 and hold[i]==0
        reserve[i] = nav[i]*(1+int(add))
    return (nav+np.cumsum(excess),hold+used,reserve,len(old.records(r)),bought)


def view(m,lots):
    nav,hold,reserve = [np.stack([part[j] for part in lots]) for j in range(3)]
    v = nav.mean(axis=0)
    gross = hold.mean(axis=0)/v
    slack = (nav-hold-reserve).sum(axis=0)
    assert slack.min()>=-1e-9 and gross.max()<=1+1e-10 and gross.min()>=0
    return SimpleNamespace(nav=nav,hold=hold,v=v,exposure=gross,min_cash=slack.min()*1e5,
                           n=sum(row[3] for row in lots),extra=sum(len(row[4]) for row in lots),
                           ret=v/np.r_[1.,v[:-1]]-1)


def describe(m,r,name,fee):
    metrics = dict(model=name,fee=fee,entries=r.n,boost=r.extra,exposure=r.exposure.mean(),
                   peak_exposure=r.exposure.max(),min_cash=r.min_cash,**old.stats(r.v,m.cal))
    for label,mask in [('all',np.ones_like(m.on[None,:]).repeat(60,axis=0)),
                       ('II',m.cls==2),('resII',m.res[:,:,0]==2)]:
        for state in ('strong','weak'):
            g = a.cell(m,r,mask,state)
            for field in ('net','dd','pnl_pp','carry'):
                metrics[f'{state}_{label}_{field}'] = g[field]
    assert abs(metrics['weak_all_pnl_pp']+metrics['strong_all_pnl_pp']-metrics['full']*100)<1e-8
    return metrics


def simulate(m,fee):
    accounts,totals,events,records = {},[],[],{}
    for policy in ('R','E','G','fast','res'):
        book = [one(m,k,policy,fee) for k in range(60)]
        records[policy] = book
        ev = pd.DataFrame([z for k,(s,b) in enumerate(zip(m.pool,book))
                            for z in a.trades(m,k,s,b,policy,m.wave[s.ts_code])])
        if policy in ('R','G','E'):
            reconcile(m,'proxy','All_I',policy,fee,ev,np.stack([b['daily_nav']/1e5 for b in book]))
        for tilt in ([False,True] if policy in ('G','res') else [False]):
            tag = {('G',True):'tilt',('res',True):'joint'}.get((policy,tilt),policy)
            lots = [lot(m,k,b,m.res[k,:,0]==2,tilt) for k,b in enumerate(book)]
            acc = view(m,lots)
            accounts[tag] = acc
            metrics = describe(m,acc,tag,fee)
            totals.append(metrics)
            g = ev.copy()
            g['restores'] = [sum(act['action']=='RESTORE' for act in tr['actions'])
                             for b in book for tr in sorted(old.records(b),key=lambda t:t['entry_bar'])]
            g['residual_ii'] = [m.res[m.codes.index(z.code),z.i,0]==2 for z in ev.itertuples()]
            g['units'] = [1+int(z.i in lots[m.codes.index(z.code)][4]) for z in ev.itertuples()]
            g['actual_pp'] = g.pnl_pp*g.units
            g['ref_amount'] = [book[m.codes.index(z.code)]['daily_nav'][z.i] for z in ev.itertuples()]
            assert abs(g.actual_pp.sum()-100*metrics['full'])<1e-8
            assert int((g.units==2).sum())==acc.extra
            if tilt:
                assert ((g.units==2)==(g.residual_ii & g.holding.ge(0)&g.holding.lt(.10))).all()
            events.append(g.assign(model=tag,fee=fee))
    if fee==30:
        e = [v for v in totals if v['model']=='E'][0]
        np.testing.assert_allclose([e['strong_II_net'],e['weak_II_net'],e['weak_II_pnl_pp']],
            [.1126632491899846,-.05100341715666201,-2.8012475278405597],atol=1e-12,rtol=0)
    return accounts,totals,pd.concat(events,ignore_index=True),records


def mismatch(m,fee,joint,ev,records):
    # The donor map is fixed for the whole period and carries no returns or prices.
    rng = np.random.default_rng(260401)
    alternate = np.random.default_rng(260402)
    cache = {}
    base = ev[ev.model=='joint'].copy()
    base['quarter'] = pd.to_datetime(base.signal).dt.to_period('Q')
    strata = []
    for _,g in base.groupby('quarter'):
        items = [(m.codes.index(z.code),z.i) for z in g.itertuples() if m.in_band[m.codes.index(z.code),z.i]]
        strata.append((items,int(g.units.eq(2).sum())))
    def record(test,runid,acc):
        return dict(test=test,draw=runid,fee=fee,entries=acc.n,boost=acc.extra,
                    exposure=acc.exposure.mean(),min_cash=acc.min_cash,**old.stats(acc.v,m.cal))
    for j in range(N):
        donor = rng.permutation(60)
        while (donor==np.arange(60)).any():
            donor = rng.permutation(60)
        lots = []
        for k,d in enumerate(donor):
            high = m.res[d,:,0]==2
            key = (k,np.packbits(high).tobytes())
            if key not in cache:
                cache[key] = lot(m,k,one(m,k,'res',fee,d),high,True)
            lots.append(cache[key])
        yield record('shuffle',j,view(m,lots))
        chosen = set()
        for keys,n in strata:
            chosen.update(keys[ix] for ix in alternate.choice(len(keys),size=n,replace=False))
        assert len(chosen)==joint.extra
        matched = view(m,[lot(m,k,b,m.res[k,:,0]==2,True,chosen)
                          for k,b in enumerate(records['res'])])
        assert (matched.n,matched.extra)==(joint.n,joint.extra)
        yield record('equal_count',j,matched)
        if j in (0,99,198):
            print('random',fee,j+1,'of',N,flush=True)
