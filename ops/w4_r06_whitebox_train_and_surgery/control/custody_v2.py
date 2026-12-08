"""Bind existing R06 source identities and enforce phase-level sandboxing for V2."""

from datetime import datetime
import errno
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
PRIOR_NAME = "V4_W4_R06_R3_SURGERY_AND_TOP200_CONTRAST_01_20261208"
PRIOR = ARCHIVE / PRIOR_NAME
R05 = ARCHIVE / "V4_W4_TOP200_WHITEBOX_RSI_LOOP_01_20261208"
PRIOR_ACTIVE = ROOT.parent / PRIOR_NAME
PRIOR_LOCK_SHA = "50eea20a8bd19845cf1a082664851d98a557201f2cd96b412956d9580e9b2f38"
TASK = "V4-W4-R06-WHITEBOX-TRAIN-AND-SURGERY-01"
SCOPE = "OWNER_AUTHORIZED_PROXY_RESEARCH"
IS = ROOT / "is"
OOS = ROOT / "oos"
LOCK = IS / "W4_R06_STAGE1_LOCK.json"
IS_PROFILE = ROOT / "control/is.bound.sandbox.sb"
OOS_PROFILE = ROOT / "control/oos.sandbox.sb"
REVIEW = ROOT / "control/PRE_OOS_REVIEW_RECEIPT.json"
OOS_AUTH = OOS / "OOS_CUSTODY_AUTHORIZATION.json"
OOS_SOURCES = {
    "quotes": "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868",
    "pool": "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72",
    "calendar": "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12",
}


