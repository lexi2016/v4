"""Synthetic only. No quotes imported."""
import sys
import numpy as np
from card_rules import bind, features

r = bind(sys.argv[1])
def check(n, full=True, ok=True, veto=False, bars=None):
    c = np.arange(n, dtype=float) * .01 + 10
    if bars is None:
        bars = [c-.01, c+.03, c-.02, c, c*100]
    return features(r, bars, verified_qfq=ok, complete_since_listing=full, veto=veto)

for n in (59, 60, 113, 114, 179, 180):
    result = check(n)
    if n == 59:
        assert result['mode'] == 'UNKNOWN'
        continue
    lengths = (14,28,57) if n < 114 else (14,28,57,114)
    expected = np.mean([10+(n-(k+1)/2)*.01 for k in lengths])
    assert abs(result['yellow']-expected)<1e-10
    assert result['mode'] == ('次新降级口径' if n<114 else '标准黄线')
    assert check(n, full=False)['mode'] == ('UNKNOWN' if n<180 else '标准黄线')
    assert check(n, ok=False)['mode']=='UNKNOWN'
    assert check(n, veto=True)['mode']=='X' and check(n, veto=None)['mode']=='UNKNOWN'
print('PASS 59/60/113/114/179/180, short cache, adjustment, veto and unknown')

c = np.linspace(10,13,180)
o, h, l, v = c-.04, c+.2, c-.2, c*0+200
c[-3:] = [13.5,13.44,13.39]
o[-3:] = [12.93,13.5,13.4]
h[-3:] = [13.55,13.6,13.5]
l[-3:] = [12.91,13.24,13.13]
v[-3:] = [480,230,140]
assert check(180,bars=[o,h,l,c,v])['B3']
v[-1] = 500
assert not check(180,bars=[o,h,l,c,v])['B3']
c[-6:] = [14.6,13.12,13.02,12.96,12.91,12.90]
o[-6:] = [12.92,14.6,13.12,13.02,12.96,12.91]
h[-6:] = [14.65,14.62,13.15,13.05,13.01,12.93]
l[-6:] = [12.85,13.05,12.97,12.91,12.88,12.88]
v[-6:] = [480,230,210,175,150,80]
result = check(180,bars=[o,h,l,c,v])
assert result['J']<=13 and result['super_B1'], result
v[-1] = 500
assert not check(180,bars=[o,h,l,c,v])['super_B1']
print('PASS synthetic B3 and super B1, volume counterexamples')
