"""Post-observation repair for the whole HK pool. Never rewrite the frozen scan."""
from scan import FIRST,LAST,inputs,signals,radar
from datetime import date
from pathlib import Path
import sys,pandas as pd,numpy as np

def repair(bars,j,quote):
    o,h,l,c,v,a=bars[:,j]
    if min(o,h,l,c,v,a)<=0 or h<l or not np.isfinite(bars[:,j]).all():return False
    if l<=min(o,c)<=max(o,c)<=h:return False
    if not quote or quote['close']!=c or abs(quote['amount']-a)>max(2,a*1e-6):return False
    # Range proxy may only use this history if the suspect bar is interior.
    valid=(np.isfinite(bars).all(axis=0)&(bars[4]>0)&(bars[5]>0)&(bars[2]>0)&
           (bars[1]>=np.maximum(bars[0],bars[3]))&(bars[2]<=np.minimum(bars[0],bars[3])))
    valid[j]=True
    start=0 if valid.all() else int(np.where(~valid)[0][-1])+1
    if start>=j:return False
    hi=bars[1,start:]
    lo=bars[2,start:]
    return bool(np.nanmax(hi)>max(o,c,h) and np.nanmin(lo)<min(o,c,l))

def run(root,out):
    if not __debug__:raise RuntimeError("assertions required")
    panel,active,pins=inputs(root,FIRST,LAST)
    snap=radar.snapshot(date(2026,9,4),True,pins)
    assert pins['20260904.json']=='f25e1d0bc2f0c041d9cf245bb0c159c929fb37f8e9447de3442a88f56360826b'
    idx=list(panel.days).index('2026-09-04')
    assert len(panel.days)-idx>25
    base=pd.read_csv(out/'frozen.csv').set_index('code')
    rows=[]
    for j,code in enumerate(panel.codes):
        b=panel.bars[:,:,j]
        ok=repair(b,idx,snap.get(code))
        r=signals(b,verified_close_index=idx if ok else None)
        simple=r['low'] and r['l']<r['prior_low5']<r['last_close'] and r['last_close']>r['o']
        r.update(code=code,name=active[code],sfc=bool(panel.deny[-1,j]),sep_close_ok=ok,
                 frozen=bool(base.at[code,'technical_pass']),undercut=simple)
        r['reversal']=r['reversal'] or simple
        legs=[k for k in ('trend','reversal','build') if r[k]]
        r['legs']='|'.join(legs)
        r['technical_pass']=bool(legs and r['liquid'] and not r['damage'])
        rows.append(r)
    frame=pd.DataFrame(rows)
    assert len(frame)==668 and frame.code.is_unique and frame.loc[frame.technical_pass,'adv20_hkd'].ge(3e7).all()
    frame.to_csv(out/'review.csv',index=False)
    print(frame[['technical_pass','frozen','undercut','sep_close_ok','liquid','damage','sfc']].sum())
    print(frame[frame.technical_pass].legs.value_counts())
if __name__=='__main__':run(*map(Path,sys.argv[1:]))