def load(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    with Path(path).open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def write(path, value):
    with Path(path).open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        f.write("\n")


def rule(verb, operation, match, path):
    return f"({verb} {operation} ({match} {json.dumps(str(path), ensure_ascii=False)}))\n"


def normalize(path):
    old = load(path)
    bound = {"files": {}, "incumbent_policy": old["incumbent_policy"]}
    for key, ref in old["files"].items():
        source = Path(ref["path"])
        if source.is_relative_to(PRIOR_ACTIVE):
            source = PRIOR / source.relative_to(PRIOR_ACTIVE)
        if source.is_symlink() or source.stat().st_size != ref["bytes"]:
            raise ValueError(f"Frozen source had an identity change: {key}")
        bound[key] = str(source)
        bound["files"][key] = {**ref, "path": str(source)}
    return bound


def setup_is():
    old_lock = PRIOR / "is/W4_R06_STAGE1_LOCK.json"
    old_manifest = PRIOR / "is/IS_INPUTS_FINAL.json"
    if digest(old_lock) != PRIOR_LOCK_SHA:
        raise ValueError("R06 prior signed lock changed")
    prior = load(old_lock)
    if digest(old_manifest) != prior["IS_source_manifest"]["sha256"]:
        raise ValueError("R06 prior signed IS manifest changed")
    manifest = normalize(old_manifest)
    for key, ref in manifest["files"].items():
        if ref["sha256"] != prior["IS_inputs"][key]["sha256"]:
            raise ValueError(f"R06 prior signed IS role changed: {key}")
        if key in ("quotes", "pool") and ref["max_date"] != "2021-12-31":
            raise ValueError(f"IS physical date mismatch: {key}")
    out = IS / "IS_INPUTS_FINAL.json"
    write(out, manifest)
    base = PRIOR / "control/is.bound.sandbox.sb"
    if digest(base) != prior["sandbox"]["profile_sha256"]:
        raise ValueError("R06 prior signed IS profile changed")
    spec = base.read_text(encoding="utf-8").replace(str(PRIOR_ACTIVE), str(ROOT))
    if "(deny network*)" not in spec:
        raise ValueError("IS sandbox must deny network")
    for read_dir in (PRIOR / "research", R05 / "research", ROOT / "research", ROOT / "control", IS):
        spec += rule("allow", "file-read-data", "subpath", read_dir)
    for ref in manifest["files"].values():
        spec += rule("allow", "file-read-data", "literal", ref["path"])
    with IS_PROFILE.open("x", encoding="utf-8") as f:
        f.write(spec)
    write(ROOT / "control/IS_SOURCE_BINDING.json", {
        "status": "PASS", "task": TASK, "owner_scope": SCOPE, "pit_certified": False,
        "source_scope": "SH_SZ_FULL_A_SIGNED_20Y", "bj_excluded_from_20y_history": True,
        "prior_is_lock_sha256": PRIOR_LOCK_SHA, "prior_is_manifest_sha256": digest(old_manifest),
        "is_manifest_sha256": digest(out), "is_profile_sha256": digest(IS_PROFILE),
        "static_name_ST_basis": "2025–2026 retained, 2024 fallback",
        "industry_scope": "STATIC_INDUSTRY_EXPLORATORY_ONLY", "market_table_copies": 0,
    })


def certify_is_sandbox():
    anchor = ROOT.parent / "V4_POOL_20Y_PROP_QFQ_20261207"
    blocked = [
        anchor / "PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet",
        anchor / "PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet",
        anchor / "TC20Y_PROP_QFQ_DAILY_ROUTING.csv",
        PRIOR / "oos/OOS_INPUTS_FINAL.json",
        PRIOR / "oos/SURGERY_SCORECARD_IS_OOS.csv",
        R05 / "oos/INCUMBENT_W2_INTENTS_OOS.csv.gz",
        R05 / "oos/full/TOP200_RECENT_2025_2026_SAMPLES.csv.gz",
        ARCHIVE / "V4_W2_R10_FINAL_INTEGRATION_20261207/frozen/W2_FROZEN_SIGNALS.parquet",
        ARCHIVE / "B1_60_FINAL_20261207/evidence/LOCKED_OOS_SIGNALS_60.parquet",
    ]
    denied = []
    for path in blocked:
        try:
            with path.open("rb"):
                raise ValueError(f"Forbidden file can be opened: {path}")
        except OSError as e:
            if e.errno != errno.EPERM:
                raise
            denied.append({"path": str(path), "errno": e.errno, "bytes_read": 0})
    source = IS / "IS_INPUTS_FINAL.json"
    allowed = []
    for key, ref in load(source)["files"].items():
        if digest(ref["path"]) != ref["sha256"]:
            raise ValueError(f"Allowed role SHA mismatch: {key}")
        allowed.append({"key": key, "path": ref["path"]})
    write(IS / "IS_SANDBOX_WITNESS_EXECUTION.json", {
        "status": "PASS", "phase": "IS", "task": TASK, "profile_path": str(IS_PROFILE),
        "profile_sha256": digest(IS_PROFILE), "blocked_open_attempts": denied, "allowed_input_opens": allowed,
        "IS_inputs_manifest_sha256": digest(source), "IS_2022_plus_quote_bytes": 0,
        "IS_2022_plus_parquet_footer_bytes": 0, "IS_2022_plus_read_bytes": 0,
        "network_allowed": False, "is_input_max_date": "2021-12-31", "owner_scope": SCOPE,
        "pit_certified": False,
    })
    print(f"PASS IS sandbox and input SHA: {len(allowed)} allowed, {len(denied)} denied", flush=True)


def start_oos(expected_sha):
    reviewed = load(REVIEW)
    if (reviewed.get("status") != "PASS" or reviewed.get("task") != TASK
            or reviewed.get("lock_sha256") != expected_sha or digest(LOCK) != expected_sha
            or reviewed.get("orchestrator_sha256") != digest(Path(__file__))
            or reviewed.get("IS_profile_sha256") != digest(IS_PROFILE)):
        raise ValueError("Exact reviewed IS lock and controller required")
    sources = {p.name: digest(p) for p in (ROOT / "research").glob("*.py")}
    if reviewed.get("research_sources_sha256") != sources:
        raise ValueError("Reviewed code changed")
    final = load(LOCK)
    if final.get("IS_2022_plus_read_bytes") != 0 or final.get("unseen_test_claim") is not False:
        raise ValueError("IS isolation or revealed diagnostic disclosure missing")
    write(OOS / "OOS_SOURCE_BINDING_ATTEMPT.json", {"status": "STARTED", "task": TASK,
                                                   "attempt": 1, "lock_sha256": expected_sha})
    previous = PRIOR / "oos/OOS_INPUTS_FINAL.json"
    last_auth = load(PRIOR / "oos/OOS_CUSTODY_AUTHORIZATION.json")
    if (last_auth["lock_sha256"] != PRIOR_LOCK_SHA or last_auth["manifest_sha256"] != digest(previous)
            or last_auth["status"] != "AUTHORIZED" or last_auth["attempt"] != 1):
        raise ValueError("Previous authorized OOS data manifest changed")
    manifest = normalize(previous)
    for key, expected in OOS_SOURCES.items():
        if manifest["files"][key]["sha256"] != expected:
            raise ValueError(f"Non-authoritative revealed source: {key}")
    manifest["stage1_lock"] = {"path": str(LOCK), "sha256": expected_sha}
    target = OOS / "OOS_INPUTS_FINAL.json"
    write(target, manifest)
    profile = IS_PROFILE.read_text(encoding="utf-8")
    for ref in manifest["files"].values():
        profile += rule("allow", "file-read-data", "literal", ref["path"])
    profile += rule("allow", "file-read-data", "subpath", OOS)
    profile += rule("allow", "file-write*", "subpath", OOS)
    profile += rule("deny", "file-write*", "subpath", IS)
    with OOS_PROFILE.open("x", encoding="utf-8") as f:
        f.write(profile)
    write(OOS_AUTH, {
        "status": "AUTHORIZED", "task": TASK, "attempt": 1, "lock_sha256": expected_sha,
        "manifest_sha256": digest(target), "review_status": "PASS", "review_receipt_path": str(REVIEW),
        "review_receipt_sha256": digest(REVIEW), "oos_profile_sha256": digest(OOS_PROFILE),
        "prior_accepted_oos_manifest_sha256": digest(previous),
        "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    })
    command = ["/usr/bin/time", "-l", "/usr/bin/sandbox-exec", "-f", str(OOS_PROFILE), sys.executable,
               "-B", str(ROOT / "research/run_v2.py"), "oos", "--manifest", str(target), "--out", str(OOS),
               "--lock", str(LOCK), "--expected-sha", expected_sha, "--custody", str(OOS_AUTH)]
    env = {**os.environ, "TMPDIR": str(OOS), "PYTHONDONTWRITEBYTECODE": "1", "OMP_NUM_THREADS": "4",
           "OPENBLAS_NUM_THREADS": "4", "VECLIB_MAXIMUM_THREADS": "4"}
    with (OOS / "ONE_PASS_OOS.log").open("x", encoding="utf-8") as f:
        subprocess.run(command, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT, check=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["setup-is"]:
        setup_is()
    elif sys.argv[1:] == ["witness"]:
        certify_is_sandbox()
    elif len(sys.argv) == 3 and sys.argv[1] == "oos":
        start_oos(sys.argv[2])
    else:
        raise ValueError("Unknown custody command")
