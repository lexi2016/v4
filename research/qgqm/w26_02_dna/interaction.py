"""Attribute actual V2.3 sleeve P&L by information known at the previous close."""
from dataclasses import replace
import json
from functools import partial
from types import SimpleNamespace
import argparse
from pathlib import Path
import sys
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
BASE = HERE.parent/'w26_02'
sys.path.insert(0, str(BASE))
from run import frozen, sha, dump, require, dataset, W03
from replay import native, gated, dynamic, records


FIVE = ('B1_common','C_match','C_anti','All_I','All_II')
PINS = {
    'plan':'7c029a8d817653d5da6241d6988010279347e964deb3b0b1d2c7604672d5fb92',
    'daily':'e157fc5b9208da3de87e9682268336ccc4dac0b590f70aa3e1d2fb346c282458',
    'receipt':'a1d91cb36460cec36d37ae989bed64688f7a0ef8eebc959d0aabd06b10ea28e5',
    'run':'7ce53f14dc2cedb46049899b85a9bb248476d560fcff6c9ce62f4d961193913e',
    'replay':'7dc627fd8e8bdb551726500272cfb1b09b0629e69f6a644ca234621639041ab1',
    'w03':'62b2d92901ccbd4fdeef862ac4863a6b9442fd35252ec7ec4486f95e6176cdda'}


def load(paths_file, prior):
    for k, p in dict(plan=HERE/'PLAN.md', run=BASE/'run.py', replay=BASE/'replay.py',
                     w03=W03/'freeze.json', receipt=prior/'receipt.json', daily=prior/'daily.csv').items():
        require(not p.is_symlink() and sha(p)==PINS[k], 'identity '+k)
    for k, v in json.loads((W03/'freeze.json').read_text()).items():
        require(sha(W03/k)==v, k)
    m = frozen.bind(paths_file)
    frozen.snapshots(m)
    m.prior = pd.read_csv(prior/'daily.csv',index_col='date')
    m.meta = json.loads((prior/'receipt.json').read_text())['market']
    assert list(m.prior.index)==m.cal and tuple(m.new.ARMS)==FIVE
    assert m.prior[['LEVEL','MOM']].isin([0,1]).all().all()
    m.reference = json.loads(Path(json.loads(paths_file.read_text())['ref25']).read_text()
                             )['schemes']['W25_DNA2_MAIN']['arms']
    m.cls = np.stack([m.dna[c][1][:,0] for c in m.codes]).astype(int)
    assert np.isin(m.cls,[1,2]).all() and ((m.cls==1).sum(axis=0)==30).all()
    return m


def profiles(x):
    rev = 1.-x
    rev[:,0] = 3.-x[:,0]
    i, ii = x.copy(), x.copy()
    i[:,0], ii[:,0] = 1., 2.
    return (np.zeros_like(x), x, rev, i, ii)


def build(m,c):
    old, ref, z, jumps = frozen.templates(m,c)
    assert not jumps
    item = dataset(m,c)
    flags = {k:getattr(item.native,k) for k in ('runner_ok','runner_break','white_break')}
    arm = {k:replace(m.new.route_dna2_sleeve(z,x,is_dna2=True),**flags)
           for k,x in zip(FIVE,profiles(m.dna[c][1]),strict=True)}
    assert np.array_equal(arm['C_match'].entry_signal,ref.entry_signal)
    arm['W22'] = replace(old,**flags)
    return arm


def baseline(m,name,group):
    result = native(m,group,False)
    if name in FIVE:
        ref = m.reference[name]
        summary = m.new._compact_ledger(result,sum(d<'2016' for d in m.cal),'SWING')
        require(summary == ref['ledgers']['SWING'], 'original SWING mismatch '+name)
        typ = pd.Series(np.concatenate([s.entry_type[s.entry_signal] for s in group])).value_counts()
        require(typ.to_dict()==ref['signals']['by_entry'], 'original trigger mismatch '+name)
    return result


