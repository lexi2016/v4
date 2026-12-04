"""One-shot ACT116-R2 gate, custody proof, calculation and recovery."""
from argparse import ArgumentParser
from pathlib import Path
import ctypes
import gzip
import json
import os
import resource
import sys
import time

import numpy as np

import authority116r as src
import eval116r as ev
import market116r as market
import report116r as rep
import scope107

N=src.N
DISPATCH_SHA="b2b206e2c3eb70d85aed9ae51428e5f72d5c04f3b4328160a16f0187c06bd127"
INDEX_SHA="fe711be21c324f7f7eba95fa2f0f7a92f13724e0005e3aa66428ef18503ab4e6"
FORMAL_AUTHORIZATION="ONE_GUARDED_FORMAL"
SCOPE_SHA="9ca4697f548de8f531b73ee15aa6d0afd3daf925b63ac0a0b3c62ce03af5682c"
FROZEN_ENGINES={
    "market116r.py":"fb8f30f8807e7d84e2f774f74e85abd51f726176456028c1ef3482af1156aae5",
    "eval116r.py":"4914ddf2ef9549a25af6b125ed0959b9128919dae1d1125599cd814018550f63",
    "synthetic116r.py":"c174b1c06b0761b563d215b4a4cd5f373283e0f94fc8888399eb958c1f9e479a",
}
DEC3_PROBE_CODES=("000001.SZ","300750.SZ","688981.SH","920000.BJ")

NEXT_STAGE=src.HERE/"METHOD_FREEZE.md"
L2_SHA,L2_PATH=src.old.PINS["L2"]
OLD_PARSER_BUNDLE=src.N.STEP/"ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"


def checksum(path):
    return N.digest(path.read_bytes())


def encode(value):
    return rep.encode(value)


def persist(path,value):
    with path.open("xb") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())


def require_index():
    data=json.loads(N.pinned(src.INDEX,INDEX_SHA))
    N.require(data["proof_status"]=="PREOPEN_DATE_AND_PACKAGE_METADATA_ONLY" and
       data["source_snapshots"]=={"CAS_DEC3":5219,"CAS_EARLIER":5,"count":5256} and
       len({r["code"] for r in data["rows"]})==len(data["rows"])==5256 and
       data["day_index"][-1]==src.CUT and src.EVAL in data["day_index"],
       "exact roster and bounded clock")
    return data


def manifest():
    files=sorted([*src.HERE.glob("*.py"),NEXT_STAGE])
    return (src.old.code_manifest()|src.prev.back.local_manifest()|src.prev.local_manifest()|
            {str(f.relative_to(src.VER)):checksum(f) for f in files})


def read_paths(index, code):
    retained,_=src.old.paths(index["rows"],None)
    retained.difference_update(p for _,p in src.old.PINS.values())
    retained.difference_update(src.N.STEP/x for x in src.N.PINS)
    retained.difference_update({src.old.past.INPUT_INDEX,src.old.LOCK,src.old.CANARY,
                                src.old.INDEX,src.old.INDEX_SHA,src.old.FORMAL,src.old.GZ,src.old.MD,src.old.SCOPE,
                                *(src.old.profile_file(phase) for phase in ("index","canary","formal"))})
    retained.update({L2_PATH,OLD_PARSER_BUNDLE,src.R1_ADMISSION,src.R1_DENY,src.HERE,src.G4_CODE,src.GB_RECEIPT,src.G4_META,src.DISPATCH,src.SCOPE,
              src.INDEX,src.LOCK,src.PROFILE,src.RELEASE,src.CANARY,*src.WRITES})
    retained.update(src.VER/item for item in code)
    retained.update((src.VER/item).parent for item in code)
    retained.update(Path(r["descriptor"]) for r in index["g4"].values())
    raw={Path(v["path"]) for r in index["rows"] for v in r["spans"]}
    extra={Path(r["package"]["path"]) for r in index["g4"].values()}|{src.GB_RAW}
    return retained,raw,extra


