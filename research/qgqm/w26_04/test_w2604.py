import numpy as np
from mechanism import cumulative


def test():
    st = [2,0,0,1,1,1,0,1,1,3,1,1,1]
    up = [True,True,False,True,True,True,True,True,True,True,True,True,True]
    turn = [0,10,99,12,16,1,9,15,13.9,0,10,np.nan,1]
    n,v = cumulative(st,up,turn)
    assert n.tolist()==[0,1,1,2,3,3,1,2,3,0,1,2,3]
    assert (v<38).tolist()==[False,True,True,True,False,False,True,True,True,False,True,False,False]
    for i in range(len(st)):
        x,y = cumulative(st[:i],up[:i],turn[:i])
        np.testing.assert_equal(x,n[:i])
        np.testing.assert_equal(y,v[:i])


if __name__=='__main__':
    test()
    print('wave prefix, boundary, missing and reset OK')