def ret_dd(ret):
    """Each row is one wealth path. Non-selected dates have flat wealth."""
    curve = np.cumprod(1.+ret,axis=1)
    peak = np.maximum(1.,np.maximum.accumulate(curve,axis=1))
    return curve[:,-1]-1., (curve/peak-1).min(axis=1)



def stats(nav,cal):
    v = np.r_[1.,nav]
    assert v.min()>0
    stats = {'full':v[-1]-1,'dd':(v/np.maximum.accumulate(v)-1).min()}
    for y in ('2014','2015','2016','1415'):
        ix = np.flatnonzero(np.array([d<'2016' if y=='1415' else d.startswith(y) for d in cal]))
        seg = v[ix[0]:ix[-1]+2]
        stats[y] = seg[-1]/seg[0]-1
        stats['dd_'+y] = (seg/np.maximum.accumulate(seg)-1).min()
    return stats


def together(m,group,arm,on):
    if arm=='E':
        return dynamic(m,group,on,False)
    return native(m,group if arm=='A' else gated(group,on),False)


def attribution(m,name,group,arm,on,result):
    # Nav units are one original 100k sleeve. Membership at t labels the full next interval.
    rows = [together(m,[s],arm,on) for s in group]
    nav = np.stack([v['daily_nav'] for v in rows])/1e5
    np.testing.assert_allclose(nav.sum(axis=0)*1e5,result['daily_nav'],atol=1e-6,rtol=0)
    assert (nav[:,0]==1.).all()
    opened = np.zeros_like(nav,dtype=int)
    for k,r in enumerate(rows):
        for tr in records(r):
            i = tr['entry_bar']-1
            assert tr['actions'][0]['sig_bar']==i and (arm=='A' or on[i])
            opened[k,i] += 1
    cls = m.cls[[m.codes.index(s.ts_code) for s in group]]
    cells = []
    for c in (1,2):
        take = cls[:,:-1]==c
        beg = (nav[:,:-1]*take).sum(axis=0)
        pnl = (np.diff(nav,axis=1)*take).sum(axis=0)
        for up,reg in [(True,'strong'),(False,'weak')]:
            keep = on[:-1]==up
            gain,dd = ret_dd((np.divide(pnl,beg,out=np.zeros_like(pnl),where=beg>0)*keep)[None,:])
            cells.append(dict(model=name,arm=arm,market=reg,dna=c,days=int(keep.sum()),
                net=gain[0],dd=dd[0],contribution_pp=pnl[keep].sum()*100/len(group),
                entries=int((opened[:,:-1]*take*keep).sum())))
    assert abs(sum(z['contribution_pp'] for z in cells)-100*result['total_nav_ret'])<1e-7
    assert sum(z['entries'] for z in cells)==result['filled_initial_entries']
    return cells,nav


def isolated(m,sl,i,policy,fee,on):
    one = replace(sl,entry_signal=np.arange(len(on))==i)
    if policy=='MOM':
        # Pass fee only to a private facade, without changing shared execution functions.
        ns = dict(vars(m.ledger))
        ns['PortfolioConfig'] = partial(m.ledger.PortfolioConfig,one_way_fee_bps=fee)
        r = dynamic(SimpleNamespace(ledger=SimpleNamespace(**ns),cal=m.cal),[one],on,False)
    else:
        r = frozen.account(m,[one],policy='NATIVE' if policy=='V22' else policy,
                           fee=fee,legacy=policy=='V22')
    trades = records(r)
    assert len(trades)==1 and trades[0]['entry_bar']==i+1
    assert all(a['exec_bar']>a['sig_bar'] for a in trades[0]['actions'])
    return r,trades[0]


