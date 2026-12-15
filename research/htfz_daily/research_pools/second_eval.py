"""Join outcome labels only to the sealed 042 screen. No member of this module ranks signals."""
import io

import numpy as np
import pandas as pd

EVENTS = '181c6bfe983a6d4ec7ead5c46c2c7a548417816dd79aec2a9605527d84943bc4'
VR = '5dc1f643ada7ef9b73e4b30d5cd6be7f870f668e0e74fa970debbae86af39af8'
SCORES = 'dbd8da28cc3c1d5c9d7a9a3726167d70484dce2c05fd6bc326925ecbf08c389e'
HORIZONS = (1,3,5)


def returns(calendar, prices, r):
    t = calendar.index(r.trade_date)
    nxt = [prices.get((d,r.ts_code)) for d in calendar[t:t+5]]
    first = nxt[0]
    locked = bool(first and first.l == first.h and first.c > first.prev)
    data = dict(locked=locked, open_price=np.nan, gap=np.nan, board_pct=np.nan)
    if first:
        data.update(open_price=first.o,gap=100*(first.o/first.prev-1),
                    board_pct=100*(first.c/first.prev-1))
    for h in HORIZONS:
        s = nxt[:h]
        state = ('未到期' if len(s)<h else '行情缺失' if None in s else
                 '一字上涨' if locked else '可计')
        value = np.nan
        if state == '可计':
            value = 100*(first.c/first.o*np.prod([y.c/y.prev for y in s[1:]])-1)
        data.update({f'status{h}':state, f'gross{h}':value, f'net{h}':value-.75})
    return data


def link():
    from binding import PACK, checked, digest, quotes, read
    from second_inputs import KEY, LOCK, U, V, Y, sources
    cfg = read(Y/'screen.json')
    assert cfg['rules']==LOCK and cfg['signal_sha256']==SCORES
    assert all(digest(k)==v for k,v in cfg['code'].items())
    days, _, _ = sources()
    x = pd.read_csv(io.BytesIO(checked(Y/'screen.csv',SCORES)),
                    dtype={'signal_date':str,'key_day':str})
    x = x.loc[x.signal_date.ne(days[-1])].copy()
    assert len(x)==1692 and set(x.signal_date)==set(days[-22:-1])
    x['trade_date'] = x.signal_date.map(dict(zip(days,days[1:])))
    ev = pd.read_csv(io.BytesIO(checked(V/'events.csv',EVENTS)),
                     dtype={'trade_date':str,'signal_date':str},
                     usecols=KEY+['trade_date','rank','pct','candidate'])
    assert len(ev)==4200 and ev.candidate.sum()==198
    assert not ev.duplicated(KEY).any()
    assert set(ev.trade_date)==set(x.trade_date)
    for t,g in ev.groupby('trade_date'):
        assert set(g.signal_date)=={days[days.index(t)-1]} and set(g['rank'])==set(range(1,201))
    x = x.merge(ev,on=KEY+['trade_date'],how='left',validate='one_to_one')
    x['hit'] = x['rank'].notna()
    x['top20'] = x['rank'].le(20)
    x['core'] = x.pop('candidate').eq(True)
    assert x.hit.sum()==154
    vr = pd.read_csv(io.BytesIO(checked(U/'results/HTFZ_041_VR5_43.csv',VR)),
                     dtype=str,usecols=['信号日','榜日T','代码'])
    vr.columns = ['signal_date','trade_date','ts_code']
    assert len(vr)==43
    x = x.merge(vr.assign(w8_vr=1),on=KEY+['trade_date'],how='left',validate='one_to_one')
    x.w8_vr = x.w8_vr.eq(1)
    assert x.w8_vr.sum()==12
    prices = {}
    for i,d in enumerate(days[-21:]):
        ids = set(x.loc[x.trade_date.isin(days[-21:][max(0,i-4):i+1]),'ts_code'])
        assert cfg['official'][d] == PACK[d]
        for b in quotes(d,ids).itertuples():
            prices[d,b.code] = b
    x = pd.concat([x,pd.DataFrame([returns(days,prices,r) for r in x.itertuples()])],axis=1)
    h = x[x.hit]
    assert h.board_pct.notna().all() and (h.board_pct-h.pct).abs().max()<.011
    return x


def summary(g):
    z = {'n':len(g),'codes':g.ts_code.nunique(),'days':g.signal_date.nunique(),
         'hits':g.hit.sum(),'p':100*g.hit.mean(),'keep':100*g.hit.sum()/154,
         'top20':g.top20.sum(),'core':g.core.sum(),'w8_vr':g.w8_vr.sum(),
         'avg_board':g.board_pct.mean(),'avg_gap':g.gap.mean()}
    for h in HORIZONS:
        s = g[f'net{h}'].dropna()
        z.update({f'n{h}':len(s),f'mean{h}':s.mean(),f'median{h}':s.median(),
                  f'pos{h}':100*(s>0).mean(), f'gross{h}':g[f'gross{h}'].mean()})
    return z


def daily(x):
    rows = []
    for d,g in x.groupby('signal_date'):
        a,b = g[g.chosen],g[g.equal_k]
        assert len(a)==len(b)
        row = dict(signal_date=d,trade_date=g.trade_date.iat[0],pool=len(g),valid=g.valid.sum(),
                   eligible=g.eligible.sum(),k=len(a),pool_hits=g.hit.sum(),hits=a.hit.sum(),
                   corr_hits=b.hit.sum(),random_hits=len(a)*g.hit.mean(),overlap=a.equal_k.sum())
        for h in HORIZONS:
            for tag,group in [('sel',a),('corr',b),('pool',g)]:
                val = group[f'net{h}'].dropna()
                row[f'{tag}_n{h}'] = len(val)
                row[f'{tag}_net{h}'] = val.mean()
        rows.append(row)
    return pd.DataFrame(rows)


def assess(x):
    d = daily(x)
    groups = dict(C=x, valid=x[x.valid], passed=x[x.eligible], selected=x[x.chosen],
                  corr=x[x.equal_k], rejected=x[~x.chosen], beyond=x[x.eligible & ~x.chosen])
    for f in ['stage','vr_first','first_block']:
        scope = x if f=='first_block' else x[x.chosen]
        for name,g in scope.groupby(f):
            groups[f+'_'+str(name)] = g
    groups['VR5_VR20high'] = x[x.chosen & x.vr_first & x.vr20.gt(.85)]
    groups['VR5_VR20low'] = x[x.chosen & x.vr_first & x.vr20.le(.85)]
    for m,g in x.groupby(x.signal_date.str[:6]):
        groups['selected_'+m] = g[g.chosen]
        groups['corr_'+m] = g[g.equal_k]
    s = pd.DataFrame({n:summary(g) for n,g in groups.items()}).T.rename_axis('group').reset_index()
    return d,s


if __name__=='__main__':
    from binding import digest, save
    from second_inputs import Y
    events = link()
    day, metrics = assess(events)
    files = {'events':events,'daily':day,'metrics':metrics}
    for k,v in files.items():
        v.to_csv(Y/(k+'.csv'),mode='x',index=False,encoding='utf-8-sig')
    save(Y/'eval.json',dict(screen=SCORES,events=EVENTS,vr=VR,source=digest(__file__),
                            outputs={k:digest(Y/(k+'.csv')) for k in files}))
    print(metrics.iloc[:7,:16].round(3).to_string(index=False))
    print('random expected hits',day.random_hits.sum(),'selected-vs-corr overlap',day.overlap.sum())
