"""Pinned historical inputs and phase-specific deny-by-default data access."""
import csv
import gzip
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import socket
import sys
from types import ModuleType
from zipfile import ZipFile

import numpy as np

HERE = Path(__file__).resolve().parent
RUN = HERE.parents[2]
OUT = RUN / "output"
METHOD = HERE / "METHOD_FREEZE.md"
SOURCES = tuple(HERE / n for n in ("scope105.py", "stats105.py", "run105.py"))
CONTRACT = RUN / "ACT105_SCOPE_FREEZE.json"
DISPATCH = OUT / "DISPATCH.txt"
PREP = OUT / "ACT105_PREOUTCOME_FREEZE.json"
CANARY = OUT / "ACT105_CANARY.json"
THRESHOLDS = OUT / "ACT105_DISCOVERY_THRESHOLDS.json"
FAILED_PREP = OUT / "failed_attempt_1" / PREP.name
FAILED_THRESHOLDS = OUT / "failed_attempt_1" / THRESHOLDS.name
STEM = RUN.name
GZ = OUT / (STEM + ".json.gz")
MD = OUT / (STEM + ".md")
ART = Path("/Users/lexi/Desktop/学习/v4_app/artifacts")
ARCHIVE = Path("/Users/lexi/Desktop/待删除文件夹")
STEP = ART / "ACT078_STEP1B_20261129/full"
ACT082 = ART / "ACT082_MULTI_TACTIC_20261130.e3BUPBcT"
NATIVE = (Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据/runtime/cache")
          / "data_layer_daily_formula_increment_update_v1/native_archive_members"
          / "a56c962378a5d3dd86a90186cc830ee6c8fd968557ce6eddeb310d203c5ff3c0")
A99 = "ACT099_FOUR_FAMILY_AND_PULLBACK_20261202"
A103 = "ACT103_FROZEN_FLAG_COVERAGE_SUBSET_20261203"
DISPATCH_SHA = "92105afd481360ebc5b89c5be5a69d3690eabca03b119080eb105061bb6c6d88"
BASE = "73de62c4e6ffc4f80fbda2df0ec25ae23eedeece"
BRANCH = "codex/act105-f1f2-negative-tail-taxonomy"
V1 = {
    "contract": (ART / "ACT086_FROZEN_CONTRACT_20261201/ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json",
                 15070, "901807c86a75f931c89783eaf1fa1bfbdefb6fa40d5873a908fbd12c7479b42c"),
    "manifest": (ART / "ACT086_FROZEN_CONTRACT_20261201/ACT086_FORWARD_FREEZE.json",
                 2202, "efa2c445a71202d9a21f5975446353ceafd1ca35c05d5363aa2f8ae77a24fdba"),
    "recorder": (Path("/Users/lexi/.codex/worktrees/act086-frozen-contract-20261201/verification/"
                      "act086_frozen_contract/run_act086_forward_paper_recorder.py"),
                 25541, "b5a2fad5d7c21bd231afd9f93827b82076cefab2b827a5a5a84635c073cc663e"),
}
PINS = {
    "step1b_reader_and_market_ma60": (STEP / "ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip",
                                     163710, "46c0c012694d847d734adbe924a87317d987f4d0098830b7d506c3b4b7a01966"),
    "legal_native_index": (STEP / "NATIVE_PREFIX_INDEX.json",
                           3383044, "e72f293e5ec26614176d47741f5bf87e959e7aadf2f12aca2bd288bfc7c829f0"),
    "legal_GBBQ": (STEP / "GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json",
                   5109860, "62b682e708d1e707b7c751848851f39016f92dfdcc530d971a10557724b56802"),
    "ledger_parent_QA": (ACT082 / "ACT082_MULTI_TACTIC_PERCENTILE_BACKTEST_PACK_20261130.zip",
                         234106, "b4df0a7d755262000f10a71d015f986a1d9c8bee766354b0784091cc0767d368"),
    "stock_prefix_numeric_SHA_ledger": (ACT082 / "STAGE_A_FEATURES.zip",
                                        9820056, "3b46eb6bb94ae3091e76ab5e1db4a4c1a38d7c850f42b571259d8cf6a4999281"),
    "ACT099": (ARCHIVE / A99 / "output" / (A99 + ".json"),
               6713734, "d0efbe02245c4f9be455055265a36f178f827e9a537112e69d1dd64014f5ebb2"),
    "ACT103": (ARCHIVE / A103 / "output" / (A103 + ".json.gz"),
               2553669, "fd9f19a45ef831330dae649fcc79fde5f1de1c1e1f3e6a578cbd6cf839fd8e32"),
}
NATIVE_BUDGET = 416898976
LIMIT = 20231229
CODES = re.compile(r"[0-9]{6}\.(?:SH|SZ)")
CANARY_CODES = ("000001.SZ", "300750.SZ", "600000.SH")
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              buy_gate_updated=False, orders_sent=False)
PROOF = dict(symbols=4451, expected_prefix_bytes=NATIVE_BUDGET, actual_prefix_bytes=NATIVE_BUDGET,
             latest_record_date=LIMIT, prohibited_2024_plus_bytes=0, native_prefix_reads_per_symbol=1,
             synthetic_bars=0)
