"""Final 60-name mechanism test. Pinned inputs, fresh output, no search."""
from pathlib import Path
import argparse
import json
import sys
import numpy as np
import pandas as pd
from mechanism import prepare, entry_test, old, PINS, HERE
from pathways import explain
from capital import simulate,mismatch,N
from test_w2604 import test


def sweep(m,fee,out):
    first,signals = entry_test(m,fee)
    accounts,metrics,events,books = simulate(m,fee)
    print('actual accounts',fee,flush=True)
    fixed,days,shadow = explain(m,books['E'],fee)
    if fee==30:
        fixed.to_csv(out/'weak_trades.csv',index=False)
        days.to_csv(out/'weak_days.csv',index=False)
    print('fixed-entry decomposition',fee,flush=True)
    rand = pd.DataFrame(mismatch(m,fee,accounts['joint'],events,books))
    joint = accounts['joint']
    stats = {}
    for key,g in rand.groupby('test'):
        assert len(g)==N
        stats[key] = dict(median=g.full.median(),q05=g.full.quantile(.05),q95=g.full.quantile(.95),
                 median_dd=g.dd.median(),median_exposure=g.exposure.median(),median_boost=g.boost.median(),
                 upper=(1+(g.full>=joint.v[-1]-1).sum())/(N+1))
    for tag in ('R','G','res'):
        stats['vs_'+tag] = m.ledger.paired_circular_block_bootstrap(joint.ret-accounts[tag].ret,20,9999,220304)
    inc = (joint.nav[:,-1]-accounts['R'].nav[:,-1])*100/60
    assert abs(inc.sum()-100*(joint.v[-1]-accounts['R'].v[-1]))<1e-9
    stats.update(worst_drop_one_pp=inc.sum()-max(inc),max_name=m.codes[int(inc.argmax())],
                 max_positive_pp=max(inc))
    return dict(entry=pd.DataFrame(first),turn_trades=pd.concat(signals,ignore_index=True),
                portfolio=pd.DataFrame(metrics),positions=events,random_draws=rand,
                fixed=pd.DataFrame(shadow)),stats


def run(args):
    test()
    m = prepare(args)
    checks,data = {},[]
    for fee in (30,50):
        block,checks[str(fee)] = sweep(m,fee,args.out)
        data.append(block)
        for name,g in block.items():
            g.to_csv(args.out/(name+'.csv'),index=False,mode='x' if fee==30 else 'a',header=fee==30)
    gate = {}
    for fee,b in zip((30,50),data):
        df = b['portfolio'].set_index('model')
        rand = checks[str(fee)]
        gate['net_'+str(fee)] = df.loc['joint','full']>max(df.loc[['R','G','res'],'full'].max(),
                                                        rand['shuffle']['median'],rand['equal_count']['median'])
        if fee==30:
            gate.update(drawdown=df.loc['joint','dd']>=df.loc['R','dd'],
                        loss=df.loc['joint','weak_II_net']>df.loc['E','weak_II_net'],
                        years=sum(df.loc['joint',y]>df.loc['R',y] for y in ('2014','2015','2016'))>=2,
                        drop_one=rand['worst_drop_one_pp']>0)
    old.dump(args.out/'receipt.json',dict(gates=gate,decision='FREEZE_CANDIDATE' if all(gate.values()) else 'HOLD',
        tests=checks,inputs=PINS,code={p.name:old.sha(p) for p in HERE.glob('*.py')},
        checks=['W25 five arms','four canaries','old turnover & E/R/G fills','E II attribution',
                'next open','preopen cash including rejects','fixed initial amounts','permutation counts'],
        summary={p.name:old.sha(p) for p in args.out.glob('*.csv')},python=sys.version,grid=0,strict_pit=False,
        parent='6896a785c5a3bc065624608be0b8c56e33fcd6a3',holdout_run=False,production_allowed=False,
        buy_gate_updated=False,orders_sent=False))
    print('checked',gate,flush=True)


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for name in ('paths','prior','ref','features','prev','out'):
        p.add_argument('--'+name,type=Path,required=True)
    args = p.parse_args()
    args.out.mkdir(exist_ok=False)
    try:
        run(args)
    except Exception as exc:
        (args.out/'failure.json').write_text(json.dumps(dict(status='FAIL',error=repr(exc))))
        raise
