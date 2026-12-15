"""Offline readback. Run after run04.py. No panel or new strategy execution."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import numpy as np
import pandas as pd
from capital import lot
from mechanism import HERE, old


def restore_test():
    m = SimpleNamespace(in_band=np.ones((1,5),bool),on=np.ones(5,bool))
    acts = [dict(sig_bar=i,exec_bar=i+1,action=n)
            for i,n in enumerate(['ENTRY','HALF_TRIM','RESTORE','FULL_EXIT'])]
    r = dict(daily_nav=np.array([100000,110000,110000,120000,120000]),
             daily_holdings=np.array([0,110000,55000,120000,0]),
             completed_trades=[dict(entry_bar=1,exit_bar=4,actions=acts)],
             open_positions=[],expired_restores=[],rejected_entries=[])
    nav,_,reserved,_,_ = lot(m,0,r,m.on,True)
    np.testing.assert_allclose(nav,[1,1.2,1.2,1.4,1.4])
    np.testing.assert_allclose(reserved,[2,0,1.1,0,0])
    acts.pop(2)
    r['expired_restores'] = [dict(sig_bar=2)]
    r['daily_holdings'][3] = 65000
    np.testing.assert_allclose(lot(m,0,r,m.on,True)[2],reserved)


def check(out):
    restore_test()
    receipt = json.loads((out/'receipt.json').read_text())
    for root,section in [(HERE,'code'),(out,'summary')]:
        for name,h in receipt[section].items():
            assert old.sha(root/name)==h
    def read(name):
        return pd.read_csv(out/(name+'.csv'))
    s,e,t,p,r,w,d,x = map(read,['portfolio','entry','turn_trades','positions','random_draws',
                                'weak_trades','weak_days','fixed'])
    for group,events,idx,col in [(e,t,['fee','model','source'],'pnl_pp'),(s,p,['fee','model'],'actual_pp')]:
        assert not events.duplicated(idx+['code','signal']).any() and (events.entry>events.signal).all()
        z = group.set_index(idx).join(events.groupby(idx)[col].agg(['size','sum']))
        assert z['size'].eq(z.entries).all()
        np.testing.assert_allclose(z['sum'],z.full*100,atol=1e-9,rtol=0)
    wave = t[t.source=='wave']
    assert wave.turn3.lt(38).all() and wave.n_yang.between(1,3).all()
    assert (w.weak_intervals.sum()==len(d)) and not d.duplicated(['code','decision']).any()
    assert (d.decision<d.marked).all() and w.signal.lt(w.entry).all()
    np.testing.assert_allclose(d.pnl_pp,d.overnight_pp+d.after_open_pp+d.fees_pp+d.no_open_pp,atol=1e-9)
    np.testing.assert_allclose(w.weak_pp.sum(),d.pnl_pp.sum(),atol=1e-9)
    for fee in [30,50]:
        z = s[s.fee==fee].set_index('model')
        assert z.min_cash.min()>0 and r.min_cash.min()>0
        assert r[r.fee==fee].groupby('test').size().eq(199).all()
        assert r[(r.fee==fee)&(r.test=='equal_count')].boost.eq(z.loc['joint','boost']).all()
        for test,g in r[r.fee==fee].groupby('test'):
            assert abs((1+(g.full>=z.loc['joint','full']).sum())/200-receipt['tests'][str(fee)][test]['upper'])<1e-10
        if fee==30:
            np.testing.assert_allclose(z.loc['E','weak_II_pnl_pp'],d.pnl_pp.sum(),atol=1e-9)
            for model,col in [('FAST_II','fast_net'),('E','net'),('G','runner_net')]:
                actual = x[(x.fee==fee)&(x.model==model)].full.item()
                np.testing.assert_allclose((w.capital*w[col]).sum()/6e6,actual,atol=1e-9)
    assert (receipt['decision']=='FREEZE_CANDIDATE')==all(receipt['gates'].values())
    print('Readback OK',len(e),len(s),len(d),len(w),len(r),receipt['decision'])


if __name__=='__main__':
    check(Path(sys.argv[1]))
