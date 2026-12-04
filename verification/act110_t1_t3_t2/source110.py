"""Bind the ACT-110 study to the admitted ACT106 ranges and ACT109R code."""
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
VER = HERE.parent
RUN = HERE.parents[2]
OUT = RUN / "output"
SCOPE = RUN / "ACT110_SCOPE_FREEZE.json"
DISPATCH = OUT / "DISPATCH.md"
PROFILE = OUT / "ACT110_SCOPE.sb"
CANARY_PROFILE = OUT / "ACT110_CANARY_SCOPE.sb"
LOCK = OUT / "ACT110_PREOUTCOME_LOCK.json"
CANARY = OUT / "ACT110_CANARY.json"
GZ = OUT / (RUN.name + ".json.gz")
MD = OUT / (RUN.name + ".md")
PASS_SIGNAL = "ACT110_REVIEW_PASS"
sys.path.insert(0, str(VER / "act109r_full_a"))
import source109r as prior

native = prior.native
PINS = {**prior.PINS, "ACT109R": (
    "8628951487eff7b545e815c6349dd7bac5c8827e793ae123f54f3befe491d2d1",
    prior.ARCHIVE / "ACT109R_FULL_A_5256_FOUR_FAMILY_M405_M101_20261203/output/ACT109R_FULL_A_5256_FOUR_FAMILY_M405_M101_20261203.json.gz")}


def conf():
    d = json.loads(SCOPE.read_bytes())
    native.require((d["task"], d["base"], d["branch"], d["pass_signal"]) ==
        ("ACT-110", "11d2df6a68b6b537e0fb6cf16f741795b8dca14a", "codex/act110-t1-t3-t2", PASS_SIGNAL),
        "ACT110 scope drift")
    native.pinned(DISPATCH, d["dispatch_sha256"])
    for key in ("ACT106", "ACT107", "ACT109R"):
        row = d["pinned_outputs"][key]
        native.require((row["sha256"], Path(row["path"])) == PINS[key], "scope input " + key)
    return d


def source():
    return prior.universe()


def code():
    paths = [*HERE.glob("*.py"), HERE / "METHOD_FREEZE.md",
             *(VER / "act109r_full_a").glob("*.py")]
    return prior.code_manifest() | {
        str(p.relative_to(VER)): native.digest(p.read_bytes()) for p in sorted(paths)}


def profile(rows, contract, *, sample):
    target = CANARY_PROFILE if sample else PROFILE
    quote = lambda p: json.dumps(str(p), ensure_ascii=False)
    setup = prior.signed.CODE.shadow(prior.sandbox_profile, HERE=HERE, RUN=RUN, OUT=OUT,
        SCOPE=SCOPE, PROFILE=target, LOCK=LOCK, CANARY=CANARY, A_RESULT=GZ, FILES=(), ANCESTORS=(),
        source_paths=lambda: {k:(p,s) for k,(s,p) in PINS.items()})
    rules = setup(rows, contract).decode().splitlines()
    dirs = (*prior.FROZEN_DIRS, "act107_bear_wy", "act106_historical_universe", "act109r_full_a")
    allowed = [*(VER / n for n in dirs), DISPATCH, MD, PROFILE, CANARY_PROFILE,
               *(VER / n for n in code())]
    rules.extend(f"(allow file-read-data (literal {quote(p)}))" for p in allowed)
    rules.append(f"(allow file-write* (literal {quote(MD)}))")
    return ("\n".join(rules) + "\n").encode()


def guard(sample):
    check = prior.signed.CODE.shadow(prior.sandbox_guard, HERE=HERE, PROFILE=CANARY_PROFILE if sample else PROFILE)
    return check()


def receipt(contract):
    return dict(task="ACT-110", scope_sha=native.digest(SCOPE.read_bytes()),
        dispatch_sha=contract["dispatch_sha256"], source={k:s for k,(s,_) in PINS.items()},
        code=code(), v1=native.v1(contract),
        profiles={p.name:native.digest(p.read_bytes()) for p in (PROFILE,CANARY_PROFILE)})
