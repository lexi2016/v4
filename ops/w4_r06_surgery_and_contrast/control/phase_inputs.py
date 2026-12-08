"""Rebind the frozen R05 data without copying rows and enforce R06 phase custody."""

from datetime import datetime
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
HOME_PATH = Path.home()
ARCHIVE = HOME_PATH / "Desktop/待删除文件夹"
PRIOR_NAME = "V4_W4_TOP200_WHITEBOX_RSI_LOOP_01_20261208"
PRIOR = ARCHIVE / PRIOR_NAME
OLD_ROOT = ROOT.parent / PRIOR_NAME
LOCK = ROOT / "is/W4_R06_STAGE1_LOCK.json"
IS_PROFILE = ROOT / "control/is.bound.sandbox.sb"
OOS_PROFILE = ROOT / "control/oos.sandbox.sb"
REVIEW = ROOT / "control/PRE_OOS_REVIEW_RECEIPT.json"
ROLE = "OWNER_AUTHORIZED_PROXY_RESEARCH"
TASK = "V4-W4-R06-R3-SURGERY-AND-TOP200-CONTRAST-01"
OOS_AUTH = ROOT / "oos/OOS_CUSTODY_AUTHORIZATION.json"
LOCK_R05 = "1da6a7ed443fd26c963c19621af4f2fd33d87ed2e98239639fe25c7920e80181"
ZIP_R05 = "78a81fe5d83827d6003bd47261044e1e7a292dcbbaf5c2833dc5fdfe77368a3c"


