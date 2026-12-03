"""Signed historical admission and process-level file isolation."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import gzip
import json
import os
import re
import socket
import sys

HERE = Path(__file__).resolve().parent
RUN = HERE.parents[2]
OUT = RUN / "output"
METHOD = HERE / "METHOD_FREEZE.md"
METHOD_SHA = "191de61876da93bd73a9ada585ee542f37da76b1eb853557cf6c787be13a8924"
FREEZE = RUN / "ACT104R1_SCOPE_FREEZE.json"
DISPATCH = OUT / "DISPATCH.txt"
LIMIT = 20231229
BUDGET = 416898976
STEM = "ACT104R1_TYPE4_UNLABELED_HIST_PROTOTYPE_20261203"
ART = Path("/Users/lexi/Desktop/学习/v4_app/artifacts")
ARCHIVE = Path("/Users/lexi/Desktop/待删除文件夹")
NATIVE = (Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据/runtime/cache")
          / "data_layer_daily_formula_increment_update_v1/native_archive_members"
          / "a56c962378a5d3dd86a90186cc830ee6c8fd968557ce6eddeb310d203c5ff3c0")
STEP = ART / "ACT078_STEP1B_20261129/full"
STEP_PACK = STEP / "ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"
INDEX = STEP / "NATIVE_PREFIX_INDEX.json"
V1_SCOPE_SHA = "264a11bc3aabc66f3e0521d89daf8a9e8f70b36dacd70d2f5efefbc2904407ad"
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              buy_gate_updated=False, orders_sent=False)
CODE_RE = re.compile(r"[0-9]{6}\.(?:SH|SZ)")

sys.path.insert(0, str(HERE.parent / "act103_frozen_flag_coverage"))
import run_coverage as A103
from bound_data import bind_sources, module_refs
from golden import board
from partition102 import require

A102 = A103.OLD
A101 = A103.PRE
A100 = A103.P
A099 = A100.OLD
EVO = A103.RSI.old.prior

PROJECTION = A103.RSI.old.ARCHIVE / EVO.PROJECTION
HISTORICAL = (STEP_PACK, INDEX, STEP / "GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json",
              ART / "ACT081_IS_OUTCOME_20261130.Ho1ibiXR/ACT081_IS_OUTCOME_EVALUATION_PACK_20261130.zip",
              ART / "ACT082_MULTI_TACTIC_20261130.e3BUPBcT/ACT082_MULTI_TACTIC_PERCENTILE_BACKTEST_PACK_20261130.zip",
              ART / "ACT082_MULTI_TACTIC_20261130.e3BUPBcT/STAGE_A_FEATURES.zip",
              ART / "ACT083_GOLDEN_PORTFOLIO_20261201.ZYdBOoer/ACT083_GOLDEN_PORTFOLIO_BACKTEST_AND_RADAR_PACK_20261201.zip",
              ART / "ACT083_GOLDEN_PORTFOLIO_20261201.ZYdBOoer/STAGE_A_FEATURES.zip",
              *(ART / "ACT084_REFINED_MODE_ACCOUNT_20261201.S3kE26jJ" / f for f in
                ("X_FREEZE.json", "METHOD_FREEZE.json", "Y_IMPLEMENTATION_FREEZE.json", "FROZEN_SIGNAL_INPUTS.zip")))
PINS = {
    "ACT099": (*A100.BINDINGS[A100.A99], A100.A99, A100.DRIVE[A100.A99]),
    "ACT100": (*A101.BINDINGS[A101.A100], A101.A100, A101.DRIVE[A101.A100]),
    "ACT101": (*A102.BINDINGS[A102.A101], A102.A101, A102.DRIVE[A102.A101]),
    "ACT102": (*A103.BINDINGS[A103.A102], A103.A102, A103.DRIVE[A103.A102]),
    "ACT103": (ARCHIVE / A103.STEM / "output",
               "fd9f19a45ef831330dae649fcc79fde5f1de1c1e1f3e6a578cbd6cf839fd8e32", 2553669,
               A103.STEM + ".json.gz", "1FiG5O6Bj5Sr3cVZ3ki6Xf4Y9u6iqw_YW"),
}
STEP_SHA = "46c0c012694d847d734adbe924a87317d987f4d0098830b7d506c3b4b7a01966"


def digest(path):
    with path.open("rb") as f:
        return sha256(f.read()).hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        f.write("\n")


def contract():
    f = read_json(FREEZE)
    require(f["task"] == "ACT-104R1" and f["pass_signal"] == "ACT104R1_REVIEW_PASS"
            and f["dispatch"]["sha256"] == V1_SCOPE_SHA and digest(DISPATCH) == V1_SCOPE_SHA
            and digest(METHOD) == METHOD_SHA, "frozen dispatch/method identity changed")
    return f


def v1_hashes(f):
    actual = {k: digest(Path(v)) for k, v in f["v1_paths"].items()}
    require(actual == f["v1_sha256_before"], "protected ACT086 V1 bytes changed")
    return actual


def expected_codes():
    require(digest(STEP_PACK) == STEP_SHA, "Step 1B archive SHA")
    with ZipFile(STEP_PACK) as z:
        meta = json.loads(z.read("ACT078_STEP1B_MANIFEST.json"))
    require(digest(INDEX) == meta["input_pins"]["ordered_native_prefix_index_summed_SHA256"], "native index SHA")
    idx = read_json(INDEX)
    keep = [e for e in idx["entries"] if e["status"] == "OK" and CODE_RE.fullmatch(e["code"]) and board(e["code"]) != "STAR"]
    require(len(keep) == len({e["code"] for e in keep}) == 4451
            and sum(e["valid_prefix_bytes"] for e in keep) == BUDGET
            and all(0 < e["valid_prefix_bytes"] == 32 * e["legal_records"] and e["last_legal_date"] <= LIMIT for e in keep)
            and max(e["last_legal_date"] for e in keep) == LIMIT, "4451 native prefix whitelist changed")
    return [e["code"] for e in keep]


def sandbox(phase, codes=()):
    f = contract()
    named = [FREEZE, DISPATCH, METHOD]
    if phase in ("prepare", "seal"):
        named.extend(Path(p) for p in f["v1_paths"].values())
    if phase == "prepare":
        named.extend((STEP_PACK, INDEX))
    if phase in ("canary", "full"):
        named.extend(HISTORICAL)
        named.extend((PROJECTION, *(p / name for p, _, _, name, _ in PINS.values())))
        named.extend(NATIVE / (code + ".day") for code in codes)
    quote = lambda p: json.dumps(str(p), ensure_ascii=False)
    source = [f for folder in (
        "act081_is_outcome", "act082_multi_tactic", "act083_golden_portfolio", "act084_refined_account",
        "act088_evo_ablation", "act089_positive_ranking", "act090_tie_crowding_amplitude",
        "act091_elite_regime", "act092_tactic_matrix", "act093_evo", "act094_four_arms", "act095_rsi_v43",
        "act096_apex", "act097_taxonomy_audit", "act098_cycle_failure_exit", "act099_family_pullback",
        "act100_f3_r5_adaptation", "act101_f3_r2_head_purity", "act102_b_line_partition",
        "act103_frozen_flag_coverage", HERE.name,
    ) for f in (HERE.parent / folder).glob("*.py")]
    local_paths = [*named, *source, *sorted({path.parent for path in source})]
    runtime = [Path(sys.prefix), Path(sys.base_prefix)]
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        "(deny file-read-data)",
        '(allow file-read-data (literal "/") (subpath "/usr") (subpath "/System")'
        ' (subpath "/Library/Apple") (subpath "/private/etc") (subpath "/private/var/db/dyld")'
        ' (subpath "/private/var/db/timezone") (subpath "/dev") (subpath "/bin"))',
        f"(allow file-write* (subpath {quote(OUT)}))",
        f"(deny file-write* (literal {quote(DISPATCH)}))",
        f"(allow file-read-data (subpath {quote(OUT)}) " + " ".join(f"(subpath {quote(p)})" for p in runtime) + ")",
        *("(allow file-read-data " + " ".join(f"(literal {quote(p)})" for p in local_paths[i:i+100]) + ")"
          for i in range(0, len(local_paths), 100)),
    )) + "\n"


def source_pins():
    return {k: dict(sha256=h, bytes=n, file_id=i) for k, (_, h, n, _, i) in PINS.items()}


def signed_results():
    reports = {}
    for key, (directory, h, size, name, _) in PINS.items():
        path = directory / name
        require(path.resolve() == path, "unexpected signed input symlink")
        data = path.read_bytes()
        require(len(data) == size and sha256(data).hexdigest() == h, key + " signed artifact changed")
        reports[key] = json.loads(gzip.decompress(data) if name.endswith(".gz") else data)
    a99, a100, a101, a102, a103 = reports.values()
    verify_sources = (
        (A099.HERE, a99["inputs"]["code_sha256"]), (A100.HERE, a100["source_code"]["code_sha256"]),
        (A101.HERE, a101["source_code"]["files"]), (A102.HERE, a102["code"]["files_sha256"]),
        (HERE.parent, a102["code"]["signed_semantic_sources_sha256"]), (A103.HERE, a103["sources"]["code_sha256"]),
    )
    for root, files in verify_sources:
        for name, h in files.items():
            require(digest(root / name) == h, "signed upstream source changed: " + name)
    for key, r in reports.items():
        gate = r["gates"]["G1"] if key == "ACT103" else r["gates"]["G0"]
        require(gate == "PASS" and {k: r[k] for k in GUARDS} == GUARDS,
                key + " signed G0/governance failed")
    for prior, successor, root in (("ACT099", a100, "upstream_pins"), ("ACT100", a101, "upstream_pins"),
                                   ("ACT101", a102, "inputs"), ("ACT102", a103["sources"], "inputs")):
        _, h, n, name, _ = PINS[prior]
        ref = successor[root]
        require(ref[name]["sha256"] == h and ref[name]["bytes"] == n, prior + " transitively signed receipt mismatch")
    return reports


def sandbox_probes(codes, phase):
    inp, _ = module_refs()
    check = inp.sandbox_check
    raw_dot, _ = EVO.prior.lineage.prior.prev.resolve(EVO.PHANTOM)
    checks = {
        "approved_native_allowed": all(check("file-read-data", NATIVE / (c + ".day")) == 0 for c in codes),
        "native_directory_data_denied": check("file-read-data", NATIVE) == 1,
        "unspecified_native_identical_extension_denied": check("file-read-data", NATIVE / "688001.SH.day") == 1,
        "canonical_source_write_denied": check("file-write-data", ART.parent) == 1,
        "writer_source_write_denied": check("file-write-data", HERE) == 1,
        "native_write_denied": check("file-write-data", NATIVE / "000001.SZ.day") == 1,
        "original_consolidated_dot_read_denied": check("file-read-data", raw_dot) == 1,
        "unapproved_status_read_denied": check("file-read-data", ART / "ST_ASOF_PROJECTION.json") == 1,
        "unapproved_named_canary_path_denied": phase != "canary" or check("file-read-data", NATIVE / "000002.SZ.day") == 1,
        "sandbox_network_denied": check("network-outbound") == 1,
    }
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
    except PermissionError:
        checks["actual_loopback_bind_denied"] = True
    else:
        checks["actual_loopback_bind_denied"] = False
    require(all(checks.values()), "physical sandbox failed: " + str(checks))
    return checks


def admit(codes, phase):
    require(digest(METHOD) == METHOD_SHA, "method not frozen")
    state, stock, candidates, counts, inherited, sealed = bind_sources(EVO.PHANTOM / "logical_child")
    inp, _ = module_refs()
    require(inp.ROOT == NATIVE and len(stock) == 4451 and len(state["dates"]) == 1214,
            "existing ACT078-084 source binding drifted")
    inp.CUT = LIMIT
    require([r["code"] for r, _ in stock] == expected_codes(), "independent source and admitted symbols differ")
    require(digest(PROJECTION) == EVO.PROJECTION_SHA, "signed static L2 projection SHA changed")
    projection = read_json(PROJECTION)
    require(set(projection) == {"map", "schema", "source_file_id", "source_sha256"}
            and projection["schema"] == "DOT_STATIC_SYMBOL_L2_ONLY"
            and projection["source_file_id"] == EVO.DOT_ID and projection["source_sha256"] == EVO.DOT_SHA,
            "projection scope drifted")
    reports = signed_results()
    a99, a100, a101, a102, a103 = reports.values()
    require(state["dates"] == a99["dates"] == a100["dates"] == a101["dates"] == a102["trade_dates"] == a103["trade_dates"]
            and sealed == a99["inputs"]["ACT084_frozen_signal_tape_sha256"]
            == a100["source_code"]["ACT084_frozen_signal_tape_sha256"] == a101["source_code"]["ACT084_frozen_signal_tape_sha256"]
            == a102["code"]["sealed_tape_sha256"] == a103["sources"]["primitive_tape_sha256"],
            "signed date grid or tape changed")
    oracle = a99["qa"]["source"]
    require(oracle == a100["qa"]["source"] == a101["qa"]["source"] == a102["qa"]["formal_source"]
            == a103["G1_identity"]["formal_native_source"], "signed native receipt chain changed")
    return state, stock, candidates, projection["map"], reports, sealed, {**inherited, **sandbox_probes(codes, phase)}


def canary_codes(candidates):
    from collections import Counter
    from bound_data import SAMPLE_CODES
    count = Counter(row[1] for batch in candidates for row in batch)
    return tuple(SAMPLE_CODES) + (min(count, key=lambda c: (-count[c], c)),)
