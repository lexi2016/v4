"""Use the frozen V2.3 ledger per independent sleeve. Keep signal and attribution clocks separate."""
from dataclasses import replace
from types import SimpleNamespace
import numpy as np
import pandas as pd
from features import private, old

BINS = ['negative','0_10','10_20','20plus','unknown']


def bucket(v):
    return BINS[np.searchsorted([0.,.1,.2],v,side='right')] if np.isfinite(v) else 'unknown'


def tighten(on, cls, small):
    return ~on & ((cls==2) | small)


def run_one(m,s,k,policy,fee):
    if policy=='R':
        return old.frozen.account(m,[s],'RUNNER',fee)
    s = replace(s,entry_signal=s.entry_signal & m.on)
    if policy=='G':
        return old.frozen.account(m,[s],'RUNNER',fee)
    assert policy in ('E','D')
    mask = ~m.on if policy=='E' else tighten(m.on,m.cls[k],m.small[k])
    ledger = m.ledger
    wide, tight = [ledger.PortfolioConfig(s1_policy=p,one_way_fee_bps=fee) for p in ('RUNNER','FULL')]
    def decide(sl,st,t,cfg):
        # The switch changes only the S1 policy, never forces a sale at a regime change.
        return ledger._evaluate_swing_close_order(sl,st,t,tight if mask[t] else wide)
    fn = private(ledger._run_portfolio_engine,_evaluate_swing_close_order=decide)
    return fn([s],m.cal,wide,'SWING')


def trades(m,k,s,r,policy,proof):
    c = s.ts_code
    v = r['daily_nav']/1e5
    last = 0
    for t in sorted(old.records(r),key=lambda row:row['entry_bar']):
        i = t['entry_bar']-1
        j = t.get('exit_bar',len(m.cal)-1)
        assert last<=i<j and s.entry_signal[i] and i==t['actions'][0]['sig_bar']
        assert (policy=='R' or m.on[i]) and all(a['exec_bar']>a['sig_bar'] for a in t['actions'])
        h = m.feat[c].at[m.cal[i],'holding_ret_checked']
        path = v[i:j+1]
        net = path[-1]/path[0]-1
        if 'net_ret' in t:
            assert abs(net-t['net_ret'])<1e-7
        leg = t['actions'][-1]
        x = leg['sig_bar']
        yield dict(code=c,signal=m.cal[i],entry=m.cal[i+1],kind=s.entry_type[i],i=i,j=j,
                   end=m.cal[j],closed='exit_bar' in t,net=net,dd=(path/np.maximum.accumulate(path)-1).min(),
                   pnl_pp=(path[-1]-path[0])*100/60,holding=h,band=bucket(h),
                   proof=int(proof.status.iloc[i]),turn3=proof.total.iloc[i],
                   class_d=m.cls[k,i],small=m.small[k,i],strong=m.on[i],
                   last_action=leg['reason'],last_signal=m.cal[x],
                   last_strong=m.on[x],last_ii=m.cls[k,x]==2,last_small=m.small[k,x],
                   trims=sum(a['reason']=='S1_RUNNER' for a in t['actions']))
        last = j


def run(m,source,name,policy,fee=30):
    group = [m.items[c][source][name] for c in m.codes]
    rows = [run_one(m,s,k,policy,fee) for k,s in enumerate(group)]
    nav = np.stack([r['daily_nav'] for r in rows])/1e5
    v = nav.mean(axis=0)
    holdings = np.stack([r['daily_holdings'] for r in rows])/1e5
    ev = pd.DataFrame([z for k,(s,r) in enumerate(zip(group,rows))
                       for z in trades(m,k,s,r,policy,m.proof[s.ts_code])])
    assert len(ev)==sum(r['filled_initial_entries'] for r in rows)
    assert abs(ev.pnl_pp.sum() - 100*(v[-1]-1))<1e-8
    assert (nav[:,0]==1).all() and not ev.duplicated(['code','signal']).any()
    if policy=='E' and fee==30:
        check = old.together(m,group,'E',m.on)
        np.testing.assert_allclose(check['daily_nav']/6e6,v,atol=1e-12,rtol=0)
        if source=='proxy':
            ref = m.ref_nav.loc[name,'E']
            assert ref.entries==len(ev)
            np.testing.assert_allclose([ref.full,ref.dd,ref.exposure],
                [v[-1]-1,check['max_drawdown'],(holdings.mean(axis=0)/v).mean()],atol=1e-12,rtol=0)
    if policy in ('R','G') and fee==30:
        check = old.frozen.account(m,group if policy=='R' else old.gated(group,m.on),'RUNNER')
        np.testing.assert_allclose(check['daily_nav']/6e6,v,atol=1e-12,rtol=0)
    if source=='real':
        assert ev.proof.eq(1).all() and ev.turn3.lt(38).all()
    metrics = dict(source=source,model=name,policy=policy,fee=fee,entries=len(ev),stocks=ev.code.nunique(),
                   opens=int((~ev.closed).sum()),wins20=int((ev.closed & ev.net.ge(.2)).sum()),
                   exposure=(holdings.mean(axis=0)/v).mean(),trims=ev.trims.sum(),
                   top5_pp=ev.loc[ev.code.isin(m.top),'pnl_pp'].sum(),**old.stats(v,m.cal))
    return SimpleNamespace(nav=nav,hold=holdings,events=ev,metrics=metrics,ret=v/np.r_[1.,v[:-1]]-1.)


