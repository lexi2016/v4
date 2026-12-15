"""Explain the original E drawdown using held stock intervals, not entry cohorts."""
from dataclasses import replace
import numpy as np
import pandas as pd
from mechanism import old, aggressive


def first(mask,begin,end):
    ix = np.flatnonzero(mask[begin:end])
    return int(ix[0])+begin if len(ix) else None


def explain(m,records,fee):
    trades,days = [],[]
    fixed = np.zeros((3,len(m.cal)))
    for k,(s,r) in enumerate(zip(m.pool,records,strict=True)):
        nav = r['daily_nav']
        hold = r['daily_holdings']
        high = m.cls[k]==2
        weak = high & ~m.on
        price = pd.Series(s.mtm_close_adj).ffill().to_numpy()
        s1 = (s.s1_any | s.high_s1 | s.s1_soft_shrink) & ~s.is_halt
        for tr in old.records(r):
            i = tr['entry_bar']-1
            start = i+1
            end = tr.get('exit_bar',len(m.cal)-1)
            code = m.codes[k]
            assert m.on[i] and i==tr['actions'][0]['sig_bar']
            alone = replace(s,entry_signal=np.arange(len(m.cal))==i)
            ref = old.together(m,[alone],'E',m.on) if fee==30 else None
            early = aggressive(m,alone,high,fee)
            runner = old.frozen.account(m,[alone],'RUNNER',fee)
            base = nav[i]
            fixed[0,start:end+1] += np.diff(nav[i:end+1])
            if ref is not None:
                np.testing.assert_allclose(ref['daily_nav'][i:end+1]/1e5,nav[i:end+1]/base,atol=1e-11,rtol=0)
            for j,v in enumerate([runner,early],1):
                assert len(old.records(v))==1 and old.records(v)[0]['entry_bar']==start
                fixed[j,1:] += np.diff(v['daily_nav'])*base/1e5
            ret = nav/base-1
            span = np.arange(start,end)
            take = span[weak[span]]
            day_pnl = 0.
            fees = {z['exec_bar']:z['fee'] for z in tr['actions']}
            for d in take:
                t = d+1
                assert hold[d]>0
                pnl = nav[t]-nav[d]
                op = s.open_adj[t]
                if not np.isfinite(op) or s.is_halt[t]:
                    gap,intra,cost,rest = 0.,0.,0.,pnl
                else:
                    gap = hold[d]*(op/price[d]-1.)
                    cost = -fees.get(t,0.)
                    intra = hold[t]*(1.-op/price[t])
                    rest = 0.
                assert abs(pnl-(gap+cost+intra+rest))<1e-4
                day_pnl += pnl
                days.append(dict(code=code,signal=m.cal[i],decision=m.cal[d],marked=m.cal[t],
                    frozen=bool(s.is_halt[d]),tradable_bar=not s.is_halt[t],pnl_pp=pnl/60000,
                    overnight_pp=gap/60000,after_open_pp=intra/60000,fees_pp=cost/60000,
                    no_open_pp=rest/60000,below_white=bool(s.white_break[d]),s1=bool(s1[d]),
                    pnl_at_decision=ret[d],pnl_at_mark=ret[t],start_holding=hold[d]))
            w = int(take[0]) if len(take) else None
            def date(u):
                return m.cal[u] if u is not None else ''
            risk = first(weak & ~s.is_halt,start,end)
            # Exit day has only an open fill. Never attribute its close signal to the position.
            stop = end if 'exit_bar' in tr else end+1
            ever = np.zeros(len(m.cal),bool)
            ever[start+1:end+1] = np.maximum.accumulate(ret[start:end])>0
            red = first(ever & (ret<=0),start,end+1)
            br = first(s.white_break & ~s.is_halt,start,stop)
            sig = first(s1,start,stop)
            after = first(s1,w,stop) if w is not None else None
            br_after = first(s.white_break & ~s.is_halt,w,stop) if w is not None else None
            prevpeak = int(np.argmax(ret[start:w+1]))+start if w is not None else None
            peak = int(np.argmax(ret[start:stop]))+start
            arm = old.records(early)[0]
            trades.append(dict(code=code,signal=m.cal[i],entry=m.cal[start],kind=s.entry_type[i],
                first_weak_ii=date(w),first_actionable=date(risk),weak_intervals=len(take),
                prev_peak=date(prevpeak),prev_peak_ret=ret[prevpeak] if w is not None else np.nan,
                ret_first_weak=ret[w] if w is not None else np.nan,peak=date(peak),peak_ret=ret[peak],
                first_below_white=date(br),below_from_weak=date(br_after),green_to_red=date(red),
                first_s1=date(sig),s1_from_weak=date(after),s1_lag=after-w if after is not None else np.nan,
                exit_signal=date(tr.get('exit_sig_bar')),end=m.cal[end],reason=tr.get('exit_reason','OPEN'),
                net=ret[end],weak_pp=day_pnl/60000,capital=base,fast_end=date(arm.get('exit_bar')),
                fast_reason=arm.get('exit_reason','OPEN'),fast_net=early['total_nav_ret'],
                runner_net=runner['total_nav_ret'],fixed_delta_pp=(early['total_nav_ret']-ret[end])*base/60000))
    book = np.stack([r['daily_nav'] for r in records])
    np.testing.assert_allclose(book.sum(axis=0),6e6+np.cumsum(fixed[0]),atol=1e-6,rtol=0)
    expected = (np.diff(book,axis=1)*((m.cls[:,:-1]==2)&~m.on[:-1])).sum()/60000
    assert abs(expected-sum(z['pnl_pp'] for z in days))<1e-9
    assert abs(expected-sum(z['weak_pp'] for z in trades))<1e-9
    fixed_rows = []
    for label,changes in zip(('E','G','FAST_II'),fixed):
        fixed_rows.append(dict(fee=fee,model=label,entries=len(trades),**old.stats(1.+np.cumsum(changes)/6e6,m.cal)))
    return pd.DataFrame(trades),pd.DataFrame(days),fixed_rows
