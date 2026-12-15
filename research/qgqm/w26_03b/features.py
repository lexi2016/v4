"""Frozen W25 routes. Swap only wave evidence or the quarterly size control."""
from dataclasses import replace
from pathlib import Path
from types import FunctionType, SimpleNamespace
import sys
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / 'w26_02_dna'
sys.path.insert(0, str(PREV))
import interaction as old

PINS = dict(plan='b2c3fbff58fcd0f117855dfa83f2cc5f3b889adfcae26787bf4a7a9b554ca340',
            parent='5c7fd42ccf3da02f970ac526420dddb2e0411712b862cd03df7e135a8ff960a3',
            features='9830b735a28867e3dc90c72dc46078b3c8907f455bdc0fe8d1d9d60c28207b57',
            cells='26c56ef304b7209151aa39bde7163b6dde1e9e931d49c2e79f69dfe1c1fcd159',
            whole='56c230a174cd1bc4d29bb5b6fcc51fafcc17a3f54c25b90e3422937b72fc63a2')


def load(args):
    files = dict(plan=HERE/'PLAN.md', parent=PREV/'interaction.py', features=args.features,
                 cells=args.ref/'cells.csv', whole=args.ref/'whole.csv')
    for k, p in files.items():
        old.require(p.is_file() and not p.is_symlink() and old.sha(p)==PINS[k], 'identity '+k)
    cols = ['ts_code','trade_date','turnover_rate_checked','holding_ret_checked','circ_mv','mv_alert']
    f = pd.read_parquet(args.features, columns=cols, use_threads=False)
    assert len(f)==91271 and f.attrs['strict_pit'] is False
    assert f.trade_date.between('2010-01-01','2016-12-31').all() and not f.mv_alert.any()
    assert (f.circ_mv>0).all() and f.turnover_rate_checked.isna().sum()==219
    assert f.holding_ret_checked.count()==60368 and not f.duplicated(cols[:2]).any()
    m = old.load(args.paths,args.prior)
    m.feat = {c:g.set_index('trade_date') for c,g in f.groupby('ts_code')}
    assert sorted(m.feat)==m.codes
    for c in m.codes:
        assert list(m.feat[c].index)==list(m.hf[c].date)
    m.on = m.prior.MOM.to_numpy(bool)
    m.ref_cells = pd.read_csv(files['cells']).set_index(['model','arm','market','dna'])
    m.ref_nav = pd.read_csv(files['whole']).set_index(['model','arm'])
    return m


def private(fn, **kwargs):
    return FunctionType(fn.__code__, dict(fn.__globals__, **kwargs), fn.__name__,
                        fn.__defaults__, fn.__closure__)


def three(stage, up, turn):
    """-1 incomplete or outside, -2 unknown, 0 failed, 1 qualified."""
    status = np.full(len(stage), -1, int)
    totals = np.full(len(stage), np.nan)
    wave = []
    for i,k in enumerate(stage):
        if k not in (0,1) or (k==0 and (i==0 or stage[i-1]!=0)):
            wave = []
        if k not in (0,1):
            continue
        if up[i] and len(wave)<3:
            wave.append(float(turn[i]))
        if len(wave)==3:
            if all(np.isfinite(x) and x>=0 for x in wave):
                totals[i] = round(sum(wave), 8)
                status[i] = int(totals[i]<38)
            else:
                status[i] = -2
    return status, totals


def real_template(m,c):
    history = []
    def features(seg, pit, mode, development, op):
        assert pit is None and mode=='LOCKUP_WAVE_PROXY' and development
        dates = seg['dates']
        turn = m.feat[c].loc[dates,'turnover_rate_checked'].to_numpy(float)
        def proof(stage,p):
            up = (p['ret']>=.03) & (p['ca']>p['oa'])
            status,total = three(stage,up,turn)
            history.append(pd.DataFrame(dict(status=status,total=total),index=dates))
            return status==1
        compute = private(m.new.compute_zge_three_questions_features,compute_lockup_wave_proxy=proof)
        return compute(seg,pit,mode,development,op)
    builder = private(m.new.build_sleeve_template,compute_zge_three_questions_features=features)
    z, jumps = builder(m.hf[c],m.cal,c,m.op,m.ledger)
    assert not jumps
    audit = pd.concat(history).reindex(m.cal)
    assert audit.status.isna().eq(z.sl.is_halt).all()
    return z,audit


