"""Frozen paired diagnostics. No access to annual sources or extra cohort."""
import hashlib,json,os,time,sys,resource
from collections import Counter
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa
import qgqm_w25_01a_clean_loader_hysteresis_s1runner as m
import qgqm_stage_b_portfolio_ledger_v2_3 as ledger

assert sys.dont_write_bytecode and __debug__
start=time.monotonic()
pa.set_cpu_count(2)
pa.set_io_thread_count(2)
home=Path(os.environ['W23'])
def pin(p,h):
    assert not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest()==h,p.name
    return p
def read(p,h):
    return json.loads(pin(p,h).read_bytes())
def save(n,x):
    Path('evidence',n+'.json').write_text(json.dumps(x,ensure_ascii=False,allow_nan=False,
        default=lambda v:v.item(),indent=1))
def resources():
    return dict(seconds=time.monotonic()-start,peak_rss_bytes=resource.getrusage(0).ru_maxrss)
manifest=read(home/'W23_A3_1_SHA256_MANIFEST.json','241d470ee6c7115bcf7ed58f9023c07dabcf62f4de99e15c0b06fe327db9ad4e')
roots={k:Path(v) for k,v in manifest['roots'].items()}
ops=pin(roots['A']/'qgqm_adaptive_ops.py','7ceef1cc11309c0c846efcd17e6972005cb4a9bafafa75682515785d2c146042')
import w23_reference as q
assert Path(q.op.__file__).resolve()==ops
op=q.op

def count(z,key):
    s=z[key].to_numpy()
    c=z.close.to_numpy()
    mask=z.eligible.to_numpy()
    good=np.isin(s,[0,1])
    valid=np.flatnonzero(mask)
    ix=np.arange(len(c))
    switch=mask & np.roll(mask,1) & (ix>0) & (s!=np.roll(s,1))
    flip=switch & (ix<len(s)-1) & np.roll(mask,-1) & (np.roll(s,1)==np.roll(s,-1))
    reopen=switch & good & (np.roll(s,1)>=2) & (c>z.wl.to_numpy())
    joint=reopen & (np.roll(c,1)<=np.roll(z.wl.to_numpy(),1)) & (ix<len(c)-1) & np.roll(mask,-1)
    joint &= (np.roll(c,-1)<=np.roll(z.wl.to_numpy(),-1)) & (np.roll(s,-1)>=2)
    end=(ix<len(c)-10)&mask&np.roll(mask,-10)
    fwd=np.full(len(c),np.nan)
    if len(c)>10:
        fwd[:-10]=np.lib.stride_tricks.sliding_window_view(c[1:],10).min(1)/c[:-10]-1
    lows=end & (c==z.close.rolling(20).min().to_numpy()) & (fwd>=0) & (np.roll(c,-10)>=1.1*c)
    wait=[];last=-11
    for i in np.flatnonzero(lows):
        if i-last<=10:continue
        last=i
        j=np.flatnonzero(good[i:i+11])
        wait.append(int(j[0]) if len(j) else 11)
    weak=(c<z.wl.to_numpy()) & (z.wl<z.yl).to_numpy() & (z.wl.diff()<0).to_numpy() & (z.close.diff()<0).to_numpy()
    bear=(z.yl.diff()<0)&(z.wl<z.yl)&(z.close<z.yl)
    row=Counter(rows=len(valid),switches=int(switch.sum()),flip=int(flip.sum()),joint=int(joint.sum()),
        reopen=int((reopen&end).sum()),failed=int((reopen&end&(fwd<=-.10)).sum()),
        positive=int((good&mask).sum()),weak_positive=int((mask&weak&good).sum()),
        bear_yellow=int((mask&bear&(s==0)).sum()))
    row.update({'lag'+str(i):wait.count(i) for i in range(12)})
    return row

def summarize(r):
    x=dict(r)
    x['failed_rate']=x['failed']/x['reopen'] if x['reopen'] else None
    waits=np.repeat(np.arange(11),[x['lag'+str(i)] for i in range(11)])
    x['recovered']=len(waits)
    x['lag_p25_median_p75_p90']=np.quantile(waits,[.25,.5,.75,.9]).tolist() if len(waits) else None
    return x

