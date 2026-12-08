"""Continue the original R07 OOS claim after its metadata-only role check abort."""

from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

from custody_r07 import LOCK, OOS, OOS_AUTH, OOS_PROFILE, REFERENCES, REVIEW, ROOT, TASK, digest, load
from custody_r07 import require_review, write


ORIGINAL = OOS / "OOS_INPUTS_FINAL.json"
ROLE_VIEW = OOS / "OOS_PHASE_ROLE_VIEW.json"
ORIGINAL_CLAIM = OOS / "OOS_ANALYSIS_ATTEMPT_USED.json"
INITIAL_LOG = OOS / "ONE_PASS_OOS.log"
PREFLIGHT = ROOT / "control/OOS_PREPAYLOAD_CONTINUATION_PREFLIGHT.json"
CONT_REVIEW = ROOT / "control/OOS_PREPAYLOAD_CONTINUATION_REVIEW.json"
CONT_CLAIM = OOS / "OOS_CONTINUATION_USED.json"
PAYLOAD_CLAIM = OOS / "OOS_PAYLOAD_EXECUTION_STARTED.json"
CONT_LOG = OOS / "ONE_PASS_OOS_CONTINUED.log"
PAYLOAD_STAGES = ("STAGE_RECEIPT.json", "TRIAL_LEDGER.json", "WB_RISK_CONTROL_SCORECARD_IS_OOS.csv",
                  "ANNUAL_RETURNS_IS_OOS.csv", "CAP_OPEN_RESIDUALS.json")


def original_pre_payload_failure():
    marker = load(ORIGINAL_CLAIM)
    auth = load(OOS_AUTH)
    original = load(ORIGINAL)
    require_review(marker["lock_sha256"])
    log = INITIAL_LOG.read_text(encoding="utf-8")
    if (marker["status"] != "ATTEMPT_CLAIMED" or marker["attempt"] != auth["attempt"] or marker["attempt"] != 1
            or marker["custody_sha256"] != digest(OOS_AUTH)
            or marker["review_receipt_sha256"] != digest(REVIEW)
            or marker["manifest_sha256"] != auth["manifest_sha256"] or marker["manifest_sha256"] != digest(ORIGINAL)
            or any((OOS / path).exists() for path in PAYLOAD_STAGES)
            or log.count("'event': 'oos_attempt_claimed_before_payload'") != 1
            or '"detail": "R07_PHASE_INPUT_ROLES_CHANGED"' not in log
            or "raw = phase_manifest(options.manifest, 'oos', prior_lock)" not in log
            or any(x in log for x in ("risk_control_completed", "baseline_60_bridge", "single_oos_completed"))):
        raise ValueError("Prior attempt was not demonstrably stopped at the expected metadata-only check")
    return marker, original


def prepare():
    marker, original = original_pre_payload_failure()
    count = set(load(ROOT / "is/IS_INPUTS_FINAL.json")["files"])
    if set(original["files"]) != count | {"confirmed_regime"}:
        raise ValueError("Expected precisely the six signed phases plus existing optional confirmed_regime")
    view = {key: value for key, value in original.items() if key != "confirmed_regime"}
    view["files"] = {key: value for key, value in original["files"].items() if key in count}
    write(ROLE_VIEW, view)
    write(PREFLIGHT, {
        "status": "METADATA_ONLY_ABORT_CONFIRMED", "task": TASK, "attempt": 1,
        "lock_sha256": marker["lock_sha256"], "original_claim_sha256": digest(ORIGINAL_CLAIM),
        "initial_failure_log_sha256": digest(INITIAL_LOG), "original_manifest_sha256": digest(ORIGINAL),
        "role_view_sha256": digest(ROLE_VIEW), "unchanged_optional_role": original["files"]["confirmed_regime"],
        "continuation_code_sha256": digest(Path(__file__)), "OOS_profile_sha256": digest(OOS_PROFILE),
        "initial_outcome": "CLAIMED_BUT_FAILED_BEFORE_INPUT_VALIDATION_OR_PIPELINE_ANALYSIS",
        "planned_evaluation_source": "original signed manifest with optional confirmed_regime and unchanged lock binding",
        "payload_evaluations_before_continuation": 0,
    })
    print(f"Metadata-only abort confirmed, continuation preflight SHA {digest(PREFLIGHT)}", flush=True)


