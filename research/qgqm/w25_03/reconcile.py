"""Read only completed tables. Conserve sleeve P&L and compare historical signal dates exactly."""
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

PRIOR = '69b4ac06996931088240b5af6f899972f7c5ac89f017348cdc8498c2e82f87b2'
ARMS = ('All_Unified', 'C_match')


def verify(flag, label):
    if not flag:
        raise ValueError(label)


def bridge(old, events, trades, out):
    verify(hashlib.sha256(old.read_bytes()).hexdigest() == PRIOR, '02A attribution')
    keys = ['code', 'signal']
    base = pd.read_csv(old, usecols=keys + ['group','A_kind','A_pp','D_kind','D_pp'])
    verify(len(base) == 380, 'prior count')
    union = base.merge(events.rename(columns={'date':'signal'})[
        keys+['Raw','kind','decision',*ARMS]], how='left', on=keys, validate='1:1')
    union['decision'] = union.decision.fillna('no_candidate')
    for arm in ARMS:
        active = trades.loc[(trades.horizon == 'SWING') & (trades.arm == arm)]
        cols = {k:arm+'_'+k for k in ('date','exit_date','kind','ret','pp')}
        bought = active[keys+list(cols)].rename(columns=cols)
        union = union.merge(bought, on=keys, how='outer', validate='1:1')
        union[arm+'_already_held'] = [
            ((active.code == c) & (active.date <= d) & (active.exit_date > d)).any()
            for c,d in zip(union.code,union.signal)]
        verify(abs(union[arm+'_pp'].sum()-active.pp.sum()) < 1e-9, 'attribution')
    union['group'] = union['group'].fillna('other_date')
    for col in ('Raw','kind','decision',*ARMS):
        ref = events.set_index(['code','date'])[col]
        cut = union.group.eq('other_date')
        pairs = pd.MultiIndex.from_frame(union.loc[cut,keys])
        union.loc[cut,col] = ref.reindex(pairs).to_numpy()
    for col in ('Raw',*ARMS):
        union[col] = union[col].eq(True)
    union.to_csv(out/'historical_bridge.csv',index=False,encoding='utf-8-sig')
    total = []
    for group,b in union.groupby('group'):
        for arm in ARMS:
            total.append(dict(group=group,arm=arm,rows=len(b),raw=int(b.Raw.sum()),
                              passed=int(b[arm].sum()),held=int(b[arm+'_already_held'].sum()),
                              filled=int(b[arm+'_pp'].count()),pp=b[arm+'_pp'].sum()))
    pd.DataFrame(total).to_csv(out/'bridge_summary.csv',index=False)


