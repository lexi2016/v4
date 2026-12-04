"""Two exact ACT114 anchors, two ranking ablations and two D-locked copies."""
import numpy as np

from market113 import lag
from signals113 import running
from signals114 import ladder, standardize

EX = "B2_EX_STAR"
AC = "B2_ANTI_CLIMAX"
HARD = "B2_HARD_FILTER_ONLY"
VOL = "B2_VOL_RANK_ONLY"
EX_NC = "B2_EX_STAR_NO_CHASE"
AC_NC = "B2_AC_NO_CHASE"
ARMS = (EX,AC,HARD,VOL,EX_NC,AC_NC)
COMP = {HARD:EX,VOL:EX,EX_NC:EX,AC_NC:AC}
NO_CHASE = (EX_NC,AC_NC)
GAP_LOW, GAP_HIGH = .95,1.02
BUCKETS = ("LT_NEG5","NEG5_TO_NEG2","NEG2_TO_0","ZERO_TO_POS2","GT_POS2")


def ablations(t, base):
    # Match the features feeding ACT114 ladder, without computing unrelated
    # OICS or U1R/U2R since they have no ACT115 test slot.
    with np.errstate(invalid="ignore",divide="ignore"):
        height=np.maximum(t.hi-t.low,1e-6)
        shadow=(t.hi-np.maximum(t.op,t.cl))/height
        current=running(t.amount,20)/20.
        ratio=t.amount/lag(current,1)
        shrink=(running(t.amount,5)/5.)/np.maximum(current,1e-6)
        ret5=np.where(np.isfinite(running(np.log1p(t.ret),5)),t.cl/lag(t.cl,5)-1.,np.nan)
    prior=ladder(t,base,ratio,shadow,ret5,shrink,np.zeros(t.cl.shape,dtype=bool))
    ex,ac=prior[EX],prior[AC]
    hard,vol,missing={},{},{}
    for d,(ids,original) in ex.items():
        selected=ac.get(d)
        if selected is not None:
            keep=np.isin(ids,selected[0])
            hard[d]=ids[keep],original[keep]
        observed=np.isfinite(shrink[ids,d])
        absent=ids[~observed]
        if len(absent):
            missing[d]=absent
        x=ids[observed]
        if len(x):
            s=standardize(original[observed])-.35*standardize(shrink[x,d])
            order=np.lexsort((x,-s))
            vol[d]=x[order],s[order]
    return dict(zip(ARMS,(ex,ac,hard,vol,ex,ac),strict=True)),missing


def opening_ratio(t):
    ratio=np.full(t.cl.shape,np.nan)
    valid=t.valid[:,1:]&t.valid[:,:-1]
    np.divide(t.op[:,1:],t.cl[:,:-1],out=ratio[:,:-1],where=valid)
    return normalize_edges(ratio)


def normalize_edges(ratio):
    """Snap algebraically exact cent/factor boundaries within four float64 ULPs."""
    normalized=np.array(ratio,dtype=np.float64,copy=True)
    for edge in (GAP_LOW,.98,1.,GAP_HIGH):
        normalized[np.abs(normalized-edge)<=4.*np.spacing(edge)]=edge
    return normalized


def gap_bucket(r):
    return np.select([r<GAP_LOW,r<.98,r<1.,r<=GAP_HIGH,r>GAP_HIGH],
                     [0,1,2,3,4],default=-1).astype(np.int8)
