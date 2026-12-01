"""One official historical stock/Y pass and aggregate/checkpoint delivery."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_SELF,RUSAGE_CHILDREN,getrusage
from zipfile import ZipFile
import gzip
import json
import os
import random
import sys
import time

import numpy as np

from hist_inputs import GUARDS,file_sha,lock_inputs,now,profile,save,tape_metadata,tape_source
from hist_metrics import Tally,summary
from hist_y import init,stock,stop,scalar

YA_SEED=831220261201


def fixtures():
    n=17
    c=np.full(n,12.)
    l=np.full(n,9.)
    o=np.full(n,10.)
    exists=np.ones(n,bool)
    x={"c":c,"l":l,"o":o,"previous_l":l,"present":exists,"active":exists.copy(),
       "action":np.zeros(n,bool),"one_price":np.zeros(n,bool),"qa_stock_active_indices":np.arange(n),"qa_stock_active_ls":l}
    c[10]=8.
    v=stop(np.array([0]),10,x)
    assert v[0][0]==0 and v[2][0]==11 and v[3][0]==10 and v[4][0]==1
    x["active"][11]=False
    v=stop(np.array([0]),10,x)
    assert v[0][0]==6 and v[3][0]==10 and scalar(0,10,x,True)[0]==6
    x["active"][11]=True
    c[3]=10.
    v=stop(np.array([0]),10,x)
    assert v[0][0]==0 and v[2][0]==4 and v[3][0]==3 and v[4][0]==2
    c[10]=12.
    c[16]=8.
    v=stop(np.array([6]),10,x)
    assert v[0][0]==1 and v[3][0]==16 and scalar(6,10,x,True)[0]==1
    return ["expiry close trigger and exact next open","untraded next open missing","day-three <= entry","cutoff after trigger"]


def members(upstream,archived,state,old,tape):
    for e,x,raw_hash in tape_source(upstream,state,old):
        key=e["code"]
        payload=archived.read(key+".NPZ")
        if sha256(payload).hexdigest()!=tape["source"][key]["member_sha256"]:
            raise ValueError("frozen A member hash mismatch")
        with np.load(BytesIO(payload),allow_pickle=False) as z:
            d,category,rows=z["d"],z["status"],z["x"]
        yield e,x,raw_hash,d,category,rows


def main(run):
    tic=time.monotonic()
    meth=(run/"HISTORICAL_METHOD_FREEZE.json").read_bytes()
    freeze=json.loads((run/"B_IMPLEMENTATION_FREEZE.json").read_bytes())
    if freeze["historical_method_sha256"]!=sha256(meth).hexdigest():
        raise ValueError("algorithm preregistration hash changed")
    prereg=json.loads(meth)
    src=Path(__file__).resolve().parent
    if any(file_sha(src/name)!=sha for name,sha in {**prereg["a_code"],**freeze["b_code"]}.items()):
        raise ValueError("preregistered source changed")
    state=lock_inputs(run)
    checks=profile(run,"B")
    hypothetical=fixtures()
    ax=run/"STAGE_A_FEATURES.zip"
    a=json.loads((run/"STAGE_A_FREEZE.json").read_bytes())
    if not (a["sha256"]==freeze["a_sha256"]==file_sha(ax) and not ax.stat().st_mode&0o222
            and a["outcomes"]==0 and a["future_reads"]==0 and a["pid"]!=os.getpid()):
        raise ValueError("separately frozen read-only A mandatory")
    dates=state["dates"]
    end=[max(i for i,d in enumerate(dates) if d//10000==year) for year in range(2019,2024)]
    sample=sorted(random.Random(YA_SEED).sample([i for i in range(len(dates)) if i not in end],24))
    qa=sorted(sample+end)
    with ZipFile(ax) as archived, ZipFile(state["act082_feature_path"]) as upstream:
        old=tape_metadata(upstream,state)
        tape=json.loads(archived.read("META.JSON"))
        if (tape["source_pins"]!=state["pins"] or tape["dates"]!=dates or tape["reference_tape_sha256"]!=state["act082_feature_sha256"]
                or tape["representative_weeks"]!=prereg["representative_weeks"]):
            raise ValueError("frozen day/week relation or matching source failed")
        tally=Tally(dates,tape["top10"])
        started=now()
        save(run/"B_ONE_OFFICIAL_ATTEMPT.json",{"started":started,"pid":os.getpid(),"workers":12,"verified_stage_a_sha256":a["sha256"]})
        with ProcessPoolExecutor(max_workers=12,mp_context=get_context("fork"),initializer=init,
                                 initargs=(state,qa,tape["top10"])) as pool:
            for k,obj in enumerate(pool.map(stock,members(upstream,archived,state,old,tape),chunksize=1,buffersize=24),1):
                tally.add(obj)
                if k%1000==0:
                    print(f"portfolio Y fixed outcomes {k}/{len(state['entries'])} | {time.monotonic()-tic:.1f}s",flush=True)
    tally.verify(tape["daily_partition"],tape["top10"],qa)
    pred=np.array(tape["daily_partition"])
    if (tally.raw_bytes!=sum(x["valid_prefix_bytes"] for x in state["entries"]) or tally.qa_rows!=pred[qa].sum()
            or tally.qa_outcomes!=5*pred[qa,:2].sum()):
        raise ValueError("independent market byte/sample totals not closed")
    checkpoint=run/"B_AGGREGATE_CHECKPOINT.npz"
    np.savez_compressed(checkpoint,count=tally.count,sums=tally.sums,pair_causes=tally.matches,population=tally.population,dates=dates)
    checkpoint.chmod(0o400)
    detail=run/"B_SELECTION_CHECKPOINT.json.gz"
    with gzip.open(detail,"xt",encoding="utf-8",compresslevel=3) as g:
        for row in tally.cases:
            g.write(json.dumps(row,ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n")
    detail.chmod(0o400)
    me,ch=getrusage(RUSAGE_SELF),getrusage(RUSAGE_CHILDREN)
    result=dict(status="HISTORICAL_PASS",scope="IS_PORTFOLIO_INSPECTION_AND_STOCK_AUDIT",guards=GUARDS,
      historic_2024_plus_raw_bytes=0,historic_2024_plus_header_probes=0,historic_2024_plus_outcomes=0,
      historical_outcome_reruns=0,stage_a=a,stage_b=dict(started=started,ended=now(),pid=os.getpid(),workers=12,
      wall_seconds=time.monotonic()-tic,cpu_seconds=me.ru_utime+me.ru_stime+ch.ru_utime+ch.ru_stime,
      peak_parent_rss=me.ru_maxrss,largest_child_rss=ch.ru_maxrss,aggregate_rss=None,physical_disk_io_bytes=None,
      historical_native_read_logical_bytes=tally.raw_bytes,sandbox_checks=checks,checkpoint=file_sha(checkpoint),
      detail_checkpoint=file_sha(detail)),denominator_failures=0,read_scope="Step1B historical 2019–2023 legal prefix; pre-2019 solely causal X warmup",
      independent_qa=dict(random_seed=YA_SEED,random_dates=[dates[i] for i in sample],year_end_stress_dates=[dates[i] for i in end],
                          mismatches=0,stock_day_partitions=tally.qa_rows,independent_scalar_outcomes=tally.qa_outcomes,
                          independent_sampled_top10_days=len(qa),synthetic_edge_cases=hypothetical,
                          method="Independent cell/gate masks from inherited ACT082 tape and independent scalar price-path engine, source bound to original prefix SHA."),
      native_today_prices_consumed_by_hist=0,
      cleanup=dict(files_removed=0,allocated_bytes_freed=0,raw_market_copies_written=0,
      kept=["frozen A and inherited tape pins","outcome aggregate checkpoint","selected case-level analytical checkpoint","reports"]))
    save(run/"HISTORICAL_QA_CHECKPOINT.json",result)
    s=summary(tally,a)
    save(run/"ACT083_PORTFOLIO_BACKTEST_SUMMARY.json",s)
    print(json.dumps({"status":result["status"],"qa_stock_days":tally.qa_rows,"independent_endpoints":tally.qa_outcomes,
      "capital":s["capital_band_reference"]["best_band"],"wall":result["stage_b"]["wall_seconds"]},ensure_ascii=False),flush=True)


if __name__=="__main__":
    if "--fixtures" in sys.argv:
        print(json.dumps(fixtures()))
    else:
        main(Path(sys.argv[1]).resolve())
