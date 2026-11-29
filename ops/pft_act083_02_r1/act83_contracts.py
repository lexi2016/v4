"""Exact input attestations and narrow reads for ACT-083-02."""
import csv
from datetime import date
import importlib
import io
import json
import sys
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
SOURCES = ROOT.parent / "frozen_sources"
CUTOFF = "2025-09-30"
COMMON_START = "2020-01-01"
LATE_START = "2023-01-01"
INDEX = "000001.SH"
BSE_START = "2021-11-15"
SEED = 20261129
REPS = 1000
BLOCK = 20
PINS = {
    "order.txt": (5511, "dd76fd6c99294d74d6b38c82f43934ec2e34c0566093890d38a4ee6a59184ad4"),
    "v11.txt": (31351, "9ebeb774bbb3bd26b4583872b133c8830636e41f8b86a7c9bd39f2059ee936e8"),
    "v111.txt": (4734, "cd0d6c7f898909953f1f6de8e93789b96b29226ea5461142e11d70953cbfc01c"),
    "r2.json": (9891, "3dab6c87804b98659f64c0b5a1efb0854d73c9ac5e7cd54f7ab558fefcf84901"),
    "sign.md": (10430, "e5e576379177884af21514c196b8c228d8c960043b49cceade7ae0f6fde28519"),
    "v10_aux.txt": (None, "c184f728ca02fe082170a8e377170db5962fe8f8997e4b0037214394a3957203"),
}
R2_DIR = Path("/Users/lexi/Desktop/学习/ACT083_01B_R2_20261129.TlUJhwB0")
R2_SYNTH = "8d8eb68a72ad4a6953d6dd4671092b02a03ad27f01b21330d9df32d1b97bc977"


def require(ok, message):
    if not ok:
        raise ValueError(message)


class EvidenceIO:
    """Track explicit logical reads, including ZIP member bytes delivered to the reader."""
    def __init__(self):
        self.bytes = {}
        self.attestations = {}
        self.member_columns = {}

    def add(self, key, n):
        self.bytes[key] = self.bytes.get(key, 0) + n

    def read(self, path):
        path = Path(path)
        data = path.read_bytes()
        self.add(str(path), len(data))
        return data

    def pin(self, name, data, expected, size=None, path=None):
        actual = sha256(data).hexdigest()
        result = dict(bytes=len(data), sha256=actual, expected_bytes=size,
                      expected_sha256=expected, path=str(path) if path else None)
        result["status"] = "PASS" if actual == expected and (size is None or size == len(data)) else "FAIL"
        self.attestations[name] = result
        require(result["status"] == "PASS", f"{name} exact-byte attestation failed")
        return data

    def file(self, name, path, expected, size=None):
        return self.pin(name, self.read(path), expected, size, path)

    def from_receipt(self, name, entry):
        return self.file(name, entry["path"], entry["expected_sha256"], entry["bytes"])


class CountedMember:
    def __init__(self, stream, audit, name):
        self.stream, self.audit, self.name = stream, audit, name

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.stream.close()

    def __iter__(self):
        return self

    def __next__(self):
        data = next(self.stream)
        self.audit.add(self.name, len(data))
        return data

    def readline(self):
        data = self.stream.readline()
        self.audit.add(self.name, len(data))
        if data:
            self.audit.member_columns[self.name] = data.decode("utf-8-sig").strip().split(",")
        return data


class AuthorizedArchive:
    def __init__(self, archive, allowed, audit):
        self.archive, self.allowed, self.audit = archive, allowed, audit

    def open(self, name):
        require(name in self.allowed, "attempt to open ZIP member outside authorized roster")
        return CountedMember(self.archive.open(name), self.audit, f"ZIP::{name}")


class Series:
    def __init__(self, raw, valid):
        self.raw = tuple(raw)
        self.bars = tuple(bar for bar in self.raw if valid(bar))
        self.days = tuple(bar.trade_date for bar in self.bars)
        self.positions = {day: i for i, day in enumerate(self.days)}
        require(len(self.positions) == len(self.days) and bool(self.days), "invalid archive member date keys")


def evaluation_apis(parent, audit):
    # The frozen engine verifies the three transitive reader source files against its Git pin.
    # The outer carrier has already been checked in this process, so do not re-read it here.
    import subprocess

    source = Path("/Users/lexi/.codex/worktrees/pft-act082-step2a-20261128")
    expected_commit = "d6a9990a616750a58e8e62510e49eecf85ca985e"
    files = ("ops/pft_act082_step2a/sources.py", "ops/pft_act080_core/core.py",
             "ops/pft_act082_step2a/calendar.py")
    git = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                         capture_output=True, check=True, text=True).stdout.strip()
    diff = subprocess.run(["git", "-C", str(source), "diff", "--quiet", "HEAD", "--", *files])
    require(git == expected_commit and diff.returncode == 0, "frozen transitive reader version mismatch")
    original_path = sys.path[:]
    try:
        sys.path.insert(0, str(parent))
        engine = importlib.import_module("feature_engine")
        evaluation = importlib.import_module("evaluation")
    finally:
        # The legacy module itself inserts its frozen worktree at index 0 while importing.
        sys.path[:] = original_path
    require(Path(engine.__file__).parent == parent and Path(evaluation.__file__).parent == parent
            and engine.SOURCE == source and engine.SOURCE_SHA == git, "unexpected frozen helper import")
    return engine, evaluation, dict(commit=git, files={p: sha256(audit.read(source / p)).hexdigest() for p in files})


