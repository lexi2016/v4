"""Describe prior-window patterns and later outcomes with explicit denominators."""
from csv import DictWriter
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from database import BIG, LEFT, UNOBSERVED
from rules import BITS, TAG_NAMES, TAG_TEXT

COLUMNS = ('code','event_date','rank','market_regime','in_common_pool','upper_limit','one_price_bar',
           't1_buyable','h5_net','h10_net','h10_mfe','h10_mae','path_label','window_bars_observed',
           'pre_tag_present_mask','pre_tag_assessable_mask','pre_bars_observed',
           'pre_amount20_pct','pre_pos750','pre_tag_counts','pre_tag_known_days')


def frame(folder):
    frames=[]
    for path in sorted(Path(folder).glob('*.parquet')):
        df=pq.read_table(path,columns=list(COLUMNS)).to_pandas()
        for key in ('t1_buyable','in_common_pool'):
            df[key]=df[key].eq(True)
        frames.append(df)
    if not frames:
        raise ValueError(f'NO_EVENT_PARTITIONS {folder}')
    result=pd.concat(frames,ignore_index=True)
    if result.duplicated(['event_date','code']).any():
        raise ValueError('DUPLICATE_ATLAS_EVENT')
    return result


def measure(x):
    a=x.to_numpy(dtype=float)
    a=a[np.isfinite(a)]
    return dict(observed=len(a),mean=float(a.mean()) if len(a) else None,
                win_rate=float((a>0).mean()) if len(a) else None,
                p5=float(np.quantile(a,.05)) if len(a) else None)


def proportion(num,den):
    return num/den if den else None


def pattern_rows(df, scope):
    for pool,group in (('ALL_SIGNED_QUOTES',df),('IN_COMMON_POOL',df[df.in_common_pool]),
                       ('OUTSIDE_COMMON_POOL',df[~df.in_common_pool])):
        for name,desc in [('ALL','全部'),*zip(TAG_NAMES,TAG_TEXT,strict=True)]:
            if name=='ALL':
                subset,known=group,len(group)
            else:
                bits=BITS[name]
                subset=group[(group.pre_tag_present_mask & bits) != 0]
                known=int(((group.pre_tag_assessable_mask & bits) != 0).sum())
            tradable=subset[subset.t1_buyable]
            treated=int(tradable.path_label.ne(UNOBSERVED).sum())
            positive=int(tradable.path_label.eq(BIG).sum())
            tail=int(tradable.path_label.eq(LEFT).sum())
            measurements={}
            for h in ('h5','h10'):
                measurements.update({f'{h}_{k}':v for k,v in measure(tradable[f'{h}_net']).items()})
            yield dict(scope=scope,pool=pool,pattern=name,pattern_zh=desc,
                       pre_window='T-20 through T-1',top200_count=len(group),assessable_count=known,
                       unknown_count=len(group)-known,pattern_present=len(subset),
                       pct_all_top200=proportion(len(subset),len(group)),
                       pct_among_assessable=proportion(len(subset),known),buyable_count=len(tradable),
                       complete_h10_labels=treated, true_big_meat_count=positive, one_day_left_tail_count=tail,
                       true_big_meat_rate=proportion(positive,treated), one_day_left_tail_rate=proportion(tail,treated),
                       **measurements)