def load(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    with Path(path).open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def write(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def normalize(source):
    prior = load(source)
    value = {"files": {}, "incumbent_policy": prior["incumbent_policy"]}
    for key, entry in prior["files"].items():
        data_path = Path(entry["path"])
        if data_path.is_relative_to(OLD_ROOT):
            data_path = PRIOR / data_path.relative_to(OLD_ROOT)
        if data_path.is_symlink() or data_path.stat().st_size != entry["bytes"]:
            raise ValueError(f"Frozen input identity differs for {key}")
        value[key] = str(data_path)
        value["files"][key] = {**entry, "path": str(data_path)}
    return value


def rule(verb, operation, mode, path):
    return f"({verb} {operation} ({mode} {json.dumps(str(path), ensure_ascii=False)}))\n"


def prepare_is():
    raw = PRIOR / "is/IS_INPUTS_FINAL.json"
    archived_lock = PRIOR / "is/full/W4_RSI_LOOP_FINAL_LOCK.json"
    archived_zip = PRIOR / "delivery" / f"{PRIOR_NAME}.zip"
    if digest(archived_lock) != LOCK_R05 or digest(archived_zip) != ZIP_R05:
        raise ValueError("R05 package or lock changed")
    r05 = load(archived_lock)
    if digest(raw) != r05["IS_manifest"]["sha256"]:
        raise ValueError("R05 original IS manifest SHA mismatch")
    manifest = normalize(raw)
    for key, item in manifest["files"].items():
        if item["sha256"] != r05["IS_inputs"][key]["sha256"]:
            raise ValueError(f"R05 IS source pin mismatch: {key}")
        if key in ("quotes", "pool") and item["max_date"] != "2021-12-31":
            raise ValueError(f"Non-IS input: {key}")
    write(ROOT / "is/IS_INPUTS_FINAL.json", manifest)
    reference = PRIOR / "control/is.sandbox.sb"
    profile = reference.read_text(encoding="utf-8").replace(str(OLD_ROOT), str(ROOT))
    if "(deny network*)" not in profile:
        raise ValueError("Required network isolation rule missing")
    profile += rule("allow", "file-read-data", "subpath", PRIOR / "research")
    for item in manifest["files"].values():
        profile += rule("allow", "file-read-data", "literal", item["path"])
    profile += rule("allow", "file-read-data", "subpath", ROOT / "is")
    with IS_PROFILE.open("x", encoding="utf-8") as out:
        out.write(profile)
    write(ROOT / "control/INPUT_PROVENANCE.json", {
        "task": TASK, "owner_scope": ROLE, "pit_certified": False, "FIT": 0,
        "signed_r05_zip_sha256": ZIP_R05, "signed_r05_lock_sha256": LOCK_R05,
        "prior_is_manifest_sha256": digest(raw), "r06_is_manifest_sha256": digest(ROOT / "is/IS_INPUTS_FINAL.json"),
        "source_roles": manifest["files"], "static_name_ST_basis": "2025–2026 with 2024 retained fallback",
        "static_industry": "STATIC_INDUSTRY_EXPLORATORY_ONLY",
        "logical_remap_only": True, "copied_market_data_bytes": 0,
    })


def witness():
    import errno

    active = ROOT.parent / "V4_POOL_20Y_PROP_QFQ_20261207"
    prohibited = [
        active / "PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet",
        active / "PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet",
        active / "TC20Y_PROP_QFQ_DAILY_ROUTING.csv",
        PRIOR / "oos/OOS_INPUTS_BOUND.json",
        PRIOR / "oos/INCUMBENT_W2_INTENTS_OOS.csv.gz",
        ARCHIVE / "V4_W2_R10_FINAL_INTEGRATION_20261207/frozen/W2_FROZEN_SIGNALS.parquet",
        ARCHIVE / "B1_60_FINAL_20261207/evidence/LOCKED_OOS_SIGNALS_60.parquet",
        PRIOR / "oos/full/TOP200_RECENT_2025_2026_SAMPLES.csv.gz",
    ]
    blocked = []
    for path in prohibited:
        try:
            with path.open("rb"):
                raise RuntimeError(f"Unsealed file accessible: {path}")
        except OSError as problem:
            if problem.errno != errno.EPERM:
                raise
            blocked.append({"path": str(path), "errno": problem.errno, "bytes_read": 0})
    source = ROOT / "is/IS_INPUTS_FINAL.json"
    manifest = load(source)
    allowed = []
    for key, identity in manifest["files"].items():
        if digest(identity["path"]) != identity["sha256"]:
            raise ValueError(f"Allowed file SHA mismatch: {key}")
        allowed.append({"key": key, "path": identity["path"]})
    write(ROOT / "is/IS_SANDBOX_WITNESS_EXECUTION.json", {
        "status": "PASS", "phase": "IS", "task": TASK, "profile_path": str(IS_PROFILE),
        "profile_sha256": digest(IS_PROFILE), "blocked_open_attempts": blocked, "allowed_input_opens": allowed,
        "IS_inputs_manifest_sha256": digest(source), "IS_2022_plus_quote_bytes": 0,
        "IS_2022_plus_parquet_footer_bytes": 0, "IS_2022_plus_read_bytes": 0,
        "network_allowed": False, "is_input_max_date": "2021-12-31", "owner_scope": ROLE,
        "pit_certified": False,
    })
    print(f"PASS IS custodian: {len(allowed)} exact pins readable, {len(blocked)} forbidden opens denied", flush=True)


def prepare_oos(expected_sha):
    review = load(REVIEW)
    if (review.get("status") != "PASS" or review.get("task") != TASK
            or review.get("lock_sha256") != expected_sha or digest(LOCK) != expected_sha
            or review.get("orchestrator_sha256") != digest(Path(__file__))
            or review.get("IS_profile_sha256") != digest(IS_PROFILE)):
        raise ValueError("R06 reviewed exact IS lock and orchestration are required")
    sources = {p.name: digest(p) for p in (ROOT / "research").glob("*.py")}
    if review.get("research_sources_sha256") != sources:
        raise ValueError("R06 approved evaluator sources changed")
    own_lock = load(LOCK)
    if own_lock.get("IS_2022_plus_read_bytes") != 0:
        raise ValueError("R06 missing physical IS isolation")
    # Fail before touching any OOS manifest if the authorization marker exists.
    marker = ROOT / "oos/OOS_SOURCE_BINDING_ATTEMPT.json"
    write(marker, {"status": "STARTED", "task": TASK, "attempt": 1, "lock_sha256": expected_sha})
    source = PRIOR / "oos/OOS_INPUTS_BOUND.json"
    prior_auth = load(PRIOR / "oos/OOS_ANALYSIS_AUTHORIZATION.json")
    if (prior_auth["lock_sha256"] != LOCK_R05 or prior_auth["manifest_sha256"] != digest(source)
            or prior_auth["attempt"] != 1 or prior_auth["status"] != "AUTHORIZED"):
        raise ValueError("Previously admitted OOS input manifest changed")
    manifest = normalize(source)
    manifest["stage1_lock"] = {"path": str(LOCK), "sha256": expected_sha}
    anchors = {
        "quotes": "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868",
        "pool": "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72",
        "calendar": "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12",
    }
    for key, expected in anchors.items():
        if manifest["files"][key]["sha256"] != expected:
            raise ValueError(f"Non-authoritative OOS source: {key}")
    path = ROOT / "oos/OOS_INPUTS_FINAL.json"
    write(path, manifest)
    profile = IS_PROFILE.read_text(encoding="utf-8")
    for identity in manifest["files"].values():
        profile += rule("allow", "file-read-data", "literal", identity["path"])
    profile += rule("allow", "file-read-data", "subpath", ROOT / "oos")
    profile += rule("allow", "file-write*", "subpath", ROOT / "oos")
    profile += rule("deny", "file-write*", "subpath", ROOT / "is")
    with OOS_PROFILE.open("x", encoding="utf-8") as book:
        book.write(profile)
    write(OOS_AUTH, {
        "status": "AUTHORIZED", "task": TASK, "attempt": 1, "lock_sha256": expected_sha,
        "manifest_sha256": digest(path), "review_status": "PASS", "review_receipt_path": str(REVIEW),
        "review_receipt_sha256": digest(REVIEW), "oos_profile_sha256": digest(OOS_PROFILE),
        "prior_oos_authority_manifest_sha256": digest(source),
        "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    })
    command = ["/usr/bin/time", "-l", "/usr/bin/sandbox-exec", "-f", str(OOS_PROFILE), sys.executable,
               "-B", str(ROOT / "research/run_r06.py"), "oos", "--manifest", str(path), "--out", str(ROOT / "oos"),
               "--lock", str(LOCK), "--expected-sha", expected_sha, "--custody", str(OOS_AUTH)]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "OMP_NUM_THREADS": "4",
           "OPENBLAS_NUM_THREADS": "4", "VECLIB_MAXIMUM_THREADS": "4"}
    with (ROOT / "oos/ONE_PASS_OOS.log").open("x", encoding="utf-8") as log:
        subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)


if __name__ == "__main__":
    if sys.argv[1] == "is":
        prepare_is()
    elif sys.argv[1] == "witness":
        witness()
    elif sys.argv[1] == "oos":
        prepare_oos(sys.argv[2])
    else:
        raise ValueError("Unknown custody phase")