def admitted(audit):
    evidence = {name: audit.file(name, SOURCES / name, expected, size)
                for name, (size, expected) in PINS.items()}
    for token in (b'"ACT083_02_ZERO_FIT_DIAGNOSTIC_ALLOWED": true', b'"H11_INPUT_READY": true',
                  b"APPROVE_ACT083_02_ZERO_FIT_DIAGNOSTIC"):
        require(token in evidence["sign.md"], "execution not authorized by pinned terminal approval")
    r2 = json.loads(evidence["r2.json"])
    require(r2["ACT083_01B_R2_PREFLIGHT_PASS"] and r2["H11_PREFLIGHT_EVIDENCE_PASS"]
            and not r2["ACT083_02_EXECUTED"], "unexpected preflight receipt status")
    require(r2["patch"]["patched_script_sha256"] == R2_SYNTH and r2["synthetic"]["all_pass"]
            and r2["synthetic"]["synthetic_only"] and r2["synthetic"]["seed"] == SEED
            and len(r2["synthetic"]["tests"]) == 6
            and all(it["status"] == "PASS" for it in r2["synthetic"]["tests"]), "01B-R2 synthetic 6/6 missing")
    audit.file("R2_synthetic_source", R2_DIR / "synthetic_r2.py", R2_SYNTH, 10761)
    return r2


def attest_market_inputs(audit, r2):
    pins = r2["input_hashes"]
    prior_evidence = r2["prior_01B"]
    prior = json.loads(audit.from_receipt("prior_01B", prior_evidence))
    require(prior["status"] == "FAIL_STOP", "original preflight history altered")
    dev = prior["input_manifest"]["DEV40_daily"]
    members = {m["allowed_member"]: m for m in dev["members"]}
    require(len(members) == 40 and f"raw_42_chains/{INDEX}.csv" not in members
            and "raw_42_chains/002865.SZ.csv" not in members, "unexpected DEV40 roster")
    require(all(n.startswith("raw_42_chains/") and n.endswith(".csv") for n in members), "unexpected member names")
    scope = r2["custody_zero_overlap"]
    custody = json.loads(audit.from_receipt("custody_independent_zero_overlap", scope))["real_sealed_evidence"]
    require(custody["selected_total_attested"] == 50 and scope["DEV40"] == 40
            and scope["saved_DEV40_SEALED_overlap"] == scope["JUNDA_DEBUG_overlap"] == 0
            and prior["custody"]["DEV40_SEALED_overlap"] == prior["custody"]["JUNDA_DEBUG7_overlap"] == 0
            and all(custody[k] == 0 for k in ("oot_open_count", "literal_exposure_intersection_attested",
                                            "canonical_exposure_intersection_attested", "selected_identities_viewed")),
            "custody attestation shows exposure or overlap")
    old = pins["S2B_07_switch_cooldown"]
    audit.from_receipt("S2B-07 switch/cooldown taskbook", old["canonical_contract_text"])
    audit.from_receipt("S2B-07 feature engine", old["frozen_feature_engine"])
    for n, entry in old["bound_scripts"].items():
        audit.from_receipt(f"S2B-07 {n}", entry)
    prior_path = Path(prior_evidence["path"])
    # The pinned carrier is searched lexically. Only the authorized sub-tree is decoded.
    inventory_path = prior_path.parent / "inventory.py"
    inventory_expected = prior["inventory_script_sha256"]
    inv_source = audit.file("01B lexical pointer helpers", inventory_path, inventory_expected)
    ns = {"__name__": "act083_pointer_helpers", "__file__": str(inventory_path)}
    exec(compile(inv_source, str(inventory_path), "exec"), ns)
    locate = ns["locate"]
    v21 = pins["V2_1_209_frozen_ledger"]
    carrier = audit.from_receipt("V2.1 exact frozen carrier", v21["carrier"])
    left, right = locate(carrier, ["common_window", "V21", "events"])
    raw = audit.pin("V2.1 exact frozen JSON pointer", carrier[left:right],
                    v21["component"]["expected_sha256"], v21["component"]["bytes"],
                    "/common_window/V21/events")
    volume = audit.from_receipt("VOL2 envelope", pins["DEV40_OHLCV"])
    qfq = dev["QFQ_basis_record"]
    audit.file("frozen QFQ basis register", qfq["path"], qfq["external_expected_sha256"], qfq["bytes"])
    old_dir = Path(old["frozen_feature_engine"]["path"]).parent
    audit.file("S2B-07 bound precheck receipt", old_dir / "intermediate/PRECHECK_RECEIPT.json", old["precheck_sha256"])
    engine, evaluation, transitive = evaluation_apis(old_dir, audit)
    ix = pins["SSE_000001_SH"]
    return members, raw, volume, ix, pins, dev["adjustment"], engine, evaluation, transitive


