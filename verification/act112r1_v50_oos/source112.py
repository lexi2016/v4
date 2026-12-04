"""Freeze and admit only fixed native files and signed upstream metadata."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from zipfile import ZipFile

HERE=Path(__file__).resolve().parent
VER=HERE.parent
RUN=HERE.parents[2]
OUT=RUN/"output"
STEM="ACT112R1_V50_2024_2025_OOS_BLIND_TEST_20261204"
SCOPE=RUN/"ACT112R1_SCOPE_FREEZE.json"
LOCK=OUT/"ACT112R1_PREOPEN_LOCK.json"
INDEX=OUT/"ACT112R1_DATE_INDEX.json"
INDEX_HASH=OUT/"ACT112R1_DATE_INDEX.sha256"
CANARY=OUT/"ACT112R1_CANARY.json"
NONCE=OUT/"ACT112R1_FORMAL_CONSUMED.json"
RELEASE=OUT/"ACT112R1_FORMAL_RELEASE.json"
BINARY=OUT/(STEM+".json.gz")
REPORT=OUT/(STEM+".md")
RECOVERY=OUT/"ACT112R1_SEALED_RESULT.json"
START,CUT,WARM=20240102,20251231,20231229
SIDECARS=("DISPATCH.md","V50_HANDOFF_SECTION_25.md")
ROOTREF=Path("/Users/lexi/Desktop/待删除文件夹/ACT112_V50_OOS_20261204")
ORIGINAL=ROOTREF/"DISPATCH.md"
GIT_AUDIT=ROOTREF/"output/GIT_SYNC_AUDIT.json"
sys.path.insert(0,str(VER/"act111_kb43_p0"))
import source111 as previous

prior=previous.prior
native=prior.native
INPUT_INDEX=native.STEP/"INDEX_RECEIPT.json"
INPUT_INDEX_SHA="6117a3b07f2e894c5378788190f1fe3a5b7efc8ea83d7d11ed78f101e0f74454"
PARSER_CODE="code/act078_inputs.py"
CODES=("000001.SZ","300750.SZ","688981.SH","920000.BJ")
BAD=("qfq_adjustment_input", "research_panel_factor_cache", "qfq_factor_cache")
def detail_file(cost):
    return OUT/(STEM+f"_DETAIL_{cost}BP.json.gz")


ALLOWED_WRITES=(LOCK,INDEX,INDEX_HASH,CANARY,NONCE,BINARY,REPORT,RECOVERY,detail_file("0"),detail_file("40"))
RUNTIME=tuple({Path(sys.prefix).resolve(),Path(sys.base_prefix).resolve()})


def sha(x):
    return hashlib.sha256(x).hexdigest()


def scope():
    d=json.loads(SCOPE.read_bytes())
    native.require(d["task"]=="ACT-112R1" and d["native_cutoff"]==CUT and d["evaluation"]==[START,CUT]
                   and d["warmup_end"]==WARM and d["pass_signal"]=="ACT112R1_REVIEW_PASS", "scope drift")
    native.pinned(RUN/"DISPATCH.md",d["dispatch_sha256"])
    return d


def entries():
    values,dates,daily,_,l2=prior.universe()
    native.require(len(values)==5256,"full fixed inventory")
    return values,dates,daily,l2


def rep(values):
    chosen=[x for x in values if x["code"] in CODES]
    native.require(len(chosen)==len(CODES),"canary names absent")
    return chosen


def parser():
    bundle=native.STEP/"ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"
    body=native.pinned(bundle,native.PINS[bundle.name])
    from io import BytesIO
    with ZipFile(BytesIO(body)) as z:
        data=z.read(PARSER_CODE)
    k=native.kernel()
    cfg=sys.modules["act078_inputs"]
    native.require(Path(cfg.ROOT)==native.NATIVE,"native reader path drift")
    return data,k,Path(cfg.GBBQ)


def evidence(conf):
    refs=[SCOPE,ORIGINAL,GIT_AUDIT,INPUT_INDEX,*(RUN/x for x in SIDECARS)]
    pinned_refs={str(p):sha(p.read_bytes()) for p in refs}
    native.require(pinned_refs[str(INPUT_INDEX)]==INPUT_INDEX_SHA,"ACT078 receipt drift")
    return dict(task="ACT-112R1",source=previous.PINS["ACT106"][0],sidecars=pinned_refs,
        v1=native.v1(conf),code=previous.manifest() | {
            str(p.relative_to(VER)):sha(p.read_bytes())
            for p in sorted([*HERE.glob("*.py"),HERE/"METHOD_FREEZE.md"])},
        gbbq_index_receipt=pinned_refs[str(INPUT_INDEX)])


def paths(conf,day_names,gbbq):
    base=[HERE,VER,HERE.parents[1],RUN,OUT,SCOPE,ORIGINAL,GIT_AUDIT,INPUT_INDEX,RELEASE,
          *(profile_file(p) for p in ("index","canary","formal")),
          *(RUN/x for x in SIDECARS),*(Path(p) for p in conf["v1_paths"].values()),
          *(native.STEP/k for k in native.PINS),*(path for _,path in previous.PINS.values()),
          *(VER/k for k in (*prior.FROZEN_DIRS,"act106_historical_universe",
                          "act107_bear_wy","act109r_full_a","act110_t1_t3_t2",previous.HERE.name)),
          *(VER/k for k in evidence(conf)["code"]),*ALLOWED_WRITES]
    n=tuple(native.NATIVE/(c+".day") for c in day_names)
    return set(base) | (set() if gbbq is None else {gbbq}), n


def blocked_name(path):
    s=str(path)
    return any(k in s for k in BAD)


def audit_install(allowed,days,*,writes):
    """Python pre-open deny. Seatbelt separately restricts non-Python open."""
    read={p.resolve() for p in (*allowed,*days)}
    output={p.resolve() for p in writes}
    def hook(event,args):
        if event in ("socket.connect","socket.bind","os.system","os.exec","subprocess.Popen"):
            raise PermissionError("ACT112R1 guarded non-reader operation "+event)
        if event!="open" or isinstance(args[0],int):
            return
        name=Path(os.fsdecode(args[0]))
        if blocked_name(name):
            raise PermissionError("ACT112R1 forbidden source name")
        p=name.resolve()
        if blocked_name(p):
            raise PermissionError("ACT112R1 forbidden resolved source name")
        mode=args[2]
        write=bool(mode & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND))
        if write and p in output:
            return
        if not write and (p in read or p==Path("/dev/null") or
                any(p.is_relative_to(root) for root in RUNTIME) or
                p.is_relative_to(Path("/usr/share/zoneinfo")) or
                p.is_relative_to(Path("/private/var/db/timezone"))):
            return
        raise PermissionError("ACT112R1 path rejected before open: "+str(p))
    sys.addaudithook(hook)


def profile(conf,rows,gbbq,phase):
    allowed,day_paths=paths(conf,[e["code"] for e in rows],gbbq)
    quote=lambda s:json.dumps(str(s),ensure_ascii=False)
    parts=["(version 1)","(allow default)","(deny network*)","(deny file-write*)","(deny file-read-data)",
           '(allow file-read-data (literal "/"))']
    for base in ("/usr","/System","/Library/Apple","/private/etc","/private/var/db/dyld",
                 "/private/var/db/timezone","/dev","/bin",*RUNTIME):
        parts.append(f"(allow file-read-data (subpath {quote(base)}))")
    parts.extend(f"(allow file-read-data (literal {quote(p)}))" for p in sorted(allowed))
    grouping={}
    for file in day_paths:
        code,market,_=file.name.split(".")
        grouping.setdefault((market,code[:4]),[]).append(code[4:])
    import scope107
    for (market,prefix),suffix in sorted(grouping.items()):
        pat=scope107.compact_regex(sorted(suffix))
        native.require({f"{i:02}" for i in range(100) if re.fullmatch(pat,f"{i:02}")}==set(suffix),
                        "exact native filename selector")
        term=f"/{prefix}{pat}[.]{market}[.]day$"
        parts.append(f"(allow file-read-data (require-all (subpath {quote(native.NATIVE)}) (regex #{quote(term)})))")
    writes=phase_writes(phase)
    parts.extend(f"(allow file-write* (literal {quote(p)}))" for p in writes)
    return ("\n".join(parts)+"\n").encode()


def phase_writes(phase):
    return {"index":(INDEX,INDEX_HASH),"canary":(CANARY,), "formal":(NONCE,BINARY,REPORT,RECOVERY,detail_file("0"),detail_file("40"))}[phase]


def profile_file(phase):
    return OUT/f"ACT112R1_{phase.upper()}.sb"


def assert_sandbox(approved,gbbq,phase):
    import ctypes
    check=ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    check.restype=ctypes.c_int
    check.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
    def query(op,path=None):
        params=(ctypes.c_char_p(os.fsencode(path)),) if path is not None else ()
        return int(check(os.getpid(),op.encode(),1 if path is not None else 0,*params))
    prohibited=native.NATIVE.parents[1]/"qfq_adjustment_input.json"
    outside=HERE.parents[1]/".git"
    native.require(query("file-read-data",prohibited)==1 and query("file-read-data",outside)==1
        and query("file-read-data",approved)==0 and query("network-outbound")==1
        and query("file-write-data",approved)==1 and query("file-read-data",gbbq)==(1 if phase=="index" else 0),
        "Seatbelt path/phase probes failed")
    return dict(raw_allow=True,qfq_deny=True,outside_deny=True,market_write_deny=True,network_deny=True)


def verify_lock(conf):
    d=json.loads(LOCK.read_bytes())
    current=evidence(conf)
    native.require(all(current[k]==d[k] for k in current),"pre-open method or signed references changed")
    for p in ("index","canary","formal"):
        native.require(sha(profile_file(p).read_bytes())==d["profiles"][p],"profile SHA mismatch")
    return d
