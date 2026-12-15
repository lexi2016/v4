import numpy as np
from features import three
from account import bucket, tighten


def check():
    st = [0,0,1,1,1,0,0,1,2,1,1,1,1]
    up = [True,False,True,True,True,True,True,True,True,True,True,True,True]
    tr = [10,80,12,15.99,99,12,13,13,10,np.nan,1,1,1]
    actual,tot = three(st,up,tr)
    assert actual.tolist()==[-1,-1,-1,1,1,-1,-1,0,-1,-1,-1,-2,-2]
    assert tot[3]==tot[4]==37.99 and tot[7]==38 and np.isnan(tot[-1])
    for n in range(len(st)+1):
        np.testing.assert_equal(three(st[:n],up[:n],tr[:n])[0],actual[:n])
    on = np.repeat([True,False],4)
    cls = np.tile([1,1,2,2],2)
    small = np.tile([False,True],4)
    assert tighten(on,cls,small).tolist()==[False]*5+[True]*3
    assert list(map(bucket,[-.1,0,.1,.2,np.nan]))==['negative','0_10','10_20','20plus','unknown']


if __name__=='__main__':
    check()
    print('boundary, reset, prefix, policy and bins OK')
