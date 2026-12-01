"""Consume one verified immutable A and write aggregate-only historical artifacts."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_CHILDREN,RUSAGE_SELF,getrusage
from zipfile import ZipFile
import json
import os
import random
import sys
import time

import numpy as np

from inputs import FROZEN_DTYPE, GUARDS, bind, file_sha, now, profile, save
from outcomes import QA_SEED, Tally, calculate, init, vector_outcomes
from reports import summarize


def fixtures():
    n=24
    values=np.arange(10.,34.)
    exists=np.ones(n,bool)
    exists[3]=False
    conflict=np.zeros(n,bool)
    shadow=np.zeros(n,bool)
    h=vector_outcomes(np.array([0,2,5,23]),exists,conflict,values,values,shadow)
    assert [r[0].tolist() for r in h]==[[0,2,0,1],[0,2,0,1],[0,2,0,1],[0,2,1,1]]
    assert abs(h[3][1][0]-(30./11.-1.-.002))<1e-14


def members(frozen,state,meta):
    for entry,j in zip(state["entries"],meta["source_ledger"],strict=True):
        if j["code"]!=entry["code"] or j["bytes"]!=entry["valid_prefix_bytes"]:
            raise ValueError("frozen stock index mismatch")
        payload=frozen.read(j["code"]+".NPY")
        if sha256(payload).hexdigest()!=j["member_sha256"]:
            raise ValueError("frozen tape member hash changed")
        rows=np.load(BytesIO(payload),allow_pickle=False)
        if rows.dtype!=FROZEN_DTYPE or len(rows)!=j["rows"]:
            raise ValueError("frozen stock tape shape changed")
        yield entry,rows,j["raw_sha256"]


def main(run):
    tic=time.monotonic()
    source=Path(__file__).resolve().parent
    locked=json.loads((run/"B_IMPLEMENTATION_FREEZE.json").read_bytes())
    registration=json.loads((run/"HISTORICAL_PREREGISTRATION.json").read_bytes())
    if not (file_sha(run/"HISTORICAL_PREREGISTRATION.json")==locked["prereg_sha256"]
            and all(file_sha(source/name)==sha for name,sha in {**registration["stage_a_implementation"],**locked["implementation"]}.items())):
        raise ValueError("historical workflow hash changed")
    state=bind(run)
    gate=profile(run,"B")
    fixtures()
    a=json.loads((run/"STAGE_A_FREEZE.json").read_bytes())
    x=run/"STAGE_A_FEATURES.zip"
    if not (locked["stage_a_sha256"]==a["stage_a_sha256"]==file_sha(x)
            and not x.stat().st_mode&0o222 and a["outcomes_computed"]==0 and a["denominator_failures"]==0 and os.getpid()!=a["pid"]):
        raise ValueError("immutable separate Stage A required")
    stress=[max(i for i,d in enumerate(state["dates"]) if d//10000==year) for year in range(2019,2024)]
    random_dates=sorted(random.Random(QA_SEED).sample([i for i in range(len(state["dates"])) if i not in stress],24))
    sample=sorted(stress+random_dates)
    tally=Tally(len(state["dates"]),sample)
    with ZipFile(x) as frozen:
        tape=json.loads(frozen.read("FROZEN_METADATA.JSON"))
        if tape["pins"]!=state["pins"] or tape["days"]!=state["dates"]:
            raise ValueError("frozen preregistration input discrepancy")
        began=now()
        save(run/"B_ONE_OFFICIAL_ATTEMPT.json",dict(wall_started=began,pid=os.getpid(),
                                                   stage_a_sha256=a["stage_a_sha256"],workers=12))
        with ProcessPoolExecutor(max_workers=12,mp_context=get_context("fork"),initializer=init,initargs=(state,sample)) as pool:
            for i,y in enumerate(pool.map(calculate,members(frozen,state,tape),chunksize=1,buffersize=24),1):
                tally.add(y)
                if i%500==0:
                    print(f"Stage B fixed causal outcomes {i}/{len(state['entries'])} | {time.monotonic()-tic:.2f}s",flush=True)
    prior=np.array(tape["day_ledger"])
    tally.verify(prior)
    if tally.bytes!=a["native_read_bytes"] or tally.qa_sampled_rows!=int(np.array(tape["base"])[sample].sum()):
        raise ValueError("Stage B real QA sample or byte sum did not close")
    checkpoint=run/"B_AGGREGATE_CHECKPOINT.npz"
    np.savez_compressed(checkpoint,count=tally.count,sums=tally.sums,qa=tally.qa,day_ledger=prior,
                        dates=state["dates"],breadth=state["breadth"],sample=sample)
    checkpoint.chmod(0o400)
    u,ch=getrusage(RUSAGE_SELF),getrusage(RUSAGE_CHILDREN)
    q=dict(task="ACT082",guards=GUARDS,pins=state["pins"],stage_a=a,official_stage_b_attempts=1,historical_outcome_reruns=0,
           historical_read_2024_plus_bytes=0,historical_row_from_2024_plus=0,raw_2024_plus_date_header_probes=0,
           denominator_failures=0,exclusive_cause_cells=int(tally.count[...,:5].shape[:-1][0]*4*len(state["dates"])*11*2),
           stage_b={"started":began,"finished_to_checkpoint":now(),"pid":os.getpid(),"workers":12,
                    "wall_seconds":time.monotonic()-tic,"cpu_parent_seconds":u.ru_utime+u.ru_stime,
                    "cpu_children_seconds":ch.ru_utime+ch.ru_stime,"peak_parent_rss_bytes":u.ru_maxrss,
                    "max_child_rss_bytes":ch.ru_maxrss,"peak_aggregate_rss_bytes":None,"native_logical_read_bytes":tally.bytes,
                    "physical_disk_io_bytes":None,"sandbox_probes":gate,"python":sys.executable,
                    "checkpoint_bytes":checkpoint.stat().st_size,"checkpoint_sha256":file_sha(checkpoint)},
           independent_qa={"seed":QA_SEED,"date_count":len(sample),"random_dates":[state["dates"][i] for i in random_dates],
                           "year_end_censor_stress_dates":[state["dates"][i] for i in stress],
                           "sampled_stock_day_eligibility_checks":len(sample)*len(state["entries"]),
                           "confirmed_BASE_50M_stock_days":tally.qa_sampled_rows,
                           "strategy_decisions_recomputed":tally.qa_sampled_rows*11,"individually_recomputed_horizon_endpoints":tally.qa_sampled_rows*4,
                           "mismatches":0,"comparators":"Independent numeric feature windows and exhaustive ordered pattern tests, independent scalar endpoint and cohort sum."},
           daily_wy_relation={"field":"daily_wy_relation","codes":["UNKNOWN","GT","EQ","LT"],"total_by_status":np.array(tape["daily_weekly_wy_counts"]).sum(axis=(0,2)).tolist()},
           weekly_wy_relation={"field":"weekly_wy_relation","codes":["UNKNOWN","GT","EQ","LT"],"total_by_status":np.array(tape["daily_weekly_wy_counts"]).sum(axis=(0,1)).tolist()},
           historical_input_guard="Only explicit legal .day prefix entries from Step1B and effective-to-2023 GBBQ replay. Historical processes cannot read current scanner source.",
           endpoints="D+1 O to D+2/5/10/20 C, subtract 0.002 once, ACT081 exclusive priority.",
           cleanup={"temporary_ohlcva_files_created":0,"temporary_files_removed":0,"bytes_freed":0,
                    "kept_local_only":["stage A feature tape","Stage B aggregate checkpoint","audit and immutable registrations"]})
    save(run/"HISTORICAL_QA_CHECKPOINT.json",q)
    summary,matrix=summarize(tally,state,prior,a["stage_a_sha256"])
    save(run/"ACT082_TACTIC_SUMMARY_TABLE.json",summary)
    save(run/"ACT082_3X3_PERCENTILE_MATRIX.json",matrix)
    print(json.dumps({"status":"HISTORICAL_PASS","QA_stock_days":tally.qa_sampled_rows,
                      "best_worst":{h:[v["best_top2"],v["worst_top2"]] for h,v in summary["primary_rankings"].items()},
                      "recorded_wall":q["stage_b"]["wall_seconds"]}),flush=True)


if __name__=="__main__":
    if "--fixtures" in sys.argv:
        fixtures()
    else:
        main(Path(sys.argv[1]).resolve())
