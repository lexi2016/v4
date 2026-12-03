"""Authority and selected frozen ancestors for ACT-109R."""
from collections import Counter
import gzip
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
VER = HERE.parent
RUN = HERE.parents[2]
OUT = RUN / "output"
STEM = RUN.name
BASE = "6a578be2a4b2094b829e04d10b247b2579c1f4c3"
BRANCH = "codex/act109r-full-a-four-family"
PROFILE = OUT / "ACT109R_SCOPE.sb"
LOCK = OUT / "ACT109R_PREOUTCOME_LOCK.json"
CANARY = OUT / "ACT109R_CANARY.json"
SCOPE = RUN / "ACT109R_SCOPE_FREEZE.json"
DISPATCH = OUT / "DISPATCH.txt"
PASS_SIGNAL = "ACT109R_REVIEW_PASS"
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              buy_gate_updated=False, orders_sent=False)
# These directories provide the pre-existing formula and paper account import chain.
FROZEN_DIRS = tuple(sorted(p.name for p in VER.iterdir() if p.is_dir()
                   and re.fullmatch(r"act0(?:78|81|82|83|84|88|89|90|91|92|93|94|95|96|97|98|99)_.*", p.name)))
for d in ("act107_bear_wy", "act099_family_pullback", "act082_multi_tactic"):
    sys.path.insert(0, str(VER / d))
from scope107 import ACT106, ARCHIVE, BOARD_COUNTS, ST, a_manifest, native, sandbox_guard, sandbox_profile
import run_family as signed

STEM099 = "ACT099_FOUR_FAMILY_AND_PULLBACK_20261202"
STEM095 = "ACT095_RSI_V43_20261202"
PIN_107 = ("eb8bd9d5ef334e79e6d6097adcb6ea8dcc1870550feca263d0b8ceab5a471db0",
           ARCHIVE / "ACT107_FULL_A_HKC_BEAR_WY_F5_20261203/output/ACT107_FULL_A_HKC_BEAR_WY_F5_20261203.json.gz")
PINS = {
    "ACT106": ACT106,
    "ACT107": PIN_107,
    "ACT099": ("d0efbe02245c4f9be455055265a36f178f827e9a537112e69d1dd64014f5ebb2",
               ARCHIVE / STEM099 / "output" / (STEM099 + ".json")),
    "ACT095": ("2c785fb3f06edad0c0c8f8108469147b90f6282e3395ec956463f40d23530cac",
               ARCHIVE / STEM095 / "output" / (STEM095 + ".json")),
    "L2": ("02c848f76fb61216eb74acf6ca3ba1d00a26c7e38c3671cf1953a3bd500ddf0d",
           ARCHIVE / STEM099 / "output/ACT093_DOT_STATIC_L2.json"),
    "ACT078_INDEX": (native.PINS["NATIVE_PREFIX_INDEX.json"], native.STEP / "NATIVE_PREFIX_INDEX.json"),
}


def load(pair):
    checksum, path = pair
    blob = native.pinned(path, checksum)
    return json.loads(gzip.decompress(blob) if path.suffix == ".gz" else blob)


def contract():
    conf = json.loads(SCOPE.read_bytes())
    native.require((conf["base"], conf["branch"], conf["pass_signal"], conf["task"]) ==
                   (BASE, BRANCH, PASS_SIGNAL, "ACT-109R"), "scope identity")
    native.pinned(DISPATCH, conf["dispatch_sha256"])
    for key in ("ACT106", "ACT107"):
        node = conf["pinned_outputs"][key]
        native.require((node["sha256"], Path(node["path"])) == PINS[key], "scope source identity")
    return conf


def universe():
    rows, dates, daily = a_manifest()
    authority = load(PINS["ACT107"])
    physical = authority["physical_read"]
    native.require(authority["A_G0"] == "PASS" and authority["universe_size"] == 5256
                   and physical["rows"] == 5132938 and physical["bytes"] == 164254016
                   and physical["prohibited_2024_plus_bytes"] == physical["market_data_20261203_bytes_read"] == 0,
                   "ACT107 A lane prior bound")
    index = load(PINS["ACT078_INDEX"])
    old = {e["code"] for e in index["entries"] if e["status"] == "OK"
           and re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", e["code"])
           and not (e["code"].endswith(".SH") and e["code"].startswith(("688", "689")))}
    actual = {e["code"] for e in rows}
    native.require(len(old) == 4451 and old < actual and Counter(
        e["board"] for e in rows if e["code"] not in old) == {"STAR": 566, "BJ": 239},
        "4451 exact membership or incremental board identity")
    l2 = load(PINS["L2"])
    native.require(l2["schema"] == "DOT_STATIC_SYMBOL_L2_ONLY" and len(l2["map"]) == 5579,
                   "frozen historic industry capacity projection")
    return rows, dates, daily, old, {c:v for c,v in l2["map"].items() if c in actual}


def code_manifest():
    dirs = (*FROZEN_DIRS, "act106_historical_universe", "act107_bear_wy", HERE.name)
    return {str(p.relative_to(VER)): native.digest(p.read_bytes())
            for name in dirs for p in sorted((VER / name).glob("*.py"))} | {
                HERE.name + "/METHOD_FREEZE.md": native.digest((HERE / "METHOD_FREEZE.md").read_bytes())}


def phase_profile(rows, conf):
    import scope107
    quote = lambda p: json.dumps(str(p), ensure_ascii=False)
    # Same compact exact filename rules and fail-closed Seatbelt operations as ACT107.
    cfg = signed.CODE.shadow(sandbox_profile, HERE=HERE, RUN=RUN, OUT=OUT,
                             SCOPE=SCOPE, PROFILE=PROFILE, LOCK=LOCK, CANARY=CANARY,
                             A_RESULT=OUT / (STEM + ".json.gz"), FILES=(), ANCESTORS=(),
                             source_paths=lambda: {k:(p,s) for k,(s,p) in PINS.items()})
    rules = cfg(rows, conf).decode().splitlines()
    package_dirs = [VER / n for n in (*FROZEN_DIRS, "act107_bear_wy", "act106_historical_universe")]
    read = [*package_dirs, OUT / (STEM + ".md")]
    read += [VER / n for n in code_manifest()]
    rules.extend(f"(allow file-read-data (literal {quote(p)}))" for p in read)
    rules.append(f"(allow file-write* (literal {quote(OUT / (STEM + '.md'))}))")
    return ("\n".join(rules) + "\n").encode()


def guard():
    import scope107
    check = signed.CODE.shadow(sandbox_guard, HERE=HERE, PROFILE=PROFILE)
    return check()
