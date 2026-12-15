"""HTFZ 044. Pre-specified descriptive comparisons. No optimization or order simulation."""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

from xray_lock import sha
from xray_outcomes import T, KEY, SEAL


def rank_probability(a, b):
    """Share in percent of pairs in which a exceeds b, allocating half on ties."""
    a, b = a.dropna(), b.dropna()
    n, m = len(a), len(b)
    if not n or not m:
        return None
    ranks = pd.concat([a, b], ignore_index=True).rank(method='average')
    return 100 * (ranks.iloc[:n].sum() - n*(n+1)/2) / (n*m)


def discrimination(a, b, field):
    # Macro average within-date, and stocks equal weighted after removing overlap.
    same = []
    for date in sorted(set(a.trade_date) & set(b.trade_date)):
        value = rank_probability(a.loc[a.trade_date==date, field],
                                 b.loc[b.trade_date==date, field])
        if value is not None:
            same.append(value)
    common = set(a.ts_code) & set(b.ts_code)
    def collapse(g):
        return g.loc[~g.ts_code.isin(common)].groupby('ts_code')[field].median()
    return dict(raw=rank_probability(a[field], b[field]), dates=len(same),
                daily=np.mean(same) if same else None,
                unique=rank_probability(collapse(a), collapse(b)))


def cell(g):
    row = dict(N=len(g), codes=g.ts_code.nunique(), dates=g.trade_date.nunique(),
               bull=int(g.bull.sum()), hole=int(g.hole.sum()), double=int(g.double.sum()))
    if len(g):
        row.update(net=g.net20.mean(), win=100*g.net20.gt(0).mean(),
                   bull_rate=100*g.bull.mean(), hole_rate=100*g.hole.mean())
    return row


def timing(g):
    d = dict(overnight=g.overnight.mean(), intraday=g.intraday.mean(),
             typical_worst=g.min_gross.median())
    for k in [c for c in g.columns if c.startswith('first_')]:
        v = g[k].dropna()
        d[k] = dict(n=len(v), median=v.median() if len(v) else None)
    for day in T:
        d[str(day)] = dict(net=g['day'+str(day)].mean(), median=g['day'+str(day)].median(),
                          **{k:int(g[k+str(day)].sum()) for k in ('w','y','cut','weak','sync')})
    return d


def summarize(x):
    groups = dict(all=x, bull=x[x.bull], hole=x[x.hole], double=x[x.double],
                  middle=x[~(x.bull|x.hole)])
    a, b = groups['bull'], groups['hole']
    measures = 'gain60 gain120 ydev yplus red10 red20 turn turn5 turn_pct turn5_pct y5_x b60 switch'.split()
    splits = {f'stage{i}': x.stage.eq(i) for i in range(4)}
    for k in 'fresh_green held_green shape_push trend_push raw19 brick19 both gentle stall on'.split():
        splits[k] = x[k].eq(1)
    splits.update(white_up=x.wy.gt(0), white_down=x.wy.lt(0), white_equal=x.wy.eq(0),
                  yellow_up=x.ysign.gt(0), yellow_down=x.ysign.lt(0),
                  yellow_equal=x.ysign.eq(0), yellow_na=x.ysign.isna(), off=x.on.eq(False),
                  proof=x.proof.eq(1), over=x.proof.eq(0), no_start=x.proof.eq(-1))
    res = dict(stock_overlap=len(set(a.ts_code)&set(b.ts_code)),
               groups={k:cell(g) for k,g in groups.items()},
               splits={k:cell(x[v]) for k,v in splits.items()},
               timing={k:timing(g) for k,g in groups.items()},
               medians={k:{m:dict(n=int(g[m].count()),p50=g[m].median()) for m in measures}
                        for k,g in groups.items()},
               chance={m:discrimination(a,b,m) for m in measures},
               concentrated=a.ts_code.value_counts().head(5).to_dict())
    return res


def main():
    j = Path(os.environ['J'])
    meta = json.loads((j/'linked.json').read_text())
    assert sha('xray_outcomes.py') == meta['calc'] and sha(j/'outcomes.csv') == meta['outcomes']
    assert sha(j/'decisions.json') == SEAL
    x = pd.read_csv(j/'outcomes.csv').rename(columns={'y5_y':'y5'})
    assert not x.duplicated(KEY).any() and len(x) == 3598 and x.net20.notna().all()
    # Mark-to-close paths include a day-1 locked-down observation, not a realizable sale.
    from archetype_data import Z
    parent = pd.read_csv(Z/'observations.csv',usecols=KEY+['status1'])
    bad = x[x.net1.isna()].merge(parent, on=KEY, validate='1:1')
    assert len(bad) == 1 and bad.status1.iat[0] == '到期一价下跌'
    for k in [1,5,20]:
        ok = x[f'net{k}'].notna()
        assert ok.sum() == 3598 - int(k==1)
        np.testing.assert_allclose(x.loc[ok,f'day{k}'], x.loc[ok,f'net{k}'], rtol=0, atol=1e-8)
    assert x[['stage','proof','trend_push','brick19','on','raw19']].notna().all().all()
    res = summarize(x)
    res.update(link=sha(j/'linked.json'), summarizer=sha(__file__))
    with (j/'results.json').open('x') as f:
        json.dump(res, f, ensure_ascii=False, allow_nan=False, indent=2, default=float)
    print(pd.DataFrame({**res['groups'], **res['splits']}).T.round(2).to_string())


if __name__=='__main__':
    main()