FAMILIES = {
    "F1": ("V4.3-FT-FIP", 37470, "251e2d87b82920ae89499f34b06c82d3028325df59c9d01266cda36a6d6e819c"),
    "F2": ("V4.3-AW-BRAKE-K5", 38465, "29130408eed7acc543b9fbb9451f19c7f70b220a09bb689c3427f1c98095471e"),
}
KEY_SHA = {
    "F1": "4671bce7a805d3bd368e73d8e360bd61d75f3bb3406999074fd21726d44cf903",
    "F2": "8de0185668e2a4bd39888fe76de50a255748ac442ef24d1182c5b7775f74d0bb",
}
WINDOWS = {"discovery": (20190102, 20211231), "validation": (20220104, LIMIT)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def bounded(path, size, expected=None):
    """Admit a literal signed file by exact size, identity and optional digest."""
    require(path.resolve() == path, f"unexpected symlink: {path}")
    with path.open("rb", buffering=0) as f:
        stamp = os.fstat(f.fileno())
        require(stamp.st_size == size, f"frozen size changed: {path}")
        data = f.read(size)
        after = os.fstat(f.fileno())
        require(len(data) == size and (stamp.st_mtime_ns, stamp.st_size) == (after.st_mtime_ns, after.st_size),
                f"frozen file changed during read: {path}")
    require(expected is None or sha256(data).hexdigest() == expected, f"frozen digest changed: {path}")
    return data


def local(path, maximum=65536):
    size = path.stat().st_size
    require(size <= maximum, f"local control exceeded size limit: {path.name}")
    return bounded(path, size)


def bind(name):
    return bounded(*PINS[name])


def file_sha(path, maximum=65536):
    return sha256(local(path, maximum)).hexdigest()


def write_json(path, value):
    payload = canonical(value) + b"\n"
    with path.open("xb") as f:
        require(f.write(payload) == len(payload), f"short checkpoint write: {path.name}")
    return sha256(payload).hexdigest()


def control():
    scope = json.loads(local(CONTRACT))
    require(scope["task"] == "ACT-105" and scope["base"] == BASE and scope["branch"] == BRANCH
            and scope["pass_signal"] == "ACT105_REVIEW_PASS"
            and scope["dispatch"]["sha256"] == file_sha(DISPATCH) == DISPATCH_SHA
            and scope["v1_paths"] == {k: str(p) for k, (p, _, _) in V1.items()}
            and scope["v1_sha256_before"] == {k: h for k, (_, _, h) in V1.items()},
            "coordinator scope, dispatch, or governance pins changed")
    return {"scope_sha256": file_sha(CONTRACT), "dispatch_sha256": DISPATCH_SHA,
            "method_sha256": file_sha(METHOD), "python_source_sha256": {p.name: file_sha(p) for p in SOURCES},
            "baseline_commit": BASE, "branch": BRANCH}


def v1_hashes():
    return {key: sha256(bounded(*pin)).hexdigest() for key, pin in V1.items()}


def universe():
    data = json.loads(bind("legal_native_index"))
    rows = [e for e in data["entries"] if e["status"] == "OK" and CODES.fullmatch(e["code"])
            and not (e["code"].endswith(".SH") and e["code"].startswith(("688", "689")))]
    require(data["cutoff"] == 20231231 and data["source_generation"] == NATIVE.name
            and len(rows) == len({e["code"] for e in rows}) == 4451
            and sum(e["valid_prefix_bytes"] for e in rows) == NATIVE_BUDGET
            and all(0 < e["valid_prefix_bytes"] == 32 * e["legal_records"] and e["last_legal_date"] <= LIMIT for e in rows)
            and max(e["last_legal_date"] for e in rows) == LIMIT, "legal native universe changed")
    calendar = np.asarray(data["observed_SSE_SZSE_dates"], dtype=np.int32)
    require(np.all(calendar[1:] > calendar[:-1]) and int(calendar[-1]) == LIMIT, "signed calendar changed")
    return rows, calendar


def profile_path(phase):
    return OUT / ("ACT105_" + phase.upper() + ".sb")


def profile(phase, tickers=(), replay=False):
    allowed = [*SOURCES, HERE, METHOD, CONTRACT, DISPATCH, *(p for p, _, _ in V1.values())]
    writable = []
    if phase == "prepare":
        allowed.append(PINS["legal_native_index"][0])
        if replay:
            allowed.extend((FAILED_PREP, FAILED_THRESHOLDS, CANARY))
        writable = [PREP, profile_path("canary"), profile_path("full")]
    elif phase in ("canary", "full"):
        allowed.extend(p for p, _, _ in PINS.values())
        allowed.extend((PREP, profile_path(phase)))
        allowed.extend(NATIVE / (code + ".day") for code in tickers)
        writable = [CANARY] if phase == "canary" else [THRESHOLDS, GZ, MD]
        if phase == "full":
            allowed.append(CANARY)
    runtime = [Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()]
    runtime.extend(Path(s) for s in ("/usr", "/System", "/Library/Apple", "/private/etc/ssl",
                                     "/private/var/db/dyld", "/private/var/db/timezone", "/dev"))
    quote = lambda p: json.dumps(str(p), ensure_ascii=False)
    literal = lambda p: f"(literal {quote(p)})"
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)", "(deny file-read-data)",
        "(allow file-read-data (literal \"/\") " + " ".join(f"(subpath {quote(p)})" for p in runtime) + ")",
        "(allow file-write* " + " ".join(map(literal, writable)) + ")",
        *("(allow file-read-data " + " ".join(map(literal, allowed[i:i+100])) + ")"
          for i in range(0, len(allowed), 100)),
    )) + "\n"


