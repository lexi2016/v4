"""One exact ACT117 source lock, guarded canary, formal and artifact recovery."""
from argparse import ArgumentParser
from pathlib import Path
from zipfile import ZipFile,ZipInfo,ZIP_DEFLATED
import gzip
import json
import os
import resource
import sys
import time

import numpy as np

import authority117 as src
import eval117 as ev
import market117 as market
import report117 as rep
import scope107
import signals117 as sig

N=src.N
PRIOR=src.prior_guard
SCOPE_SHA="0f29ec8e58ebf881f677d0ce1fca2ea9178c0f751ec0bc3446b9d527634c9ad5"
INDEX_SHA="2385755aa154fe6cf25ea19195d7323d9bca1d229cd2d4329e466d92fe353e14"
L2_SHA,L2_PATH=src.r2.old.PINS["L2"]
AUTH="ONE_GUARDED_FORMAL"
BUNDLE=N.STEP/"ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"


def index():
    i=json.loads(N.pinned(src.INDEX,INDEX_SHA))
    N.require(i["status"]=="DATE_ONLY_INDEX" and i["warm"]==src.WARM and i["cutoff"]==src.CUT and
        i["numeric_OHLCV_bytes_read"]==i["GBBQ_bytes_read"]==i["G4_bytes_read"]==0 and len(i["rows"])==5256,
        "exact header-only authority")
    return i


def code_manifest():
    return PRIOR.manifest()|{str(f.relative_to(src.VER)):PRIOR.checksum(f)
        for f in sorted([*src.HERE.glob("*.py"),src.HERE/"METHOD_FREEZE.md"])}


def read_paths(i,code):
    allowed,_=src.r2.old.paths(i["rows"],None)
    allowed.difference_update(p for _,p in src.r2.old.PINS.values())
    allowed.difference_update(N.STEP/x for x in N.PINS)
    allowed.difference_update({src.r2.old.past.INPUT_INDEX,src.r2.old.LOCK,src.r2.old.CANARY,
        src.r2.old.INDEX,src.r2.old.INDEX_SHA,src.r2.old.FORMAL,src.r2.old.GZ,src.r2.old.MD,src.r2.old.SCOPE,
        *(src.r2.old.profile_file(p) for p in ("index","canary","formal"))})
    allowed.update({src.HERE,src.DISPATCH,src.PATCH,src.SCOPE,src.INDEX,src.LOCK,src.CANARY,src.PROFILE,
                    src.RELEASE,src.r2.GB_RECEIPT,L2_PATH,BUNDLE,*src.WRITES})
    allowed.update(src.VER/name for name in code)
    allowed.update((src.VER/name).parent for name in code)
    paths={Path(sp["path"]) for r in i["rows"] for sp in r["spans"]}
    return allowed,paths


def profile(i,code):
    allowed,paths=read_paths(i,code)
    quote=lambda s:json.dumps(str(s),ensure_ascii=False)
    rules=["(version 1)","(allow default)","(deny network*)","(deny file-write*)",
           "(deny file-read-data)",'(allow file-read-data (literal "/"))']
    for base in sorted({"/usr","/System","/Library/Apple","/private/etc","/private/var/db/dyld",
                 "/private/var/db/timezone","/dev","/bin",*map(str,src.r2.old.past.RUNTIME)}):
        rules.append(f"(allow file-read-data (subpath {quote(base)}))")
    rules.extend(f"(allow file-read-data (literal {quote(p)}))" for p in sorted(allowed|{src.r2.GB_RAW}))
    groups={}
    for p in paths:
        symbol,exchange,*_=p.name.split(".")
        groups.setdefault((p.parent,exchange,symbol[:4]),set()).add(symbol[4:])
    digest="[.]"+"[0-9a-f]"*64+"[.]day$"
    for (base,exchange,prefix),suffixes in sorted(groups.items()):
        N.require(base in (src.r2.CAS,N.NATIVE),"only exact signed/native CAS roots")
        pat=f"/{prefix}{scope107.compact_regex(sorted(suffixes))}[.]{exchange}"
        if base==src.r2.CAS:
            terms=f"(regex #{quote(pat+'[.][0-9a-f]+[.]day$')}) (regex #{quote(digest)})"
        else:
            terms=f"(regex #{quote(pat+'[.]day$')})"
        rules.append(f"(allow file-read-data (require-all (subpath {quote(base)}) {terms}))")
    rules.extend(f"(allow file-write* (literal {quote(p)}))" for p in (src.CANARY,*src.WRITES))
    return ("\n".join(rules)+"\n").encode()


