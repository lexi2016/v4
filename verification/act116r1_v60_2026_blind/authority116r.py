"""Preflight source selection and strictly date-word-only index."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from struct import Struct
import json
import os
import re
import sys

HERE=Path(__file__).resolve().parent
VER=HERE.parent
RUN=HERE.parents[2]
OUT=RUN/"output"
sys.path.insert(0,str(VER/"act115_v60_b2_entry"))
import source115 as prev

old=prev.old
N=old.N
CUT=20261203
EVAL=20260105
HIST_TAIL=20261019
DISPATCH=RUN/"DISPATCH.md"
SCOPE=RUN/"ACT116R2_SCOPE_FREEZE.md"
PRIOR=Path("/Users/lexi/Desktop/待删除文件夹/ACT116_V60_2026_BLIND_OOS_20261204/output")
R1=PRIOR.parent.parent/"ACT116R1_V60_2026_BLIND_OOS_20261204/output"
R1_ADMISSION=R1/"ACT116R1_SEALED_SOURCE_ADMISSION.json"
R1_ADMISSION_SHA="184efebeac8541ad563a8b0d7afafc53572c7d65c7540938e8bf3c76309e8c2f"
R1_PROFILE=R1/"ACT116R1_FORMAL.sb"
R1_PROFILE_SHA="01b2806abd3a15d7f2ef7c3cdf7a1c9044ba7f9f25b2374c20ac9be5ed801951"
PROOFS={
    "ACT116_NATIVE_DATES_CANDIDATE.json":"11f8fe5f7db423dda9de892dea35653f04e60fe540b2bada21f4da40673bfaa6",
    "ACT116_MISSING_DEC3_CAS_DATE_WITNESS.json":"31e4953d96724cf02617886a88c94fdddf3ccd647a9f561cf7e8f0c14b9e955f",
}
STATE=Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state")
OWNER=N.NATIVE.parent.parent
CAS=OWNER/"native_daily_history"
G4ROOT=STATE/"research_panel_daily/receipts/a_sync_authority/official_daily"
GBROOT=OWNER/"official_gbbq"
GB_RECEIPT=GBROOT/"capture_receipts/c0e8bb1b25afd31ad3bc4ed98bdf739089a0d3ced9e4a7823a023e3928abf90a.json"
GB_RECEIPT_SHA="78d0d2046b27d8e642ecf72550f1c6269c6dbdbd316f24726a6f91a0bee2e117"
GB_SHA="5902474b47f2c4af6774492ec3b8ae7b83a321382a6c9ca3443a2d59cd930e1b"
GB_ID=[16777229,92302299,6043807,1796212701856867029]
GB_RAW=GBROOT/(GB_SHA+".gbbq")
PRODUCER=Path("/Users/lexi/Library/Application Support/com.lexi.v4.local/candidates/act032r-802104c1e-20261204/v4-r2-20261201-workbench-perfect-pattern-scheduler-r1/app")
G4_CODE=PRODUCER/"ops/_a_share_daily_sync_parts/official_daily_package.py"
LIFE=PRODUCER/"ops/a_share_lifecycle_notes.json"
POLICY=PRODUCER/"contracts/a_share_daily_source_policy.json"
OLD113=Path("/Users/lexi/Desktop/待删除文件夹/ACT113_V60_ULTRASHORT_20261204/output/ACT113_DATE_INDEX.json")
OLD113_SHA="c1d664461e7e7684b6857f9dfab249d9e1105879adffa85d814924db9a45623d"
INDEX=OUT/"ACT116R2_DATES_INDEX.json"
LOCK=OUT/"ACT116R2_METHOD_LOCK.json"
CANARY=OUT/"ACT116R2_SYNTHETIC_CANARY.json"
PROFILE=OUT/"ACT116R2_FORMAL.sb"
R1_DENY=OUT/"ACT116R2_R1_DENIED_POLICY_PROOF.json"
RELEASE=RUN/"ACT116R2_FORMAL_RELEASE.json"
NONCE=OUT/"ACT116R2_FORMAL_STARTED.json"
CHECKPOINT=OUT/"ACT116R2_SEALED_RECOVERY.json.gz"
ADMISSION=OUT/"ACT116R2_SEALED_SOURCE_ADMISSION.json"
STEM="ACT116_R2_V60_2026_BLIND_OOS_VALIDATION_20261204"
GZ=OUT/(STEM+".json.gz")
MD=OUT/(STEM+".md")
WRITES=(NONCE,ADMISSION,CHECKPOINT,GZ,MD)
DATE=Struct("<I")


def identity(path):
    return N.identity(path.stat())


def checked(path,stamp=None):
    N.require(path.is_absolute() and path.resolve()==path,"source alias")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    actual=N.identity(os.fstat(fd))
    if stamp is not None and actual!=stamp:
        os.close(fd)
        raise ValueError(f"source identity drift {path.name}")
    return fd,actual


def checked_close(fd,stamp):
    actual=N.identity(os.fstat(fd))
    os.close(fd)
    N.require(actual==stamp,"source changed during bounded read")


def prior_sources():
    src={f:json.loads(N.pinned(PRIOR/f,sha)) for f,sha in PROOFS.items()}
    return src["ACT116_NATIVE_DATES_CANDIDATE.json"],src["ACT116_MISSING_DEC3_CAS_DATE_WITNESS.json"]


def cas_receipt(src,code):
    p=Path(src["path"])
    m=re.fullmatch(re.escape(code)+r"\.([a-f0-9]{64})\.day",p.name)
    N.require(p.parent==CAS and m is not None,"CAS owner and literal code")
    receipt=p.with_suffix(".receipt.json")
    if src.get("receipt_identity") is not None:
        N.require(identity(receipt)==src["receipt_identity"],"CAS receipt identity drift")
    payload=receipt.read_bytes()
    rule=json.loads(payload)
    N.require(set(rule)=={"policy","frozen_native","current_native","added_dates"} and
      rule["policy"]=="FROZEN_NATIVE_WHOLE_ROW_THEN_DAILY_MISSING_KEYS_V1","CAS whole-row lineage")
    sym,market=code.split(".")
    want=STATE/"research_panel_daily/tdx/vipdoc"/market.lower()/"lday"/(market.lower()+sym+".day")
    native=rule["current_native"]
    N.require(Path(native["path"])==want and re.fullmatch("[0-9a-f]{64}",native["sha256"]) is not None
           and rule["added_dates"]==sorted(set(rule["added_dates"])) and all(d<=CUT for d in rule["added_dates"]),
           "CAS source and admitted dates")
    leaf=rule["frozen_native"]
    leaf_proof=None
    if leaf is not None:
        orig=leaf["original_ref"]
        source=Path(leaf["path"])
        stem=Path(orig["path"]).name
        expected_prefix=Path("/Users/lexi/Desktop/学习/因子工厂/research/a_share_v194_full_history_20261024")
        recovered=expected_prefix.parent/"a_share_local_panel_completion_20261024/residual_recovery_r1"
        original_owned=(source.is_relative_to(expected_prefix) and stem.startswith(code+"."))
        suffix=market.lower()+sym+".day"
        restored_owned=source.is_relative_to(recovered) and source.name==suffix and any(
            re.search(r"(^|_)"+sym+r"($|[._])",part) for part in source.parts[:-1])
        repair=expected_prefix.parents[2]/"agents调试/Z哥方法论/top200_yesterday_20261110/source_gap_repair_r3/direct_update/301314_existing_history_binding"
        other_bound=code=="301314.SZ" and source.parent==repair and re.fullmatch(r"301314\.[a-f0-9]{64}\.day",stem)

        N.require(leaf["source_role"]=="native" and orig["kind"]=="day_bytes" and orig["name"]=="native" and
                  source==Path(orig["path"]) and (original_owned or restored_owned or other_bound) and
                  source.resolve()==source and identity(source)[2]==orig["bytes"] and
                  leaf["sha256"]==orig["sha256"] and re.fullmatch("[a-f0-9]{64}",leaf["sha256"]) is not None,
                  "CAS V194 original leaf role/code/SHA provenance")
        leaf_proof=dict(path=str(source),sha256=leaf["sha256"],identity=identity(source))
    return dict(path=str(receipt),sha256=N.digest(payload),source_full_sha256=m[1],
                added_dates=rule["added_dates"],immutable_source_snapshot=True,frozen_native=leaf_proof)


G4_META=RUN/"G4DAY_ARCHIVE_METADATA.json"
G4_META_SHA="0eebf6dfe117fbf3da09770e54a7bddeb8204723b0b3e4c1a808020a72296404"


def g4_refs(days):
    proof=json.loads(N.pinned(G4_META,G4_META_SHA))
    N.require(proof["zip_member_payload_bytes_read"]==0 and proof["zip_metadata_bytes_total"]==12210
              and [r["target_date"] for r in proof["packages"]]==[d for d in days if HIST_TAIL<d<=CUT],
              "G4 pre-open package/date authority")
    output={}
    for r in proof["packages"]:
        d=r["target_date"]
        p=Path(r["descriptor"])
        q=json.loads(N.pinned(p,r["descriptor_sha256"]))
        package=Path(r["package"]["path"])
        want={f"{m}{str(d)[2:]}.{s}" for m in ("bj","sh","sz") for s in ("cod","md1")}
        N.require(p==G4ROOT/str(d)/"input.json" and q["schema_version"]=="a_sync_official_daily_input.v1"
           and q["source_kind"]=="TDX_OFFICIAL_G4DAY" and q["source_url"]==f"https://www.tdx.com.cn/products/data/data/g4day/{d}.zip"
           and int(q["target_date"])==d and int(q["previous_session"])==days[days.index(d)-1]
           and q["package"]==r["package"] and package.parent==p.parent/"packages"
           and package.resolve()==package and identity(package)==r["package_identity"]
           and len(r["zip_members"])==6 and set(r["zip_members"])==want,"G4 immutable owner descriptor")
        output[str(d)]=r
    return output


def span(path,stamp,low,high,word_tally):
    fd,st=checked(path,stamp)
    count=st[2]//32
    memo={}
    def word(i):
        N.require(0<=i<count,"native date offset")
        if i not in memo:
            value=os.pread(fd,4,32*i)
            N.require(len(value)==4,"short .day date word")
            memo[i]=DATE.unpack(value)[0]
            word_tally["date_words"]+=1
            if memo[i]>CUT:
                word_tally["post_cutoff_date_words"]+=1
        return memo[i]
    def index(threshold):
        i,j=0,count
        while i<j:
            m=(i+j)//2
            if word(m)<threshold:
                i=m+1
            else:
                j=m
        return i
    try:
        N.require(count>0 and count*32==st[2],"native record size")
        lo=index(low)
        hi=index(high+1)
        keys=[]
        h=sha256()
        previous=word(lo-1) if lo else None
        after=word(hi) if hi<count else None
        if lo>=hi:
            return None,keys
        N.require((previous is None or previous<low) and (after is None or after>high),"native boundary words")
        last=0
        for i in range(lo,hi):
            date=word(i)
            N.require(low<=date<=high and date>last,"nonmonotone or forbidden .day date word")
            keys.append(date)
            h.update(DATE.pack(date))
            last=date
        return dict(path=str(path),identity=st,lo=lo,hi=hi,first=keys[0],last=keys[-1],
                    before=previous,after=after,date_sha256=h.hexdigest()),keys
    finally:
        checked_close(fd,st)


def lifecycle():
    p=json.loads(N.pinned(POLICY,"2c883e0373400fb302bdba4197d23abae4e79f0127e2c1087a8eeee0d983aef0"))
    facts=json.loads(N.pinned(LIFE,"7403a9954d9ae915dcb99cbba03a5dd19d6b85152396c5ff0634e286cdd9357b"))
    return {r["ts_code"]:r for r in facts["verified_delistings"]+p["verified_delisting_additions"]}


def bind(workers):
    proof,missing=prior_sources()
    signed,dates,_,_=old.past.entries()
    full={r["code"]:r for r in signed}
    earlier={r["symbol"]:r["latest"][0] for r in missing if r["latest"] and r["latest"][0]["full_last"]>HIST_TAIL}
    life=lifecycle()
    old_index=json.loads(N.pinned(OLD113,OLD113_SHA))
    old_days=old_index["day_index"]
    fixed_tail=proof["old_clock"]+proof["new_tail_clock"]
    def one(w):
        code=w["code"]
        ref=full[code]
        ow=w["old_probe"]
        N.require(ow["identity"]==ref["identity"] and Path(ow["path"])==N.NATIVE/(code+".day"),"signed prefix alignment")
        primary=w["raw_cas"]
        ca=primary or earlier.get(code)
        board=ref["board"]
        floor=old.FLOORS[board]
        cap=min(HIST_TAIL,ca["full_first"]-1) if ca else HIST_TAIL
        tally=Counter()
        signed_span,dates1=span(Path(ow["path"]),ow["identity"],floor,cap,tally)
        spans=[]
        if signed_span:
            signed_span.update(source="SIGNED_ACT078",legal_high=cap)
            a,b=ref["start_row_inclusive"],ref["end_row_exclusive"]
            if signed_span["lo"]<=a and b<=signed_span["hi"]:
                signed_span.update(historical_signed_rows=[a,b],historical_signed_digest=ref["subrange_sha256"])
            spans.append(signed_span)
        dates2=[]
        if ca:
            receipt=cas_receipt(ca,code)
            chosen,dates2=span(Path(ca["path"]),ca["identity"],floor,CUT,tally)
            N.require(chosen is not None and chosen["last"]==ca["full_last"] and
                      (not dates1 or dates1[-1]<dates2[0]),"nonoverlap CAS dated source")
            N.require(set(receipt["added_dates"]).issubset(set(dates2)) and
                      (receipt["frozen_native"] is not None or set(receipt["added_dates"])==set(dates2)),
                      "whole-row added or all-current date mismatch")
            chosen.update(source="CAS_DEC3" if primary else "CAS_EARLIER",legal_high=CUT,receipt=receipt)
            spans.append(chosen)
        d=dates1+dates2
        N.require(bool(d),"empty signed/native stock source")
        stated=life.get(code)
        stop=int(stated.get("last_trading_date") or stated["delisting_effective_date"]) if stated else CUT
        if stated and not stated.get("last_trading_date"):
            stop-=1
        candidate=[x for x in fixed_tail if max(HIST_TAIL,d[-1])<x<=stop] if primary is None else []
        return dict(code=code,board=board,first=d[0],native_last=d[-1],spans=spans,source_days=d,
                    gap_expected_end=stop,verified_lifecycle=stated,g4_tail_expected=candidate,date_words=dict(tally))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows=list(pool.map(one,proof["entries"]))
    observed=sorted({d for r in rows for d in r["source_days"]})
    days=sorted(set(observed)|set(fixed_tail))
    N.require([d for d in days if d<=20231229]==old_days and [d for d in days if d>=20250102]==fixed_tail and
              days[-5:]==[20261127,20261130,20261201,20261202,20261203],"inherited/2026 exchange clocks differ")
    require_2024(days)
    g4=g4_refs(days)
    ds=set(days)
    for r in rows:
        d=r.pop("source_days")
        N.require(set(d)<=ds,"off-clock native word")
        seen=set(d)
        r["absent_2026"]=[x for x in days if EVAL<=x<=r["gap_expected_end"] and x not in seen]
    tally=Counter()
    for r in rows:
        tally.update(r["date_words"])
    return dict(rows=rows,day_index=days,g4=g4,proof_status="PREOPEN_DATE_AND_PACKAGE_METADATA_ONLY",
                date_words=dict(tally),source_metadata_sha256=PROOFS,
                source_snapshots=dict(CAS_DEC3=sum(any(v["source"]=="CAS_DEC3" for v in r["spans"]) for r in rows),
                                      CAS_EARLIER=sum(any(v["source"]=="CAS_EARLIER" for v in r["spans"]) for r in rows),
                                      count=len(rows)))

def require_2024(days):
    d24=[d for d in days if 20240101<=d<=20241231]
    N.require(len(d24)==242 and N.digest(json.dumps(d24,separators=(",",":")).encode())==
                  "cb7b3ebdd9adb090b2eed51d345d7146228fa136fe062fbcd8b938dc7c1f264f",
              "ACT112R1 date-only 2024 clock mismatch")


def rebind(index):
    """Strengthen existing complete date-word proof using metadata only."""
    require_2024(index["day_index"])
    assert index["g4"]==g4_refs(index["day_index"])
    for row in index["rows"]:
        for segment in row["spans"]:
            r=segment.get("receipt")
            if r is not None:
                stronger=cas_receipt(segment,row["code"])
                N.require(all(stronger[k]==v for k,v in r.items()),"prior header proof owner lineage drift")
                if stronger["frozen_native"] is None:
                    N.require(len(stronger["added_dates"])==segment["hi"]-segment["lo"],"all-current date count")
                segment["receipt"]=stronger
    return index