def verify_tables(dev, extra, prior, out):
    out.mkdir(exist_ok=False)
    def read(name):
        return pd.read_csv(dev / (name+'.csv'))
    trades, stocks, nav = map(read, ('trades','stocks','nav'))
    accounts, events, fixed = map(read, ('accounts','events','fixed_sales'))
    cases = events.merge(read('later'), on=['code','date'],validate='1:1')
    verify(len(cases) == len(events) == 15166 and len(nav)==733, 'size')
    verify((trades.signal < trades.date).all() and (trades.date < trades.exit_date).all(), 'clock')
    verify(len(fixed)==1696 and fixed.groupby(['code','date']).policy.nunique().eq(8).all(), 'pairing')
    verify((fixed.date < fixed.entry).all() and (fixed.entry < fixed.exit).all(), 'exit clock')
    verify(len(accounts)==36 and len(nav.columns)==25, 'account count')
    errors, nav_errors = [], []
    for r in accounts.itertuples():
        if r.horizon.startswith('stress'):
            continue
        sub = stocks[(stocks.arm == r.arm)&(stocks.horizon == r.horizon)]
        book = trades[(trades.arm == r.arm)&(trades.horizon == r.horizon)]
        verify(sub.code.nunique()==60 and len(book)==r.entries, 'ledger size')
        daily = nav[r.arm+'_'+r.horizon]
        errors.extend([abs(x-r.net) for x in (sub.net.mean(),book.pp.sum()/100)])
        nav_errors.append(abs(daily.iloc[-1]/6000000-1-r.net))
        verify(abs(sub.net.mean() - book.pp.sum()/100)<1e-12, 'sleeve contribution')
    # The ledger rounds closed returns to 8 decimals. Use 02A index_trades' frozen
    # cash bound (1e-5 percentage points) only for these compounded rounded trades.
    verify(max(errors)*100<1e-5 and max(nav_errors)<1e-12, 'wealth')
    port = pd.read_csv(extra/'exit_portfolios.csv')
    by_code = pd.read_csv(extra/'exit_stocks.csv')
    ext = by_code.groupby(['arm','policy','fee']).ret.agg(['size','mean']).reset_index()
    control = port.merge(ext,on=['arm','policy','fee'],validate='1:1')
    verify(len(control)==16 and control['size'].eq(60).all() and
           (control.net-control['mean']).abs().max()*100<1e-5,'additional exits')
    notes = pd.read_csv(extra/'brick_trace.csv')
    keys = ['code','date']
    verify(set(map(tuple,notes[keys].values)) == set(map(tuple,cases.loc[cases.brick,keys].values))
           and len(notes)==439,'brick coverage')
    base = trades[(trades.horizon=='SWING')&(trades.arm==ARMS[0])]
    path = cases.loc[cases.b1_ok|cases.b2_ok|cases.b3_ok].copy()
    path['existing'] = [((base.code==c)&(base.date<=day)&(base.exit_date>day)).any()
                        for c,day in zip(path.code,path.date)]
    path.to_csv(out/'paths.csv',index=False,encoding='utf-8-sig')
    cases.loc[cases.All_Unified!=cases.C_match].to_csv(out/'changes.csv',index=False,encoding='utf-8-sig')
    funnel = []
    for k,b in cases.loc[cases.Raw].groupby('kind'):
        u = b.loc[b.hard.isna()]
        funnel.append(dict(kind=k,raw=len(b),eligible=len(u),common=int(u.All_Unified.sum()),
                           personal=int(u.C_match.sum()),changed=int((u.All_Unified!=u.C_match).sum()),
                           entries=int(base.kind.eq(k).sum()),pp=base.loc[base.kind==k,'pp'].sum()))
    pd.DataFrame(funnel).to_csv(out/'funnel.csv',index=False)
    groups = np.load(dev/'donors.npy',allow_pickle=False)
    verify(groups.shape==(12,199,60) and (np.sort(groups,axis=2)==np.arange(60)).all(),'permutations')
    null = read('permutations')
    verify(len(null)==199 and null.draw.nunique()==199, 'draws')
    stats = {}
    match = accounts[accounts.arm=='C_match'].set_index('horizon')
    for k in ('T2','SWING'):
        own = float(match.at[k,'net'])
        stats[k] = dict(own=own, at_least=int((null[k]>=own).sum()),
                        linear_q95=float(null[k].quantile(.95)))
    profit = stocks[stocks.horizon=='SWING'].pivot(index='code',columns='arm',values='net')
    delta = ((profit.C_match-profit.All_Unified)*100/60).sort_values(ascending=False)
    delta.rename('increment_pp').to_csv(out/'increment.csv')
    bridge(prior, events, trades, out)
    receipt = dict(scope='legacy60 only', accounts_checked=24, exit_books=len(control),
                   max_wealth_error=max(errors), max_nav_error=max(nav_errors), paired_trades=len(fixed)//8, donor_sets=12*199,
                   placement=stats, all_b3_preheld=bool(path[path.b3_ok].existing.all()),
                   delta_ex_top2_same_denominator_pp=delta.iloc[2:].sum(),
                   changed_stocks=int((delta.abs()>1e-10).sum()), attribution_sha256=PRIOR)
    (out/'reconciliation.json').write_text(json.dumps(receipt,indent=2)+'\n')


if __name__=='__main__':
    verify_tables(*map(Path,sys.argv[1:]))
