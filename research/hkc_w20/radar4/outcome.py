"""Label join only after output freeze."""
import sys,pandas as pd
from pathlib import Path
w=Path(sys.argv[1])
if not __debug__:raise RuntimeError('assertions required')
x=pd.read_csv(w/'review.csv')
base=pd.read_csv(w/'frozen.csv').set_index('code')
assert x.frozen.equals(x.code.map(base.technical_pass))
y=pd.read_csv(w/'observed1404.csv').merge(x,on='code',how='left',validate='1:1')
y['error_bp']=((y.price/y.last_close-1)*100-y.pct)*100
assert len(y)==20 and y.name.notna().all()
print(y[['code','technical_pass','frozen','legs','liquid','adv20_hkd','error_bp']].round(2).to_string(index=False))
y['asof']='2026-12-14T14:04:00+08:00'
y['source']='user supplied Sina sgt_hk; 15 min delayed; no turnover filter'
y['rank']=range(1,len(y)+1)
y['event_separate']=y.code.eq('HK.02333')
y.to_csv(w/'replay.csv',index=False)
