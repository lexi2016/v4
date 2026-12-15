"""Three predeclared contrasts. Run on pinned 60-name artifacts only."""
from pathlib import Path
import argparse
import sys
import json
import numpy as np
import pandas as pd
from features import old, load, neutralize, build, PINS, HERE
from account import run, run_one, bands, split, summary
from test_w2603b import check


def inputs(m):
    diagnostics = neutralize(m)
    m.top = sorted(m.codes,key=lambda c:m.ranks['22'][c]['sleeve_ret'],reverse=True)[:5]
    m.items,m.proof = {},{}
    first = (*old.frozen.CANARY,'002563.SZ')
    for c in first:
        m.items[c],m.proof[c] = build(m,c)
        old.frozen.check_sleeve(m,m.items[c]['proxy']['C_match'],'25')
        k = m.codes.index(c)
        for source in ('proxy','real'):
            s = m.items[c][source]['All_I']
            for policy in ('R','G','E','D'):
                r = run_one(m,s,k,policy,30)
                assert all(a['exec_bar']>a['sig_bar'] for t in old.records(r) for a in t['actions'])
                assert all(policy=='R' or m.on[t['entry_bar']-1] for t in old.records(r))
                if policy=='E':
                    np.testing.assert_equal(r['daily_nav'],old.together(m,[s],'E',m.on)['daily_nav'])
    print('4 canaries and 12 quarterly snapshots OK',flush=True)
    for c in m.codes:
        if c not in m.items:
            m.items[c],m.proof[c] = build(m,c)
    for name in old.FIVE:
        old.baseline(m,name,[m.items[c]['proxy'][name] for c in m.codes])
    print('original five ledgers + signals reproduced',flush=True)
    return diagnostics


def turnover(m,x,y):
    a,b = x.events,y.events
    both = a.merge(b,on=['code','i'],suffixes=('_p','_r'))
    lost = a[~pd.MultiIndex.from_frame(a[['code','i']]).isin(pd.MultiIndex.from_frame(b[['code','i']]))]
    model = x.metrics['model']
    orig,new = [np.stack([m.items[c][s][model].entry_signal for c in m.codes]) for s in ('proxy','real')]
    assert len(lost)==len(a)-len(both)
    return dict(model=model,before=orig.sum(),after=new.sum(),added_signals=(new&~orig).sum(),
                lost_signals=(orig&~new).sum(),shared=len(both),new_entries=len(b)-len(both),
                lost_entries=len(lost),incomplete=lost.proof.eq(-1).sum(),missing=lost.proof.eq(-2).sum(),
                high_turn=lost.proof.eq(0).sum(),qualified_lost=lost.proof.eq(1).sum(),
                lost_pp=lost.pnl_pp.sum(),added_pp=b.pnl_pp.sum()-both.pnl_pp_r.sum(),
                shared_change_pp=both.pnl_pp_r.sum()-both.pnl_pp_p.sum(),
                lost_20=int((lost.closed & lost.net.ge(.2)).sum()),
                added_20=int((b.closed & b.net.ge(.2)).sum()-(both.closed_r & both.net_r.ge(.2)).sum()))


def study(args):
    check()
    m = load(args)
    diagnostics = inputs(m)
    out = args.out
    results = {}
    def calc(source,name,policy,fee=30):
        key = source,name,policy,fee
        if key not in results:
            results[key] = run(m,*key)
        return results[key]
    def save(name,records):
        pd.DataFrame(records).to_csv(out/(name+'.csv'),index=False)
    save('quarter',diagnostics)
    changes = []
    for name in old.FIVE:
        x,y = [calc(s,name,'R') for s in ('proxy','real')]
        change = turnover(m,x,y)
        assert abs(change['added_pp']+change['shared_change_pp']
                   -change['lost_pp']-100*(y.metrics['full']-x.metrics['full']))<1e-8
        changes.append(change)
    save('changes',changes)
    print('1/3 proxy and real',flush=True)
    e = calc('proxy','All_I','E')
    save('bands',[z for r in (calc('proxy','All_I','R'),e) for z in bands(m,r)])
    cells = list(split(m,e,'original',m.cls))+list(split(m,e,'residual',m.res[:,:,0]))
    for z in cells:
        if z['dimension']=='original' and z['size']=='all' and z['dna']:
            ref = m.ref_cells.loc['All_I','E',z['market'],z['dna']]
            np.testing.assert_allclose([z['net'],z['dd'],z['pnl_pp']],[ref.net,ref.dd,ref.contribution_pp],
                                       atol=1e-12,rtol=0)
    save('size',cells)
    for model in ('C_match','C_anti','All_I'):
        for source in ('proxy','resid'):
            calc(source,model,'E')
    print('2/3 original E and cell reconciliation',flush=True)
    for fee in (30,50):
        for model in ('All_I','C_anti'):
            for policy in ('R','G','E','D'):
                calc('proxy',model,policy,fee)
    print('3/3 gated, selective and universal exits',flush=True)
    save('summary',[summary(m,r) for r in results.values()])
    events = pd.concat([r.events.assign(source=s,model=n,policy=p,fee=f)
                        for (s,n,p,f),r in results.items()],ignore_index=True)
    save('trades',events)
    tests = {}
    def paired(key,a,b):
        diff = a.ret-b.ret
        tests[key] = m.ledger.paired_circular_block_bootstrap(diff,20,9999,220304)
    target = calc('proxy','All_I','D')
    for n in ('All_I','C_anti'):
        for p in ('R','G','E','D'):
            if (n,p)!=('All_I','D'):
                paired('D_vs_'+n+'_'+p,target,calc('proxy',n,p))
    paired('residual_match_minus_anti',calc('resid','C_match','E'),calc('resid','C_anti','E'))
    old.dump(out/'checks.json',dict(pins=PINS,top=m.top,tests=tests,quarterly=m.checks,
        entries=len(events),canaries=[*old.frozen.CANARY,'002563.SZ'],accounts=len(results),
        code={p.name:old.sha(p) for p in HERE.glob('*.py')},panel=m.seen,grid=0,fit_outcomes=0,
        checks=['orig_five','E_cells','ledger_dates','actual_pnl','wave_only','MOM_weak_block'],
        strict_pit=False,production_allowed=False,buy_gate_updated=False,orders_sent=False))
    print('OK',len(results),'accounts',len(events),'trade observations including repeated controls',flush=True)


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for k in ('paths','prior','features','ref','out'):
        p.add_argument('--'+k,required=True,type=Path)
    args = p.parse_args()
    args.out.mkdir(exist_ok=False)
    try:
        study(args)
    except Exception as exc:
        (args.out/'failure.json').write_text(json.dumps(dict(status='FAIL',error=repr(exc))))
        raise
