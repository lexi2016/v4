"""Verify the exact runtime overlay against archived receipt bindings in scratch."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def verify_legacy_empty_rejected(publisher, date: str, scratch: Path) -> None:
    safe = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
    source = scratch / "input"
    source.mkdir()
    receipt = {"target_date": date, "status": "READY", "coverage_rate": 1.0, "row_count": 1,
               "sha256": "1" * 64, **safe}

    def write(path, value):
        path.write_text(json.dumps(value))
        return path

    write(source / f"hk-{date}.json", receipt)
    close = write(source / "close.json", {"trade_date": date, "status": "MODEL_REVIEW_READY", **safe})
    close_receipt = write(source / "close-receipt.json", {
        "trade_date": date, "source_sha256": publisher._sha256(close), "payload_path": close.name,
    })
    panel = write(source / "panel.json", {"trade_date": date})
    panel_pointer = source / "panel.current"
    panel_pointer.write_text(str(panel))
    for field in ("row_count", "coverage_rate"):
        output = scratch / field
        write(source / f"a-{date}.json", {**receipt, field: 0})
        with patch.object(publisher, "_formal_data_root", lambda: output):
            captured = io.StringIO()
            with contextlib.redirect_stdout(captured):
                rc = publisher.main([
                    "--date", date, "--data-root", str(output), "--producer-receipt-root", str(source),
                    "--selector-pointer", str(panel_pointer), "--backtest-pointer", str(panel_pointer),
                    "--close-review-path", str(close), "--close-review-receipt", str(close_receipt),
                ])
        lane = json.loads(captured.getvalue())["lanes"]["A"]
        assert rc == 2 and lane["status"] == "CANNOT_CONFIRM", (field, rc, lane["status"])
        assert lane["reason"] == "A_PRODUCER_EMPTY_OUTPUT", (field, lane["reason"])


def main() -> None:
    original_app, publisher_file, executor_file, archived = map(Path, sys.argv[1:])
    source_root = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(original_app), str(source_root)]
    publisher = load("ops.publish_research_panel_runtime_receipt", publisher_file)
    executor = load("infrastructure.scheduling.executor_registry_review", executor_file)

    a = json.loads((archived / "20261209_ashare_research_panel.json").read_bytes())
    hk = json.loads((archived / "20261209_hkconnect_research_panel.json").read_bytes())
    date = a["business_date"]
    exact_inputs = {
        "V4_RESEARCH_PANEL_RECEIPT_ROOT": str(Path(a["source_receipt_path"]).parent),
        "V4_SELECTOR_POINTER": a["selector_pointer_path"],
        "V4_BACKTEST_POINTER": a["backtest_pointer_path"],
        "V4_CLOSE_REVIEW_PATH": hk["close_review_path"],
        "V4_CLOSE_REVIEW_RECEIPT": hk["close_review_receipt_path"],
    }
    assert a["business_date"] == hk["business_date"] == "20261209"
    with tempfile.TemporaryDirectory(prefix="v4-045-panel-evidence-") as scratch:
        scratch = Path(scratch).resolve()
        verify_legacy_empty_rejected(publisher, date, scratch)
        output = scratch / "data"

        class IsolatedExecutor:
            data_root = output
            selector_data_root = None
            calls = []

            def _run(self, module_name, argv):
                assert module_name == publisher.__name__
                self.calls.append(argv)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = publisher.main(argv)
                return {"status": "SUCCEEDED" if code == 0 else "FAILED", "rc": code, "stdout": out.getvalue()}

            def _decoded_stdout(self, result):
                return json.loads(result["stdout"])

        fake_executor = IsolatedExecutor()
        with patch.object(publisher, "_formal_data_root", lambda: output), patch.dict(os.environ, exact_inputs):
            seeds = {}
            for lane, node in (("A", "ashare_research_panel"), ("HK", "hkconnect_research_panel")):
                source = Path(a["source_receipt_path"] if lane == "A" else hk["source_receipt_path"])
                path = output / "runtime_graph" / "evidence" / "research_panel_status" / date / f"{node}.json"
                seed = publisher._base(node, date, source, "", status="CANNOT_CONFIRM", reason="ISOLATED_TEST_SEED")
                seeds[lane] = publisher._commit_lane(path, seed, supersedes_sha256=None)["canonical_sha256"]
            request = SimpleNamespace(business_date=date)
            result = executor._research_panel_runtime_evidence(fake_executor, request)
            arg = fake_executor.calls[0]
            assert json.loads(arg[arg.index("--supersedes-sha256") + 1]) == seeds
            assert result["rc"] == 0 and result["evidence_status"] == "PARTIAL"
            lanes = result["source_result"]["lanes"]
            assert lanes["A"]["status"] == lanes["HK"]["status"] == "PARTIAL"
            assert lanes["A"]["row_count"] == 5518
            assert lanes["A"]["qfq_raw_accepted_count"] == 5575
            assert lanes["A"]["qfq_eligible_target_count"] == 5579
            assert lanes["A"]["qfq_factor_excluded_count"] == 57
            assert lanes["A"]["qfq_raw_quarantined_count"] == 267
            assert lanes["A"]["qfq_accepted_coverage_rate"] == 5518 / 5579
            assert all(x["supersedes_sha256"] == seeds[lane] for lane, x in lanes.items())
            assert lanes["A"]["selector_artifact_sha256"] == a["selector_artifact_sha256"]
            assert lanes["A"]["backtest_artifact_sha256"] == a["backtest_artifact_sha256"]
            paths = {key: Path(path) for key, path in result["source_result"]["paths"].items()}
            before = {key: path.read_bytes() for key, path in paths.items()}
            replay = executor._research_panel_runtime_evidence(fake_executor, request)
            assert replay["rc"] == 0 and replay["evidence_status"] == "PARTIAL"
            assert all(x["publication_status"] == "NOOP" for x in replay["source_result"]["lanes"].values())
            assert {key: path.read_bytes() for key, path in paths.items()} == before

    print(json.dumps({
        "source_coverage": {"raw_input": lanes["A"]["coverage_rate"], "qfq_output": lanes["A"]["qfq_accepted_coverage_rate"]},
        "publication_rc": result["rc"], "scheduler_status": result["status"], "evidence_status": result["evidence_status"],
        "A_raw_ready": 5575, "A_qfq_paired": 5518, "A_factor_excluded": 57, "HK": lanes["HK"]["status"],
        "same_input_replay": "NOOP", "output_writes": "SCRATCH_ONLY",
    }, sort_keys=True))


if __name__ == "__main__":
    main()