def segment(f,seq):
    s=op.split_suspension_segments(f)[0][0]
    p=op.compute_base_primitives(s)
    z=q.personal(s,p)
    cfg,st,e,b,route,anchor=q.neutral(s,p)
    z['p1']=m.P1_DUAL_CLOCK_HYSTERESIS(z.old.to_numpy(),p,q.reference_red(p))
    # Replay only the known historical field defect as a separate named control.
    sc=f.raw_close.iloc[0]*np.cumprod(np.r_[1.,1+f.proxy_gain.to_numpy()[1:]])/f.raw_close.to_numpy()
    hist=dict(s,volume=f.amount.to_numpy()/sc,raw_volume=f.amount.to_numpy(),amount=f.raw_volume.to_numpy())
    for k in ('open','high','low','close'):
        hist[k]=s['raw_'+k]*sc
    z['historical']=q.personal(hist,op.compute_base_primitives(hist)).old
    z['date']=s['dates'];z['seg']=seq
    z['eligible']=z.ready & (z.date>='2014-01-01')
    for k in ('open','high','low','close','raw_volume'):
        z[k]=s[k]
    for k in ('wl','yl','atr_pct','oc','vr20'):
        z[k]=p[k]
    z['entry_type']=route;z['anchor']=anchor
    z['stage']=st['stage']
    z['exit_route']=np.where((~np.isfinite(p['amount20']))|(p['amount20']<cfg.chip.amount_small_cutoff),'small_pulse','large_trend')
    for k in ('s1_any','didi','wl_dead_cross_yl','fangmaifei_score','above_both','V3_ZG_WL'):
        z[k]=e[k]
    for k in ('four_brick_hit','flip_green'):
        z[k]=b[k]
    z['runner_ok'],z['runner_break']=m.s1_signals(p,e)
    return z

def sleeve(f,z,cal):
    s=ledger.SleeveInput.create_default(f.ts_code.iloc[0],len(cal))
    raw=f.set_index('date').reindex(cal)
    y=z.set_index('date').reindex(cal)
    s.is_halt=raw.raw_open.isna().to_numpy()
    for k in ('open','high','low','close'):
        setattr(s,'raw_'+k,raw['raw_'+k].to_numpy(float))
        setattr(s,k+'_adj',raw[k].to_numpy(float))
    s.ref_prev_close=raw.ref_prev_close.to_numpy(float)
    s.mtm_close_adj=s.close_adj.copy()
    s.volume=raw.volume.to_numpy(float)
    for k in ('yl','oc','stage','s1_any','didi','wl_dead_cross_yl','fangmaifei_score','above_both','four_brick_hit','flip_green'):
        setattr(s,k,y[k].to_numpy(dtype=getattr(s,k).dtype,na_value=0))
    s.white_break=(y.close<y.wl).to_numpy(bool)
    s.runner_ok=y.runner_ok.eq(True).to_numpy(bool)
    s.runner_break=y.runner_break.ne(False).to_numpy(bool)
    s.high_s1=s.s1_any.copy()
    s.v3_zg_wl=y.V3_ZG_WL.to_numpy(int,na_value=0)
    s.is_yang=s.close_adj>s.open_adj
    s.entry_type=y.entry_type.fillna('NONE').to_numpy(object)
    s.entry_signal=(s.entry_type!='NONE') & y.eligible.eq(True).to_numpy(bool)
    s.stop_anchor_px=y.anchor.to_numpy(float)
    s.exit_route=y.exit_route.fillna('small_pulse').to_numpy(object)
    atr=y.atr_pct.to_numpy(float)
    cfg=q.config([0.,0.,0.])
    s.stop_anchor_buf_pct=cfg.stop.anchor_buf_atr*atr
    s.stop_be_arm_pct=cfg.stop.be_arm_atr*atr
    s.stop_be_floor_pct[:]=q.FEE_FLOOR
    s.stop_yin_veto_oc_pct=-cfg.stop.yin_veto_oc_atr*atr
    s.profit_pad_pct=4*atr
    assert not (s.is_halt&s.entry_signal).any() and np.isfinite(s.stop_anchor_px[s.entry_signal]).all()
    return s

def account(ss,cal,policy,fee):
    r=m.run_swing(ss,cal,policy,fee)
    assert np.allclose(r['daily_nav'],r['daily_cash']+r['daily_holdings'],rtol=0,atol=1e-6)
    assert r['filled_initial_entries']==r['completed_trade_count']+r['open_position_count']
    trades=r['completed_trades']+r['open_positions']
    assert all(t['trims_in_position']<=1 for t in trades)
    actions=[a for t in trades for a in t['actions']]
    assert all(a['exec_bar']>a['sig_bar'] for a in actions)
    out={k:r[k] for k in ('total_nav_ret','max_drawdown','filled_initial_entries','completed_trade_count',
        'open_position_count','censored_position_count','total_fees_paid','mean_daily_gross_exposure',
        'deferred_sell_bars_total','deferred_exit_count','deferred_bars_total','deferred_loss_vs_signal','rejected_entry_count')}
    out['reasons']=dict(Counter(a['reason'] for a in actions))
    out['delays']=[{k:t[k] for k in ('ts_code','exit_sig_bar','exit_date','deferred_bars','signal_close_to_fill_ret',
                    'due_open_to_fill_ret','deferred_loss_vs_signal')} for t in r['completed_trades'] if t['deferred_exit']]
    out['runner_trades']=[t for t in trades if any(a['reason']=='S1_RUNNER' for a in t['actions'])]
    return out

