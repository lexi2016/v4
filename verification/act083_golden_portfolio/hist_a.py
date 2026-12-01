"""Freeze golden event and control identities, all labels and Top10 membership before any Y."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_SELF,RUSAGE_CHILDREN,getrusage
from zipfile import ZipFile,ZIP_DEFLATED
import json
import os
import shutil
import sys
import time

import numpy as np

from hist_inputs import GUARDS,file_sha,json_bytes,lock_inputs,now,profile,representatives,save,tape_metadata,tape_source
from hist_features import evaluate,init
from golden import sort_key

def main(run,canary=False):
    start=time.monotonic()
    freeze=json.loads((run/"HISTORICAL_METHOD_FREEZE.json").read_bytes())
    here=Path(__file__).resolve().parent
    if any(file_sha(here/k)!=v for k,v in freeze["a_code"].items()) or not file_sha(run/"DRIVE_DISPATCH_REVISION.json")==freeze["dispatch_sha256"]:
        raise ValueError("historical method hash mismatch")
    state=lock_inputs(run)
    probes=profile(run,"A")
    available=shutil.disk_usage(run).free
    bound=sum(e["legal_records"] for e in state["entries"])*120
    if available<2*bound:
        raise OSError("historical output budget insufficient")
    reps=representatives(state)
    if not canary:
        save(run/"A_START.json",dict(wall=now(),workers=12,high_water_byte_budget=2*bound,available_bytes=available))
    day_groups=[[] for _ in state["dates"]]
    daily=np.zeros((len(day_groups),3),dtype=np.int64)
    meta={}
    with ZipFile(state["act082_feature_path"]) as parent:
        upstream=tape_metadata(parent,state)
        src=tape_source(parent,state,upstream)
        if canary:
            init(state)
            sample=[evaluate(next(src)) for _ in range(3)]
            save(run/"A_CANARY.json",dict(codes=[x[0] for x in sample],golden_counts=[len(x[3]) for x in sample],outcomes=0))
            return
        path=run/"STAGE_A_FEATURES.zip"
        with ZipFile(path,"x",compression=ZIP_DEFLATED,compresslevel=1) as z, ProcessPoolExecutor(
            max_workers=12,mp_context=get_context("fork"),initializer=init,initargs=(state,)) as pool:
            for nth,(code,ids,flags,rows,raw_bytes) in enumerate(pool.map(evaluate,src,chunksize=1,buffersize=24),1):
                for i in range(3):
                    daily[ids[flags==i],i]+=1
                for t in rows:
                    day_groups[int(t["d"])].append((code,int(t["mask"]),float(t["amount20"]),float(t["slope"]),float(t["vr5"]),float(t["tight"])))
                tmp=BytesIO()
                np.savez(tmp,d=ids,status=flags,x=rows)
                b=tmp.getvalue()
                z.writestr(code+".NPZ",b)
                meta[code]={"member_sha256":sha256(b).hexdigest(),"candidate_count":len(rows),"raw_bytes_stage_a":raw_bytes}
                if nth%1000==0:
                    print(f"portfolio A prior tapes and D-only profiles {nth}/{len(state['entries'])}",flush=True)
            if not np.array_equal(daily.sum(axis=1),np.asarray(upstream["base"]).sum(axis=1)):
                raise ValueError("portfolio BASE/event/control/UNKNOWN-day checks failed")
            top={}
            for i,rows in enumerate(day_groups):
                if not len(rows)==len({r[0] for r in rows})==daily[i,1]:
                    raise ValueError("duplicate golden event per stock and D")
                ranked=sorted(rows,key=lambda q:sort_key(*q[2:],q[0]))
                if ranked:
                    top[str(i)]=[r[0] for r in ranked[:10]]
            high=state["breadth_bucket"]==2
            if np.any(daily[high,1]):
                raise ValueError("high-market risk veto failed")
            z.writestr("META.JSON",json_bytes(dict(
                 source=meta,dates=state["dates"],top10=top,daily_partition=daily.tolist(),representative_weeks=reps,
                 reference_tape_sha256=state["act082_feature_sha256"],source_pins=state["pins"])))
    path.chmod(0o400)
    me,ch=getrusage(RUSAGE_SELF),getrusage(RUSAGE_CHILDREN)
    q=dict(status="STAGE_A_FROZEN",sha256=file_sha(path),bytes=path.stat().st_size,pid=os.getpid(),finished=now(),
           guards=GUARDS,day_count=len(daily),BASE50=int(daily.sum()),confirmed_golden=int(daily[:,1].sum()),
           confirmed_controls=int(daily[:,0].sum()),UNKNOWN=int(daily[:,2].sum()),TOP10=sum(map(len,top.values())),
           no_new_signal_dates=int(np.count_nonzero(daily[:,1]==0)),representative_weeks=len(reps),
           native_raw_bytes=sum(r["raw_bytes_stage_a"] for r in meta.values()),future_reads=0,outcomes=0,
           wall_seconds=time.monotonic()-start,cpu_seconds=me.ru_utime+me.ru_stime+ch.ru_utime+ch.ru_stime,
           parent_rss_bytes=me.ru_maxrss,largest_child_rss_bytes=ch.ru_maxrss,sandbox_checks=probes)
    save(run/"STAGE_A_FREEZE.json",q)
    (run/"STAGE_A_FREEZE.json").chmod(0o400)
    print(json.dumps({k:q[k] for k in ("status","sha256","bytes","confirmed_golden","TOP10","wall_seconds")}),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),"--canary" in sys.argv)