def sandbox_profile(index,code):
    retained,native,extra=read_paths(index,code)
    quote=lambda s:json.dumps(str(s),ensure_ascii=False)
    rules=["(version 1)","(allow default)","(deny network*)","(deny file-write*)",
           "(deny file-read-data)",'(allow file-read-data (literal "/"))']
    for base in ("/usr","/System","/Library/Apple","/private/etc","/private/var/db/dyld",
                 "/private/var/db/timezone","/dev","/bin",*src.old.past.RUNTIME):
        rules.append(f"(allow file-read-data (subpath {quote(base)}))")
    rules.extend(f"(allow file-read-data (literal {quote(x)}))" for x in sorted(retained|extra))
    groups={}
    for p in native:
        sym,market,*_=p.name.split(".")
        groups.setdefault((p.parent,market,sym[:4]),set()).add(sym[4:])
    for (base,exchange,prefix),suffix in sorted(groups.items()):
        N.require(base in (src.CAS,N.NATIVE),"only exact admitted native roots")
        pat=scope107.compact_regex(sorted(suffix))
        code_and_exchange=f"/{prefix}{pat}[.]{exchange}"
        if base==src.CAS:
            # Keep roster alternation and the exact digest length in separate
            # regex programs so Seatbelt does not emit an oversized branch jump.
            shaped_name=code_and_exchange+"[.][0-9a-f]+[.]day$"
            digest_suffix="[.]"+"[0-9a-f]"*64+"[.]day$"
            terms=f"(regex #{quote(shaped_name)}) (regex #{quote(digest_suffix)})"
        else:
            terms=f"(regex #{quote(code_and_exchange+'[.]day$')})"
        rules.append(f"(allow file-read-data (require-all (subpath {quote(base)}) {terms}))")
    rules.extend(f"(allow file-write* (literal {quote(x)}))" for x in (src.CANARY,*src.WRITES))
    return ("\n".join(rules)+"\n").encode()


def verify_metadata(index):
    N.pinned(src.DISPATCH,DISPATCH_SHA)
    N.pinned(src.SCOPE,SCOPE_SHA)
    N.pinned(src.GB_RECEIPT,src.GB_RECEIPT_SHA)
    N.require(src.identity(src.GB_RAW)==src.GB_ID and src.GB_RAW.resolve()==src.GB_RAW,"Dec3 GBBQ stat pin")
    N.require(src.g4_refs(index["day_index"])==index["g4"],"G4 metadata and index drift")
    for r in index["rows"]:
        for sp in r["spans"]:
            p=Path(sp["path"])
            N.require(p.resolve()==p and src.identity(p)==sp["identity"] and sp["last"]<=src.CUT,
                      "native pre-open stat drift")


def original_admission():
    old=json.loads(N.pinned(src.R1_ADMISSION,src.R1_ADMISSION_SHA))
    values=[v for d in old["candidate_gap_status"].values() for v in d.values()]
    N.require(not old["economic_results_computed"] and len(old["G4_admission"])==33 and len(values)==194 and
              values.count("A1_COVERED_ACTUAL_BAR")==69 and
              sum(v.startswith("A2_") for v in values)==125 and
              len(old["candidate_gap_status"]["301139.SZ"])==6 and
              set(old["candidate_gap_status"]["301139.SZ"].values())=={"A1_COVERED_ACTUAL_BAR"},
              "R1 raw-free admission oracle")
    return old


def evidence(code):
    N.require(all(code[str((src.HERE/file).relative_to(src.VER))]==digest
                  for file,digest in FROZEN_ENGINES.items()),"R1 economic engine changed")
    old=original_admission()
    return dict(task="ACT116-R2",version=2,dispatch=DISPATCH_SHA,index_sha256=INDEX_SHA,code=code,
                unchanged_economic_engines=FROZEN_ENGINES,
                R1_source_admission_sha256=src.R1_ADMISSION_SHA,
                R1_G4_decisions_sha256=N.digest(encode(old["candidate_gap_status"])),
                R1_profile_sha256=src.R1_PROFILE_SHA,R1_denied_policy_receipt_sha256=checksum(src.R1_DENY),
                scope_sha256=checksum(src.SCOPE),profile_sha256=checksum(src.PROFILE),
                V1=N.v1(src.old.V1),G4_metadata_sha256=checksum(src.G4_META),
                G4_owner_parser_sha256=checksum(src.G4_CODE),GBBQ_capture_sha256=checksum(src.GB_RECEIPT),
                static_L2_sha256=L2_SHA,
                future_raw_open_prerequisite=FORMAL_AUTHORIZATION,
                exclusive_nonce=str(src.NONCE),recovery=str(src.CHECKPOINT))


