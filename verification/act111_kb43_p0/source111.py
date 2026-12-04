"""Immutable ACT-111 scope, signed range envelope and reproducible OS guard."""
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
VER = HERE.parent
RUN = HERE.parents[2]
OUT = RUN / "output"
SCOPE = RUN / "ACT111_SCOPE_FREEZE.json"
LOCK = OUT / "ACT111_PREOUTCOME_LOCK.json"
CANARY = OUT / "ACT111_CANARY.json"
GZ = OUT / (RUN.name + ".json.gz")
MD = OUT / (RUN.name + ".md")
PASS_SIGNAL = "ACT111_REVIEW_PASS"
EVIDENCE = ("DISPATCH.md", "KB43_REFERENCE.md", "ACT109R_REFERENCE.md", "ACT110_REFERENCE.md")
sys.path.insert(0, str(VER / "act110_t1_t3_t2"))
import source110 as ancestor

prior = ancestor.prior
native = prior.native
PINS = ancestor.PINS


def contract():
    d = json.loads(SCOPE.read_bytes())
    native.require(d["task"] == "ACT-111" and d["pass_signal"] == PASS_SIGNAL
                   and Path(d["run"]) == RUN, "ACT111 scope identity")
    for name in EVIDENCE:
        native.pinned(RUN / name, d["document_text_sha256"][name])
    for name, pin in d["pinned_outputs"].items():
        native.require((pin["sha256"], Path(pin["path"])) == PINS[name], "source ID " + name)
    return d


def manifest():
    return ancestor.code() | {str(p.relative_to(VER)): native.digest(p.read_bytes())
                              for p in sorted([*HERE.glob("*.py"), HERE / "METHOD_FREEZE.md"])}


def profile_path(sample):
    return OUT / ("ACT111_CANARY_SCOPE.sb" if sample else "ACT111_SCOPE.sb")


def scope_profile(entries, conf, sample):
    profile = profile_path(sample)
    cfg = prior.signed.CODE.shadow(
        prior.sandbox_profile, HERE=HERE, RUN=RUN, OUT=OUT, SCOPE=SCOPE, PROFILE=profile,
        LOCK=LOCK, CANARY=CANARY, A_RESULT=GZ, FILES=(), ANCESTORS=(),
        source_paths=lambda: {k:(p,s) for k,(s,p) in PINS.items()})
    rules = cfg(entries, conf).decode().splitlines()
    quote = lambda p: json.dumps(str(p), ensure_ascii=False)
    dirs = (*prior.FROZEN_DIRS, "act106_historical_universe", "act107_bear_wy",
            "act109r_full_a", "act110_t1_t3_t2", HERE.name)
    readable = [*(VER / name for name in dirs), *(RUN / name for name in EVIDENCE),
                MD, profile_path(False), profile_path(True), *(VER / name for name in manifest())]
    rules.extend(f"(allow file-read-data (literal {quote(p)}))" for p in readable)
    rules.extend(f"(allow file-write* (literal {quote(p)}))" for p in (MD,))
    return ("\n".join(rules) + "\n").encode()


def guard(sample):
    return prior.signed.CODE.shadow(prior.sandbox_guard, HERE=HERE,
        PROFILE=profile_path(sample))()


def receipt(conf):
    return dict(task="ACT-111", scope_sha=native.digest(SCOPE.read_bytes()), code=manifest(),
                documents=conf["document_text_sha256"], v1=native.v1(conf),
                source={key:pair[0] for key,pair in PINS.items()},
                profiles={profile_path(s).name:native.digest(profile_path(s).read_bytes())
                          for s in (False, True)})
