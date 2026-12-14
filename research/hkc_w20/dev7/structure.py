"""R07's single pre-registered structural group with the existing cents account."""
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import json
import os
import sys

import numpy as np
import pandas as pd

if not __debug__:
    raise RuntimeError("normal Python mode required")
HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ["B"])
sys.path[:0] = [str(HERE.parent / "dev"), str(ROOT / "src")]
from market import slide
from pit import latest, prepare, read, PROFIT
from portfolio20 import HEAD, account
from rebuild import rebuild

def structure(o, h, low, c, v):
    """Apply the frozen structure to exactly 120 trailing observations."""
    if len(c) != 120 or not np.isfinite([o, h, low, c, v]).all() or min(v) <= 0:
        return None
    if min(low) <= 0 or (h < np.maximum(o,c)).any() or (low > np.minimum(o,c)).any():
        return None
    spread = max(h) - min(low)
    position = (c[-1] - min(low)) / spread if spread > 0 else 1.
    if position > .35:
        return None
    for j in range(115,120):
        if c[j]<o[j] and v[j]>=3.5*v[j-5:j].mean() and v[j]>=max(v[j-19:j+1]):
            return None
    body = abs(o[-1] - c[-1])
    wick = min(o[-1], c[-1]) - low[-1]
    base = min(low[-6:-1])
    engulfing = c[-2]<o[-2] and c[-1]>o[-1] and o[-1]<=c[-2] and c[-1]>=o[-2]
    shape = (h[-1]>low[-1] and wick>=1.8*body and wick>=.52*(h[-1]-low[-1])) or (
            low[-1]<base<c[-1] and 2*c[-1]>=h[-1]+low[-1]) or engulfing
    reversal = shape and v[-1]>=1.2*v[-6:-1].mean()
    red = c[-5:]>o[-5:]
    ratio = v[-5:].mean()/v[-25:-5].mean()
    means = [np.mean(c[-n:]) for n in (14,28,57,114)]
    build = (sum(red)>=4 and 1.2<=ratio<=3.5 and v[-5:][red].sum()>v[-5:][~red].sum()
             and max(c[-5:]/c[-6:-1]-1)<=.1 and c[-1]>=np.mean(means)>=min(low[-5:]))
    return ((float(reversal)+float(build))*(1-position), bool(reversal), bool(build), float(position))

def plan(q, facts):
    result={}; coverage=[]; candidates=[]
    for t, (asof, execution) in enumerate(zip(q.dates[:-1],q.dates[1:])):
        if asof[:7]==execution[:7]:
            continue
        j0=q.si[t]
        chosen=[]
        totals=dict(eligible=0,liquid=0,F1_known=0,F1_positive=0,structural=0)
        for j,code in enumerate(q.codes):
            if not q.flags[j0,j]:
                continue
            totals['eligible']+=1
            amt=q.a[j0-19:j0+1,j]
            if j0<119 or len(amt)!=20 or not np.isfinite(amt).all() or min(amt)<=0:
                continue
            if amt.mean()<30e6 or q.c[j0,j]<1 or not q.good[j0,j] or slide(q.c[j0,j],0,asof,'HIST') is None:
                continue
            totals['liquid']+=1
            report=latest(facts.get(code,()),asof)
            if report is None:
                continue
            totals['F1_known']+=1
            if Decimal(report[PROFIT])<=0:
                continue
            totals['F1_positive']+=1
            win=slice(j0-119,j0+1)
            score=structure(*(getattr(q,k)[win,j] for k in 'ohlcv'))
            if not score or not score[0]:
                continue
            chosen.append((-score[0],code,j,score,report['doc_id']))
        chosen.sort()
        totals['structural']=len(chosen)
        picked=chosen[:8] if len(chosen)>=6 else []
        result[t]=[item[2] for item in picked]
        coverage.append(dict(t=t,date=asof,execution=execution,selected=len(picked),**totals))
        for _,code,j,score,doc in chosen:
            candidates.append(dict(date=asof,code=code,score=score[0],reversal=score[1],build=score[2],
                                   range_position=score[3],doc_id=doc,selected=j in result[t]))
    return result,coverage,candidates

def main(stage):
    out=Path(os.environ['W'])/'dev/stats'
    q,_,audit=rebuild()
    assert q.dates[-1]<'2022' and all(code.startswith('HK.') for code in q.codes)
    facts=prepare(read(Path(os.environ['A'])/'pit.zip')[0])
    plans,coverage,candidates=plan(q,facts)
    assert all(len(x) in (0,6,7,8) for x in plans.values())
    assert len(coverage)==47 and all(c['F1_known']<=c['liquid'] for c in coverage)
    q.tag='STRUCTURE'
    log=defaultdict(list)
    if stage=='canary':
        first=next((t for t,val in plans.items() if val),None)
        stop=min(first+3,len(q.dates)-1) if first is not None else len(q.dates)-1
        account(q,None,0,5,stop,log,monthly_plan=plans)
        assert len(log['daily'])==stop+1 and (first is None or len(log['fills'])>0)
        (out/'canary.json').write_text(json.dumps(dict(first_signal=first,days=stop+1,fills=len(log['fills']))))
        return
    assert stage=='full' and (out/'canary.json').is_file()
    for ticks in (5,1):
        block=defaultdict(list)
        account(q,None,0,ticks,902,block,monthly_plan=plans)
        for name,rows in block.items():
            log[name].extend(('STRUCTURE',*x[1:]) for x in rows)
    for name,cols in HEAD.items():
        pd.DataFrame(log[name],columns=('tag ticks '+cols).split()).to_csv(out/(name+'.csv'),index=False)
    pd.DataFrame(coverage).to_csv(out/'coverage.csv',index=False)
    pd.DataFrame(candidates).to_csv(out/'candidates.csv',index=False)
    (out/'run.json').write_text(json.dumps(audit,default=str,indent=2))
if __name__=='__main__':
    main(sys.argv[1])