def freeze():
    N.require(not src.NONCE.exists() and not src.RELEASE.exists(),"too late to freeze")
    idx=require_index()
    verify_metadata(idx)
    code=manifest()
    persist(src.PROFILE,sandbox_profile(idx,code))
    lock=evidence(code)
    persist(src.LOCK,encode(lock))
    print("METHOD_LOCKED",checksum(src.LOCK),lock["profile_sha256"],flush=True)


def probe_selection(index):
    table={r["code"]:r for r in index["rows"]}
    dec=[(c,sp) for c in DEC3_PROBE_CODES for sp in table[c]["spans"] if sp["source"]=="CAS_DEC3"]
    early=[(r["code"],sp) for r in index["rows"] for sp in r["spans"] if sp["source"]=="CAS_EARLIER"]
    N.require(len(dec)==4 and len(early)==5 and len({Path(sp["path"]) for _,sp in dec+early})==9,
              "exact actual date-header canary scope")
    return dec+early


def date_capability(probes):
    selected={Path(sp["path"]) for _,sp in probes}
    active_path=None
    exact_flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC

    def gate(event,args):
        if event!="open" or isinstance(args[0],int):
            return
        name=Path(os.fsdecode(args[0]))
        if name in selected or name.resolve() in selected:
            if name!=active_path or args[2]!=exact_flags:
                raise PermissionError("CAS canary path is date-capability only")

    sys.addaudithook(gate)

    def read_date(sp):
        nonlocal active_path
        path=Path(sp["path"])
        row=sp["hi"]-1
        offset=32*row
        N.require(active_path is None and path in selected and path.parent==src.CAS and
                  0<=sp["lo"]<=row<sp["hi"] and offset+4<=sp["identity"][2] and
                  sp["first"]<=sp["last"]<=sp["legal_high"]<=src.CUT,
                  "date capability can only read one admitted header word")
        active_path=path
        try:
            fd,stamp=src.checked(path,sp["identity"])
        finally:
            active_path=None
        try:
            word=os.pread(fd,4,offset)
        finally:
            src.checked_close(fd,stamp)
        N.require(len(word)==4 and src.DATE.unpack(word)[0]==sp["last"],"kept CAS date header drift")
        return dict(path=str(path),identity=stamp,offset=offset,date=sp["last"],physical_bytes=4)
    return read_date


def policy_query():
    handle=ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    handle.restype=ctypes.c_int
    handle.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
    def query(op,path):
        return int(handle(os.getpid(),op.encode(),1,ctypes.c_char_p(os.fsencode(path))))
    return query


def verify_r1_policy(probes):
    row=next(sp for code,sp in probes if code=="000001.SZ")
    p=json.loads(src.R1_DENY.read_bytes())
    expected=dict(path=row["path"],R1_profile_sha256=src.R1_PROFILE_SHA,file_read_data=1,
                  actual_raw_files_opened=0,phase="R1_PROFILE_POLICY_QUERY_ONLY")
    N.require(p==expected,"R1 exact denial evidence mismatch")


def verify_all_policy(index,lock,probes):
    _,native,extra=read_paths(index,lock["code"])
    query=policy_query()
    kinds={k:sum(sp["source"]==k for r in index["rows"] for sp in r["spans"])
           for k in ("SIGNED_ACT078","CAS_DEC3","CAS_EARLIER")}
    native_denied=[str(p) for p in sorted(native) if query("file-read-data",p)!=0]
    extra_denied=[str(p) for p in sorted(extra) if query("file-read-data",p)!=0]
    N.require(not native_denied and not extra_denied,(native_denied[:2],extra_denied[:2]))
    qfq=N.NATIVE.parents[1]/"qfq_adjustment_input.json"
    not_admitted=src.CAS/("000000.SZ."+"0"*64+".day")
    uncontrolled=N.NATIVE/"000000.SZ.day"
    N.require(all(query("file-read-data",x)==1 for x in (qfq,not_admitted,uncontrolled)),
              "qfq or unauthorized native path is permitted")
    immutable_write_denied=all(query("file-write-data",p)==1 for p in
        ({Path(sp["path"]) for _,sp in probes}|extra))
    N.require(immutable_write_denied,"indexed market mutation was permitted")
    verify_r1_policy(probes)
    return dict(native_exact_paths=len(native),native_spans_by_lane=kinds,official_raw_exact_paths=len(extra),
                exact_R1_dec3_policy_deny_is_now_allow=True,unauthorized_native_deny=True,
                qfq_deny=True,immutable_write_deny=True,numeric_bytes_from_policy_queries=0)


