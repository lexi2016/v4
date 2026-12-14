"""Outcome-only acceptance checks. Do not call from the signal generator."""
import sys,hashlib
from pathlib import Path
import numpy as np
import pandas as pd
if not __debug__:raise RuntimeError('checks required')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'radar4'))
import scan
p=Path(sys.argv[1])
for a,b in [('2025-12-31',scan.LAST),(scan.FIRST,'2026-12-14'),('2026-01-02',scan.LAST)]:
    try:scan.inputs(None,a,b)
    except ValueError:continue
    raise RuntimeError('date fuse')
for n,x,passed in [(19,3e7,False),(20,3e7,True),(20,29999999,False),(20,np.nan,False)]:
    assert bool(scan.liquidity(np.full(n,x))>=3e7)==passed
for name in ['frozen.csv','review.csv','binding.json','observed1404.csv','replay.csv']:
    assert (p/name).read_bytes()==(p/'verified'/name).read_bytes()
assert hashlib.sha256((p/'observed1404.csv').read_bytes()).hexdigest()=='c297e323a6d8eda4798ed39beda032da12df87724a25c130d98ebc2c71b99db0'
x=pd.read_csv(p/'review.csv')
y=pd.read_csv(p/'replay.csv')
a=pd.read_csv(p/'comparison1357.csv').merge(x,on='code',validate='1:1')
a['asof']='2026-12-14T13:57:00+08:00'
a['source']='user supplied'
assert len(a)==6 and not a.technical_pass.any()
a.to_csv(p/'six.csv',index=False)
assert len(y)==20 and y.pct.is_monotonic_decreasing and y.error_bp.abs().max()<.5
assert x.loc[x.technical_pass,'adv20_hkd'].ge(3e7).all()
assert y.set_index('code').at['HK.09678','undercut'] and y.set_index('code').at['HK.02097','build']
print('PASS 3 date rejects, 4 amount boundaries, 5 byte checks, 6 exclusions, 20 joins')
for frame in [x,y,y[~y.event_separate]]:
    print(len(frame),frame.liquid.sum(),frame.frozen.sum(),frame.technical_pass.sum())
for r in a.itertuples():print(r.code,r.adv20_hkd,r.legs,r.technical_pass)
print('52w labels below 21%',(y.range_pct<21).sum(),'max bp',y.error_bp.abs().max())
