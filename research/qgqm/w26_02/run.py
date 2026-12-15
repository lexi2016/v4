"""Reproduce QGQM W26-02 from existing immutable local artifacts only."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import time
import numpy as np
import pandas as pd
from market import breadth
from replay import records, native, dynamic, gated, paths, matched, account

HERE = Path(__file__).resolve().parent
W03 = HERE.parent / 'w25_03'
sys.path.insert(0, str(W03))
from inputs import frozen, dump, sha, require, dataset, sleeve
from portfolio import index_trades

PINS = {'plan':'d70af2dac8f1967fe0463749c06b88e792ef5723e23e070682cdf9b229c13efd',
        'market':'ee3a475079303ea8ea7ab12558f01654c774c98012a80b034c022d92fdf34a07',
        'old':'ce7ca349f2da02ac3c53469fb45ce76e9309896b8b68b2fa61fa09f18e3f78e5',
        'other':'52886a870402ada6017073bbe799ec10d3a76955b3856827e29db096663d5d61'}
NAMES = ['W22','W25_01B','All_Unified','Raw','Raw_H20']
GATES = ['LEVEL','MOM']


def build(m, c):
    old, new, _, jumps = frozen.templates(m, c)
    z = dataset(m, c)
    flags = {k:getattr(z.native, k) for k in ('runner_ok','runner_break','white_break')}
    raw = sleeve(z, z.raw)
    assert not jumps and np.array_equal(new.entry_signal, z.w25.entry_signal)
    return [replace(old, **flags), replace(new, **flags), sleeve(z, z.common), raw, raw]


def metrics(cal, nav, exposure, count):
    ret = nav / np.r_[1., nav[:-1]] - 1.
    peak = np.maximum.accumulate(np.r_[1., nav])[1:]
    crash = (cal >= '2015-06-15') & (cal <= '2015-08-31')
    annual = {str(y):np.prod(1+ret[np.char.startswith(cal, str(y))])-1 for y in range(2014,2017)}
    return dict(net=nav[-1]-1, dd=np.min(nav/peak-1), exposure=exposure.mean(), entries=int(count),
                crash=np.prod(1+ret[crash])-1, ex_crash=np.prod(1+ret[~crash])-1,
                ex_2015=(1+annual['2014'])*(1+annual['2016'])-1, **annual)


def arrays(r):
    return r['daily_nav']/r['initial_total_nav'], r['daily_gross_exposure'], r['filled_initial_entries']


def verify(r, simulated, k=0):
    for actual, val in zip(arrays(r), simulated):
        np.testing.assert_allclose(actual, val[k], rtol=0, atol=1e-10)


def run(args):
    start = time.monotonic()
    out = args.out
    require(sha(HERE/'PLAN.md') == PINS['plan'], 'plan')
    for name, sig in json.loads((W03/'freeze.json').read_text()).items():
        require(sha(W03/name)==sig, name)
    for key in ['old','other']:
        require(sha(getattr(args, key)) == PINS[key], key)
    b, info = breadth(args.market, PINS['market'])
    m = frozen.bind(args.paths)
    frozen.snapshots(m)
    b = b.loc['2014-01-01':]
    assert list(b.index)==m.cal and b.notna().all().all()
    n = len(b)
    cal = np.asarray(m.cal)
    arms = {}
    for c in frozen.CANARY:
        arms[c] = build(m,c)
        for k, v in enumerate(['22','25']):
            frozen.check_sleeve(m,arms[c][k],v)
    on = b.LEVEL.values
    tiny = [arms[c][0] for c in frozen.CANARY]
    cache = paths(m, tiny, False)
    verify(native(m,gated(tiny,on),False), account(cache,on[None,:]))
    probe = dynamic(m,tiny,on,False)
    assert all(on[r['entry_bar']-1] for r in records(probe))
    dump(out/'canary.json',dict(codes=list(frozen.CANARY),market=info,checks='A22 A25 B E'))
    print('canary', len(arms), flush=True)
    for c in m.codes:
        if c not in arms:
            arms[c] = build(m,c)
        if len(arms)%15==0:
            print('built', len(arms), round(time.monotonic()-start,1), flush=True)
    old, other = [pd.read_csv(p, index_col='date') for p in (args.old,args.other)]
    assert list(old.index)==list(other.index)==m.cal
    reference = [old.A_nav,other.W25_01B_SWING,other.All_Unified_SWING,other.Raw_SWING,other.Raw_H20]
    portfolio = [[arms[c][k] for c in m.codes] for k in range(len(NAMES))]
    baselines, err = [], {}
    for name, group, ref in zip(NAMES, portfolio, reference):
        r = native(m, group, name=='Raw_H20')
        err[name] = float(np.max(abs(r['daily_nav']-ref.values)))
        require(err[name]<=1e-4,'baseline '+name+' '+str(err))
        baselines.append(r)
    dump(out/'baseline.json',err)
    print('A verified',err,flush=True)
    rows, trades, random, checks = [], [], [], []
    daily = pd.DataFrame(index=cal)
    daily[['LEVEL','MOM']] = b[GATES].astype(int)
    for j,(name,group,a) in enumerate(zip(NAMES,portfolio,baselines)):
        h20 = name=='Raw_H20'
        cache = paths(m,group,h20)
        verify(a,account(cache,np.ones((1,n),bool)))
        def record(g, label, result, ledger=None):
            nav, exposure, count = result
            key = name+'_'+g+'_'+label
            daily[key] = nav
            daily[key+'_exp'] = exposure
            detail = dict(model=name,gate=g,arm=label)
            rows.append(dict(**detail,**metrics(cal,nav,exposure,count)))
            if ledger is None:
                return
            indexed,_ = index_trades(m,ledger,{s.ts_code:s for s in group})
            for (code,i), t in indexed.items():
                if g!='none':
                    assert b[g].iat[i]
                trades.append(dict(**detail, code=code, signal=m.cal[i], entry=t['date'], kind=t['kind'],
                    exit=t['exit_date'], reason=t['reason'], net=t['ret'], contribution_pp=t['pp'],
                    first_trim=next((x['date'] for x in json.loads(t['actions']) if x['action']=='HALF_TRIM'),'')))
        record('none','A',arrays(a),a)
        for h,g in enumerate(GATES):
            on = b[g].values
            target = native(m,gated(group,on),h20)
            verify(target,account(cache,on[None,:]))
            record(g,'B',arrays(target),target)
            half = account(cache,on[None,:],half=True)
            assert half[2][0]==a['filled_initial_entries']
            record(g,'C',[v[0] for v in half])
            e = dynamic(m,group,on,h20)
            if h20:
                for t in records(e):
                    due = t['entry_bar'] + 20
                    if due < n:
                        assert t.get('exit_sig_bar',n) < due or t['pending_order_kind']=='FULL_EXIT'
            record(g,'E',arrays(e),e)
            seed = 260215 + 2*j + h
            howmany = target['filled_initial_entries']
            masks, prob, tried = matched(cache,n,howmany,seed)
            sim = account(cache,masks)
            assert (sim[2]==howmany).all()
            for k in (0,99,198):
                verify(native(m,gated(group,masks[k]),h20),sim,k)
            for k,(v,x,num) in enumerate(zip(*sim)):
                random.append(dict(model=name,gate=g,draw=k+1,**metrics(cal,v,x,num)))
            checks.append(dict(model=name,gate=g,seed=seed,p=prob,proposals=tried,n=howmany,matched=len(masks)))
            print('checked',name,g,howmany,tried,round(time.monotonic()-start,1),flush=True)
    daily.index.name = 'date'
    daily.to_csv(out/'daily.csv',float_format='%.12g')
    for fn, data in [('results',rows),('trades',trades),('random',random)]:
        pd.DataFrame(data).to_csv(out/(fn+'.csv'),index=False)
    dump(out/'receipt.json',dict(status='DEV_COMPLETED',pins=PINS,market=info,cal_days=n,groups=checks,
        baseline_max_error=err,random_native_checks=30,research_only=True,production_allowed=False,
        buy_gate_updated=False,orders_sent=False,fit=0,panel_python_opens=m.seen,seconds=time.monotonic()-start,
        version=sys.version,numpy=np.__version__,pandas=pd.__version__,
        script_sha={p.name:sha(p) for p in HERE.glob('*.py')},inputs_sha=sha(frozen.HERE/'pins.json')))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('market','paths','old','other','out'):
        p.add_argument('--'+k,type=Path,required=True)
    a=p.parse_args()
    a.out.mkdir(exist_ok=False)
    try:
        run(a)
    except Exception as exc:
        dump(a.out/'failure.json',dict(status='FAILED',error=repr(exc)))
        raise
