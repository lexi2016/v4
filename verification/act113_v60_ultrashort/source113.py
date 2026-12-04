"""Pinned ACT-113 paths and per-phase read guard."""
from pathlib import Path
import json
import sys

HERE=Path(__file__).resolve().parent
VER=HERE.parent
RUN=HERE.parents[2]
OUT=RUN/"output"
STEM="ACT113_V60_ULTRASHORT_PURE_STOCK_PICKING_2019_2023_20261204"
START=20180102
EVAL=20190102
CUT=20231231
FLOORS={"MAIN":START,"GEM":START,"STAR":20190722,"BJ":20211115,"A_BOARD_UNRESOLVED":EVAL}
GZ=OUT/(STEM+".json.gz")
MD=OUT/(STEM+".md")
LOCK=OUT/"ACT113_PREOUTCOME_LOCK.json"
CANARY=OUT/"ACT113_CANARY.json"
INDEX=OUT/"ACT113_DATE_INDEX.json"
INDEX_SHA=OUT/"ACT113_DATE_INDEX.sha256"
FORMAL=OUT/"ACT113_FORMAL_STARTED.json"
DISPATCH=RUN/"DISPATCH.md"
SCOPE=RUN/"ACT113_SCOPE_FREEZE.md"
sys.path.insert(0,str(VER/"act112r1_v50_oos"))
import source112 as past
import bounded112

N=past.native
P=past.prior
USER="/Users/lexi"
BASE=Path(USER+"/Desktop/学习/v4_app/artifacts/ACT086_FROZEN_CONTRACT_20261201")
V1=dict(v1_paths={
    "contract":str(BASE/"ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json"),
    "recorder":USER+"/.codex/worktrees/act086-frozen-contract-20261201/verification/act086_frozen_contract/run_act086_forward_paper_recorder.py",
    "manifest":str(BASE/"ACT086_FORWARD_FREEZE.json")},
    v1_sha256_before={
    "contract":"901807c86a75f931c89783eaf1fa1bfbdefb6fa40d5873a908fbd12c7479b42c",
    "recorder":"b5a2fad5d7c21bd231afd9f93827b82076cefab2b827a5a5a84635c073cc663e",
    "manifest":"efa2c445a71202d9a21f5975446353ceafd1ca35c05d5363aa2f8ae77a24fdba"})
PINS={k:v for k,v in past.previous.PINS.items() if k!="ACT109R"}


def code_manifest():
    return past.previous.manifest() | {
        str(f.relative_to(VER)):N.digest(f.read_bytes())
        for d in ("act112r1_v50_oos","act111_kb43_p0",HERE.name)
        for f in sorted((VER/d).glob("*.py"))} | {
        str((HERE/"METHOD_FREEZE.md").relative_to(VER)):N.digest((HERE/"METHOD_FREEZE.md").read_bytes())}


def profile_file(phase):
    return OUT/f"ACT113_{phase.upper()}.sb"


def write_targets(phase):
    return {"index":(INDEX,INDEX_SHA), "canary":(CANARY,), "formal":(FORMAL,GZ,MD)}[phase]


def paths(rows,gbbq):
    paths=[HERE,VER,RUN,HERE.parents[1],OUT,LOCK,CANARY,INDEX,INDEX_SHA,FORMAL,GZ,MD,DISPATCH,SCOPE,
           *(profile_file(p) for p in ("index","canary","formal")),
           *(Path(x) for x in V1["v1_paths"].values()),past.INPUT_INDEX,
           *(N.STEP/x for x in N.PINS if not x.startswith("GBBQ_EFFECTIVE_EVENTS")),
           *(p for _,p in PINS.values()),
           *(VER/d for d in (*P.FROZEN_DIRS,"act106_historical_universe","act107_bear_wy",
                             "act109r_full_a","act110_t1_t3_t2","act112r1_v50_oos","act111_kb43_p0")),
           *(VER/f for f in code_manifest())]
    if gbbq is not None:
        paths.append(gbbq)
    return set(paths),tuple(N.NATIVE/(r["code"]+".day") for r in rows)


def profile(rows,gbbq,phase):
    import scope107
    import re
    paths_allowed,files=paths(rows,gbbq)
    quote=lambda x:json.dumps(str(x),ensure_ascii=False)
    rules=["(version 1)","(allow default)","(deny network*)","(deny file-write*)","(deny file-read-data)",
           '(allow file-read-data (literal "/"))']
    for base in ("/usr","/System","/Library/Apple","/private/etc","/private/var/db/dyld",
                 "/private/var/db/timezone","/dev","/bin",*past.RUNTIME):
        rules.append(f"(allow file-read-data (subpath {quote(base)}))")
    rules.extend(f"(allow file-read-data (literal {quote(p)}))" for p in sorted(paths_allowed))
    groups={}
    for file in files:
        code,market,_=file.name.split(".")
        groups.setdefault((market,code[:4]),[]).append(code[4:])
    for (market,prefix),suffix in sorted(groups.items()):
        pattern=scope107.compact_regex(sorted(suffix))
        N.require({f"{i:02}" for i in range(100) if re.fullmatch(pattern,f"{i:02}")}==set(suffix),
                  "inexact Seatbelt filename selection")
        regex=f"/{prefix}{pattern}[.]{market}[.]day$"
        rules.append(f"(allow file-read-data (require-all (subpath {quote(N.NATIVE)}) (regex #{quote(regex)})))")
    rules.extend(f"(allow file-write* (literal {quote(x)}))" for x in write_targets(phase))
    return ("\n".join(rules)+"\n").encode()


def setup():
    N.pinned(DISPATCH,"16a8277ac2b234e8d7e6500112ee8fe37d88ebb69c2c6d69b0be47da2db07b0d")
    rows,days,daily,l2=past.entries()
    return rows,days,daily,l2,past.parser()


def receipt():
    return dict(task="ACT-113",dispatch=N.digest(DISPATCH.read_bytes()),scope=N.digest(SCOPE.read_bytes()),
                code=code_manifest(),v1=N.v1(V1),
                sources={k:v[0] for k,v in PINS.items()},
                ACT078_receipt=N.digest(N.pinned(past.INPUT_INDEX,past.INPUT_INDEX_SHA)),
                sandbox={p:N.digest(profile_file(p).read_bytes()) for p in ("index","canary","formal")})


def phase_open(phase):
    refs,days,daily,l2,parser=setup()
    chosen=past.rep(refs) if phase=="canary" else refs
    code,k,gbbq=parser
    read,day=paths(chosen,None if phase=="index" else gbbq)
    guard=past.assert_sandbox(day[0],gbbq,phase)
    past.audit_install(read,day,writes=write_targets(phase))
    N.require(json.loads(LOCK.read_bytes())==receipt(),"locked process authority drift")
    return chosen,days,daily,l2,code,k,gbbq,read,day,guard