def kernel(pack):
    manifest = json.loads(pack.read("ACT078_STEP1B_MANIFEST.json"))
    pins = manifest["input_pins"]
    require(pins["ordered_native_prefix_index_summed_SHA256"] == PINS["legal_native_index"][2]
            and pins["admitted_GBBQ_event_file_sha256"] == PINS["legal_GBBQ"][2], "Step1B manifest pin mismatch")
    for name in ("act078_inputs", "act078_metrics"):
        member = "code/" + name + ".py"
        content = pack.read(member)
        require(sha256(content).hexdigest() == manifest["implementation"][name + ".py"], "native kernel code changed")
        module = ModuleType(name)
        module.__file__ = str(HERE / (name + ".py"))
        sys.modules[name] = module
        exec(compile(content, member, "exec"), module.__dict__)
    inp, src = (sys.modules[n] for n in ("act078_inputs", "act078_metrics"))
    require(inp.ROOT == NATIVE and src.NATIVE.itemsize == 32, "native reader substitution")
    inp.CUT = LIMIT
    return inp, src


def native_admission():
    entries, calendar = universe()
    with ZipFile(BytesIO(bind("step1b_reader_and_market_ma60"))) as pack:
        inp, src = kernel(pack)
        member = pack.read("ACT078_STEP1B_MARKET_TIMELINE.csv").decode()
        timeline = [(int(row["trade_date"].replace("-", "")), float(row["breadth_fraction"]))
                    for row in csv.DictReader(StringIO(member))]
    dates, breadth = (np.asarray(c) for c in zip(*timeline, strict=True))
    require(len(dates) == 1214 and np.array_equal(dates, calendar[-1214:])
            and int(dates[0]) == 20190102 and np.isfinite(breadth).all()
            and np.all((breadth >= 0) & (breadth <= 1)), "date / MA60 historical oracle changed")
    actions = json.loads(bind("legal_GBBQ"))["data"]
    require(all(e[0] <= LIMIT for events in actions.values() for e in events), "GBBQ effective date escaped cutoff")
    with ZipFile(BytesIO(bind("ledger_parent_QA"))) as z:
        qa = json.loads(z.read("ACT082_QA_AND_CAUSAL_RECEIPT.json"))
    require(qa["stage_a"]["stage_a_sha256"] == PINS["stock_prefix_numeric_SHA_ledger"][2]
            and qa["stage_a"]["stage_a_bytes"] == PINS["stock_prefix_numeric_SHA_ledger"][1]
            and qa["stage_a"]["act081_daywise_parity"]
            and qa["independent_qa"]["mismatches"] == qa["denominator_failures"] == 0, "native ledger seal mismatch")
    with ZipFile(BytesIO(bind("stock_prefix_numeric_SHA_ledger"))) as z:
        # Other members are checksum-bound as archive bytes. No dated feature array is decoded.
        ledger = json.loads(z.read("FROZEN_METADATA.JSON"))
    require(ledger["days"] == dates.tolist() and ledger["pins"]["native_index"] == PINS["legal_native_index"][2],
            "native ledger grid or origin changed")
    wanted = {e["code"]: e for e in entries}
    shares = {}
    for row in ledger["source_ledger"]:
        c = row["code"]
        if c in wanted:
            e = wanted.pop(c)
            h = row["raw_sha256"]
            require(row["bytes"] == e["valid_prefix_bytes"] and row["date_keys_sha256"] == e["date_header_sha256"]
                    and re.fullmatch("[a-f0-9]{64}", h), "per-symbol numeric ledger mismatch")
            shares[c] = h
    require(not wanted, "missing numeric prefix SHA from inherited ledger")
    return entries, calendar, dates, breadth, actions, shares, inp, src