def contrasts(df,scope):
    def paired(name,metric,left_mask=None):
        vs=[]
        for label in (BIG,LEFT):
            sample=df[df.path_label.eq(label)]
            if left_mask is not None:
                sample=sample.loc[left_mask.loc[sample.index]]
            values=metric.loc[sample.index].dropna()
            vs.append((len(sample),len(values),float(values.mean()) if len(values) else None))
        total_a,n_a,a=vs[0]
        total_b,n_b,b=vs[1]
        return dict(scope=scope,pre_window='T-20 through T-1',metric=name,
                    true_big_meat_total=total_a,true_big_meat_observed=n_a,true_big_meat_value=a,
                    one_day_left_tail_total=total_b,one_day_left_tail_observed=n_b,one_day_left_tail_value=b,
                    big_minus_tail=a-b if a is not None and b is not None else None)
    labels=df.path_label.isin((BIG,LEFT))
    sub=df.loc[labels].copy()
    for name in ('pre_amount20_pct','pre_pos750','pre_bars_observed'):
        yield paired(name,df[name])
    def full_series(values):
        return pd.Series(values,index=sub.index).reindex(df.index)
    counts=np.stack(sub.pre_tag_counts.to_numpy()) if len(sub) else np.empty((0,len(TAG_NAMES)),int)
    known=np.stack(sub.pre_tag_known_days.to_numpy()) if len(sub) else np.empty_like(counts)
    for j,name in enumerate(TAG_NAMES):
        assessable=df.pre_tag_assessable_mask.map(lambda mask: bool(mask & BITS[name]))
        occurrence=(df.pre_tag_present_mask & BITS[name]).ne(0).where(assessable)
        yield paired(name+'_presence_rate',occurrence.astype(float))
        count=full_series(counts[:,j].astype(float))
        # Rates use full-or-positive observability. Exact counts need all 20 days.
        valid_count=full_series((known[:,j]==20).astype(float))
        yield paired(name+'_mean_count_full_observation',count.where(valid_count.eq(1)))
        if name in ('DUAL_BULL','DUAL_BEAR','DUAL_BULL_DIVERGING'):
            observed=full_series(known[:,j])
            yield paired(name+'_mean_share_of_observed_days',count/observed.where(observed>0))
    observed_days=full_series((known[:,:4] == 20).all(axis=1).astype(float))
    yield paired('FOUR_KEY_K_TAGS_total_mean_count_full_observation',
                 full_series(counts[:,:4].sum(axis=1)).where(observed_days.eq(1)))


def write_rows(path,records):
    records=list(records)
    if not records:
        raise ValueError(f'NO_ROWS {Path(path).name}')
    with Path(path).open('x',encoding='utf-8-sig',newline='') as f:
        writer=DictWriter(f,list(records[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(records)


def sample(df, seed=20261208):
    """Select 18+18, guaranteeing both pressure years, then stratifying year/regime."""
    rng=np.random.default_rng(seed)
    output=[]
    for label in (BIG,LEFT):
        pool=df[df.path_label.eq(label)&df.t1_buyable&df.window_bars_observed.eq(41)].copy()
        pool['year']=[x.year for x in pool.event_date]
        pool=pool.sort_values(['event_date','code']).reset_index(drop=True)
        by_yr={int(k): list(v) for k,v in pool.groupby('year').indices.items()}
        by_stratum={k:list(v) for k,v in pool.groupby(['year','market_regime']).indices.items()}
        selected=[]
        def choose(indices,size):
            values=[int(i) for i in indices if int(i) not in selected]
            if len(values)<size:
                raise ValueError('ATLAS_PRESSURE_SAMPLE_SHORTAGE')
            picked=[]
            previous=set()
            for _ in range(size):
                available=[i for i in values if pool.at[i,'market_regime'] not in previous] or values
                take=int(rng.choice(available))
                previous.add(pool.at[take,'market_regime'])
                values.remove(take)
                selected.append(take)
                picked.append(take)
            return picked
        for year in (2024,2026):
            choose(by_yr[year],2)
        remaining=[year for year in sorted(by_yr) if year not in (2024,2026)]
        # Respect archive/IS/diagnostic boundaries while sampling by calendar year.
        periods = ([y for y in remaining if y<2008],
                   [y for y in remaining if 2008<=y<=2021],
                   [y for y in remaining if y>2021])
        for period,amount in zip(periods,(2,9,3),strict=True):
            picked=rng.permutation(period)[:amount]
            for year in picked:
                choices=[k for k in sorted(by_stratum) if k[0]==year]
                stratum=choices[int(rng.integers(len(choices)))]
                choose(by_stratum[stratum],1)
        remainder=18-len(selected)
        if remainder:
            unused=[i for i in range(len(pool)) if i not in selected]
            choose(unused,remainder)
        if len(selected)!=18:
            raise ValueError('ATLAS_LABEL_CARDINALITY')
        for i in sorted(selected,key=lambda x:(pool.at[x,'event_date'],pool.at[x,'code'])):
            x=pool.loc[i]
            output.append(dict(label=label,date=x.event_date.isoformat(),code=x.code,regime=x.market_regime,
                               split=x['atlas_scope'],rank=int(x['rank'])))
    if len({(r['date'],r['code']) for r in output})!=36:
        raise ValueError('ATLAS_REPEATED_EVENT')
    return output