def metadata(i):
    N.pinned(src.DISPATCH,src.DISPATCH_SHA)
    N.pinned(src.PATCH,src.PATCH_SHA)
    N.pinned(src.SCOPE,SCOPE_SHA)
    N.pinned(src.r2.GB_RECEIPT,src.r2.GB_RECEIPT_SHA)
    N.require(src.r2.identity(src.r2.GB_RAW)==src.r2.GB_ID and src.r2.GB_RAW.resolve()==src.r2.GB_RAW,
              "immutable GBBQ stat")
    for r in i["rows"]:
        for sp in r["spans"]:
            p=Path(sp["path"])
            N.require(p.resolve()==p and src.r2.identity(p)==sp["identity"] and sp["last"]<=src.CUT,
                      "indexed native path, identity and cutoff")


def evidence(code):
    return dict(task="ACT117",scope_sha256=SCOPE_SHA,dispatch_sha256=src.DISPATCH_SHA,
                patch_sha256=src.PATCH_SHA,index_sha256=INDEX_SHA,profile_sha256=PRIOR.checksum(src.PROFILE),
                immutable_R2_date_receipt_sha256=src.DATE_INPUT_SHA,source_paths=code,V1=N.v1(src.r2.old.V1),
                static_L2=L2_SHA,GBBQ_receipt=src.r2.GB_RECEIPT_SHA,cutoff=src.CUT,
                warm_start=src.WARM,formal_start=src.START,method_reference="R01_DEVELOPMENT_DISPATCH_BOUND")


def freeze():
    N.require(not src.NONCE.exists() and not src.RELEASE.exists(),"late freeze")
    i=index()
    metadata(i)
    code=code_manifest()
    PRIOR.persist(src.PROFILE,profile(i,code))
    lock=evidence(code)
    PRIOR.persist(src.LOCK,src.encode(lock))
    print("METHOD_LOCKED",PRIOR.checksum(src.LOCK),lock["profile_sha256"],flush=True)


def guarded(phase):
    i=index()
    lock=json.loads(src.LOCK.read_bytes())
    allowed,paths=read_paths(i,lock["source_paths"])
    signed=min(p for p in paths if p.parent==N.NATIVE)
    os_guard=src.r2.old.past.assert_sandbox(signed,src.r2.GB_RAW,"formal")
    sample=PRIOR.probe_selection(i) if phase=="canary" else []
    probe=PRIOR.date_capability(sample) if sample else None
    raw=paths|{src.r2.GB_RAW} if phase=="formal" else {Path(sp["path"]) for _,sp in sample}
    write=src.WRITES if phase=="formal" else ((src.CANARY,) if phase=="canary" else (src.GZ,src.MD))
    src.r2.old.past.audit_install(allowed,raw,writes=write)
    N.require(lock==evidence(code_manifest()),"exact frozen runtime identity drift")
    if phase!="recover":
        metadata(i)
    return i,lock,allowed,raw,os_guard,probe,sample


