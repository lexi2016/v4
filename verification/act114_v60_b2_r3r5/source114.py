"""Exact ACT-113 market authority with isolated ACT-114 process paths."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
VER = HERE.parent
RUN = HERE.parents[2]
OUT = RUN / "output"
sys.path.insert(0, str(VER / "act113_v60_ultrashort"))
import source113 as old

N = old.N
past = old.past
STEM = "ACT114_V60_B2_PURIFY_AND_R3R5_COMPLEMENT_2019_2023_20261204"
DISPATCH = RUN / "DISPATCH.md"
DISPATCH_SHA = "c127b34747339dde210235e364effdae5bcc112002aa0c677bf4b0d6a19783f5"
SCOPE = RUN / "ACT114_SCOPE_FREEZE.md"
LOCK = OUT / "ACT114_METHOD_LOCK.json"
INDEX = OUT / "ACT114_DATE_INDEX.json"
INDEX_SHA = OUT / "ACT114_DATE_INDEX.sha256"
CANARY = OUT / "ACT114_CANARY.json"
NONCE = OUT / "ACT114_FORMAL_STARTED.json"
GZ = OUT / (STEM + ".json.gz")
MD = OUT / (STEM + ".md")
ANCHOR = Path("/Users/lexi/Desktop/待删除文件夹/ACT113_V60_ULTRASHORT_20261204/output") / (old.STEM + ".json.gz")
ANCHOR_SHA = "704aaa422db47cd833b1af9b4f5a5821a834d2f2ce2953d732df1acebfc98ec7"


def profile_path(phase):
    return OUT / f"ACT114_{phase.upper()}.sb"


def phase_writes(phase):
    return {"index": (INDEX, INDEX_SHA), "canary": (CANARY,), "formal": (NONCE, GZ, MD)}[phase]


def local_manifest():
    return {str(f.relative_to(VER)): N.digest(f.read_bytes())
            for f in sorted((*HERE.glob("*.py"), HERE / "METHOD_FREEZE.md"))}


def paths(rows, gbbq, phase):
    allowed, files = old.paths(rows, gbbq)
    retained = allowed - {old.LOCK, old.CANARY, old.INDEX, old.INDEX_SHA, old.FORMAL, old.GZ, old.MD, old.SCOPE,
                           *(old.profile_file(p) for p in ("index", "canary", "formal"))}
    retained.update({HERE, DISPATCH, SCOPE, LOCK, INDEX, INDEX_SHA, CANARY, NONCE, GZ, MD,
                     *(VER / f for f in local_manifest()),
                     *(profile_path(p) for p in ("index", "canary", "formal"))})
    if phase == "formal":
        retained.add(ANCHOR)
    return retained, files


def profile(rows, gbbq, phase):
    # Reuse the proven exact radix selector and runtime profile. Replace only the
    # phase-specific old literals after the market selector has been built.
    allowed, _ = paths(rows, gbbq, phase)
    old_allowed, _ = old.paths(rows, gbbq)
    q = lambda p: json.dumps(str(p), ensure_ascii=False)
    policy = old.profile(rows, gbbq, phase).decode().splitlines()
    remove = {f"(allow file-read-data (literal {q(p)}))" for p in old_allowed - allowed}
    remove.update(f"(allow file-write* (literal {q(p)}))" for p in old.write_targets(phase))
    N.require(remove <= set(policy), "old profile exception drift")
    policy = [line for line in policy if line not in remove]
    policy.extend(f"(allow file-read-data (literal {q(p)}))" for p in sorted(allowed - old_allowed))
    policy.extend(f"(allow file-write* (literal {q(p)}))" for p in phase_writes(phase))
    return ("\n".join(policy) + "\n").encode()


def refs():
    N.pinned(DISPATCH, DISPATCH_SHA)
    rows, dates, _, l2 = past.entries()
    return rows, dates, l2, past.parser()


def receipt():
    return dict(task="ACT-114", dispatch_sha256=DISPATCH_SHA, scope_sha256=N.digest(SCOPE.read_bytes()),
                original_code=old.code_manifest(), local_code=local_manifest(), V1=N.v1(old.V1),
                sources={k:v[0] for k,v in old.PINS.items()},
                ACT078_receipt=N.digest(N.pinned(past.INPUT_INDEX, past.INPUT_INDEX_SHA)),
                ACT113_gzip_sha256=ANCHOR_SHA,
                sandbox={p: N.digest(profile_path(p).read_bytes()) for p in ("index", "canary", "formal")})


def phase_open(phase):
    rows, dates, l2, (code, kernel, gbbq) = refs()
    use = past.rep(rows) if phase == "canary" else rows
    allowed, files = paths(use, None if phase == "index" else gbbq, phase)
    guard = past.assert_sandbox(files[0], gbbq, phase)
    past.audit_install(allowed, files, writes=phase_writes(phase))
    N.require(receipt() == json.loads(LOCK.read_bytes()), "pre-market authority drift")
    return use, dates, l2, code, kernel, gbbq, allowed, files, guard
