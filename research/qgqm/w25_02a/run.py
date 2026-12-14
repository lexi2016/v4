import argparse
import json
import platform
import resource
import sys
import time
from pathlib import Path
import numpy as np
import pandas as pd
from frozen import sha, require, bind, HERE, CANARY, snapshots
from evidence import build
from portfolio import matrices,rows


def dump(path,data):
    path.write_text(json.dumps(data,indent=2,ensure_ascii=False,allow_nan=False,
                               default=lambda x:x.item())+'\n')


def run(args):
    start=time.monotonic()
    out=args.out
    pre=json.loads(args.canary.read_text())
    require(pre['base']==sha(HERE/'frozen.py') and pre['plan']==sha(HERE/'PLAN.md')
            and pre['pins']==sha(HERE/'pins.json') and set(pre['checks'])==set(CANARY),'canary mismatch')
    m=bind(args.paths)
    snapshots(m)
    items={}
    for c in m.codes:
        items[c]=build(m,c)
        if len(items)%10==0:
            print('templates',len(items),round(time.monotonic()-start,1),flush=True)
    res,idx,reject=matrices(m,items,out)
    res['groups']=rows(m,items,idx,reject,out)
    require(abs(sum(g['sum'] for g in res['groups'].values())-res['change_pp']['net'])<1e-5,'attribution')
    dump(out/'matrix.json',res)
    print('matrix',res['change_pp'],res['groups'],flush=True)
    if args.fixed:
        from fixed import replay
        dump(out/'fixed.json',replay(m,items,idx,out))
    dump(out/'receipt.json',dict(status='COMPLETED_DEV_DIAGNOSTIC',fixed=args.fixed,
         checks=m.checks,anomaly_splits=sum(o.jumps for o in items.values()),
         script_sha={p.name:sha(p) for p in sorted(HERE.glob('*.py'))},
         pins=pre['pins'],plan=pre['plan'],canary=sha(args.canary),parquet_python_opens=m.seen,
         python=platform.python_version(),numpy=np.__version__,pandas=pd.__version__,
         seconds=time.monotonic()-start,ru_maxrss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
         research_only=True,stage_B='NOT_RUN',fit=0,production_allowed=False,buy_gate_updated=False,
         orders_sent=False,unrelated_panels='NO_ACCESS_BY_DESIGN'))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('paths','canary','out'):
        p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--fixed',action='store_true')
    args=p.parse_args()
    args.out.mkdir(exist_ok=False)
    try:
        run(args)
    except Exception as exc:
        dump(args.out/'failure.json',dict(status='FAILED',error=repr(exc)))
        raise
