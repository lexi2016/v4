"""Resolve registered source paths, enforce the physical IS boundary, launch OOS once."""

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
IS, OOS = ROOT / "is", ROOT / "oos"
REFERENCES = ROOT / "control/SOURCE_REGISTRY.json"
IS_PROFILE = ROOT / "control/is.bound.sandbox.sb"
OOS_PROFILE = ROOT / "control/oos.sandbox.sb"
LOCK = IS / "W4_R07_STAGE1_LOCK.json"
REVIEW = ROOT / "control/PRE_OOS_REVIEW_RECEIPT.json"
OOS_AUTH = OOS / "OOS_CUSTODY_AUTHORIZATION.json"
TASK = "V4-W4-R07-WHITEBOX-RISK-CONTROL"
SCOPE = "OWNER_AUTHORIZED_PROXY_RESEARCH"
REVEALED_PINS = {
    "quotes": "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868",
    "pool": "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72",
    "calendar": "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12",
}


def load(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    with Path(path).open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def write(path, obj):
    with Path(path).open("x", encoding="utf-8") as output:
        json.dump(obj, output, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        output.write("\n")


def registered_pin(registry, name):
    item = registry[name]
    path = Path(item["path"])
    if not path.is_absolute() or path.is_symlink() or path.stat().st_size != item["bytes"]:
        raise ValueError(f"Direct identity failed for {name}")
    if digest(path) != item["sha256"]:
        raise ValueError(f"SHA-256 failed for {name}")
    return path


def sb_rule(verb, operation, match, path):
    return f"({verb} {operation} ({match} {json.dumps(str(path), ensure_ascii=False)}))\n"


def phase_manifest(path):
    source = load(path)
    manifest = {"files": {}, "incumbent_policy": source["incumbent_policy"]}
    for key, item in source["files"].items():
        input_path = Path(item["path"])
        if not input_path.is_absolute() or input_path.is_symlink() or input_path.stat().st_size != item["bytes"]:
            raise ValueError(f"Registered source failed file identity: {key}")
        manifest[key] = str(input_path)
        manifest["files"][key] = item
    return manifest


def setup_is():
    registry = load(REFERENCES)
    lock = load(registered_pin(registry, "r06_lock"))
    raw = registered_pin(registry, "r06_is_manifest")
    checkpoint = registered_pin(registry, "r06_h10_checkpoint")
    prior_profile = registered_pin(registry, "r06_is_profile")
    if (lock["IS_source_manifest"]["sha256"] != digest(raw)
            or lock["IS_outputs"][checkpoint.name]["sha256"] != digest(checkpoint)
            or lock["sandbox"]["profile_sha256"] != digest(prior_profile)):
        raise ValueError("R06 manifest, checkpoint or sandbox not bound to its frozen lock")
    old_root = Path(lock["IS_source_manifest"]["path"]).parents[1]
    manifest = phase_manifest(raw)
    for key, item in manifest["files"].items():
        if lock["IS_inputs"][key]["sha256"] != item["sha256"]:
            raise ValueError(f"Prior IS identity changed: {key}")
        if key in ("quotes", "pool") and item["max_date"] != "2021-12-31":
            raise ValueError(f"Input admits revealed dates: {key}")
    target = IS / "IS_INPUTS_FINAL.json"
    write(target, manifest)
    profile = prior_profile.read_text(encoding="utf-8").replace(str(old_root), str(ROOT))
    if "(deny network*)" not in profile:
        raise ValueError("Profile must deny networking")
    for directory in (ROOT / "control", ROOT / "research", IS,
                      Path(registry["r05_research_dir"]), Path(registry["r06_research_dir"])):
        profile += sb_rule("allow", "file-read-data", "subpath", directory)
    for item in manifest["files"].values():
        profile += sb_rule("allow", "file-read-data", "literal", item["path"])
    for key in ("r06_lock", "r06_h10_checkpoint", "r06_is_manifest", "r06_trial_ledger", "r06_cv_scorecard"):
        if key in registry:
            profile += sb_rule("allow", "file-read-data", "literal", registry[key]["path"])
    with IS_PROFILE.open("x", encoding="utf-8") as file:
        file.write(profile)
    witness_orig = load(registered_pin(registry, "r06_sandbox_proof"))
    prohibited = [x["path"] for x in witness_orig["blocked_open_attempts"]]
    revealed = Path(registry["r06_oos_manifest_path"])
    prohibited.extend((str(revealed), str(revealed.parent / "WHITEBOX_AND_SURGERY_SCORECARD_IS_OOS.csv")))
    write(ROOT / "control/IS_CONTAINMENT_ROUTE.json", {
        "task": TASK, "status": "REGISTERED", "forbidden_paths": list(dict.fromkeys(prohibited)),
        "registry_sha256": digest(REFERENCES), "manifest_sha256": digest(target),
        "profile_sha256": digest(IS_PROFILE), "network_allowed": False,
        "dataset_disposition": "reference in place, no copied market table", "FIT_expected": 0,
    })


def witness_inside_is():
    route = load(ROOT / "control/IS_CONTAINMENT_ROUTE.json")
    denied, allowed = [], []
    for forbidden in route["forbidden_paths"]:
        try:
            with Path(forbidden).open("rb"):
                raise ValueError(f"Prohibited source opened: {forbidden}")
        except OSError as error:
            if error.errno != errno.EPERM:
                raise
            denied.append({"path": forbidden, "errno": error.errno, "bytes_read": 0})
    manifest = IS / "IS_INPUTS_FINAL.json"
    for key, item in load(manifest)["files"].items():
        if digest(item["path"]) != item["sha256"]:
            raise ValueError(f"Allowed source failed SHA: {key}")
        allowed.append({"key": key, "path": item["path"]})
    write(IS / "IS_SANDBOX_WITNESS_EXECUTION.json", {
        "task": TASK, "status": "PASS", "phase": "IS", "pit_certified": False, "owner_scope": SCOPE,
        "IS_inputs_manifest_sha256": digest(manifest), "profile_path": str(IS_PROFILE),
        "profile_sha256": digest(IS_PROFILE), "is_input_max_date": "2021-12-31",
        "blocked_open_attempts": denied, "allowed_input_opens": allowed, "network_allowed": False,
        "IS_2022_plus_quote_bytes": 0, "IS_2022_plus_parquet_footer_bytes": 0,
        "IS_2022_plus_read_bytes": 0,
    })
    print(f"PASS IS isolation: {len(allowed)} exact inputs and {len(denied)} denied opens", flush=True)


def require_review(lock_sha):
    review = load(REVIEW)
    zero_facts = {"FIT": 0, "IS_2022_plus_quote_bytes": 0, "IS_2022_plus_parquet_footer_bytes": 0,
                  "IS_2022_plus_read_bytes": 0}
    actual = {"task": TASK, "status": "PASS", "lock_sha256": lock_sha,
              "reviewer_role": "sol_high_reviewer", "independent": True, **zero_facts,
              "orchestrator_sha256": digest(Path(__file__)), "IS_profile_sha256": digest(IS_PROFILE),
              "references_sha256": digest(REFERENCES),
              "research_sources_sha256": {p.name: digest(p) for p in (ROOT / "research").glob("*.py")}}
    if (not review.get("reviewer") or not review.get("writer") or review["reviewer"] == review["writer"]
            or digest(LOCK) != lock_sha or any(review.get(k) != v for k, v in actual.items())):
        raise ValueError("Current frozen evidence does not match exact independent OOS approval")
    current = load(LOCK)
    if any(current.get(k) != v for k, v in zero_facts.items()):
        raise ValueError("IS isolation or zero FIT evidence missing")


def start_oos(lock_sha):
    require_review(lock_sha)
    write(OOS / "OOS_SOURCE_BINDING_ATTEMPT.json", {
        "status": "STARTED", "task": TASK, "attempt": 1, "lock_sha256": lock_sha,
    })
    registry = load(REFERENCES)
    source = Path(registry["r06_oos_manifest_path"])
    old_auth = load(registry["r06_oos_authorization_path"])
    if (old_auth["status"] != "AUTHORIZED" or old_auth["attempt"] != 1
            or old_auth["manifest_sha256"] != digest(source)
            or old_auth["lock_sha256"] != registry["r06_lock"]["sha256"]):
        raise ValueError("Prior authorized revealed inputs changed")
    manifest = phase_manifest(source)
    for key, value in REVEALED_PINS.items():
        if manifest["files"][key]["sha256"] != value:
            raise ValueError(f"Revealed authoritative source mismatch: {key}")
    manifest["stage1_lock"] = {"path": str(LOCK), "sha256": lock_sha}
    target = OOS / "OOS_INPUTS_FINAL.json"
    write(target, manifest)
    profile = IS_PROFILE.read_text(encoding="utf-8")
    for item in manifest["files"].values():
        profile += sb_rule("allow", "file-read-data", "literal", item["path"])
    for command in (("allow", "file-read-data", OOS), ("allow", "file-write*", OOS), ("deny", "file-write*", IS)):
        profile += sb_rule(command[0], command[1], "subpath", command[2])
    with OOS_PROFILE.open("x", encoding="utf-8") as f:
        f.write(profile)
    write(OOS_AUTH, {
        "status": "AUTHORIZED", "task": TASK, "attempt": 1, "lock_sha256": lock_sha,
        "manifest_sha256": digest(target), "review_status": "PASS", "review_receipt_path": str(REVIEW),
        "review_receipt_sha256": digest(REVIEW), "oos_profile_sha256": digest(OOS_PROFILE),
        "references_sha256": digest(REFERENCES), "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    })
    command = ["/usr/bin/time", "-l", "/usr/bin/sandbox-exec", "-f", str(OOS_PROFILE), sys.executable, "-B",
               str(ROOT / "research/run_r07.py"), "oos", "--references", str(REFERENCES), "--manifest", str(target),
               "--out", str(OOS), "--lock", str(LOCK), "--expected-sha", lock_sha, "--custody", str(OOS_AUTH)]
    env = {**os.environ, "TMPDIR": str(OOS), "PYTHONDONTWRITEBYTECODE": "1", "OMP_NUM_THREADS": "4",
           "OPENBLAS_NUM_THREADS": "4", "VECLIB_MAXIMUM_THREADS": "4"}
    with (OOS / "ONE_PASS_OOS.log").open("x", encoding="utf-8") as log:
        subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["setup-is"]:
        setup_is()
    elif sys.argv[1:] == ["witness"]:
        witness_inside_is()
    elif len(sys.argv) == 3 and sys.argv[1] == "oos":
        start_oos(sys.argv[2])
    else:
        raise ValueError("Unknown R07 custody command")