def canary():
    import synthetic117
    i,lock,allowed,_,guard,date_probe,probes=guarded("canary")
    N.require(not src.NONCE.exists() and not src.RELEASE.exists(),"preopen canary timing")
    _,paths=read_paths(i,lock["source_paths"])
    q=PRIOR.policy_query()
    invalid=[str(p) for p in sorted(paths) if q("file-read-data",p)!=0]
    N.require(not invalid,invalid[:3])
    pending_root=src.r2.G4ROOT/"20261203/packages"
    qfq=N.NATIVE.parents[1]/"qfq_adjustment_input.json"
    unauthorized=src.r2.CAS/("000000.SZ."+"0"*64+".day")
    N.require(all(q("file-read-data",p)==1 for p in (qfq,unauthorized,pending_root))
              and q("file-read-data",src.r2.GB_RAW)==0 and
              all(q("file-write-data",p)==1 for p in ({src.r2.GB_RAW}|{Path(sp["path"]) for _,sp in probes})),
              "OS deny controls or GBBQ route")
    for _,sp in probes:
        N.require(sp["last"]<=src.CUT,"cannot sample a cutoff-prohibited row")
    observed=[date_probe(sp)|{"code":c,"source":sp["source"]} for c,sp in probes]
    denied=0
    for p in (src.r2.GB_RAW,*[Path(sp["path"]) for _,sp in probes],min(p for p in paths if p.parent==N.NATIVE)):
        try:
            sys.audit("open",str(p),"rb",os.O_RDONLY)
        except PermissionError:
            denied+=1
    N.require(denied==11,"metadata capability leaked to general preflight")
    test=synthetic117.exercise(allowed)
    z=dict(task="ACT117",status="PASS",method_sha256=PRIOR.checksum(src.LOCK),
        index_sha256=INDEX_SHA,profile_sha256=lock["profile_sha256"],OS_guard=guard,
        indexed_native_policy_queries=len(paths),CAS_date_header_probes=observed,
        CAS_date_word_bytes=sum(x["physical_bytes"] for x in observed),general_raw_denials=denied,
        preopen_economic_bytes=0,G4_policy_deny=True,unauthorized_CAS_policy_deny=True,synthetic=test)
    PRIOR.persist(src.CANARY,src.encode(z))
    print("METADATA_CANARY_PASS",PRIOR.checksum(src.CANARY),flush=True)


def release(lock):
    raw=src.CANARY.read_bytes()
    can=json.loads(raw)
    wanted=dict(task="ACT117",authorization=AUTH,method_sha256=PRIOR.checksum(src.LOCK),
                index_sha256=INDEX_SHA,canary_sha256=N.digest(raw))
    N.require(can["status"]=="PASS" and can["method_sha256"]==wanted["method_sha256"] and
              can["profile_sha256"]==lock["profile_sha256"] and can["index_sha256"]==INDEX_SHA and
              can["CAS_date_word_bytes"]==36 and can["preopen_economic_bytes"]==0,"preopen proof mismatch")
    b=src.RELEASE.read_bytes()
    actual=json.loads(b)
    N.require(all(actual.get(k)==v for k,v in wanted.items()),"exclusive root ticket missing or wrong")
    return wanted|{"release_sha256":N.digest(b)},can


class CohortAudit:
    """One ALL intent path per mode/arm/bucket/H with ranked order and no raw prices."""
    def __init__(self,stream,t):
        self.zip=ZipFile(stream,"w")
        self.t=t
        self.counts={}
        self.tail={}

    def append(self,lane,bucket,arm,H,d,i,s,x):
        name=f"{lane}/{bucket}/{arm}/H{H}"
        assert name not in self.counts
        x=np.where(x<self.t.n,x,65535)
        payload=np.column_stack((d,i,s,x)).astype("<u2",copy=False)
        entry=ZipInfo(name+".u16")
        entry.compress_type=ZIP_DEFLATED
        self.zip.writestr(entry,payload.tobytes(),compresslevel=5)
        key=ev.STATES
        for v in (5,6,4):
            candidates=np.flatnonzero(s==v)
            if len(candidates):
                j=int(candidates[-1])
                target=d[j]+H
                entry_day=d[j]+1
                clock=self.t.dates
                self.tail[name+"/"+key[v]]=dict(code=str(self.t.codes[i[j]]),signal=int(clock[d[j]]),
                   entry=int(clock[entry_day]) if entry_day<len(clock) and v in ev.ENTERED else None,H=H,
                   planned_exit=int(clock[target]) if target<len(clock) else None,actual_exit=None,
                   state=key[v])
        self.counts[name]=len(d)

    def finish(self,stream):
        self.zip.close()
        stream.flush()
        os.fsync(stream.fileno())
        return dict(schema=["calendar_signal_index","ordered_frozen_security_index","state_enum","actual_exit_index_or_65535"],
               dtype="<u2",records=sum(self.counts.values()),rows_by_partition=self.counts,
               intent_audit_sha256=PRIOR.checksum(src.LEDGER),representative_tail_chronology=self.tail,
               pricing_or_return_fields=0)


