"""User-specified HK-only online P1. Columns are stocks. No traceback."""
import numpy as np
import pandas as pd

# yellow green orange red
M=np.array([[0,1.20,2.80,1.15],[2.80,0,.70,1.10],
            [2.80,1.60,0,1.00],[1.00,2.20,2.80,0]])
def scale(x):
    """Zero center. Finite history survives gaps. Infinite positive clocks saturate."""
    hist=pd.DataFrame(np.where(np.isfinite(x),x,np.nan)).expanding(min_periods=1)
    iqr=(hist.quantile(.75)-hist.quantile(.25)).to_numpy()
    d=np.maximum(np.nan_to_num(iqr,nan=0.)/1.349,.0001)
    return np.clip(x/d,-6.,6.)

def choose(cost,last):
    k=cost.argmin(axis=1)
    j=np.arange(len(k))
    return np.where((last>=0)&(cost[j,last]==cost[j,k]),last,k)

def decode(S,F):
    n,m=S.shape
    labels=np.full((n,m),-1,dtype=np.int8)
    prev=np.zeros((m,4))
    trans=3.*M
    for t in range(n):
        ok=np.isfinite(S[t])&np.isfinite(F[t])
        p,q=[1./(1.+np.exp(-x[t]/.5)) for x in (S,F)]
        emit=np.column_stack(((1-p)*q,p*q,p*(1-q),(1-p)*(1-q)))
        loss=-np.log(np.maximum(emit,1.e-12))
        # Invalid yesterday => all four previous costs zero. Column minima are zero.
        cost=loss+(prev[:,:,None]+trans[None,:,:]).min(axis=1)
        cost[~ok]=0.
        last=labels[t-1] if t else np.full(m,-1,dtype=np.int8)
        labels[t,ok]=choose(cost,last)[ok]
        prev=cost
    return labels

def test_p1():
    x=np.array([[0.,np.inf],[1.,np.nan],[2.,-1.],[3.,1.],[np.nan,2.]])
    z=scale(x)
    assert z[0,0]==0 and z[0,1]==6 and np.isnan(z[1,1])
    assert np.isclose(z[3,0],3*1.349/1.5) and np.isclose(z[3,1],1.349)
    v=np.array([[-1.,1.,1.,-1.],[0.,0.,0.,0.],[np.nan]*4,[1.,-1.,-1.,1.]])
    w=np.array([[1.,1.,-1.,-1.],[0.,0.,0.,0.],[np.nan]*4,[-1.,-1.,1.,1.]])
    assert decode(v,w).tolist()==[[0,1,2,3],[0,1,2,3],[-1]*4,[2,3,0,1]]
    assert choose(np.zeros((2,4)),np.array([3,-1])).tolist()==[3,0]
    # A direct 1->2 warning is cheaper than reversal 2->1.
    assert decode(np.array([[6.,6.],[6.,6.]]),np.array([[6.,-6.],[-2.,2.]])).tolist()==[[1,2],[2,2]]