def guarded(phase):
    idx=require_index()
    lock=json.loads(src.LOCK.read_bytes())
    allow,native,extra=read_paths(idx,lock["code"])
    probe=min(p for p in native if p.parent==N.NATIVE)
    guard=src.old.past.assert_sandbox(probe,src.GB_RAW,"formal")
    probes=probe_selection(idx) if phase=="canary" else []
    date_reader=date_capability(probes) if probes else None
    guarded_raw=(native|extra if phase=="formal" else {Path(sp["path"]) for _,sp in probes})
    writes=src.WRITES if phase=="formal" else ((src.CANARY,) if phase=="canary" else (src.GZ,src.MD))
    src.old.past.audit_install(allow,guarded_raw,writes=writes)
    current=evidence(manifest())
    N.require(lock==current,"locked methods, sources, or profiles changed")
    if phase!="recover":
        verify_metadata(idx)
    return idx,allow,guarded_raw,guard,lock,date_reader


def authority(lock):
    method_sha=checksum(src.LOCK)
    raw=src.CANARY.read_bytes()
    can=json.loads(raw)
    can_sha=N.digest(raw)
    N.require(can["status"]=="PASS" and can["method_sha256"]==method_sha
        and can["index_sha256"]==INDEX_SHA and can["profile_sha256"]==lock["profile_sha256"]
        and can["date_capability"]["date_word_bytes"]==36 and can["actual_economic_raw_bytes"]==0
        and can["policy_query"]["exact_R1_dec3_policy_deny_is_now_allow"],
        "synthetic canary did not bind current lock")
    release=src.RELEASE.read_bytes()
    require=dict(task="ACT116-R2",authorization=FORMAL_AUTHORIZATION,method_sha256=method_sha,
                 index_sha256=INDEX_SHA,canary_sha256=can_sha)
    found=json.loads(release)
    N.require(all(found.get(k)==v for k,v in require.items()),"unique controller release missing or wrong")
    return require|{"release_sha256":N.digest(release)},can


def canary():
    import synthetic116r
    idx,allowed,_,guard,lock,read_date=guarded("canary")
    N.require(not src.NONCE.exists() and not src.RELEASE.exists(),"canary must run before release")
    probes=probe_selection(idx)
    policy=verify_all_policy(idx,lock,probes)
    actual=[read_date(sp)|{"code":code,"source":sp["source"]} for code,sp in probes]
    checks=synthetic116r.exercise(allowed)
    checks["pinned_L2_roster_members"]=len(static_l2(idx))
    denied=0
    targets=(Path(idx["rows"][0]["spans"][0]["path"]),src.GB_RAW,
             Path(next(iter(idx["g4"].values()))["package"]["path"]),
             *(Path(sp["path"]) for _,sp in probes))
    for p in targets:
        try:
            sys.audit("open",str(p),"rb",os.O_RDONLY)
        except PermissionError:
            denied+=1
    N.require(denied==len(targets),"canary audit must deny all real economic targets outside the date capability")
    result=dict(task="ACT116-R2",status="PASS",method_sha256=checksum(src.LOCK),
                index_sha256=INDEX_SHA,profile_sha256=lock["profile_sha256"],OS_guard=guard,
                checked_real_raw_preopen_denials=denied,actual_economic_raw_bytes=0,synthetic=checks,
                policy_query=policy,date_capability=dict(date_word_bytes=sum(r["physical_bytes"] for r in actual),
                    economic_bytes=0,admitted_probe_count=len(actual),probes=actual))
    persist(src.CANARY,encode(result))
    print("SYNTHETIC_CANARY_PASS",checksum(src.CANARY),flush=True)


