"""Freeze selected cohort, exact rank order and held-day features separately from execution."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_CHILDREN,RUSAGE_SELF,getrusage
from zipfile import ZIP_DEFLATED,ZipFile
import io
import json
import os
import sys
import time

import numpy as np

from acct_inputs import CONFIGS,GUARDS,ORACLE,bind,file_sha,json_bytes,now,profile,rank_key,save,source_rows,statcheck
from observations import init,stream


def run(r,canary):
    begin=time.monotonic()
    freeze=json.loads((r/"METHOD_FREEZE.json").read_bytes())
    src=Path(__file__).resolve().parent
    if any(file_sha(src/name)!=key for name,key in freeze["X_code"].items()) or file_sha(r/"DRIVE_DISPATCH_REVISION.json")!=freeze["dispatch"]:
        raise ValueError("Stage A source method freeze changed")
    b=bind(r)
    probes=statcheck(r,"A")
    rows=source_rows(b)
    if canary:
        probe=[next(rows) for _ in range(3)]
        rows.close()
        init(b)
        x=[stream(x) for x in probe]
        save(r/"X_CANARY.json",dict(stocks=[z[0] for z in x],selected={k:sum(len(z[1].get(k,())) for z in x) for k in CONFIGS},outcomes=0))
        return
    path=r/"FROZEN_SIGNAL_INPUTS.zip"
    save(r/"X_ATTEMPT.json",dict(started=now(),workers=12,baseline=freeze["X_code"],outcomes=0))
    daily={m:[[] for _ in b["dates"]] for m in CONFIGS}
    meta={}
    raw_bytes=0
    with ZipFile(path,"x",compression=ZIP_DEFLATED,compresslevel=1) as f,ProcessPoolExecutor(
            max_workers=12,mp_context=get_context("fork"),initializer=init,initargs=(b,)) as pool:
        for i,(c,d,q,nb) in enumerate(pool.map(stream,rows,chunksize=1,buffersize=24),1):
            if q is None:
                continue
            raw_bytes+=nb
            for mode,found in d.items():
                for x in found:
                    daily[mode][x[0]].append(x)
            block=io.BytesIO()
            np.save(block,q,allow_pickle=False)
            raw=block.getvalue()
            f.writestr(c+".NPY",raw)
            meta[c]=sha256(raw).hexdigest()
            if i%500==0:
                print(f"ACT084 features locked for {i} selected symbols",flush=True)
        counts={}
        for mode,ds in daily.items():
            computed=(sum(map(len,ds)),sum(bool(x) for x in ds))
            if computed!=ORACLE[mode] or any(any(z[0]!=j for z in a) or len(a)!=len({z[1] for z in a}) for j,a in enumerate(ds)):
                raise ValueError(f"independently frozen candidate oracle {mode} changed: {computed}")
            if any(ds[i] and b["breadth_bucket"][i]==2 for i in range(len(ds))):
                raise ValueError("overheated-market event leaked")
            counts[mode]=dict(selected=computed[0],dates=computed[1],primary_rank_histogram=dict(Counter(rank_key(x)[0] for a in ds for x in a)))
            for x in ds:
                x.sort(key=rank_key)
        assert counts["MODE_A_CORE"]["primary_rank_histogram"][5]==69 and counts["MODE_A_STRICT_B2"]["primary_rank_histogram"][5]==82
        f.writestr("META.JSON",json_bytes(dict(dates=b["dates"],breadth=b["breadth"].tolist(),symbols=meta,
                                              candidates=daily,act083_tape_sha=b["act083_tape_sha"],pins=b["pins"])))
    path.chmod(0o400)
    own,child=getrusage(RUSAGE_SELF),getrusage(RUSAGE_CHILDREN)
    out=dict(status="X_FROZEN",pid=os.getpid(),at=now(),historical_outcomes=0,post_D_feature_read_ahead_bytes=0,
             manifest=file_sha(path),frozen_bytes=path.stat().st_size,source_count=len(meta),native_read_bytes=raw_bytes,
             counts=counts,worker_slots=12,wall_seconds=time.monotonic()-begin,cpu_seconds=own.ru_utime+own.ru_stime+child.ru_utime+child.ru_stime,
             rss_parent=own.ru_maxrss,rss_largest_child=child.ru_maxrss,sandbox_probes=probes)
    save(r/"X_FREEZE.json",out)
    (r/"X_FREEZE.json").chmod(0o400)
    print(json.dumps({k:out[k] for k in ("manifest","counts","native_read_bytes","wall_seconds","source_count")},ensure_ascii=False),flush=True)


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve(),"--canary" in sys.argv)