def cutoff_index_dates(stream, cutoff=CUTOFF):
    """Project only capped ISO date keys, stopping at the first trailing date prefix."""
    header = stream.readline().decode("utf-8-sig").split(",", 1)[0]
    require(header == "D", "unexpected date column in signed SSE member")
    last = None
    dates = []
    cutoff_key = cutoff.encode("ascii")
    while prefix := stream.read(10):
        require(len(prefix) == 10 and prefix[4:5] == prefix[7:8] == b"-"
                and prefix.replace(b"-", b"").isdigit(), "malformed date prefix in signed SSE member")
        if prefix > cutoff_key:
            break
        d = prefix.decode("ascii")
        require(date.fromisoformat(d).isoformat() == d and stream.read(1) == b","
                and (last is None or last < d), "noncanonical or nonincreasing SSE date")
        dates.append(d)
        last = d
        stream.readline()
    return dates


def read_market(audit, members, volume, ix, pins, engine):
    with ZipFile(io.BytesIO(volume)) as archive:
        manifest_name = "RAW_42_CHAINS_VERIFIED_MANIFEST.csv"
        manifest = archive.read(manifest_name)
        audit.add(f"ZIP::{manifest_name}", len(manifest))
        manifest_pin = pins["DEV40_OHLCV"]["member_manifest"]
        audit.pin("VOL2 member manifest", manifest, manifest_pin["expected_sha256"],
                  manifest_pin["bytes"], manifest_name)
        ix_bytes = archive.read(ix["member"])
        audit.add(f"ZIP::{ix['member']} exact raw hash", len(ix_bytes))
        audit.pin("SSE exact native index member", ix_bytes, ix["expected_sha256"], ix["bytes"], ix["member"])
        raw_index_days = cutoff_index_dates(io.BytesIO(ix_bytes))
        require(len(raw_index_days) == 8495 and raw_index_days[0] == "1990-12-19"
                and raw_index_days[-1] == CUTOFF and raw_index_days == sorted(set(raw_index_days)),
                "exact SSE calendar/date bounds incorrect")
        contents = {it["security_id"]: it for it in csv.DictReader(io.StringIO(manifest.decode("utf-8-sig")))}
        authorized = AuthorizedArchive(archive, set(members) | {ix["member"]}, audit)
        result = {}
        member_rows = {}
        for name, member in list(sorted(members.items())) + [(ix["member"], None)]:
            code = name.removeprefix("raw_42_chains/").removesuffix(".csv")
            info = archive.getinfo(name)
            if member is not None:
                require(code in contents and info.file_size == member["full_member_declared_bytes"]
                        and member["last_date_per_read_guard"] <= CUTOFF
                        and member["capped_dates_exact"], f"{code} manifest or envelope identity mismatch")
            raw = tuple(engine._read_through(authorized, code, CUTOFF, parse_ohlcv=True))
            require(bool(raw) and raw[-1].trade_date <= CUTOFF, f"{code} cutoff violated")
            if member is not None:
                require((len(raw), raw[0].trade_date, raw[-1].trade_date) ==
                        (member["rows_date_projected_through_cutoff"], member["first_date_per_read_guard"],
                         member["last_date_per_read_guard"]), f"{code} through-date extent violates attestation")
            if code == INDEX:
                require([bar.trade_date for bar in raw] == raw_index_days,
                        "SSE numeric reader differs from through-cutoff date projection")
            raw = tuple(b for b in raw if not code.endswith(".BJ") or b.trade_date >= BSE_START)
            result[code] = Series(raw, engine.valid)
            member_rows[code] = dict(rows=len(raw), first=raw[0].trade_date, last=raw[-1].trade_date,
                                     valid_stock_Klines=len(result[code].bars), zip_member_bytes=info.file_size,
                                     pinned_member_sha256=(member["full_member_external_expected_sha256"]
                                                           if member is not None else ix["expected_sha256"]))
        return result, member_rows


def decode_frozen_legacy(raw, codes):
    records = json.loads(raw)
    visible, seen, dates = 0, set(), []
    for record in records:
        code, d = record["security_id"], record["D"]
        require(code in codes and COMMON_START <= d <= CUTOFF, "V2.1 event is outside DEV40/common cutoff")
        require((code, d) not in seen, "V2.1 event key duplicated")
        seen.add((code, d))
        e = record["evaluation"]
        for k in (2, 5, 10, 20):
            row = e["horizons"][str(k)]
            day = row["actual_end_date"]
            require((day is None and row["status"] == "RIGHT_CENSORED" and row["net_return"] is None)
                    or (day is not None and d < day <= CUTOFF and row["status"] == "OBSERVED_REFERENCE"),
                    "V2.1 frozen label status/date mismatch")
            if day is not None:
                dates.append(day)
                visible += k == 10
    require((len(records), visible, len({c for c, _ in seen}), max(dates)) == (209, 207, 38, "2025-09-29"),
            "V2.1 209/207/38/max-date invariant failed")
    return records
