"""Explain failures of the frozen volume proxy. Neither labels nor inferred turnover."""
import numpy as np
import pandas as pd


def inspect_wave(x, dates):
    """Reconstruct subconditions on contemporaneous bars; require exact parity before emitting."""
    start = -1
    evidence = False
    first=[]
    rows=[]
    sums=[0.,0.,0.]
    for i,k in enumerate(x.stage):
        if k not in (0,1) or (k==0 and (i==0 or x.stage[i-1]!=0)):
            start=i
            first=[]
            sums=[0.,0.,0.]
            evidence=False
        reasons=[]
        if k not in (0,1):
            reasons.append('phase')
        else:
            evidence |= bool(x.gentle[i])
            if x.up3[i] and len(first)<3:
                first.append(dates[i])
                for j,arr in enumerate([x.vr20,x.vr60,x.vr250]):
                    sums[j]+=float(arr[i]) if np.isfinite(arr[i]) else 1.5
            if not evidence and not first:
                reasons.append('no_proof')
            for value,lim,label in zip(sums,[5.8,6.4,13.5],['vr20','vr60','vr250']):
                if value>lim:
                    reasons.append(label)
            if np.isfinite(x.v20_250[i]) and x.v20_250[i]>2.8:
                reasons.append('expansion')
        j=max(0,i-29)
        c,o,v=x.c[j:i+1],x.o[j:i+1],x.v[j:i+1]
        up,down=v[c>o].sum(),v[c<o].sum()
        lo=max(0,i-24)
        peak=lo+int(x.v[lo:i+1].argmax())
        if k in (0,1):
            if not (up>=down and up>0):
                reasons.append('up_down')
            if i-peak<12 and not (x.c[peak]>=x.o[peak] or x.c[peak]>=x.prim['prev_c'][peak]):
                reasons.append('peak_bear')
        rows.append((dates[max(0,start)],'|'.join(first),evidence,*sums,x.v20_250[i],up,down,
                     dates[peak],'|'.join(reasons)))
    result=pd.DataFrame(rows,index=dates,columns='reset_date first3 gentle sum20 sum60 sum250 expansion up30 down30 peak25 blocks'.split())
    np.testing.assert_array_equal(result.blocks.eq('').to_numpy(), x.ok)
    return result
