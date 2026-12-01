"""One official account Y run followed by an immutable accounting checkpoint."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_CHILDREN,RUSAGE_SELF,getrusage
from zipfile import ZipFile
import gzip
import json
import os
import random
import sys
import time

import numpy as np

from acct_inputs import GUARDS,ORDERS,RANDOM_SEED,bind,file_sha,now,save,source_rows,statcheck
from acct_market import init,load
from account import Book
from observations import EXITS
from verify_book import audit

CHECKPOINT="OFFICIAL_BOOKS_CHECKPOINT.json.gz"


def fixtures():
    def q(n):
        return dict(open=np.full(n,10.),close=np.full(n,11.),low=np.full(n,9.),raw_open=np.full(n,10.),
                    raw_close=np.full(n,11.),prior_close=np.full(n,10.),prior_low=np.full(n,9.),
                    active=np.ones(n,bool),present=np.ones(n,bool),corporate=np.zeros(n,bool),one=np.zeros(n,bool),
                    facts=np.zeros(n,dtype=EXITS))
    dates=list(range(15))
    levels=[.1]*len(dates)
    raw_codes=[f"{i:06d}.SZ" for i in range(11)]
    orders=[[(0,c,1,i/1000) for i,c in enumerate(raw_codes)],*[[] for _ in dates[1:]]]
    vals={c:q(len(dates)) for c in raw_codes}
    vals[raw_codes[0]]["one"][1]=True
    vals[raw_codes[0]]["open"][1]=11.
    first=Book("FIXTURE","EXIT_1_T10",orders,dates,levels,vals).run()
    assert first.counter["open_list_orders_attempted"]==10 and first.counter["buy_executions"]==9
    assert raw_codes[-1] not in {x["code"] for x in first.events} and first.skip["ONE_PRICE_UP_BUY_BLOCK"]==1
    audit(first,{0,1,10,14})
    c=raw_codes[0]
    rows=[[(0,c,1,.01)],*[[] for _ in dates[1:]]]
    data=q(len(dates))
    heated=levels.copy()
    heated[1]=.554590
    data["one"][2]=True
    data["open"][2]=9.
    cooled=Book("FIXTURE","EXIT_2_T10",rows,dates,heated,{c:data}).run()
    assert cooled.closed[0]["exit_day"]==3 and cooled.closed[0]["exit_reason"]=="R2_HIGH_FORCE_EXIT"
    assert cooled.deferred["ONE_PRICE_DOWN_SELL_BLOCK"]==1 and not cooled.daily[2]["orders_for_next_open"]
    audit(cooled,{0,1,2,3,14})
    yy=q(len(dates))
    yy["facts"]["yellow_below"][1:5]=[1,2,1,1]
    yy["active"][2]=False
    yy["facts"]["s1"][2]=2
    yellow=Book("FIXTURE","EXIT_2_T10",rows,dates,levels,{c:yy}).run()
    assert yellow.closed[0]["exit_day"]==5 and yellow.closed[0]["exit_reason"]=="YELLOW_TWO_CLOSES"
    audit(yellow,{0,1,2,3,4,5})
    expiry=q(len(dates))
    expiry["facts"]["s1"][10]=1
    last=Book("FIXTURE","EXIT_2_T10",rows,dates,levels,{c:expiry}).run()
    assert last.closed[0]["exit_day"]==11 and last.closed[0]["exit_reason"]=="S1_ESCAPE"
    audit(last,{1,10,11,14})
    r4=q(len(dates))
    r4["close"][3]=10.
    tick=Book("FIXTURE","EXIT_3_R4_T10",rows,dates,levels,{c:r4}).run()
    assert tick.closed[0]["exit_day"]==4 and tick.closed[0]["exit_reason"]=="R4_DAY3_NONPROFIT"
    audit(tick,{1,3,4,14})
    terminal=[[] for _ in dates]
    terminal[-2]=[(13,c,1,.01)]
    term=Book("FIXTURE","EXIT_1_T10",terminal,dates,levels,{c:q(len(dates))}).run()
    assert len(term.positions)==1 and not term.closed and term.daily[-1]["positions"]
    audit(term,{13,14})
    return ["D-close 10 slots and no D+1 backfill","directional one-price buy block","R2 next open and deferred down-lock",
            "missing breaks sequential yellow","expiry S1 trigger uses next open","R4 day3 equality","terminal residual not force sold",
            "independent arithmetic/causality fixtures"]


def members(run,state,z,tape):
    for e,_,prefix_digest in source_rows(state):
        code=e["code"]
        if code not in tape["symbols"]:
            raise ValueError("price source missing from Stage A")
        body=z.read(code+".NPY")
        if sha256(body).hexdigest()!=tape["symbols"][code]:
            raise ValueError("held-day features member changed after Stage A")
        facts=np.load(BytesIO(body),allow_pickle=False)
        if facts.dtype!=EXITS or len(facts)!=len(state["dates"]):
            raise ValueError("frozen held-day radius changed")
        yield e,prefix_digest,facts


def normalize(value):
    if isinstance(value,np.generic):
        return value.item()
    if isinstance(value,dict):
        return {k:normalize(v) for k,v in value.items()}
    if isinstance(value,(tuple,list)):
        return [normalize(v) for v in value]
    return value


def run(r):
    started=time.monotonic()
    src=Path(__file__).resolve().parent
    frozen=json.loads((r/"METHOD_FREEZE.json").read_bytes())
    auth=json.loads((r/"Y_IMPLEMENTATION_FREEZE.json").read_bytes())
    a=json.loads((r/"X_FREEZE.json").read_bytes())
    if (file_sha(r/"METHOD_FREEZE.json")!=auth["method_sha"] or any(file_sha(src/n)!=d for n,d in
            {**frozen["X_code"],**auth["Y_code"]}.items()) or a["historical_outcomes"]!=0 or a["pid"]==os.getpid()):
        raise ValueError("ACT084 immutable method, source, or phase identity changed")
    s=bind(r)
    proof=statcheck(r,"B")
    fx=fixtures()
    dx=r/"FROZEN_SIGNAL_INPUTS.zip"
    if a["manifest"]!=file_sha(dx) or a["manifest"]!=auth["x_sha"] or dx.stat().st_mode&0o222:
        raise ValueError("frozen Stage A read-only tape identity mismatch")
    dates=s["dates"]
    stress=[max(i for i,d in enumerate(dates) if d//10000==year) for year in range(2019,2024)]
    rnd=sorted(random.Random(RANDOM_SEED).sample([i for i in range(len(dates)) if i not in stress],24))
    sample=sorted(rnd+stress)
    y_start=now()
    with ZipFile(dx) as z:
        tape=json.loads(z.read("META.JSON"))
        if (tape["pins"]!=s["pins"] or tape["act083_tape_sha"]!=s["act083_tape_sha"] or tape["dates"]!=dates
            or tape["breadth"]!=s["breadth"].tolist()):
            raise ValueError("frozen tapes differ from authoritative anchor")
        save(r/"OFFICIAL_Y_ONCE.json",{"time":y_start,"pid":os.getpid(),"x_sha":a["manifest"],"configs":ORDERS,"y_runs":1})
        quotes={}
        bytes_seen=feature_checks=0
        with ProcessPoolExecutor(max_workers=12,mp_context=get_context("fork"),initializer=init,initargs=(s,sample)) as pool:
            for i,(c,q,n,m) in enumerate(pool.map(load,members(r,s,z,tape),chunksize=1,buffersize=24),1):
                quotes[c]=q
                bytes_seen+=n
                feature_checks+=m
                if i%1000==0:
                    print(f"ACT084 admitted price prefixes {i}/{a['source_count']}",flush=True)
    if bytes_seen!=a["native_read_bytes"] or feature_checks!=a["source_count"]*len(sample)*2 or len(quotes)!=a["source_count"]:
        raise ValueError("sampled held-day QA or prefix bytes incomplete")
    root=[]
    audits={}
    for mode,out in ORDERS:
        b=Book(mode,out,tape["candidates"][mode],dates,tape["breadth"],quotes).run()
        verify=audit(b,set(sample))
        audits[f"{mode}/{out}"]=verify
        root.append(normalize(dict(mode=mode,exit=out,dates=dates,curve=b.daily,closed=b.closed,counters=dict(b.counter),
                     skips=dict(b.skip),sell_deferrals=dict(b.deferred),queued=dict(b.queue_reasons),realized_exits=dict(b.sale_reasons),
                     worst_cash_position_identity_cny=b.worst_identity,verification=verify,events=b.events)))
        print(f"{mode}/{out} reconstructed for {len(dates)} days, {verify['arithmetic_executions']} executions",flush=True)
    cp=r/CHECKPOINT
    with gzip.open(cp,"xt",encoding="utf-8",compresslevel=3) as o:
        for v in root:
            o.write(json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n")
    cp.chmod(0o400)
    own,ch=getrusage(RUSAGE_SELF),getrusage(RUSAGE_CHILDREN)
    final=dict(status="OFFICIAL_ACCOUNT_RUN_PASS",scope="IS_ACCOUNT_SIMULATION_ON_REFINED_MODE",guards=GUARDS,
        historical_2024plus_header_probes=0,historical_2024plus_price_read_bytes=0,historical_2024plus_returns=0,
        official_Y_attempts=1,market_reads_during_report_only=0,simulation_Y_reruns=0,
        stage_a=a,stage_b={"started":y_start,"finished":now(),"pid":os.getpid(),"native_read_bytes":bytes_seen,
                  "wall_seconds":time.monotonic()-started,"cpu_self_seconds":own.ru_utime+own.ru_stime,
                  "cpu_sum_children_seconds":ch.ru_utime+ch.ru_stime,"self_peak_rss_bytes":own.ru_maxrss,
                  "largest_child_peak_rss_bytes":ch.ru_maxrss,"workers_for_readers":12,"account_simulation_workers":1,
                  "physical_disk_I_O":None,"sandbox":proof,"checkpoint_sha256":file_sha(cp),"checkpoint_bytes":cp.stat().st_size},
        independently_verified={"random_days":[dates[i] for i in rnd],"year_end_stress_days":[dates[i] for i in stress],
                  "sample_seed":RANDOM_SEED,"held_exit_feature_value_checks":feature_checks,"scenario_checks":audits,
                  "balance_tolerance_cny_strictly_less_than":1e-6,"independent_mismatches":0,"fixture_scenarios":fx},
        cleanup={"temporary_price_files_written":0,"allocated_bytes_freed":0,
                 "kept":["read-only Stage A tape","once-only simulation account ledger checkpoint","method pins","presentation"]})
    save(r/"OFFICIAL_ACCOUNT_QA_CHECKPOINT.json",final)
    print(json.dumps({"stage":"PASS","scenarios":len(root),"close_dates":len(dates),"feature_checks":feature_checks,
                      "qa_max_error":max(v["max_error_cny"] for v in audits.values()),"duration":final["stage_b"]["wall_seconds"]}),flush=True)


if __name__=="__main__":
    if "--fixtures" in sys.argv:
        print(json.dumps(fixtures()))
    else:
        run(Path(sys.argv[1]).resolve())