def fixed(m,name,group,b,by_stock,on):
    """Compare the same B tickets, with exactly the same principal in all four arms."""
    ix = {c:k for k,c in enumerate(m.codes)}
    for fee in (30,50):
        for policy in ('V22','FULL','RUNNER','MOM'):
            nav,hold = np.zeros((2,len(on)))
            busy = np.zeros((len(group),len(on)),int)
            overlaps = trims = 0
            for t in sorted(records(b),key=lambda t:t['entry_bar']):
                k,i = ix[t['ts_code']],t['entry_bar']-1
                principal = by_stock[k,i]/len(group)
                r,u = isolated(m,group[k],i,policy,fee,on)
                assert t['entry_px']==u['entry_px'] and on[i]
                nav += principal*(r['daily_nav']/1e5-1.)
                hold += principal*r['daily_holdings']/1e5
                overlaps += int(busy[k,i+1]>0)
                busy[k,i+1:u.get('exit_bar',len(on))] += 1
                trims += int(u['trims_in_position']>0)
            nav += 1.
            if policy=='V22' and fee==30:
                np.testing.assert_allclose(nav,b['daily_nav']/6e6,atol=1e-10,rtol=0)
            yield dict(model=name,bps=fee,exit=policy,entries=len(records(b)),**stats(nav,m.cal),
                       overlap=overlaps,peak_gross=(hold/nav).max(),trimmed=trims)


def run(args):
    m = load(args.paths,args.prior)
    on = m.prior.MOM.to_numpy(bool)
    items = {c:build(m,c) for c in frozen.CANARY}
    for c,arms in items.items():
        frozen.check_sleeve(m,arms['W22'],'22')
        frozen.check_sleeve(m,arms['C_match'],'25')
    small = [v['C_match'] for v in items.values()]
    for ar in 'ABE':
        attribution(m,'canary',small,ar,on,together(m,small,ar,on))
    print('3 stocks ABE OK',flush=True)
    for c in m.codes:
        if c not in items:
            items[c] = build(m,c)
    groups = {s:[items[c][s] for c in m.codes] for s in (*FIVE,'W22')}
    original = {s:baseline(m,s,group) for s,group in groups.items()}
    print('5 native SWING accounts reconciled',flush=True)
    cells,totals,exits,returns = [],[],[],{}
    for name,group in groups.items():
        for ar in 'ABE':
            r = original[name] if ar=='A' else together(m,group,ar,on)
            v = r['daily_nav']/6e6
            if name in ('C_match','W22'):
                old = 'W25_01B' if name=='C_match' else name
                col = old+('_none_A' if ar=='A' else '_MOM_'+ar)
                np.testing.assert_allclose(v,m.prior[col].values,atol=1e-10,rtol=0)
            block,stock = attribution(m,name,group,ar,on,r)
            cells.extend(block)
            returns[name,ar] = r['daily_ret']
            totals.append(dict(model=name,arm=ar,entries=r['filled_initial_entries'],
                               exposure=r['mean_daily_gross_exposure'],**stats(v,m.cal)))
            if ar=='B' and name in ('C_match','W22'):
                exits.extend(fixed(m,name,group,r,stock,on))
        print(name,'OK',flush=True)
    boot = {}
    for ar in 'ABE':
        diff = returns['C_match',ar]-returns['C_anti',ar]
        boot[ar] = m.ledger.paired_circular_block_bootstrap(diff,20,9999,220304)
    for file,rows in [('fixed',exits),('whole',totals),('cells',cells)]:
        pd.DataFrame(rows).to_csv(args.out/(file+'.csv'),index=False)
    dump(args.out/'checks.json',dict(pins=PINS,code=sha(Path(__file__)),bootstrap=boot,
        quarterly=m.checks,changed=int(np.any(m.cls!=m.cls[:,:1],axis=1).sum()),market=m.meta,
        first_three=list(frozen.CANARY),prior_reconciled=6,cells=len(cells),
        five_originals=True,parquet=m.seen,fit=0,production_allowed=False,orders_sent=False))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    for k in ('paths','prior','out'):
        parser.add_argument('--'+k,required=True,type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    run(args)