def lineage(dates, breadth, ticker_sha):
    a99 = json.loads(bind("ACT099"))
    a103 = json.loads(gzip.decompress(bind("ACT103")))
    p99, n99, h99 = PINS["ACT099"]
    a99_pin = a103["sources"]["inputs"][p99.name]
    proof = a103["G1_identity"]
    require(a99["task"] == "ACT-099" and a103["task"] == "ACT-103"
            and a99["gates"]["G0"] == a103["gates"]["G1"] == proof["status"] == "PASS"
            and all({k: report[k] for k in GUARDS} == GUARDS for report in (a99, a103))
            and {"sha256": h99, "bytes": n99, "file_id": "1P5lzCLNevjlLUv-wI_U1sJZyFn7GfEP8"} == a99_pin
            and a99["dates"] == a103["trade_dates"] == dates.tolist()
            and a99["qa"]["source"] == proof["formal_native_source"] == PROOF,
            "ACT099 / ACT103 frozen lineage mismatch")
    audit = a103["candidate_audit"]
    require(audit["columns"] == ["D_index", "original_rank", "ticker", "B1", "B2", "coverage_state", "nominal_status"]
            and set(audit["rows"]) == set(FAMILIES), "ACT103 candidate encoding changed")
    membership, receipts = {}, {}
    for family, (variant, count, raw_sha) in FAMILIES.items():
        full = audit["rows"][family]
        prior = a99["H2"]["intake_per_base"][variant]
        now = proof["raw_flag_coverage"][family]
        require(len(full) == count == prior["raw_D_count"] == now["original_count"]
                and raw_sha == prior["exact_original_pool_D_rank_sha256"] == now["raw_D_sha256"]
                and sha256(canonical(full)).hexdigest() == now["membership_sha256"],
                family + " frozen raw identity mismatch")
        keys = [row[:3] for row in full]
        key_sha = sha256(canonical(keys)).hexdigest()
        require(key_sha == KEY_SHA[family], family + " dated-rank-key oracle changed")
        last_d, rank = -1, 0
        seen = set()
        for d, r, code in keys:
            require(0 <= d < len(dates) and d >= last_d and code in ticker_sha and (d, code) not in seen,
                    family + " invalid dated ticker key")
            rank = rank + 1 if d == last_d else 1
            require(r == rank, family + " raw original rank gap")
            last_d = d
            seen.add((d, code))
        membership[family] = keys
        receipts[family] = dict(raw_D_count=count, ACT099_ACT103_raw_D_sha256=raw_sha,
                                ACT103_signed_row_sha256=now["membership_sha256"],
                                ACT105_key_sha256=key_sha)
    regimes = np.select([breadth < .20, breadth < .3491, breadth < .554590], [1, 2, 3], default=4)
    cool_high = np.r_[np.full(5, False), breadth[5:] - breadth[:-5] < 0]
    five = np.where((regimes == 4) & cool_high, 5, regimes)
    require({str(i): int(np.count_nonzero(five == i)) for i in range(1, 6)} == a99["taxonomy_regimes"],
            "inherited MA60 regime totals changed")
    return membership, receipts, regimes


def probes(inp, codes, phase):
    check = inp.sandbox_check
    denied = NATIVE / "688001.SH.day"
    other = NATIVE / "000002.SZ.day"
    checks = {
        "literal_native_allowlist": all(check("file-read-data", NATIVE / (c + ".day")) == 0 for c in codes),
        "native_directory_read_data_denied": check("file-read-data", NATIVE) == 1,
        "out_of_scope_native_denied": check("file-read-data", denied) == 1,
        "canary_other_in_scope_stock_denied": phase != "canary" or check("file-read-data", other) == 1,
        "unlisted_artifact_read_denied": check("file-read-data", ART / "ACT105_FORBIDDEN_PROBE") == 1,
        "unlisted_archive_read_denied": check("file-read-data", ARCHIVE / "ACT105_FORBIDDEN_PROBE") == 1,
        "native_write_denied": check("file-write-data", NATIVE / (codes[0] + ".day")) == 1,
        "source_write_denied": check("file-write-data", SOURCES[0]) == 1,
        "v1_write_denied": all(check("file-write-data", p) == 1 for p, _, _ in V1.values()),
        "network_denied": check("network-outbound") == 1,
    }
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
    except PermissionError:
        checks["loopback_bind_denied"] = True
    else:
        checks["loopback_bind_denied"] = False
    require(all(checks.values()), f"physical sandbox probes failed: {checks}")
    return checks
