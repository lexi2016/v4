"""Immutable W26-03B parents. Local callbacks change only turnover proof or the exit decision."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import sys
import json
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
PARENT = HERE.parent/'w26_03b'
sys.path.insert(0,str(PARENT))
import features as f
import account as a
import study as last
from features import old, private
from test_w2603b import check as check_previous

PINS = {'plan':'63a2d65de6c393f6d9051c678b44c095feb23852b0662b159b3523ed0ac4601d',
        'summary.csv':'4a235809247aae20d5e8a6b7918ed13a32e06485256593c1ff39e6aed3711204',
        'trades.csv':'7389cddb47bccc57a7b2a0bf79a68ba2f6cb8f94c64765b343d12fb207c02c59',
        'checks.json':'5e1e9d702835b62564b237d665e04c16ba574135dc46be4de6358c68cada11d1'}


def cumulative(stage,up,turn):
    """Audit the first three qualifying bars. Do not revise earlier decisions."""
    count = np.zeros(len(stage),int)
    total = np.full(len(stage),np.nan)
    wave = []
    for i,k in enumerate(stage):
        if k not in (0,1) or (k==0 and (i==0 or stage[i-1]!=0)):
            wave = []
        if k not in (0,1):
            continue
        if up[i] and len(wave)<3:
            wave.append(float(turn[i]))
        count[i] = len(wave)
        if wave and all(np.isfinite(x) and x>=0 for x in wave):
            total[i] = round(sum(wave),8)
    return count,total


def progressive(m,c):
    counts = []
    def use_original(stage,up,turn):
        status,_ = m.new._wave_status_certified(stage,up,turn,np.zeros_like(up))
        n,v = cumulative(stage,up,turn)
        expected = np.where(n==0,-1,np.where(np.isfinite(v),(v<38).astype(int),-2))
        np.testing.assert_equal(status,expected)
        counts.extend(n)
        return status,v
    template = private(f.real_template,three=use_original)
    z,proof = template(m,c)
    segments,_ = m.new.split_causal_segments(m.hf[c],m.op,gap_days=30)
    dates = np.concatenate([x['dates'] for x in segments])
    proof['n'] = pd.Series(counts,index=dates).reindex(m.cal)
    prev = m.proof[c]
    mature = proof.n==3
    np.testing.assert_equal(proof.status[mature].values,prev.status[mature].values)
    np.testing.assert_allclose(proof.total[mature],prev.total[mature],equal_nan=True)
    m.items[c]['wave'] = {}
    for name,quad in zip(old.FIVE,old.profiles(m.dna[c][1])):
        if name not in ('All_I','C_match'):
            continue
        base = m.items[c]['proxy'][name]
        signals = m.new.route_dna2_sleeve(z,quad)
        assert proof.status[signals.entry_signal].eq(1).all()
        for field in vars(base):
            if field not in ('entry_type','entry_signal','stop_anchor_px','runner_ok','runner_break','white_break'):
                np.testing.assert_equal(getattr(signals,field),getattr(base,field))
        m.items[c]['wave'][name] = old.frozen.cross(signals,base)
    return proof


def aggressive(m,s,high,fee):
    """Queue a full exit at the first tradable weak close in high class. Never bypass a pending sale."""
    book = m.ledger
    mask = high & ~m.on
    cfg = book.PortfolioConfig(s1_policy='RUNNER',one_way_fee_bps=fee)
    def decide(sl,st,t,config):
        action = book._evaluate_swing_close_order(sl,st,t,config)
        if st.pos_state!='FLAT' and mask[t] and (action is None or action.kind!='FULL_EXIT'):
            return book.PendingOrder('FULL_EXIT',book.PRIORITY_FULL_EXIT,'WEAK_II_EXIT',t)
        return action
    engine = private(book._run_portfolio_engine,_evaluate_swing_close_order=decide)
    return engine(old.gated([s],m.on),m.cal,cfg,'SWING')


def one(m,k,policy,fee,donor=None):
    s = m.pool[k]
    if policy in ('R','G','E'):
        return a.run_one(m,s,k,policy,fee)
    assert policy in ('fast','res')
    high = m.cls[k]==2 if policy=='fast' else m.res[k if donor is None else donor,:,0]==2
    return aggressive(m,s,high,fee)


def prepare(args):
    for key,h in PINS.items():
        p = HERE/'PLAN.md' if key=='plan' else args.prev/key
        old.require(not p.is_symlink() and old.sha(p)==h,'pin '+key)
    prev = json.loads((args.prev/'checks.json').read_text())
    for k,h in prev['code'].items():
        old.require(old.sha(PARENT/k)==h,'parent source '+k)
    m = f.load(args)
    m.prior_rows = pd.read_csv(args.prev/'summary.csv')
    m.previous = pd.read_csv(args.prev/'trades.csv')
    check_previous()
    last.inputs(m)
    m.pool = [m.items[c]['proxy']['All_I'] for c in m.codes]
    m.locked = np.stack([m.feat[c].holding_ret_checked.reindex(m.cal).to_numpy() for c in m.codes])
    m.in_band = (m.locked>=0)&(m.locked<.10)
    m.wave = {}
    first = [*old.frozen.CANARY,'002563.SZ']
    for c in first:
        m.wave[c] = progressive(m,c)
        k = m.codes.index(c)
        control = aggressive(m,m.pool[k],np.zeros_like(m.on),30)
        np.testing.assert_equal(control['daily_nav'],one(m,k,'G',30)['daily_nav'])
        for mode in ('fast','res'):
            r = one(m,k,mode,30)
            for t in old.records(r):
                assert m.on[t['entry_bar']-1] and all(v['sig_bar']<v['exec_bar'] for v in t['actions'])
    print('W26-04 four stock controls OK',flush=True)
    for c in m.codes:
        if c not in m.wave:
            m.wave[c] = progressive(m,c)
    m.proof = m.wave
    return m


def reconcile(m,source,name,policy,fee,events,nav):
    def select(frame):
        return frame[(frame.source==source)&(frame.model==name)&(frame.policy==policy)&(frame.fee==fee)]
    orig = select(m.prior_rows).iloc[0]
    stats = old.stats(nav.mean(axis=0),m.cal)
    np.testing.assert_allclose([stats['full'],stats['dd']],[orig.full,orig.dd],atol=1e-12,rtol=0)
    keys = ['code','signal','entry','end','kind']
    def index(df):
        return df.set_index(keys).sort_index()
    left,right = index(events),index(select(m.previous))
    assert left.index.equals(right.index) and len(left)==orig.entries
    np.testing.assert_allclose(left.net,right.net,atol=1e-12,rtol=0)


def entry_test(m,fee):
    rows,events = [],[]
    for name in ('All_I','C_match'):
        for source in ('proxy','real','wave'):
            r = a.run(m,source,name,'R',fee)
            g = r.events.copy()
            g['n_yang'] = [m.wave[z.code].n.iloc[z.i] for z in g.itertuples()]
            if source=='proxy':
                base = g.set_index(['code','signal'])
            if source!='wave' and fee==30:
                reconcile(m,source,name,'R',fee,g,r.nav)
            if source=='wave':
                assert g.n_yang.between(1,3).all() and g.turn3.lt(38).all()
            push = g[g.kind.eq('trend_push')].set_index(['code','signal'])
            oldpush = base[base.kind.eq('trend_push')]
            common = push.index.intersection(oldpush.index)
            key = g[g.code.eq('002390.SZ')&g.signal.eq('2015-02-04')&g.kind.eq('brick_19')]
            prior_proof = base.proof.value_counts()
            rows.append(dict(**r.metrics,push=len(push),retained=len(common),push_pp=push.pnl_pp.sum(),
                push20=(push.closed & push.net.ge(.2)).sum(),brick_pp=g[g.kind.eq('brick_19')].pnl_pp.sum(),
                brick_case=key.net.iloc[0] if len(key) else np.nan,
                one=(g.n_yang==1).sum(),two=(g.n_yang==2).sum(),three=(g.n_yang==3).sum(),
                proxy_none=prior_proof.get(-1,0),proxy_missing=prior_proof.get(-2,0),
                proxy_over=prior_proof.get(0,0),proxy_pass=prior_proof.get(1,0)))
            events.append(g.assign(model=name,source=source,fee=fee))
    return rows,events