def package(z):
    binary,page=rep.pack(z)
    for f,v in ((src.GZ,binary),(src.MD,page)):
        if f.exists():
            N.require(f.read_bytes()==v,"delivery changed after seal")
        else:
            PRIOR.persist(f,v)
    print("SEALED",len(binary),N.digest(binary),len(page),N.digest(page),flush=True)


def formal(workers):
    s=time.monotonic()
    i,lock,allowed,raw,guard,_,_=guarded("formal")
    ticket,can=release(lock)
    N.require(all(not p.exists() for p in src.WRITES),"once-only formal already opened")
    l2=json.loads(N.pinned(L2_PATH,L2_SHA))["map"]
    gbbq_code,_,_=src.r2.old.past.parser()
    PRIOR.persist(src.NONCE,src.encode(ticket|{"pid":os.getpid(),"formal_started":True}))
    print("NONCE_FSYNCED",PRIOR.checksum(src.NONCE),flush=True)
    events,gb_consume=market.gbbq(gbbq_code)
    PRIOR.persist(src.ADMISSION,src.encode(dict(ticket=ticket,GBBQ=gb_consume,cutoff=src.CUT,G4_bytes_read=0)))
    print("BOUNDED_GBBQ_ADMISSION",PRIOR.checksum(src.ADMISSION),flush=True)
    m=market.collect(i,events,allowed,raw,workers)
    t=m.t
    print("FROZEN_FEATURES_FINISHED",flush=True)
    b2,_=sig.source_b2(t,m.px,m.facts,m.core,m.breadth,l2)
    del m.px,m.facts,m.core
    dates=i["day_index"]
    start=dates.index(src.START)
    temp=sig.old.temperatures(m.breadth)
    groups=sig.base_groups(t)
    variants=sig.features(t)
    plans=sig.select(t,variants,b2,groups,start)
    del variants
    print("FROZEN_SELECTIONS_FINISHED",flush=True)
    with src.LEDGER.open("xb") as stream:
        proof=CohortAudit(stream,t)
        z=ev.evaluate(t,plans,groups,temp,start,proof.append)
        audit=proof.finish(stream)
    cover=market.coverage(t,m.observed,m.zero_turnover,m.invalid,start,ev.ERAS)
    final=N.v1(src.r2.old.V1)
    N.require(final==lock["V1"] and gb_consume["future_numeric_bytes_read"]==0 and
              all(len(cs)==162 for gr in z["cells"].values() for cs in gr.values()) and
              all(len(cs)==54 for cs in z["supplemental_B2_cap"].values()),"G0 final schema, V1 and cutoff")
    check=[r for r in z["cells"]["AMOUNT_150M"]["40"] if r["pool"]=="ALL"]
    beyond=sum(r["unmatured_target_beyond"] for r in check)
    unsettled=sum(r["unmatured_due_unsettled"] for r in check)
    cumulative=np.cumsum(t.valid,axis=1)
    b2_coverage={}
    for lo,hi,name in ev.ERAS:
        d=np.flatnonzero((t.dates>=lo)&(t.dates<=hi))
        b2_coverage[name]=dict(B2_raw_signal_days=sum(j in b2 for j in d),
              B2_main_pool_signal_days=sum(j in plans["AMOUNT_150M"][sig.ARMS[0]] for j in d),
              opening_day_effective_750_observed=int((groups["AMOUNT_150M"][1][:,d[0]]&(cumulative[:,d[0]]>=750)).sum()))
    z.update(task="ACT117",G0="PASS",calendar=dates[start:],full_native_calendar=dates,
       calendar_signal_offset=start,stock_index=t.codes.tolist(),board_id=t.board.tolist(),market_temperature=temp[start:].tolist(),
       benchmark_breadth_counts=m.breadth_counts[:,start:].T.tolist(),V1=dict(before=lock["V1"],after=final),
       method=ticket,canary=can,OS_guard=guard,EXECUTION_LEVEL="DAILY_OPEN_PROXY",
       HISTORICAL_ST_PIT_STATUS="SNAPSHOT_ONLY_NOT_DAILY_PIT",history_coverage=cover,
       data_authority=dict(roster=t.size,BJ=int((t.board==3).sum()),warm_start=src.WARM,
         native_physical=m.physical_read,date_words=i["date_words"],G4_bytes_read=0,GBBQ=gb_consume,
         causal_actions_applied=m.action_counts,CAS_source_counts=i["source_counts"],
         invalid_stock_dates_count=sum(map(len,m.invalid.values())),B2_coverage=b2_coverage),
       intent_audit=audit,unmatured=dict(main_all_arm_bucket_H_total=beyond+unsettled,main_all_target_beyond=beyond,
            main_all_due_unsettled=unsettled,main_all_mature_delayed=sum(r["mature_delayed"] for r in check)),
       stats_contract=dict(B=ev.REPS,block=ev.BLOCK,seed=ev.SEED,half_life=ev.HALF,H=ev.HORIZONS,fees=ev.COSTS,
            Holm_family=ev.SLOTS,candidate_amount_CNY=150_000_000,states=ev.STATES,
            matched_day_excess="FULL_A_EQUAL_WEIGHT_MATURE_PRIMARY"),
       controls=dict(prohibited_2026_plus_ohlcv_bytes_read=0,prohibited_2026_plus_gbbq_numeric_bytes_read=0,
            qfq_adjustment_input_bytes_read=0,same_day_buy_sell_count=0,synthetic_bars=0,FIT=0,S_FIT=0,B_FIT=0,
            RESEARCH_ONLY=True,PRODUCTION_ALLOWED=False,buy_gate_updated=False,orders_sent=False,research_panel_writes=0),
       resources=dict(workers=workers,elapsed_s=round(time.monotonic()-s,3),maxrss_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    PRIOR.persist(src.RECOVERY,gzip.compress(src.encode(z),compresslevel=8,mtime=0))
    print("PREPACK_RECOVERY_FSYNCED",PRIOR.checksum(src.RECOVERY),flush=True)
    package(z)


def recover():
    _,lock,_,_,_,_,_=guarded("recover")
    ticket,_=release(lock)
    nonce=json.loads(src.NONCE.read_bytes())
    result=json.loads(gzip.decompress(src.RECOVERY.read_bytes()))
    N.require(result["method"]==ticket and result["G0"]=="PASS" and
              all(nonce.get(k)==v for k,v in ticket.items()),"artifact-only recovery authority")
    package(result)


def main():
    p=ArgumentParser()
    p.add_argument("phase",choices=("freeze","canary","formal","recover"))
    p.add_argument("--workers",type=int,default=10,choices=range(1,13))
    x=p.parse_args()
    if x.phase=="formal":
        formal(x.workers)
    else:
        {"freeze":freeze,"canary":canary,"recover":recover}[x.phase]()


if __name__=="__main__":
    main()
