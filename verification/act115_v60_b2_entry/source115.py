"""ACT115 phase isolation atop the frozen signed native source."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
VER = HERE.parent
RUN = HERE.parents[2]
OUT = RUN / "output"
sys.path.insert(0,str(VER/"act114_v60_b2_r3r5"))
import source114 as back

old = back.old
N = back.N
past = back.past
DISPATCH = RUN/"DISPATCH.md"
DISPATCH_SHA = "df5443f2c4b7bd229a809793e871a40a83d305ba0470490aa61bd70ee1e327bd"
SCOPE = RUN/"ACT115_SCOPE_FREEZE.md"
PANEL = RUN/"RESEARCH_PANEL_SCHEMA_AUDIT.json"
PANEL_SHA = "cf6c6b0caa5c920ffcc3ed578565d34d5f6141869d72f99a110d2ccf8da5e5db"
LOCK = OUT/"ACT115_METHOD_LOCK.json"
INDEX = OUT/"ACT115_DATE_INDEX.json"
INDEX_SHA = OUT/"ACT115_DATE_INDEX.sha256"
CANARY = OUT/"ACT115_CANARY.json"
NONCE = OUT/"ACT115_FORMAL_STARTED.json"
STEM = "ACT115_V60_B2_ENTRY_FILTER_AND_ABLATION_2019_2023_20261204"
GZ = OUT/(STEM+".json.gz")
MD = OUT/(STEM+".md")
ANCHOR = Path("/Users/lexi/Desktop/待删除文件夹/ACT114_V60_B2_R3R5_20261204/output")/(back.STEM+".json.gz")
ANCHOR_SHA = "64ec2c4bf6c55118a04e9b566e22c61a456fccf1d22736a78ed45781f32590d5"


def phase_writes(phase):
    return {"index":(INDEX,INDEX_SHA),"canary":(CANARY,),"formal":(NONCE,GZ,MD)}[phase]


def profile_path(phase):
    return OUT/f"ACT115_{phase.upper()}.sb"


def local_manifest():
    return {str(f.relative_to(VER)):N.digest(f.read_bytes())
            for f in sorted((*HERE.glob("*.py"),HERE/"METHOD_FREEZE.md"))}


def paths(rows, gbbq, phase):
    allow, files = back.paths(rows,gbbq,phase)
    allow.difference_update({back.SCOPE,back.LOCK,back.INDEX,back.INDEX_SHA,back.CANARY,back.NONCE,back.GZ,back.MD,
                             back.ANCHOR,*(back.profile_path(p) for p in ("index","canary","formal"))})
    allow.update({HERE,DISPATCH,SCOPE,PANEL,LOCK,INDEX,INDEX_SHA,CANARY,NONCE,GZ,MD,
                  *(VER/f for f in local_manifest()),
                  *(profile_path(p) for p in ("index","canary","formal"))})
    if phase=="formal":
        allow.add(ANCHOR)
    return allow, files


def profile(rows,gbbq,phase):
    inherited,_=back.paths(rows,gbbq,phase)
    allow,_=paths(rows,gbbq,phase)
    q=lambda p:json.dumps(str(p),ensure_ascii=False)
    policy=back.profile(rows,gbbq,phase).decode().splitlines()
    remove={f"(allow file-read-data (literal {q(p)}))" for p in inherited-allow}
    remove.update(f"(allow file-write* (literal {q(p)}))" for p in back.phase_writes(phase))
    N.require(remove<=set(policy),"prior guarded phase changed")
    policy=[r for r in policy if r not in remove]
    policy.extend(f"(allow file-read-data (literal {q(p)}))" for p in sorted(allow-inherited))
    policy.extend(f"(allow file-write* (literal {q(p)}))" for p in phase_writes(phase))
    return ("\n".join(policy)+"\n").encode()


def refs():
    N.pinned(DISPATCH,DISPATCH_SHA)
    rows,days,_,l2=past.entries()
    return rows,days,l2,past.parser()


def receipt():
    return dict(task="ACT-115", dispatch_sha256=DISPATCH_SHA, scope_sha256=N.digest(SCOPE.read_bytes()),
                original_ACT113_code=old.code_manifest(), original_ACT114_code=back.local_manifest(),
                local_code=local_manifest(), panel_audit_sha256=N.digest(N.pinned(PANEL,PANEL_SHA)), V1=N.v1(old.V1),
                sources={k:v[0] for k,v in old.PINS.items()},
                ACT078_receipt=N.digest(N.pinned(past.INPUT_INDEX,past.INPUT_INDEX_SHA)),
                ACT114_gzip_sha256=ANCHOR_SHA,
                sandbox={p:N.digest(profile_path(p).read_bytes()) for p in ("index","canary","formal")})


def phase_open(phase):
    rows,days,l2,(code,k,gbbq)=refs()
    use=past.rep(rows) if phase=="canary" else rows
    allowed,files=paths(use,None if phase=="index" else gbbq,phase)
    guard=past.assert_sandbox(files[0],gbbq,phase)
    past.audit_install(allowed,files,writes=phase_writes(phase))
    N.require(receipt()==json.loads(LOCK.read_bytes()),"pre-market authority drift")
    return use,days,l2,code,k,gbbq,allowed,files,guard