def neutralize(m):
    obs = {c:m.new.extract_dna2_observables(g) for c,g in m.hf.items()}
    sizes, quads, diagnostics = [],[],[]
    for d,_,latest in m.checks:
        dates = [m.new._dna2_window(obs[c],d).index[-1] for c in m.codes]
        assert max(dates)==latest and all(t<=obs[c].index[obs[c].index.searchsorted(d)-20]
                                         for c,t in zip(m.codes,dates))
        mv = np.array([m.feat[c].at[t,'circ_mv'] for c,t in zip(m.codes,dates)])
        log = np.log(mv)
        small = mv<np.median(mv)
        assert small.sum()==30
        errors = []
        def augment(y,x):
            residual, model = m.a33.desize._ols_residual(y,np.column_stack((x,log)))
            errors.append(abs(np.corrcoef(residual,log)[0,1]))
            return residual,model
        quad,_,_,_ = m.new.compute_dna2_snapshot(obs,d,m.codes,SimpleNamespace(_ols_residual=augment))
        assert len(errors)==27 and max(errors)<1e-9 and (quad[:,0]==2).sum()==30
        orig = np.stack([m.dna[c][1][m.cal.index(d)] for c in m.codes])
        diag = dict(date=d,earliest=min(dates),latest=latest,median_mv_yi=np.median(mv)/1e4,
                    max_corr=max(errors),flips=int((quad[:,0]!=orig[:,0]).sum()),
                    small_ii=int(((orig[:,0]==2)&small).sum()),small_res_ii=int(((quad[:,0]==2)&small).sum()))
        for label,arr in [('old',orig),('res',quad)]:
            for j in (1,2,3):
                diag[f'{label}_r{j}'] = np.corrcoef(arr[:,j],log)[0,1]
        diagnostics.append(diag)
        sizes.append(small)
        quads.append(quad)
    q = np.searchsorted([d for d,_,_ in m.checks],m.cal,side='right')-1
    assert q.min()==0 and q.max()==11
    m.small = np.stack(sizes,axis=1)[:,q]
    m.res = np.stack(quads,axis=1)[:,q,:]
    return diagnostics


def build(m,c):
    item = old.dataset(m,c)
    flags = {k:getattr(item.native,k) for k in ('runner_ok','runner_break','white_break')}
    z, audit = real_template(m,c)
    base,jumps = m.new.build_sleeve_template(m.hf[c],m.cal,c,m.op,m.ledger)
    assert not jumps
    def route(template,quad):
        return {name:replace(m.new.route_dna2_sleeve(template,x),**flags)
                for name,x in zip(old.FIVE,old.profiles(quad),strict=True)}
    original = route(base,m.dna[c][1])
    np.testing.assert_equal(original['C_match'].entry_signal,item.w25.entry_signal)
    real = route(z,m.dna[c][1])
    residual = route(base,m.res[m.codes.index(c)])
    for name in old.FIVE:
        x,y = original[name],real[name]
        assert audit.status[y.entry_signal].eq(1).all()
        for field in vars(x):
            if field not in ('entry_signal','entry_type','stop_anchor_px'):
                np.testing.assert_equal(getattr(x,field),getattr(y,field))
        common = x.entry_signal & y.entry_signal & (x.entry_type==y.entry_type)
        np.testing.assert_equal(x.stop_anchor_px[common],y.stop_anchor_px[common])
    return {'proxy':original,'real':real,'resid':residual},audit
