"""Independent vectorized prefix check against the 69 frozen RS signals, no trading loop."""
import sys,os,json
from pathlib import Path
if not __debug__:raise RuntimeError("validation requires assertions")
sys.path.insert(0,str(Path(os.environ['B'])/'src'))
import pandas as pd
import numpy as np
from rebuild import rebuild
q,_,_=rebuild()
osc=pd.read_csv(Path(os.environ['W'])/'dev/stats/osc.csv')
diffs=[]
for key,saved in osc.itertuples(index=False,name=None):
    t,c=key.split('-')
    j,=np.flatnonzero(q.codes==c)
    i=q.si[int(t)]
    assert q.c[i,j]>max(q.c[i-8:i,j]) and q.streak[i,j]>=115
    def px(arr):return pd.Series(arr[i-int(q.streak[i,j])+1:i+1,j])
    low=px(q.l).rolling(9).min()
    rsv=(px(q.c)-low)/(px(q.h).rolling(9).max()-low).clip(lower=.01)*100
    seeded=pd.Series([50.,*rsv.dropna()])
    k=seeded.ewm(alpha=1/3,adjust=False).mean()
    d=k.ewm(alpha=1/3,adjust=False).mean()
    diffs.append(abs(saved-3*k.iloc[-1]+2*d.iloc[-1]))
assert len(diffs)==69 and max(diffs)<1e-9
print(json.dumps(dict(n=len(diffs),max_abs=max(diffs),j_lt55=int((osc.J<55).sum()),median=osc.J.median(),above_prev8_high_close=69)))
