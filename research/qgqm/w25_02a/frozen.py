"""Bounded 60-name diagnostic. Import the frozen functions, never run upstream CLIs."""
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from dataclasses import replace

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
CANARY = ('600770.SH', '002390.SZ', '600422.SH')


def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def module(k, path):
    spec = importlib.util.spec_from_file_location('frozen_' + k, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def bind(config):
    require(__debug__ and sys.dont_write_bytecode and os.getenv('PYTHONDONTWRITEBYTECODE') == '1',
            'Require -B, assertions and PYTHONDONTWRITEBYTECODE=1')
    paths = {k: Path(v) for k, v in json.loads(config.read_text()).items()}
    pins = json.loads((HERE/'pins.json').read_text())
    require(set(paths) == set(pins), 'unexpected input')
    for k, (name, _) in pins.items():
        p = paths[k]
        require(p.name == name and p.is_absolute() and not p.is_symlink() and p.resolve() == p,
                'unapproved input path ' + k)
    seen = []
    def guard(event, args):
        if event == 'open' and not isinstance(args[0], int):
            raw = os.fsdecode(args[0])
            if raw.lower().endswith(('.parquet', '.pq')):
                require(raw == str(paths['panel']) and not args[2] & (os.O_RDWR | os.O_WRONLY),
                        'other panel forbidden')
                seen.append('panel')
        if event in ('socket.connect', 'subprocess.Popen'):
            raise RuntimeError('offline only')
    sys.addaudithook(guard)
    for k, p in paths.items():
        require(sha(p) == pins[k][1], 'SHA mismatch '+k)
    for k in 'AIXB':
        os.environ[k] = str(paths[k].parent)
    # Unused import-time arguments of the old module. No paths to any other cohorts.
    for k in ('DEV', 'POOL', 'W', 'O', 'D2'):
        os.environ[k] = str(paths['panel'] if k == 'DEV' else HERE/'disabled')
    m = SimpleNamespace(**{k: module(k, paths[k]) for k in ('a33','old','new','loader','ledger')})
    m.op, m.native = m.a33.op, m.a33.b
    m.refs, m.ranks = {}, {}
    for key, scheme, rows in [('22','M2_BREATH_SOP','m2_all60_ranking_brief'),
                              ('25','W25_DNA2_MAIN','w25_all60_ranking_brief')]:
        r = json.loads(paths['ref'+key].read_text())
        m.refs[key] = r['schemes'][scheme]['arms']['C_match']
        m.ranks[key] = {z['ts_code']:z for z in r[rows]}
    codes = sorted(m.ranks['22'])
    require(len(codes)==60 and codes==sorted(m.ranks['25']), 'membership mismatch')
    panel = m.loader.load_dev(paths['panel'], pins['panel'][1], codes)
    require(panel.shape==(91271,12), 'schema')
    cal = sorted(set(panel.trade_date[panel.trade_date >= '2014-01-01']))
    require(len(cal)==733 and cal[-1]=='2016-12-30', 'calendar')
    m.cal, m.codes, m.seen = cal, codes, seen
    m.hf = {}
    for code, g in panel.groupby('code'):
        f = m.a33.to_dev(g.reset_index(drop=True))
        clean = m.loader.dev_symbol(g)
        for col in ('open','high','low','close','volume','amount'):
            np.testing.assert_allclose(f[col], clean[col], rtol=1e-12)
        m.hf[code] = f
    return m


def snapshots(m):
    old = {c:m.a33.observables(f) for c,f in m.hf.items()}
    new = {c:m.new.extract_dna2_observables(f) for c,f in m.hf.items()}
    q = pd.to_datetime(m.cal).to_period('Q')
    cuts = np.r_[0, 1+np.flatnonzero(q[1:]!=q[:-1])]
    buck = np.searchsorted(cuts, np.arange(len(q)), side='right')-1
    o, n, checks = [], [], []
    for i in cuts:
        d = m.cal[i]
        a, _, _, u = m.a33.snapshot(old, d, m.codes)
        b, _, _, v = m.new.compute_dna2_snapshot(new, d, m.codes, m.a33.desize)
        for c in m.codes:
            for series, win in [(old[c],m.a33.window),(new[c],m.new._dna2_window)]:
                require(win(series,d).index[-1] <= series.index[series.index.searchsorted(d)-20],
                        'future DNA snapshot')
        a[:,0] = np.where(a[:,2] < .5, 1., 2.)
        checks.append([d, u['latest'], v['latest_le_d_minus_20']])
        o.append(a)
        n.append(b)
    m.checks = checks
    m.dna = {c:(np.stack(o)[:,i][buck], np.stack(n)[:,i][buck]) for i,c in enumerate(m.codes)}


def cross(entry, exit_side, signal=None):
    """Structure & signal stay with entry. Route, buffers and exit events come from exit_side."""
    return replace(exit_side, entry_signal=entry.entry_signal if signal is None else signal,
                   entry_type=entry.entry_type, stop_anchor_px=entry.stop_anchor_px)


def account(m, sleeves, policy='NATIVE', fee=30, legacy=False):
    engine = m.native if legacy else m.ledger
    cfg = engine.PortfolioConfig(one_way_fee_bps=fee, s1_bypass_fangmaifei=True,
                                 allow_fangmaifei_exempt_soft_s1=True, lock_signal_day_stop_buffer=True)
    if not legacy:
        cfg.s1_policy = policy
    return engine.run_closed_swing_ledger(sleeves, m.cal, cfg)


def check_sleeve(m, sl, ver):
    r = account(m,[sl],legacy=True)
    row = m.ranks[ver][sl.ts_code]
    require(abs(r['total_nav_ret']-row['sleeve_ret'])<1e-6 and
            r['completed_trade_count']==row['trades'], f'{sl.ts_code} v{ver} {r["total_nav_ret"]} {row}')
    return r['total_nav_ret']


def templates(m,c):
    args = (m.hf[c], m.cal, c, m.op, m.ledger)
    o = m.old.build_sleeve_template(*args)
    n, jumps = m.new.build_sleeve_template(*args)
    a,b = m.dna[c]
    s = m.old.map_scheme_sleeve(o,a,'BREATH',m.ledger)
    t = m.new.route_dna2_sleeve(n,b)
    for field in ('open_adj','close_adj','high_adj','low_adj','ref_prev_close','raw_open',
                  'raw_high','raw_low','raw_close','lim','volume','is_halt','is_delisted'):
        np.testing.assert_equal(getattr(s,field),getattr(t,field))
    return s,t,n,jumps