def package(z):
    binary,page=rep.pack(z)
    for path,value in ((src.GZ,binary),(src.MD,page)):
        if path.exists():
            N.require(path.read_bytes()==value,"unexpected previously formatted deliverable")
        else:
            persist(path,value)
    print("SEALED",len(binary),N.digest(binary),len(page),N.digest(page),flush=True)


def static_l2(index):
    obj=json.loads(N.pinned(L2_PATH,L2_SHA))
    N.require(obj["schema"]=="DOT_STATIC_SYMBOL_L2_ONLY" and len(obj["map"])==5579,
              "original frozen industry capacity projection")
    return {r["code"]:obj["map"][r["code"]] for r in index["rows"] if r["code"] in obj["map"]}


def formal(workers):
    started=time.monotonic()
    idx,allow,raw,guard,lock,_=guarded("formal")
    ticket,can=authority(lock)
    N.require(all(not p.exists() for p in src.WRITES),"once-only run already opened or materialized")
    r1=original_admission()
    l2=static_l2(idx)
    gbbq_code,_,_=src.old.past.parser()
    g4_code=src.G4_CODE.read_bytes()
    N.require(N.digest(g4_code)==lock["G4_owner_parser_sha256"],"owner parser drift")
    persist(src.NONCE,encode(ticket|{"formal_started":True,"pid":os.getpid()}))
    print("NONCE_FSYNCED",checksum(src.NONCE),flush=True)
    events,ginfo=market.gbbq(gbbq_code)
    supplied,decisions,packages=market.g4(idx["g4"],idx["rows"],g4_code)
    candidate=dict(GBBQ_record_custody=ginfo,G4_admission=packages,candidate_gap_status=decisions)
    parity={k:encode(v)==encode(r1[k]) for k,v in candidate.items()}
    persist(src.ADMISSION,encode(dict(ticket=ticket,**candidate,R1_parity=parity,
              R1_admission_sha256=src.R1_ADMISSION_SHA,economic_results_computed=False)))
    N.require(all(parity.values()),"R1/R2 immutable source admission parity failed")
    print("AUTHENTICATED_BOUNDED_SOURCE_ADMISSION_FINISHED",checksum(src.ADMISSION),flush=True)
    t,px,facts,core,breadth,breadth_counts,invalid,actions,physical=market.collect(
        idx,events,supplied,allow,raw,workers)
    print("FROZEN_FEATURES_FINISHED",flush=True)
    gaps,unresolved,lifecycle=market.gap_ledger(idx,decisions,invalid,t)
    plans,vol,unavailable,notes=ev.plans(t,px,facts,core,breadth,l2)
    del px,facts,core
    start=idx["day_index"].index(src.EVAL)
    temp=ev.stats.fees.temperatures(breadth)
    z=ev.evaluate(t,plans,vol,temp,start,gaps)
    after=N.v1(src.old.V1)
    N.require(after==lock["V1"] and z["same_day_buy_sell_count"]==0 and
        ginfo["future_numeric_bytes_read"]==0 and
        len(z["cells"]["40"])==len(z["cells"]["0"])==54,"G0 post-process custody")
    coverage=dict(roster=t.size,BJ=int((t.board==3).sum()),CAS_DEC3=5219,CAS_EARLIER=5,
      A1_valid_bars=sum(x=="A1_COVERED_ACTUAL_BAR" for s in decisions.values() for x in s.values()),
      A1_known_zero_volume=sum(x=="KNOWN_NONTRADE_ZERO_VOLUME" for s in decisions.values() for x in s.values()),
      A2_symbol_dates=int(gaps.sum()))
    all_40=[row for row in z["cells"]["40"] if row["pool"]=="ALL"]
    z.update(task="ACT116-R2",G0="PASS",coverage=coverage,sample_mode="FROZEN_ROSTER_2026_BLIND_OOS",
       date_index=idx["day_index"][start:],full_code_index=t.codes.tolist(),stockboard_index=t.board.tolist(),
       historical_warm_start=idx["day_index"][0],date_index_and_method=ticket,canary=can,OS_guard=guard,
       R1_source_admission_parity=parity,
       input_GBBQ=ginfo,GBBQ_applied_counts=actions,physical_native=physical,G4_authenticated=packages,
       G0_coverage_audit=dict(G4_stock_date_decisions=decisions,A2_unresolved_symbol_date_reasons=unresolved,
          verified_lifecycle_non_opportunities=lifecycle,A2_buy_policy="NO_BUY_ON_GAP",
          A2_mature_and_censored_sensitivity="cells.*[].A2_worst_case"),
       source_metadata_date_proof=dict(words=idx["date_words"],bytes=4*sum(idx["date_words"].values()),
              G4_zip_metadata_bytes=12210,R2_canary_date_word_bytes=can["date_capability"]["date_word_bytes"],
              admitted_numeric_bytes_preopen=0),
       rank_sha256={a:N.digest(encode({d:[order.tolist(),score.tolist()] for d,(order,score) in hist.items()}))
                    for a,hist in plans.items()},
       breadth_counts=breadth_counts[:,start:].T.tolist(),temperature=temp[start:].tolist(),
       historical_ST_status=src.old.P.ST,V1=dict(before=lock["V1"],after=after),
       unmatured=dict(overlapping_40bp_cell_sum=sum(row["entered_unmatured_total"] for row in z["cells"]["40"]),
          ALL_40bp_across_arm_and_H=sum(row["entered_unmatured_total"] for row in all_40),
          ALL_40bp_target_beyond=sum(row["entered_target_beyond_cutoff"] for row in all_40),
          ALL_40bp_due_unsettled=sum(row["entered_due_unsettled"] for row in all_40),
          ALL_counting_key="arm, signal date, security, H; no TOP pools or 0bp re-count"),
       guards=dict(fits=0,orders_sent=0,production_allowed=False,buy_gate_updated=False,
         direct_latest_quote_bytes=0,post_Dec3_OHLCV_bytes=0,post_Dec3_GBBQ_numeric_bytes=0,
         qfq_input_bytes=0,overlapping_raw_rows=0,synthetic_market_bars=0,external_market_requests=0),
       dispatch_assertions=dict(RESEARCH_ONLY=True,PRODUCTION_ALLOWED=False,qfq_adjustment_input_bytes_read=0,
         post_20261203_bytes_read=0,same_day_buy_sell_count=z["same_day_buy_sell_count"],synthetic_bars=0,
         parameter_tuning_iterations=0,S_FIT=0,B_FIT=0,buy_gate_updated=False,orders_sent=False,research_panel_writes=0),
       fees={str(f):market.frozen.FEES[f] for f in ev.FEES},
       bootstrap=dict(B=ev.stats.DRAW,block_days=ev.stats.BLOCK,seed=ev.stats.SEED,FDR_slots_per_cost_pool=18),
       runtime=dict(workers=workers,seconds=round(time.monotonic()-started,3),
                    maxrss_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    z["receipt_rows_40bp"]=rep.rows(z)
    persist(src.CHECKPOINT,gzip.compress(encode(z),compresslevel=8,mtime=0))
    print("PREPACK_RECOVERY_FSYNCED",checksum(src.CHECKPOINT),flush=True)
    package(z)


def recover():
    _,_,_,_,lock,_=guarded("recover")
    ticket,_=authority(lock)
    token=json.loads(src.NONCE.read_bytes())
    z=json.loads(gzip.decompress(src.CHECKPOINT.read_bytes()))
    N.require(z["date_index_and_method"]==ticket and all(token.get(k)==v for k,v in ticket.items())
        and z["G0"]=="PASS" and z["coverage"]["roster"]==5256,"sealed recovery input custody")
    package(z)


def main():
    p=ArgumentParser()
    p.add_argument("phase",choices=("freeze","canary","formal","recover"))
    p.add_argument("--workers",type=int,default=10,choices=range(1,13))
    arg=p.parse_args()
    if arg.phase=="formal":
        formal(arg.workers)
    else:
        {"freeze":freeze,"canary":canary,"recover":recover}[arg.phase]()


if __name__=="__main__":
    main()
