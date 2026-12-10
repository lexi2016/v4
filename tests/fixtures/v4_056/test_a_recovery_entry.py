"""Drive the explicit A-share recovery through its command interface."""
from pathlib import Path
import subprocess
import sys


ENTRY = Path(__file__).resolve().parents[3] / "ops/release_overlays/v4_056/a_recovery.py"


def test_explicit_recovery_cli_requires_a_sealed_intent(tmp_path):
    missing = tmp_path / "missing-intent.json"
    result = subprocess.run(
        [sys.executable, "-B", str(ENTRY), "preflight", "--intent", str(missing)],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2
    assert "A_RECOVERY_INTENT_NOT_SEALED" in result.stdout


def test_recovery_requires_os_network_denial(tmp_path):
    import hashlib
    import json
    import os

    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({
        "schema": "v4.a_qfq_recovery_intent.v1", "recovery_id": "a" * 32,
        "previous_date": 20261209, "target_date": 20261210,
        **{key: "b" * 64 for key in ("generation_id", "computation_dependency_sha256", "baseline_sha256",
            "managed_current_sha256", "snapshot_sha256", "failed_receipt_sha256",
            "sync_receipt_sha256", "release_manifest_sha256")},
    }))
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    env = dict(os.environ, V4_A_QFQ_RECOVERY_INTENT_SHA256=digest(intent),
               V4_A_QFQ_RECOVERY_ENTRY_SHA256=digest(ENTRY))
    result = subprocess.run([sys.executable, "-B", str(ENTRY), "preflight", "--intent", str(intent)],
                            capture_output=True, text=True, env=env, timeout=10)
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"].endswith("A_RECOVERY_NETWORK_FENCE_REQUIRED")


def test_changed_signed_intent_rejects_before_any_other_resolution(tmp_path):
    import hashlib
    import json
    import os

    intent = tmp_path / "intent.json"
    intent.write_text("{}")
    env = dict(os.environ, V4_A_QFQ_RECOVERY_ENTRY_SHA256=hashlib.sha256(ENTRY.read_bytes()).hexdigest(),
               V4_A_QFQ_RECOVERY_INTENT_SHA256="1" * 64)
    result = subprocess.run([sys.executable, "-B", str(ENTRY), "preflight", "--intent", str(intent)],
                            capture_output=True, text=True, env=env, timeout=10)
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"].endswith("A_RECOVERY_INPUT_SHA_MISMATCH")