def approved():
    original_pre_payload_failure()
    record = load(PREFLIGHT)
    review = load(CONT_REVIEW)
    expected = {
        "task": TASK, "status": "PASS_PRE_PAYLOAD_CONTINUATION", "attempt": 1, "independent": True,
        "reviewer_role": "sol_high_reviewer", "lock_sha256": digest(LOCK),
        "original_claim_sha256": digest(ORIGINAL_CLAIM), "original_manifest_sha256": digest(ORIGINAL),
        "role_view_sha256": digest(ROLE_VIEW), "preflight_sha256": digest(PREFLIGHT),
        "continuation_code_sha256": digest(Path(__file__)), "OOS_profile_sha256": digest(OOS_PROFILE),
        "payload_evaluations_before_continuation": 0,
    }
    if (not review.get("reviewer") or not review.get("writer") or review["reviewer"] == review["writer"]
            or any(review.get(key) != value for key, value in expected.items())
            or any(record.get(key) != expected[key] for key in (
                "original_claim_sha256", "original_manifest_sha256", "role_view_sha256", "continuation_code_sha256"))):
        raise ValueError("Exact independent continuation approval is missing")
    return expected


def evaluate():
    expected = approved()
    if (load(CONT_CLAIM).get("status") != "CONTINUED_ORIGINAL_CLAIM"
            or load(CONT_CLAIM).get("review_receipt_sha256") != digest(CONT_REVIEW)):
        raise ValueError("Continuation controller claim missing")
    sys.path.insert(0, str(ROOT / "research"))
    import run_r07 as runner

    inputs, pipeline, checkpoint, prior_lock, executed = runner.bind_sources(REFERENCES)
    frozen_identity = load(LOCK)["identity"]
    runner.validate_identity(frozen_identity)
    if executed != frozen_identity["executed_dependency_sha256"]:
        raise ValueError("Rebound runtime dependency inventory differs from R07 lock")
    _, frozen = runner.verify_oos_lock(inputs, pipeline, frozen_identity, LOCK, expected["lock_sha256"])
    roles = runner.phase_manifest(ROLE_VIEW, "oos", prior_lock)
    original = load(ORIGINAL)
    original_six = {key: value for key, value in original.items() if key != "confirmed_regime"}
    original_six["files"] = {key: value for key, value in original["files"].items() if key != "confirmed_regime"}
    if (roles != original_six or "confirmed_regime" not in original["files"]
            or roles["stage1_lock"] != {"path": str(LOCK), "sha256": expected["lock_sha256"]}):
        raise ValueError("Role projection unexpectedly changed a source or lock")
    write(PAYLOAD_CLAIM, {
        "status": "ORIGINAL_ATTEMPT_PAYLOAD_ENTERED", "attempt": 1, "task": TASK, "lock_sha256": expected["lock_sha256"],
        "original_custody_claim_sha256": digest(ORIGINAL_CLAIM), "continuation_claim_sha256": digest(CONT_CLAIM),
        "original_manifest_sha256": digest(ORIGINAL), "references_sha256": digest(REFERENCES),
    })
    pipeline.log("original_oos_attempt_entered_payload", attempt=1, original_claim=str(ORIGINAL_CLAIM))
    # The previous runner admits confirmed_regime as a named optional reader role.
    manifest = inputs.source_manifest(ORIGINAL, is_only=False)
    receipt = pipeline.analyze(manifest, OOS, "oos", checkpoint, frozen)
    runner.validate_identity(frozen_identity)
    inputs.write_json(OOS / pipeline.RECEIPT, dict(task=TASK, **receipt, status="COMPLETED"))
    pipeline.log("single_oos_completed", scorecard_rows=receipt["scorecard_rows"])


def launch():
    proof = approved()
    write(CONT_CLAIM, {**proof, "status": "CONTINUED_ORIGINAL_CLAIM", "review_receipt_sha256": digest(CONT_REVIEW),
                       "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()})
    cmd = ["/usr/bin/time", "-l", "/usr/bin/sandbox-exec", "-f", str(OOS_PROFILE), sys.executable,
           "-B", str(Path(__file__).resolve()), "evaluate"]
    env = {**os.environ, "TMPDIR": str(OOS), "PYTHONDONTWRITEBYTECODE": "1", "OMP_NUM_THREADS": "4",
           "OPENBLAS_NUM_THREADS": "4", "VECLIB_MAXIMUM_THREADS": "4"}
    with CONT_LOG.open("x", encoding="utf-8") as log:
        subprocess.run(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["prepare"]:
            prepare()
        case ["launch"]:
            launch()
        case ["evaluate"]:
            evaluate()
        case _:
            raise ValueError("Unknown recovery phase")