def bands(m,r):
    ev = r.events
    delta = np.diff(r.nav,axis=1)
    cashflow = np.zeros((len(BINS),delta.shape[1]))
    for row in ev.itertuples():
        cashflow[BINS.index(row.band),row.i:row.j] += delta[m.codes.index(row.code),row.i:row.j]/60
    np.testing.assert_allclose(cashflow.sum(axis=0),delta.mean(axis=0),atol=1e-12,rtol=0)
    for band,change in zip(BINS,cashflow):
        g = ev[ev.band==band]
        wealth = np.r_[1.,1.+np.cumsum(change)]
        assert abs((wealth[-1]-1)*100-g.pnl_pp.sum())<1e-8
        yield dict(policy=r.metrics['policy'],band=band,entries=len(g),stocks=g.code.nunique(),
                   opens=(~g.closed).sum(),mean=g.net.mean(),median=g.net.median(),win=g.net.gt(0).mean(),
                   mean_trade_dd=g.dd.mean(),median_trade_dd=g.dd.median(),pnl_pp=g.pnl_pp.sum(),
                   dd=(wealth/np.maximum.accumulate(wealth)-1).min(),strong=g.strong.sum())


def cell(m,r,mask,state):
    keep = m.on[:-1] if state=='strong' else ~m.on[:-1]
    selected = mask[:,:-1]
    start = (r.nav[:,:-1]*selected).sum(axis=0)
    pnl = (np.diff(r.nav,axis=1)*selected).sum(axis=0)
    held = (r.hold[:,:-1]*selected).sum(axis=0)
    assert np.all(start>0)
    gain,dd = old.ret_dd((pnl/start*keep)[None,:])
    return dict(net=gain[0],dd=dd[0],pnl_pp=pnl[keep].sum()*100/60,
                n_mean=selected[:,keep].sum(axis=0).mean(),carry=(held[keep]/start[keep]).mean(),
                series=pnl/start*keep)


def split(m,r,dim,cls):
    for state in ('strong','weak'):
        daily = {}
        for size,mask in [('all',np.ones_like(m.small)),('small',m.small),('large',~m.small)]:
            for k in (0,1,2):
                g = cell(m,r,mask if not k else mask & (cls==k),state)
                daily[size,k] = g.pop('series')
                yield dict(dimension=dim,market=state,size=size,dna=k,**g)
        # Equalize the size mix each date. Keep observed sleeves inside each cell.
        for k in (1,2):
            v = (daily['small',k]+daily['large',k])/2
            ret,dd = old.ret_dd(v[None,:])
            yield dict(dimension=dim,market=state,size='balanced',dna=k,net=ret[0],dd=dd[0])


def summary(m,r):
    row = dict(r.metrics)
    for state in ('strong','weak'):
        for prefix,mask in [('all',np.ones_like(m.small)),('II',m.cls==2),('I',m.cls==1)]:
            z = cell(m,r,mask,state)
            for key in ('net','dd','pnl_pp','carry'):
                row[f'{state}_{prefix}_{key}'] = z[key]
        assert abs(row[state+'_all_pnl_pp']-sum(row[state+'_'+k+'_pnl_pp'] for k in ['I','II']))<1e-8
    assert abs(row['strong_all_pnl_pp']+row['weak_all_pnl_pp']-100*row['full'])<1e-8
    return row
