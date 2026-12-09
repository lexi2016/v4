from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest


SAFETY = {
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _set_pointed_artifact_dates(pointer: Path, dates: list[str]) -> None:
    artifact = Path(pointer.read_text(encoding="utf-8").strip())
    _write_json(artifact, {"rows": [{"trade_date": value} for value in dates]})


def _fixtures(tmp_path: Path) -> dict[str, Path]:
    date = "20260821"
    producer = tmp_path / "producer-receipts"
    selector_artifact = tmp_path / "selector-20260821.json"
    backtest_artifact = tmp_path / "backtest-20260821.json"
    selector_pointer = tmp_path / "selector.current"
    backtest_pointer = tmp_path / "backtest.current"
    _write_json(selector_artifact, {"trade_date": date, "rows": [{"symbol": "A.600000"}]})
    _write_json(backtest_artifact, {"trade_date": date, "rows": [{"symbol": "A.600000"}]})
    selector_pointer.write_text(str(selector_artifact), encoding="utf-8")
    backtest_pointer.write_text(str(backtest_artifact), encoding="utf-8")
    _write_json(
        producer / f"a-{date}.json",
        {
            "schema_version": "v3.macos.research_panel_receipt.v1",
            "lane": "A",
            "target_date": date,
            "status": "READY",
            "row_count": 58,
            "coverage_rate": 1.0,
            "sha256": "a" * 64,
            "sync": {
                "authority_status": "REBUILD_REQUIRED",
                "quarantined_rebuild_symbols": 2,
                "rebuild_candidates_promoted": False,
            },
            **SAFETY,
        },
    )
    _write_json(
        producer / f"hk-{date}.json",
        {
            "schema_version": "v3.macos.research_panel_receipt.v1",
            "lane": "HK",
            "target_date": date,
            "status": "READY",
            "row_count": 100,
            "coverage_rate": 1.0,
            "sha256": "b" * 64,
            **SAFETY,
        },
    )
    close_review = tmp_path / "close-review.json"
    _write_json(
        close_review,
        {
            "schema_version": "v3_5.close_review.v1",
            "trade_date": date,
            "status": "MODEL_REVIEW_READY",
            **SAFETY,
        },
    )
    close_receipt = tmp_path / "close-review.receipt.json"
    _write_json(
        close_receipt,
        {
            "schema_version": "v3_import_receipt.v1",
            "payload_path": close_review.name,
            "source_sha256": _sha(close_review),
            "trade_date": date,
        },
    )
    return {
        "date": Path(date),
        "producer": producer,
        "selector_pointer": selector_pointer,
        "backtest_pointer": backtest_pointer,
        "close_review": close_review,
        "close_receipt": close_receipt,
    }


def test_publisher_projects_exact_receipts_without_payload_copy(tmp_path: Path) -> None:
    from ops.publish_research_panel_runtime_receipt import publish_research_panel_status

    fixtures = _fixtures(tmp_path)
    result = publish_research_panel_status(
        business_date="20260821",
        data_root=tmp_path / "data",
        producer_receipt_root=fixtures["producer"],
        selector_pointer=fixtures["selector_pointer"],
        backtest_pointer=fixtures["backtest_pointer"],
        close_review_path=fixtures["close_review"],
        close_review_receipt_path=fixtures["close_receipt"],
    )

    assert result["business_date"] == "20260821"
    assert result["lanes"]["A"]["status"] == "PARTIAL"
    assert "REBUILD_REQUIRED" in result["lanes"]["A"]["reason"]
    assert result["lanes"]["HK"]["status"] == "READY"
    for lane in ("ashare_research_panel", "hkconnect_research_panel"):
        path = tmp_path / "data" / "runtime_graph" / "evidence" / "research_panel_status" / "20260821" / f"{lane}.json"
        assert path.is_file()
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["business_date"] == "20260821"
        assert "rows" not in payload
        assert all(payload[name] is False for name in SAFETY)
    assert not list((tmp_path / "data").rglob("*.tmp"))


def test_publisher_rejects_stale_hk_close_review_as_cannot_confirm(tmp_path: Path) -> None:
    from ops.publish_research_panel_runtime_receipt import publish_research_panel_status

    fixtures = _fixtures(tmp_path)
    stale = json.loads(fixtures["close_review"].read_text(encoding="utf-8"))
    stale["trade_date"] = "20260820"
    _write_json(fixtures["close_review"], stale)
    result = publish_research_panel_status(
        business_date="20260821",
        data_root=tmp_path / "data",
        producer_receipt_root=fixtures["producer"],
        selector_pointer=fixtures["selector_pointer"],
        backtest_pointer=fixtures["backtest_pointer"],
        close_review_path=fixtures["close_review"],
        close_review_receipt_path=fixtures["close_receipt"],
    )

    assert result["lanes"]["HK"]["status"] == "CANNOT_CONFIRM"
    assert "DATE" in result["lanes"]["HK"]["reason"]


def test_publisher_accepts_historical_pointer_dates_through_target(tmp_path: Path) -> None:
    from ops.publish_research_panel_runtime_receipt import publish_research_panel_status

    fixtures = _fixtures(tmp_path)
    for pointer in (fixtures["selector_pointer"], fixtures["backtest_pointer"]):
        _set_pointed_artifact_dates(pointer, ["20190101", "20200102", "20260821"])

    result = publish_research_panel_status(
        business_date="20260821",
        data_root=tmp_path / "data",
        producer_receipt_root=fixtures["producer"],
        selector_pointer=fixtures["selector_pointer"],
        backtest_pointer=fixtures["backtest_pointer"],
        close_review_path=fixtures["close_review"],
        close_review_receipt_path=fixtures["close_receipt"],
    )

    assert result["lanes"]["A"]["status"] == "PARTIAL"
    assert "REBUILD_REQUIRED" in result["lanes"]["A"]["reason"]


@pytest.mark.parametrize(
    ("dates", "reason"),
    [
        (["20190101", "20260820"], "POINTER_DATE_BEFORE_TARGET"),
        (["20190101", "20260822"], "POINTER_DATE_AFTER_TARGET"),
    ],
)
def test_publisher_rejects_pointer_without_exact_target_max(
    tmp_path: Path, dates: list[str], reason: str
) -> None:
    from ops.publish_research_panel_runtime_receipt import publish_research_panel_status

    fixtures = _fixtures(tmp_path)
    for pointer in (fixtures["selector_pointer"], fixtures["backtest_pointer"]):
        _set_pointed_artifact_dates(pointer, dates)

    result = publish_research_panel_status(
        business_date="20260821",
        data_root=tmp_path / "data",
        producer_receipt_root=fixtures["producer"],
        selector_pointer=fixtures["selector_pointer"],
        backtest_pointer=fixtures["backtest_pointer"],
        close_review_path=fixtures["close_review"],
        close_review_receipt_path=fixtures["close_receipt"],
    )

    assert result["lanes"]["A"]["status"] == "CANNOT_CONFIRM"
    assert reason in result["lanes"]["A"]["reason"]
    assert "count=2" in result["lanes"]["A"]["reason"]


def test_runtime_graph_bindings_declare_only_the_two_research_panel_receipts() -> None:
    from infrastructure.runtime_graph.bindings import load_v35_evidence_bindings

    bindings = load_v35_evidence_bindings()
    for node_id, filename in (
        ("ashare_research_panel", "ashare_research_panel.json"),
        ("hkconnect_research_panel", "hkconnect_research_panel.json"),
    ):
        binding = bindings[node_id]
        assert binding["expected_outputs"] == [
            f"{{data_root}}/runtime_graph/evidence/research_panel_status/{{date}}/{filename}"
        ]
        assert {source["kind"] for source in binding["status_sources"]} == {"v35_artifact"}
        assert binding["status_sources"][0]["path"].endswith(f"/{filename}")
        assert all("page_receipt" not in json.dumps(binding) for _ in (0,))


def test_runtime_graph_service_and_api_router_initialize_with_panel_bindings(tmp_path: Path) -> None:
    from apps.api.v35_api.runtime_graph_router import create_runtime_graph_router
    from infrastructure.runtime_graph.service import RuntimeGraphService

    service = RuntimeGraphService(tmp_path / "service-data")
    assert {"ashare_research_panel", "hkconnect_research_panel"}.issubset(
        service.allowed_node_ids
    )

    router = create_runtime_graph_router(tmp_path / "api-data")
    assert {getattr(route, "path", "") for route in router.routes} >= {
        "/api/v3/runtime-graph/snapshot",
        "/api/v3/runtime-graph/status",
    }


def test_collector_entrypoints_are_posix_and_bound_to_8873() -> None:
    import inspect

    from infrastructure.runtime_graph.http_client import validate_api_base
    from ops import collect_runtime_graph as collector
    from ops import run_v3_5_runtime_graph_collector as runner

    assert collector.DEFAULT_API_BASE == "http://127.0.0.1:8873"
    assert runner.DEFAULT_API_BASE == "http://127.0.0.1:8873"
    assert validate_api_base(collector.DEFAULT_API_BASE) == collector.DEFAULT_API_BASE
    with pytest.raises(ValueError, match="API_BASE_UNSAFE"):
        validate_api_base("http://127.0.0.1:8872")
    command = runner._child_command(
        business_date="20260821",
        data_root=Path("/tmp/v35-runtime-data"),
        api_base=runner.DEFAULT_API_BASE,
    )
    assert runner.DEFAULT_API_BASE in command
    assert "shell=True" not in inspect.getsource(runner)
    assert "8872" not in Path(collector.__file__).read_text(encoding="utf-8")
    assert "8872" not in Path(runner.__file__).read_text(encoding="utf-8")


def _qfq_receipts(fixtures: dict[str, Path]) -> tuple[Path, dict, Path, dict]:
    date = str(fixtures["date"])
    receipt_path = fixtures["producer"] / f"a-{date}.json"
    receipt = json.loads(receipt_path.read_text())
    # Three raw-ready A shares, one raw eligible gap and one verified obsolete.
    accepted = ["000001.SZ", "000002.SZ"]
    factor_gap = "000003.SZ"
    raw_gaps = ["000004.SZ", "000005.SZ"]
    manifest_path = fixtures["producer"] / "quarantine_manifest.json"
    manifest = {
        "generation_id": "qfq-test",
        "excluded_from_accepted": True,
        "reasons": {
            factor_gap: {
                "factor_only": True,
                "reason": "DAILY_ADJUSTMENT_INPUT_UNAVAILABLE",
                "factor_evidence": {
                    "status": "NO_APPROVED_SAME_DAY_FACTOR_SOURCE",
                    "target_date": int(date), "ts_code": factor_gap,
                },
            },
            **{code: {"reason": "ORIGINAL_RAW_TARGET_QUARANTINE"} for code in raw_gaps},
        },
    }
    _write_json(manifest_path, manifest)
    receipt.update({
        "status": "PARTIAL", "row_count": 2, "coverage_rate": 0.75,
        "accepted_target_date_file_count": 3, "target_count": 5,
        "scope_eligibility": {
            "eligible_target_count": 4, "verified_obsolete_count": 1,
            "unresolved_eligible_count": 1,
        },
        "formula": {
            "status": "READY",
            "authority": {"generation_id": "qfq-test", "selector_increment_rows": 2},
            "counts": {role: {"target_date_symbols": 2} for role in ("selector", "backtest")},
            "daily_symbol_coverage": {
                "schema": "a_share_qfq_daily_symbol_coverage.v1", "target_date": int(date),
                "accepted_target_codes": accepted, "factor_excluded_target_codes": [factor_gap],
                "raw_quarantined_target_codes": raw_gaps, "raw_accepted_count": 3,
            },
            "quarantine_manifest": {"path": str(manifest_path), "sha256": _sha(manifest_path)},
        },
    })
    for role in ("selector", "backtest"):
        artifact = Path(fixtures[f"{role}_pointer"].read_text())
        _write_json(artifact, {"rows": [{"trade_date": date, "ts_code": code} for code in accepted]})
        receipt[f"{role}_sha256"] = _sha(artifact)
    return receipt_path, receipt, manifest_path, manifest


def _run_qfq_publisher(fixtures: dict[str, Path], data_root: Path) -> int:
    from ops.publish_research_panel_runtime_receipt import main

    return main([
        "--date", str(fixtures["date"]), "--data-root", str(data_root),
        "--producer-receipt-root", str(fixtures["producer"]),
        "--selector-pointer", str(fixtures["selector_pointer"]),
        "--backtest-pointer", str(fixtures["backtest_pointer"]),
        "--close-review-path", str(fixtures["close_review"]),
        "--close-review-receipt", str(fixtures["close_receipt"]),
    ])


@pytest.fixture
def qfq_fixtures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    from ops import publish_research_panel_runtime_receipt as publisher

    monkeypatch.setattr(publisher, "_formal_data_root", lambda: tmp_path / "data")
    return _fixtures(tmp_path)


def test_qfq_verified_partial_is_successful_publication_without_all_green(
    tmp_path: Path, capsys, qfq_fixtures,
) -> None:
    fixtures = qfq_fixtures
    receipt_path, receipt, _, _ = _qfq_receipts(fixtures)
    _write_json(receipt_path, receipt)
    close = json.loads(fixtures["close_review"].read_text())
    close["status"] = "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE"
    _write_json(fixtures["close_review"], close)
    import_receipt = json.loads(fixtures["close_receipt"].read_text())
    import_receipt["source_sha256"] = _sha(fixtures["close_review"])
    _write_json(fixtures["close_receipt"], import_receipt)

    assert _run_qfq_publisher(fixtures, tmp_path / "data") == 0
    result = json.loads(capsys.readouterr().out)
    a_lane = result["lanes"]["A"]
    assert a_lane["status"] == result["lanes"]["HK"]["status"] == "PARTIAL"
    assert a_lane["row_count"] == 2
    assert a_lane["coverage_rate"] == 0.75  # raw ready / eligible
    assert a_lane["qfq_accepted_coverage_rate"] == 0.5  # paired output / eligible
    assert a_lane["qfq_factor_excluded_count"] == 1
    assert a_lane["qfq_quarantine_manifest_sha256"] == receipt["formula"]["quarantine_manifest"]["sha256"]


@pytest.mark.parametrize(("defect", "reason"), [
    ("input_floor", "A_QFQ_PAIRED_COVERAGE_MISMATCH"),
    ("unexplained_gap", "A_QFQ_COVERAGE_ARITHMETIC_MISMATCH"),
    ("quarantine_tamper", "A_QFQ_QUARANTINE_SHA256_MISMATCH"),
    ("producer_underfloor", "A_PRODUCER_NOT_READY:FAILED"),
    ("reported_floor_failure", "A_QFQ_PRODUCER_ADMISSION_FAILED"),
])
def test_qfq_rejects_unproven_output_gap(
    tmp_path: Path, capsys, qfq_fixtures, defect: str, reason: str,
) -> None:
    fixtures = qfq_fixtures
    receipt_path, receipt, manifest_path, manifest = _qfq_receipts(fixtures)
    if defect == "input_floor":
        receipt["formula"]["counts"]["backtest"]["target_date_symbols"] = 1
    elif defect == "unexplained_gap":
        receipt["formula"]["daily_symbol_coverage"]["factor_excluded_target_codes"] = []
    elif defect == "quarantine_tamper":
        manifest["reasons"]["000003.SZ"]["factor_only"] = False
        _write_json(manifest_path, manifest)
    elif defect == "producer_underfloor":
        receipt["status"] = "FAILED"
        receipt["reason"] = "ORIGINAL_ACCEPTED_FLOOR_FAILED:backtest"
    else:
        receipt["formula"]["reason"] = "ORIGINAL_ACCEPTED_FLOOR_FAILED:backtest"
    _write_json(receipt_path, receipt)

    assert _run_qfq_publisher(fixtures, tmp_path / "data") == 2
    lane = json.loads(capsys.readouterr().out)["lanes"]["A"]
    assert lane["status"] == "CANNOT_CONFIRM"
    assert lane["reason"] == reason


def _candidate_lane(status: str, **claims: object) -> dict[str, object]:
    return {
        "business_date": "20260821",
        "node_id": "ashare_research_panel",
        "schema_version": "v3_5.runtime_graph.research_panel_status.v1",
        "status": status,
        "effective_status": status,
        "reason": status,
        **SAFETY,
        **claims,
    }


def test_lane_cas_rejects_missing_predecessor_and_preserves_idempotence(tmp_path: Path) -> None:
    from ops.publish_research_panel_runtime_receipt import _commit_lane

    path = tmp_path / "lane.json"
    rejected = _commit_lane(path, _candidate_lane("PARTIAL"), supersedes_sha256="a" * 64)
    assert rejected["supersession_rejected"] is True
    assert not path.exists()

    base = _commit_lane(path, _candidate_lane("CANNOT_CONFIRM"), supersedes_sha256=None)
    patched = _commit_lane(path, _candidate_lane("PARTIAL"), supersedes_sha256=base["canonical_sha256"])
    assert patched["publication_status"] == "PUBLISHED"
    stored = path.read_bytes()
    unrelated = _commit_lane(path, _candidate_lane("PARTIAL"), supersedes_sha256="d" * 64)
    assert unrelated["supersession_rejected"] is True
    assert path.read_bytes() == stored
    replay = _commit_lane(path, _candidate_lane("PARTIAL"), supersedes_sha256=base["canonical_sha256"])
    assert replay["publication_status"] == "NOOP"
    stale = _commit_lane(path, _candidate_lane("READY"), supersedes_sha256=base["canonical_sha256"])
    assert stale["supersession_rejected"] is True
    assert path.read_bytes() == stored


def test_lane_cas_rejects_tampered_current_or_source_receipt_sha(tmp_path: Path) -> None:
    from ops.publish_research_panel_runtime_receipt import _commit_lane

    path = tmp_path / "lane.json"
    producer_digest = "a" * 64
    base = _commit_lane(path, _candidate_lane("CANNOT_CONFIRM", receipt_sha256=producer_digest),
                        supersedes_sha256=None)
    source_only = _commit_lane(path, _candidate_lane("PARTIAL"), supersedes_sha256=producer_digest)
    assert source_only["supersession_rejected"] is True

    original = json.loads(path.read_bytes())
    original["reason"] = "tampered"
    _write_json(path, original)
    tampered = path.read_bytes()
    refused = _commit_lane(path, _candidate_lane("PARTIAL"), supersedes_sha256=base["canonical_sha256"])
    assert refused["conflict_rejected"] is True
    assert path.read_bytes() == tampered


def test_concurrent_lane_cas_serializes_read_and_atomic_replace(tmp_path: Path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from ops import publish_research_panel_runtime_receipt as publisher

    path = tmp_path / "lane.json"
    base = publisher._commit_lane(path, _candidate_lane("CANNOT_CONFIRM"), supersedes_sha256=None)
    old_sha = base["canonical_sha256"]
    original_write = publisher._atomic_json
    partial_write = Event()
    drop_partial_write = Event()
    ready_entered = Event()
    ready_write = Event()

    def delayed_write(output, payload):
        if payload["status"] == "PARTIAL":
            partial_write.set()
            assert drop_partial_write.wait(1), "test never released the delayed write"
        if payload["status"] == "READY":
            ready_write.set()
        original_write(output, payload)

    def ready_update():
        ready_entered.set()
        return publisher._commit_lane(path, _candidate_lane("READY"), supersedes_sha256=old_sha)

    monkeypatch.setattr(publisher, "_atomic_json", delayed_write)
    with ThreadPoolExecutor(max_workers=2) as workers:
        partial = workers.submit(
            publisher._commit_lane, path, _candidate_lane("PARTIAL"), supersedes_sha256=old_sha,
        )
        assert partial_write.wait(1)
        ready = workers.submit(ready_update)
        assert ready_entered.wait(1)
        # The original race publishes READY while PARTIAL is held before
        # replace. The stable lock instead keeps READY from reaching write.
        observed_unlocked_write = ready_write.wait(0.2)
        drop_partial_write.set()
        assert partial.result(timeout=1)["publication_status"] == "PUBLISHED"
        assert ready.result(timeout=1)["publication_status"] == "SUPERSESSION_REJECTED"
    assert not observed_unlocked_write
    assert json.loads(path.read_bytes())["status"] == "PARTIAL"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(("field", "value"), [("row_count", 0), ("coverage_rate", 0.0)])
def test_legacy_ready_with_zero_output_is_not_accepted(tmp_path: Path, capsys, qfq_fixtures, field, value):
    fixtures = qfq_fixtures
    date = str(fixtures["date"])
    path = fixtures["producer"] / f"a-{date}.json"
    receipt = json.loads(path.read_bytes())
    receipt["sync"] = {"authority_status": "READY"}
    receipt[field] = value
    _write_json(path, receipt)

    assert _run_qfq_publisher(fixtures, tmp_path / "data") == 2
    lane = json.loads(capsys.readouterr().out)["lanes"]["A"]
    assert lane["status"] == "CANNOT_CONFIRM"
    assert lane["reason"] == "A_PRODUCER_EMPTY_OUTPUT"
