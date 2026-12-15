import argparse
import json
import platform
from pathlib import Path
import resource
import time

import numpy as np
import pandas as pd
from inputs import HERE,CASES,canary,dataset,check_links,frozen,require,dump,sha
from accounts import universe,history_arms,evaluate,null_runs
from outcomes import build_events,diagnostics
from exit_tests import simulate


def run(paths,out):
    start=time.monotonic()
    lock=json.loads((HERE/'freeze.json').read_text())
    for name,digest in lock.items():
        require(sha(HERE/name)==digest,'freeze mismatch '+name)
    m=frozen.bind(paths)
    m.original=json.loads(Path(json.loads(paths.read_text())['ref25']).read_text())['schemes']['W25_DNA2_MAIN']['arms']['B1_common']
    frozen.snapshots(m)
    interim={}
    check={}
    for c in CASES:
        z=dataset(m,c)
        check[c]=canary(m,c,z)
        interim[c]=z
    dump(out/'canary.json',check)
    print('canary',sum(map(len,check.values())),flush=True)
    items={}
    for c in m.codes:
        items[c]=interim[c] if c in interim else dataset(m,c)
        check_links(items[c].hist)
    print('structure',len(items),flush=True)
    arms=universe(m,items)
    raw_lock=np.stack([items[c].common for c in m.codes]).tobytes()
    extra,profiles,perms,masks,shifts=history_arms(m,items)
    require(raw_lock==np.stack([items[c].common for c in m.codes]).tobytes(),'common changed')
    arms.update(extra)
    profiles.to_csv(out/'profiles.csv',index=False)
    np.save(out/'donors.npy',perms.astype('int16'),allow_pickle=False)
    signals={name:np.stack([sl.entry_signal for sl in group.values()]).tobytes() for name,group in arms.items()}
    ledgers,gates=evaluate(m,arms,out)
    dump(out/'participation.json',gates)
    x,y=build_events(m,items,arms,shifts)
    x.to_csv(out/'events.csv',index=False,encoding='utf-8-sig')
    y.to_csv(out/'later.csv',index=False)
    diagnostics(x,y).to_csv(out/'questions.csv',index=False)
    print('controls reproduced and hypotheses scored',len(x),flush=True)
    simulate(m,items,arms['All_Unified'],ledgers['All_Unified'],profiles,out)
    print('fixed-entry exits complete',flush=True)
    null_runs(m,items,masks,perms,out)
    for name,group in arms.items():
        require(signals[name]==np.stack([sl.entry_signal for sl in group.values()]).tobytes(),'signal mutation')
    dump(out/'receipt.json',dict(run='LEGACY60_DEV_ONLY',status='COMPLETED',fit=0,
        frozen=sha(HERE/'freeze.json'),upstream=frozen.sha(frozen.HERE/'pins.json'),
        calendar=[m.cal[0],m.cal[-1],len(m.cal)],codes=m.codes,quarterly=m.checks,
        approved_python_panel_opens=m.seen,cases=check,events=len(x),replicates=199,
        RESEARCH_ONLY=True,production_allowed=False,orders_sent=False,buy_gate_updated=False,
        stage_B='NOT_RUN',other_panels='BLOCKED_BY_DESIGN',python=platform.python_version(),
        numpy=np.__version__,pandas=pd.__version__,seconds=time.monotonic()-start,
        peak_rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('paths',type=Path)
    parser.add_argument('out',type=Path)
    a=parser.parse_args()
    a.out.mkdir(exist_ok=False)
    try:
        run(a.paths,a.out)
    except Exception as exc:
        dump(a.out/'failure.json',dict(status='FAILED',reason=repr(exc)))
        raise
