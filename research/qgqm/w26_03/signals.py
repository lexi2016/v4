"""Bind EOD fields to the original decision day. No outcome or ranking filters."""
from pathlib import Path
import argparse
import json
import sys
import numpy as np
import pandas as pd
from ingredients import HERE, KEY, FIELDS, sha
PREV = HERE.parent/'w26_02_dna'
sys.path.insert(0,str(PREV))
import interaction as old


def attach(events,features):
    if not (events.entry>events.signal).all():
        raise ValueError('entry must follow the signal')
    joined=events.merge(features,how='left',left_on=['code','signal'],right_on=KEY,
                        validate='many_to_one',indicator=True)
    if not joined['_merge'].eq('both').all():
        raise ValueError('missing signal day projection')
    return joined.drop(columns=KEY+['_merge'])


def run(args):
    assert __debug__ and sha(PREV/'interaction.py')=='5c7fd42ccf3da02f970ac526420dddb2e0411712b862cd03df7e135a8ff960a3'
    assert sha(args.whole)=='56c230a174cd1bc4d29bb5b6fcc51fafcc17a3f54c25b90e3422937b72fc63a2'
    target=pd.read_csv(args.whole).set_index(['model','arm'])
    receipt=json.loads((args.out/'eod.json').read_text())
    p=args.out/'legacy60_eod_features.parquet'
    assert sha(p)==receipt['feature_sha'] and receipt['script']==sha(HERE/'ingredients.py')
    assert receipt['recovery_code']==sha(HERE/'recover.py')
    features=pd.read_parquet(p)
    assert len(features)==91271 and not features.duplicated(KEY).any()
    assert features.attrs['strict_pit'] is False
    m=old.load(args.paths,args.prior)
    on=m.prior.MOM.to_numpy(bool)
    items={c:old.build(m,c) for c in m.codes}
    events=[]
    for name in (*old.FIVE,'W22'):
        group=[items[c][name] for c in m.codes]
        for arm in 'ABE':
            r=old.baseline(m,name,group) if arm=='A' else old.together(m,group,arm,on)
            ref=target.loc[(name,arm)]
            assert ref.entries==len(old.records(r))
            np.testing.assert_allclose([ref.full,ref.dd],[r['total_nav_ret'],r['max_drawdown']],atol=1e-12,rtol=0)
            for trade in old.records(r):
                code=trade['ts_code']
                k=m.codes.index(code)
                i=trade['actions'][0]['sig_bar']
                assert i+1==trade['entry_bar'] and (arm=='A' or on[i])
                events.append(dict(model=name,arm=arm,code=code,signal=m.cal[i],entry=trade['entry_date'],
                    market='strong' if on[i] else 'weak',dna=m.cls[k,i],kind=group[k].entry_type[i]))
    z=attach(pd.DataFrame(events),features)
    assert len(z)==target.entries.sum() and not z.duplicated(['model','arm','code','signal']).any()
    z.sort_values(['model','arm','signal','code']).to_csv(args.out/'signal_features.csv',index=False)
    q=z.groupby(['model','arm']).agg(entries=('code','size'),turn_count=('turnover_rate','count'),
        mv_count=('circ_mv','count'),holding_count=('holding_ret','count'),
        turn_checked=('turnover_rate_checked','count'),holding_checked=('holding_ret_checked','count'),
        turn_median=('turnover_rate_checked','median'),mv_median_wan=('circ_mv','median'),
        holding_median=('holding_ret_checked','median'))
    q.to_csv(args.out/'signal_coverage.csv')
    print('18 unchanged ledgers',len(z),'bindings',len(z.drop_duplicates(['code','signal'])),'unique keys')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for k in ('out','paths','prior','whole'):
        parser.add_argument('--'+k,type=Path,required=True)
    run(parser.parse_args())
