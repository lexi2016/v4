"""Unit probes on synthetic prices only, loading just the pinned ledger code."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import numpy as np
from run import frozen
from replay import account, dynamic, matched, paths, records, native


def test(ledger_path):
    pins = json.loads((frozen.HERE / 'pins.json').read_text())
    assert ledger_path.name == pins['ledger'][0] and frozen.sha(ledger_path)==pins['ledger'][1]
    l = frozen.module('fixture', ledger_path)
    n = 26
    m = SimpleNamespace(ledger=l,cal=[f'2014-01-{i+1:02}' for i in range(n)])
    s = l.SleeveInput.create_default('CASE',n)
    yes, no = np.ones(n,bool), np.zeros(n,bool)
    s.runner_ok, s.runner_break, s.white_break = yes.copy(), no.copy(), no.copy()
    s.entry_signal[0] = True
    s.s1_any[2] = True
    weak = yes.copy()
    weak[2] = False
    assert not records(dynamic(m,[s],no,False))
    f = records(dynamic(m,[s],weak,False))[0]
    assert f['entry_bar']==1 and f['exit_bar']==3 and f['exit_reason']=='S1_FULL'
    h = records(dynamic(m,[s],yes,False))[0]
    assert h['actions'][1]['action']=='HALF_TRIM' and h['actions'][1]['exec_bar']==3
    s.s1_any[2] = False
    s.is_halt[20:22] = True
    assert records(dynamic(m,[s],yes,True))[0]['exit_bar']==22
    a = native(m,[s],True)
    cache = paths(m,[s],True)
    c, _, num = account(cache,no[None,:],half=True)
    np.testing.assert_allclose(c[0],.5+.5*a['daily_nav']/100000,rtol=0,atol=1e-12)
    assert num[0]==1
    masks,_,_ = matched(cache,n,1,37,5)
    assert (account(cache,masks)[2]==1).all()
    print('synthetic checks OK: entry lag, gate, weak FULL, strong trim, H20 halt, C capital, D count')


if __name__=='__main__':
    test(Path(sys.argv[1]))