def snapshot(z):
    # Highest historical case density in a contiguous 150-bar window.
    x=z[z.eligible].copy()
    pick=None
    for _,part in x.groupby('seg'):
        n=min(len(part),150)
        if n<2:continue
        sw=part.historical.diff().ne(0).astype(int)
        scores=sw.rolling(n-1).sum().iloc[n-1:].to_numpy()
        i=int(scores.argmax())
        if pick is None or scores[i]>pick[0]:
            pick=(scores[i],part.iloc[i:i+n])
    part=pick[1]
    cols='date open high low close raw_volume wl yl historical old p1'.split()
    return part[cols].to_dict('records')

def dev(canary):
    exp=json.load(open('evidence/export.json'))['legacy60']
    lock=read(roots['W']/'local/cv_lock.json','a9be5b77ac4f7de54620ecc4ef68560b67db6bd2de846b8ac91abb934d53f33f')
    codes=set(lock['source']['roster'])
    df=m.load_dev(exp['name'],exp['sha256'],codes)
    cal=sorted(set(df.trade_date[df.trade_date>='2014-01-01']))
    assert len(cal)==733
    totals={k:Counter() for k in ['historical','old','p1']}
    per={};plots={};ss=[];bridges=Counter();worst=[]
    for code,g in df.groupby('code'):
        if canary and code not in ('000509.SZ','600422.SH','600862.SH'):continue
        f=m.dev_symbol(g)
        rr=f.raw_close.pct_change()
        cr=f.close.pct_change()
        rawtr=np.maximum(f.raw_high,f.raw_close.shift())-np.minimum(f.raw_low,f.raw_close.shift())
        tr=np.maximum(f.high,f.close.shift())-np.minimum(f.low,f.close.shift())
        bridge=(f.ref_prev_close-f.raw_close.shift()).abs()>1e-6
        bridges.update(changes=int(bridge.sum()),raw25=int((rr<=-.25).sum()),clean25=int((cr<=-.25).sum()),
                       raw50=int((rr<=-.50).sum()),clean50=int((cr<=-.50).sum()))
        for i in np.flatnonzero(rr<=-.25):
            worst.append(dict(code=code,date=f.date.iloc[i],raw=rr[i],corrected=cr[i],
                raw_tr=rawtr[i]/f.raw_close[i-1],clean_tr=tr[i]/f.close[i-1]))
        by={k:Counter() for k in totals}
        pieces=[]
        for seq,(_,piece) in enumerate(f.groupby(pd.to_datetime(f.date).diff().dt.days.gt(30).cumsum())):
            if piece.date.iloc[-1]<'2014-01-01':continue
            z=segment(piece.reset_index(drop=True),seq) if len(piece)>=2 else None
            if z is None:continue
            pieces.append(z)
            for k in by:by[k].update(count(z,k))
        z=pd.concat(pieces,ignore_index=True)
        per[code]={k:summarize(by[k]) for k in by}
        for k in totals:totals[k].update(by[k])
        plots[code]=snapshot(z)
        ss.append(sleeve(f,z,cal))
    assert len(ss)==(3 if canary else 60)
    if not canary:assert totals['old']['rows']==30585,totals['old']['rows']
    top=sorted(per,key=lambda c:(-per[c]['historical']['switches'],c))[:5]
    results={f'{policy}_{fee}':account(ss,cal,policy,fee) for fee in (30,50) for policy in ('NATIVE','FULL','DEFENSIVE','RUNNER')}
    entries=int(sum(s.entry_signal.sum() for s in ss))
    output=dict(metrics={k:summarize(x) for k,x in totals.items()},top=top,per=per,orders=entries,
        calendar=len(cal),bridge=dict(bridges),extreme=sorted(worst,key=lambda d:d['raw']),
        ledgers=results,resources=resources())
    save('canary' if canary else 'legacy',output)
    if not canary:save('top5',{k:plots[k] for k in top})
    print(output['metrics'],entries,top,output['resources'])
    print({k:(v['total_nav_ret'],v['reasons']) for k,v in results.items() if k.endswith('30')})

if __name__=='__main__':
    assert sys.argv[1:] in (['canary'],['legacy'])
    dev(sys.argv[1]=='canary')
