"""Run the installed Main 17:30 scheduler, dispatcher and publisher together."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


DATE = "20261210"
SAFETY = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read(path):
    return json.loads(path.read_bytes())


def test_main_1730_entry_publishes_and_supersedes_real_receipts(tmp_path):
    configured = os.environ.get("V4_MAIN_SCHEDULER_APP")
    if not configured:
        pytest.skip("requires a sealed Main scheduler application to replay")
    app = Path(configured).resolve(strict=True)
    home = tmp_path / "isolated-home"
    state = home / "Library/Application Support/com.lexi.v4.local/state"
    data = state / "data"
    data.mkdir(parents=True)
    inputs = state / "evidence"
    producer = inputs / "producer"
    producer.mkdir(parents=True)
    pointers = {}
    for role in ("selector", "backtest"):
        artifact = inputs / f"{role}.json"
        _json(artifact, {"trade_date": DATE, "rows": [{"symbol": "A.600000"}]})
        pointers[role] = inputs / f"{role}.current"
        pointers[role].write_text(str(artifact))
    close = inputs / "close.json"
    close_sha = _json(close, {"schema_version": "v3_5.close_review.v1", "trade_date": DATE,
                              "status": "MODEL_REVIEW_READY", **SAFETY})
    close_receipt = inputs / "close-receipt.json"
    _json(close_receipt, {"schema_version": "v3_import_receipt.v1", "payload_path": close.name,
                          "source_sha256": close_sha, "trade_date": DATE})
    env = {
        "HOME": str(home), "PATH": os.environ["PATH"], "TZ": "Asia/Shanghai",
        "PYTHONDONTWRITEBYTECODE": "1", "RESEARCH_ONLY": "true",
        "V4_RESEARCH_PANEL_RECEIPT_ROOT": str(producer),
        "V4_SELECTOR_POINTER": str(pointers["selector"]),
        "V4_BACKTEST_POINTER": str(pointers["backtest"]),
        "V4_CLOSE_REVIEW_PATH": str(close), "V4_CLOSE_REVIEW_RECEIPT": str(close_receipt),
    }

    def dispatch(name):
        ledger = tmp_path / name
        run = subprocess.run(
            [sys.executable, "-B", "-m", "ops.run_v4_macos_scheduler", "--slot", "1730",
             "--date", DATE, "--data-root", str(data), "--ledger-root", str(ledger),
             "--timeout-seconds", "30"],
            cwd=app, env=env, capture_output=True, text=True, timeout=60, check=False,
        )
        output = json.loads(run.stdout)
        assert (output["slot"], output["target_date"]) == ("1730", "20261211")
        # The independent preselection provider roots were deliberately not supplied.
        assert run.returncode == 1, (run.stdout, run.stderr)
        dispatch_receipt = _read(ledger / output["receipt_path"])
        by_workload = {item["workload_id"]: item for item in dispatch_receipt["workload_results"]}
        assert by_workload["preselection_pools"]["status"] == "FAILED"
        return by_workload["research_panel_runtime_evidence"]

    first = dispatch("missing-input-ledger")
    assert first["modules"] == ["ops.publish_research_panel_runtime_receipt"], first
    assert first["status"] == "FAILED"
    evidence = data / "runtime_graph/evidence/research_panel_status" / DATE
    names = {"A": "ashare_research_panel", "HK": "hkconnect_research_panel"}
    before = {lane: _read(evidence / f"{node}.json") for lane, node in names.items()}
    assert {item["status"] for item in before.values()} == {"CANNOT_CONFIRM"}

    source_sha = {}
    for lane, rows in (("A", 58), ("HK", 100)):
        source_sha[lane] = _json(producer / f"{lane.lower()}-{DATE}.json", {
            "schema_version": "v3.macos.research_panel_receipt.v1", "lane": lane,
            "target_date": DATE, "status": "READY", "row_count": rows,
            "coverage_rate": 1.0, "sha256": "a" * 64, **SAFETY,
        })
    result = dispatch("complete-input-ledger")
    assert (result["status"], result["exit_code"]) == ("SUCCEEDED", 0), result
    for lane, node in names.items():
        after = _read(evidence / f"{node}.json")
        assert after["status"] == "READY", after
        assert after["source_receipt_sha256"] == source_sha[lane]
        assert after["supersedes_sha256"] == before[lane]["canonical_sha256"]
        assert all(after[key] is value for key, value in SAFETY.items())
