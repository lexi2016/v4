"""Independent same-entry shadow accounts. No reinvestment or pooled portfolio claims."""
import numpy as np
import pandas as pd
from frozen import account,cross,require
from portfolio import write


def once(m,sl,i,policy):
    r=account(m,[sl],policy)
    records=r['completed_trades']+r['open_positions']
    require(len(records)==1 and records[0]['entry_bar']==i+1, 'fixed execution changed')
    t=records[0]
    require(all(a['sig_bar']<a['exec_bar'] for a in t['actions']), 'T+1 failure')
    trims=[a for a in t['actions'] if a['action']=='HALF_TRIM']
    return dict(ret=r['total_nav_ret'],exit=t.get('exit_date','MTM'),reason=t.get('exit_reason','MTM'),
                trim=trims[0]['date'] if trims else '',trim_signal=m.cal[trims[0]['sig_bar']] if trims else '',
                trim_reason=trims[0]['reason'] if trims else '',deferred=r['deferred_sell_bars_total'],
                final_signal=m.cal[t['exit_sig_bar']] if 'exit_sig_bar' in t else '')


def can_sell(ledger,sl,t):
    return (not sl.is_delisted[t] and np.isfinite(sl.open_adj[t]) and sl.open_adj[t]>0
            and not ledger.is_limit_down_sell_blocked(sl.is_halt[t],sl.raw_open[t],
                sl.ref_prev_close[t],sl.lim[t],sl.open_liquidity_proven[t]))


def fourth(m,sl,i,flag,base):
    """Single trade. Follow native up to its first order or a fourth brick, whichever comes first."""
    led=m.ledger
    cfg=led.PortfolioConfig()
    fee=cfg.one_way_fee_bps/1e4
    start=i+1
    s=led.SleeveState(sl.ts_code,0.,pos_state='FULL',entry_bar=start,entry_sig_bar=i,
       entry_px=sl.open_adj[start],entry_type=sl.entry_type[i],stop_anchor_px=sl.stop_anchor_px[i],
       stop_anchor_buf_pct=sl.stop_anchor_buf_pct[i],exit_route=sl.exit_route[i],
       is_small_cap_s1_hard=sl.is_small_cap_s1_hard[i])
    order=trim=done=sell_sig=None
    why='MTM'
    delay=0
    mtm=np.nan
    for t in range(start,len(m.cal)):
        if order is not None and t>order and (trim is None or sell_sig is not None):
            if not can_sell(led,sl,t):
                delay+=1
            elif sell_sig is not None:
                done=t
                break
            elif trim is None:
                trim=t
        mtm=led._resolve_mtm_price(sl,t,mtm)
        if t==len(m.cal)-1 or sl.is_halt[t] or sl.is_delisted[t]:
            continue
        if order is None:
            if led._evaluate_swing_close_order(sl,s,t,cfg) is not None:
                return dict(base)
            if flag[t] and not sl.white_break[t]:
                order=t
        elif sell_sig is None:
            _,reason,hard=led._evaluate_op6_stop(sl,s,t,cfg)
            if hard or sl.white_break[t]:
                sell_sig=t
                why=reason if hard else 'WHITE_BREAK'
    if order is None:
        return dict(base)
    require(trim is None or trim>order, 'same day trim')
    require(done is None or done>sell_sig, 'same day exit')
    # A pending blocked trim can be superseded by a hard sell of the entire position.
    sold=.5 if trim is not None else 0.
    gross=sold*sl.open_adj[trim]*(1-fee) if sold else 0.
    gross+=(1-sold)*(sl.open_adj[done]*(1-fee) if done is not None else mtm)
    return dict(ret=gross/(s.entry_px*(1+fee))-1,exit=m.cal[done] if done is not None else 'MTM',
                reason=why if done is not None else 'MTM',trim=m.cal[trim] if trim is not None else '',
                trim_signal=m.cal[order],trim_reason='FOUR' if trim is not None else 'PENDING_OR_REPLACED',
                deferred=delay,final_signal=m.cal[sell_sig] if sell_sig is not None else '')


def comparisons(m,o,i,origin):
    mask=np.zeros(len(m.cal),bool)
    mask[i]=True
    original=o.a if origin=='A' else o.d
    old,new,p1=(cross(original,sl,mask) for sl in (o.a,o.d,o.p1))
    cases={k:once(m,sl,i,'NATIVE') for k,sl in [('X22',old),('X25',new),('P1',p1)]}
    for policy in ('FULL','RUNNER','DEFENSIVE'):
        cases[policy]=once(m,new,i,policy)
    hit=o.v.red.eq(4).to_numpy()
    strong=hit & new.is_yang & o.v.ret.ge(.04).to_numpy()
    for key,flags in [('FOUR',hit),('FOUR4',strong)]:
        cases[key]=fourth(m,new,i,flags,cases['X25'])
    return cases


def replay(m,items,idx,out):
    rows=[]
    for arm in ['A','D']:
        for (c,i),actual in sorted(idx[arm].items()):
            obj=items[c]
            cases=comparisons(m,obj,i,arm)
            check=cases['X22' if arm=='A' else 'X25']
            require(abs(actual['ret']-check['ret'])<1e-7 and check['exit']==actual['exit_date']
                    and check['reason']==actual['reason'],f'fixed mismatch {c} {i}')
            for k,case in cases.items():
                rows.append(dict(source=arm,code=c,signal=m.cal[i],entry=m.cal[i+1],kind=actual['kind'],
                    px=actual['price'],anchor=actual['anchor'],variant=k,p1_signal=obj.p1.entry_signal[i],
                    **case,delta_bp=(case['ret']-cases['X25']['ret'])*10000))
    df=pd.DataFrame(rows)
    write(out,'same_entry',df)
    checks=[]
    for (source,variant),g in df.groupby(['source','variant']):
        delta=g.delta_bp
        i=delta.abs().idxmax()
        checks.append(dict(source=source,variant=variant,n=len(g),mean_ret=g.ret.mean(),
            median_ret=g.ret.median(),mean_delta_bp=delta.mean(),better=(delta>1e-6).sum(),
            worse=(delta < -1e-6).sum(),max_abs_code=g.code[i],max_abs_entry=g.entry[i],
            max_abs_delta_bp=delta[i],mean_without_largest_bp=delta.drop(i).mean(),
            n_trim=(g.trim!='').sum(),n_runner=g.trim_reason.eq('S1_RUNNER').sum(),
            n_four=g.trim_reason.eq('FOUR').sum(),open=g.exit.eq('MTM').sum(),delay=g.deferred.sum()))
    write(out,'fixed_summary',checks)
    return checks
