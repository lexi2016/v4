"""Deterministic tests. Execute with PANEL_PYTHON -B."""
import json
import numpy as np
import pandas as pd
import qgqm_w25_01a_clean_loader_hysteresis_s1runner as m
from qgqm_stage_b_portfolio_ledger_v2_3 import SleeveInput
from qgqm_adaptive_ops import compute_base_primitives, split_suspension_segments

def must_fail(fn):
    try:fn()
    except ValueError:return
    raise AssertionError('Fail-closed test was accepted')

def test_split():
    n=180
    px=np.r_[np.full(140,20.),np.full(40,10.)]
    f=pd.DataFrame(dict(ts_code='SYN',date=pd.date_range('2012-01-02',periods=n).strftime('%Y-%m-%d'),
        raw_open=px,raw_close=px,raw_high=1.01*px,raw_low=.99*px,volume=20000/px,amount=20000.,ref_prev_close=px))
    x=m.causal_prices(f)
    p=compute_base_primitives(split_suspension_segments(x)[0][0])
    assert p['ret'][140]==0 and abs(p['atr20'][140]-.4)<1e-9 and abs(p['tr'][140]-.4)<1e-9
    assert p['wl'][140]==p['yl'][140]==20 and x.raw_open[140]==10 and x.volume[140]==1000
    pd.testing.assert_frame_equal(m.causal_prices(f.iloc[:140]),x.iloc[:140],check_exact=True)
    pd.testing.assert_frame_equal(m.causal_prices(f.assign(volume=f.volume/100),100),x,check_exact=True)
    must_fail(lambda:m.causal_prices(f.rename(columns={'amount':'volume','volume':'amount'})))
    must_fail(lambda:m.causal_prices(f.assign(ref_prev_close=np.nan)))
    must_fail(lambda:m.causal_prices(f.iloc[::-1]))

def test_state():
    p=dict(ca=np.array([9.,11.,8.,11.,12.,9.,8.]),wl=np.array([9.5,10,9,9.1,9.3,9.1,9]),
           yl=np.array([10.,10.,9.9,9.95,10.,9.95,9.9]),vr20=np.ones(7),atr20=np.ones(7))
    x=m.P1_DUAL_CLOCK_HYSTERESIS(np.zeros(7,int),p,np.zeros(7,bool))
    assert x[1]>=2 and x[2]==3 and x[4]==0 and x[5]==x[6]==3

def test_orders():
    dates=pd.bdate_range('2014-03-03',periods=10).strftime('%Y-%m-%d').tolist()
    s=SleeveInput.create_default('SYN',10)
    s.entry_signal[0]=True
    s.runner_ok=np.ones(10,bool)
    s.runner_break=np.zeros(10,bool)
    s.white_break=np.zeros(10,bool)
    s.s1_any[[2,4]]=True
    s.runner_break[4]=True
    s.white_break[6]=True
    s.is_halt[7]=True
    def trade(mode):return m.run_swing([s],dates,mode)['completed_trades'][0]
    t=trade('RUNNER')
    assert [a['exec_bar'] for a in t['actions']]==[1,3,8] and t['deferred_bars']==1
    assert t['trims_in_position']==1 and t['restores_in_position']==0
    assert trade('FULL')['exit_bar']==3 and trade('DEFENSIVE')['exit_bar']==5
    s.is_halt[3]=True
    s.raw_open[4]=s.open_adj[4]=s.raw_low[4]=s.low_adj[4]=9.0
    assert trade('RUNNER')['trims_in_position']==0
    s.is_halt[3]=False
    s.raw_open[4]=s.open_adj[4]=s.raw_low[4]=s.low_adj[4]=10.0
    s.runner_ok[2]=False
    assert trade('RUNNER')['exit_bar']==3
    s.runner_ok[2]=True
    s.is_small_cap_s1_hard[0]=True
    assert trade('RUNNER')['exit_bar']==3
    s.white_break=None
    must_fail(lambda:trade('RUNNER'))

if __name__=='__main__':
    assert __debug__
    for test in (test_split,test_state,test_orders):test()
    print(json.dumps(dict(split_units_prefix='PASS',hysteresis='PASS',runner='PASS')))
