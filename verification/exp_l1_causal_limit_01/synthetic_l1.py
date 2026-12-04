"""Independent hand fixtures for method primitives. No formal market runner."""
import json

import numpy as np

from contracts_l1 import cap_from_reference,edge20,matches,quote_class,source_contract
from vendor_edge.edge import edge


def check_edge():
    rng=np.random.default_rng(20261205)
    mid=100.*np.exp(np.cumsum(rng.normal(0.,.012,54)))
    o=mid*(1+rng.uniform(-.004,.004,len(mid)))
    c=mid*(1+rng.uniform(-.004,.004,len(mid)))
    h=np.maximum(o,c)*1.006
    l=np.minimum(o,c)*.994
    actual=edge20(o,h,l,c)
    expected=np.asarray([np.nan]*19+[edge(o[i-19:i+1],h[i-19:i+1],l[i-19:i+1],c[i-19:i+1])
                                     for i in range(19,len(mid))])
    np.testing.assert_allclose(actual,expected,rtol=1.e-9,atol=2.e-12,equal_nan=True)
    new=c.copy()
    new[-1]=0.
    perturbed=edge20(o,h,l,new)
    np.testing.assert_array_equal(actual[:-1],perturbed[:-1])
    assert np.isnan(perturbed[-1])
    return int(np.isfinite(actual).sum())


def check_matches():
    n=12
    codes=np.asarray([f"{i:06d}.SZ" for i in np.arange(n)[::-1]])
    values=np.ones((n,3))
    ex=np.array(["SZ"]*n)
    board=np.array(["GEM"]*n)
    status=np.array(["NON_ST"]*n)
    status[4]="UNKNOWN"
    status[3]="ST"
    ex[8]="SH"
    selected=np.array([0,1])
    out=matches(values,np.ones(n,bool),codes,ex,board,status,selected)
    assert out[0]["ids"].tolist()==out[1]["ids"].tolist()==[11,10,9,7,6]
    not_enough=matches(values,np.arange(n)<9,codes,ex,board,status,np.array([0,1,4]))
    assert all(v is None for v in not_enough.values())
    return 5


def check_quote():
    assert cap_from_reference(np.array([500,501,499,521])).tolist()==[500,501,499,521]
    assert quote_class(499,500,"VALID")=="FILL_DAILY_OPEN_PROXY"
    assert quote_class(500,500,"VALID")=="UNCERTAIN_AT_LIMIT"
    assert quote_class(501,500,"VALID")=="UNFILLED_ABOVE_LIMIT"
    assert quote_class(501,500,"VALID",False)=="FILL_DAILY_OPEN_PROXY"
    for state in ("KNOWN_HALT","KNOWN_ZERO_TURNOVER","KNOWN_ONE_PRICE_UP"):
        assert quote_class(499,500,state)=="CONFIRMED_UNFILLED_FROZEN_BUY_GATE"
    assert quote_class(499,500,"UNKNOWN_OBSERVATION")=="ENTRY_QUOTE_UNOBSERVABLE"
    assert quote_class(499,0,"VALID")=="REFERENCE_UNOBSERVABLE"
    return True


if __name__=="__main__":
    y=dict(kind="SYNTHETIC_AND_PINNED_METADATA_ONLY",source=source_contract(),edge_scalar_parity_days=check_edge(),
           matching_exact_peers=check_matches(),quote_state_and_native_tick_examples=check_quote(),
           real_economic_bytes=0)
    print(json.dumps(y,sort_keys=True,ensure_ascii=False))
