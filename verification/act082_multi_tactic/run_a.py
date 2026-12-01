"""Create an immutable historical tape of signal dates/strategy statuses only."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_CHILDREN, RUSAGE_SELF, getrusage
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import json
import os
import shutil
import sys
import time

import numpy as np

import features
from inputs import FROZEN_DTYPE, GUARDS, bind, file_sha, json_bytes, now, profile, save
from rules import NAMES


def zip_entry(z,name,raw):
    info=ZipInfo(name,(2026,11,30,0,0,0))
    info.compress_type=ZIP_DEFLATED
    z.writestr(info,raw,compresslevel=1)


def main(run, workers, canary):
    start=time.monotonic()
    frozen=json.loads((run/"HISTORICAL_PREREGISTRATION.json").read_bytes())
    here=Path(__file__).resolve().parent
    if (not all(file_sha(here/name)==key for name,key in frozen["stage_a_implementation"].items())
            or file_sha(run/"DRIVE_DISPATCH_REVISION.json")!=frozen["dispatch_sha256"]):
        raise ValueError("Stage A preregistration changed")
    state=bind(run)
    gate=profile(run,"A")
    source_sum=sum(e["valid_prefix_bytes"] for e in state["entries"])
    ceiling=sum(e["legal_records"] for e in state["entries"])*FROZEN_DTYPE.itemsize
    free=shutil.disk_usage(run).free
    if free<2*ceiling+100_000_000:
        raise OSError("Stage A local projection scratch budget failed")
    entries=state["entries"][:3] if canary else state["entries"]
    if canary:
        features.init(state)
        sizes=[len(features.stream(e)[0]) for e in entries]
        save(run/"STAGE_A_CANARY.json",dict(examined_sources=3,rows=sizes,zero_y_computations=True))
        return
    save(run/"STAGE_A_ATTEMPT.json",dict(wall_started=now(), total_sources=len(entries), expected_native_bytes=source_sum,
                                        maximum_uncompressed_output_bytes=ceiling, free_bytes=free, workers=workers))
    path=run/"STAGE_A_FEATURES.zip"
    base=np.zeros((len(state["dates"]),4),np.int64)
    day_ledger=np.zeros((*base.shape,len(NAMES),3),np.int64)
    wy_cross=np.zeros((len(state["dates"]),4,4),np.int64)
    journal=[]
    with ZipFile(path,"x") as z, ProcessPoolExecutor(max_workers=workers,mp_context=get_context("fork"),
                                                  initializer=features.init,initargs=(state,)) as pool:
        for row_i,(rows,meta) in enumerate(pool.map(features.stream,entries,chunksize=1,buffersize=workers*2),1):
            ids, ranks = rows["d"], rows["rank"]
            if not (np.all(np.diff(ids.astype(int))>0) and np.all(rows["flags"]<=2)):
                raise ValueError("historical feature member did not close")
            base[ids,ranks]+=1
            wy_cross[ids,rows["daily"],rows["weekly"]]+=1
            for t in range(len(NAMES)):
                day_ledger[ids,ranks,t,rows["flags"][:,t]]+=1
            b=BytesIO()
            np.save(b,rows,allow_pickle=False)
            payload=b.getvalue()
            journal.append({**meta,"rows":len(rows),"member_sha256":sha256(payload).hexdigest()})
            zip_entry(z,meta["code"]+".NPY",payload)
            if row_i%500==0:
                print(f"Stage A deterministic streams {row_i}/{len(entries)} | {time.monotonic()-start:.2f}s",flush=True)
        if not np.all(day_ledger.sum(axis=-1)==base[...,None]):
            raise ValueError("event/control/UNKNOWN partitions do not close")
        prior=np.array(state["prev_day_counts"])
        if not (np.array_equal(base.sum(axis=1),prior[:,0]) and np.array_equal(day_ledger[:,:,0,1].sum(axis=1),prior[:,1])
                and np.array_equal(day_ledger[:,:,0,0].sum(axis=1),prior[:,2])):
            raise ValueError("ACT081 BASE or T01 daywise parity failed")
        meta=dict(days=state["dates"],source_ledger=journal,pins=state["pins"],base=base.tolist(),
                  day_ledger=day_ledger.tolist(),daily_weekly_wy_counts=wy_cross.tolist())
        zip_entry(z,"FROZEN_METADATA.JSON",json_bytes(meta))
    path.chmod(0o400)
    self,children=getrusage(RUSAGE_SELF),getrusage(RUSAGE_CHILDREN)
    receipt=dict(wall_finished=now(),workers=workers,pid=os.getpid(),guards=GUARDS,stage_a_sha256=file_sha(path),
                 stage_a_bytes=path.stat().st_size,native_read_bytes=sum(x["bytes"] for x in journal),
                 feature_tape_rows=int(base.sum()),native_sources=len(entries),physical_read_ahead_bytes=0,outcomes_computed=0,
                 denominator_failures=0,act081_daywise_parity=True,base_rank_counts=base.sum(axis=0).tolist(),
                 tactic_status_totals={n:day_ledger[:,:,i].sum(axis=(0,1)).tolist() for i,n in enumerate(NAMES)},
                 wall_seconds=time.monotonic()-start,sandbox_probes=gate,
                 parent_cpu_seconds=self.ru_utime+self.ru_stime,workers_cpu_seconds=children.ru_utime+children.ru_stime,
                 parent_rss_bytes=self.ru_maxrss,largest_child_rss_bytes=children.ru_maxrss)
    save(run/"STAGE_A_FREEZE.json",receipt)
    (run/"STAGE_A_FREEZE.json").chmod(0o400)
    print(json.dumps({"status":"STAGE_A_FROZEN","sha256":receipt["stage_a_sha256"],"rows":receipt["feature_tape_rows"],
                      "wall_seconds":receipt["wall_seconds"]}),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),12,"--canary" in sys.argv[2:])
