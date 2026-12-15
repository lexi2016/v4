"""Synthetic checks of rolling support, replacement, stability and the signal join."""
import numpy as np
import pandas as pd
from ingredients import holding,direct
from signals import attach


def test_windows():
    n=750
    p=np.linspace(7,14,n)
    t=np.linspace(1.,5.,n)
    reset=np.zeros(n,bool)
    v,_=holding(p,t,reset)
    assert np.isnan(v[:249]).all()
    for k in (249,387,749):
        np.testing.assert_allclose(v[k],direct(p[k-249:k+1],t[k-249:k+1]),rtol=0,atol=1e-12)
        np.testing.assert_equal(v[:k+1],holding(p[:k+1],t[:k+1],reset[:k+1])[0])
    t[249]=np.nan
    t[500]=125.
    v,_=holding(p,t,reset)
    assert np.isnan(v[249:499]).all() and np.isfinite(v[499]) and v[500]==0
    reset[500]=True
    v,_=holding(p,t,reset)
    assert np.isnan(v[500:749]).all() and np.isfinite(v[749])
    assert np.isnan(holding(p,t*0,reset)[0]).all()


def test_join():
    e=pd.DataFrame(dict(code=['X'],signal=['2014-02-05'],entry=['2014-02-06']))
    f=pd.DataFrame(dict(ts_code=['X','X'],trade_date=['2014-02-05','2014-02-06'],x=[1,999]))
    assert attach(e,f).x.item()==1
    for event,data in [(e,f.iloc[1:]),(e,pd.concat([f,f])),(e.assign(entry=e.signal),f)]:
        try:
            attach(event,data)
        except ValueError:
            continue
        raise AssertionError('accepted invalid event')


if __name__=='__main__':
    test_windows()
    test_join()
    print('rolling and signal-day checks OK')
