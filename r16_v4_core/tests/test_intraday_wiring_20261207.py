"""Tests for 18874 intraday PDF PARTIAL enqueue and A-share non-Futu quote fallback."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from infrastructure import zsxq_pdf_ingestion as zpi
from v4_core.api.routes_research import build_research_router
from v4_core.api.routes_stage import build_stage_router
from v4_core.runner.a_share_intraday_quote_fallback import (
    execute_d1_stage_fallback_selections,
    fetch_a_share_intraday_quotes,
    fetch_sina_a_share_quotes,
    fetch_tencent_a_share_quotes,
    read_a_stage_fallback_selection,
    read_intraday_quote_fallback_receipt,
)
from v4_core.runner.pdf_partial_enqueue import (
    enqueue_staged_partial_pdfs,
    read_pdf_partial_enqueue_summary,
)

ZONE = ZoneInfo("Asia/Shanghai")


def _canon(obj: object) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _seed_partial_owner_and_staged(tmp_path: Path, *, extra_pdf: bool = False) -> tuple[Path, Path]:
    owner_root = tmp_path / "owner_data"
    iso_root = tmp_path / "iso_data"
    day = "20261207"
    iso_day = "2026-12-07"
    slot = "0900"
    run_id = "20261207_090000_090000000001"
    run_dir = owner_root / "external_sources" / "zsxq_hourly" / run_id
    run_dir.mkdir(parents=True)
    status_dir = owner_root / "research_module" / "runtime_outputs" / "zsxq_hourly" / day / slot
    status_dir.mkdir(parents=True)

    recent_doc = {
        "success": True,
        "count": 1,
        "has_more": True,
        "topics_brief": [
            {
                "topic_id": "1001",
                "title": "Test PDF Topic",
                "create_time": "2026-12-07T08:55:00+08:00",
                "group": {"group_id": "1555", "name": "GroupA"},
                "files": [
                    {
                        "file_id": "99887766",
                        "name": "report.pdf",
                        "size": 12345,
                        "create_time": "2026-12-07T08:55:00+08:00",
                    }
                ],
            }
        ],
    }
    if extra_pdf:
        files = recent_doc["topics_brief"][0]["files"]
        files.append({**files[0], "file_id": "99887767", "name": "other.pdf"})
    fetch_doc = {
        "success": True,
        "count": 1,
        "groups": [{"group_id": "1555", "source_has_more": True, "reached_since": False, "error": None}],
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    summary_doc = {
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    recent_raw = _canon(recent_doc)
    fetch_raw = _canon(fetch_doc)
    summary_raw = _canon(summary_doc)
    (run_dir / "zsxq_recent_topics.json").write_bytes(recent_raw)
    (run_dir / "zsxq_recent_topics_fetch_result.json").write_bytes(fetch_raw)
    (run_dir / "zsxq_summary.json").write_bytes(summary_raw)

    status_doc = {
        "trade_date": day,
        "slot": slot,
        "latest_run_id": run_id,
        "fetch_ok": True,
        "status": "PARTIAL",
        "cannot_confirm": [zpi.BOUNDED_PAGINATION_REASON],
        "topic_count": 1,
        "fetch_result_sha256": _sha(fetch_raw),
        "summary_sha256": _sha(summary_raw),
        "paths": {"run_dir": f"external_sources/zsxq_hourly/{run_id}"},
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    status_raw = _canon(status_doc)
    (status_dir / f"v35_zsxq_hourly_status_{day}_{slot}.json").write_bytes(status_raw)

    staged_dir = iso_root / "native_inputs" / iso_day / "staged"
    staged_dir.mkdir(parents=True)
    payload_doc = {
        "RESEARCH_ONLY": True,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
        "upstream_evidence": {
            "owner_slot": slot,
            "run_id": run_id,
            "owner_status_sha256": _sha(status_raw),
            "owner_fetch_result_sha256": _sha(fetch_raw),
            "owner_topics_sha256": _sha(recent_raw),
        },
    }
    payload_raw = _canon(payload_doc)
    payload_sha = _sha(payload_raw)
    (staged_dir / f"{payload_sha}.json").write_bytes(payload_raw)
    manifest_doc = {
        "schema": "v4.native_capture_staging.v1",
        "trade_date": iso_day,
        "capture_mode": "REAL_OBSERVATION",
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
        "sources": {"research/1000": {"path": f"{payload_sha}.json", "sha256": payload_sha}},
    }
    manifest_raw = _canon(manifest_doc)
    manifest_sha = _sha(manifest_raw)
    (staged_dir / f"{manifest_sha}.json").write_bytes(manifest_raw)
    return owner_root, iso_root


def test_pdf_partial_enqueue_isolated_and_tamper_checked(tmp_path: Path) -> None:
    owner_root, iso_root = _seed_partial_owner_and_staged(tmp_path)
    assert not (owner_root / "external_sources" / "zsxq_hourly" / "zsxq_pdf_ingestion_index.json").exists()

    receipt = enqueue_staged_partial_pdfs(
        iso_root, owner_root, "2026-12-07", now=lambda: datetime(2026, 12, 7, 10, 55, tzinfo=ZONE)
    )
    assert receipt["total_unique_enqueued_documents"] == 1
    assert receipt["by_slot"] == {"0900": 1}
    assert receipt["owner_data_root_mutated"] is False
    assert receipt["RESEARCH_ONLY"] is True
    assert receipt["orders_sent"] is False
    assert not (owner_root / "external_sources" / "zsxq_hourly" / "zsxq_pdf_ingestion_index.json").exists()
    assert (iso_root / "external_sources" / "zsxq_hourly" / "zsxq_pdf_ingestion_index.json").is_file()

    # Tampered staged manifest hash must fail closed
    staged_dir = iso_root / "native_inputs" / "2026-12-07" / "staged"
    manifest_file = next(p for p in staged_dir.glob("*.json") if "research/1000" in p.read_text())
    manifest = json.loads(manifest_file.read_text())
    payload_file = staged_dir / manifest["sources"]["research/1000"]["path"]
    payload_doc = json.loads(payload_file.read_text())
    payload_doc["upstream_evidence"]["owner_topics_sha256"] = "0" * 64
    new_payload_raw = _canon(payload_doc)
    new_payload_sha = _sha(new_payload_raw)
    payload_file.write_bytes(new_payload_raw)
    manifest["sources"]["research/1000"] = {"path": payload_file.name, "sha256": new_payload_sha}
    manifest_file.write_bytes(_canon(manifest))

    with pytest.raises(zpi.ZsxqPdfError, match="SOURCE_STAGED_ATTESTATION_MISMATCH"):
        enqueue_staged_partial_pdfs(iso_root, owner_root, "2026-12-07")


def test_a_share_intraday_quote_fallback_parsing_and_wrong_date_filter() -> None:
    def fake_sina(url: str, headers: dict[str, str], timeout: float) -> str:
        return (
            'var hq_str_sh600519="贵州茅台,1518.00,1513.00,1523.48,1525.00,1507.50,0,0,1715734,2603366548.00,'
            '0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,2026-12-07,10:57:00,00,";\n'
            'var hq_str_sz000001="平安银行,11.00,11.00,11.10,11.20,10.90,0,0,1000,11100.00,'
            '0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,2026-12-04,15:00:00,00,";\n'
        )

    def fake_tencent(url: str, headers: dict[str, str], timeout: float) -> str:
        fields = ["0"] * 40
        fields[1] = "平安银行"
        fields[3] = "11.15"
        fields[4] = "11.00"
        fields[5] = "11.02"
        fields[30] = "20261207105705"
        fields[33] = "11.20"
        fields[34] = "10.95"
        fields[36] = "1200"
        fields[37] = "1338.0"
        return f'v_sz000001="{"~".join(fields)}";\n'

    sina_rows = fetch_sina_a_share_quotes(["600519.SH", "000001.SZ"], day="2026-12-07", http_get=fake_sina)
    assert [r["symbol"] for r in sina_rows] == ["600519.SH"]
    assert sina_rows[0]["futu_history_calls"] == 0

    tencent_rows = fetch_tencent_a_share_quotes(["000001.SZ"], day="2026-12-07", http_get=fake_tencent)
    assert len(tencent_rows) == 1 and tencent_rows[0]["last_price"] == 11.15

    combined = fetch_a_share_intraday_quotes(
        ["600519.SH", "000001.SZ"],
        day="2026-12-07",
        fetcher=lambda provider, syms, day: (
            fetch_sina_a_share_quotes(syms, day=day, http_get=fake_sina)
            if provider == "sina_hq"
            else fetch_tencent_a_share_quotes(syms, day=day, http_get=fake_tencent)
        ),
    )
    assert combined["status"] == "READY"
    assert combined["fetched_count"] == 2
    assert combined["providers_used"] == ["sina_hq", "tencent_qt"]
    assert combined["futu_history_calls"] == 0
    assert combined["orders_sent"] is False


def test_readonly_api_endpoints_for_pdf_queue_and_quote_fallback(tmp_path: Path) -> None:
    owner_root, iso_root = _seed_partial_owner_and_staged(tmp_path)
    enqueue_staged_partial_pdfs(iso_root, owner_root, "2026-12-07")

    q_dir = iso_root / "intraday_quotes" / "2026-12-07"
    q_dir.mkdir(parents=True)
    (q_dir / "a_share_fallback_latest.json").write_bytes(
        _canon(
            {
                "schema_version": "v4.a_share_intraday_quote_fallback.v1",
                "trade_date": "2026-12-07",
                "status": "READY",
                "fetched_count": 254,
                "futu_history_calls": 0,
                "RESEARCH_ONLY": True,
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            }
        )
    )

    pub_index = SimpleNamespace(
        native=SimpleNamespace(data=iso_root, manifests=SimpleNamespace(claimed=lambda: False)),
        clock=lambda: datetime(2026, 12, 7, 10, 58, tzinfo=ZONE),
    )
    store = SimpleNamespace(list_run_dates=lambda: ["20261207"])
    app = FastAPI()
    app.include_router(build_research_router(store, pub_index, native=True))
    app.include_router(build_stage_router(store, pub_index, native=True))
    client = TestClient(app)

    r1 = client.get("/api/v4/research/pdf-queue?date=20261207")
    assert r1.status_code == 200
    assert r1.json()["total_unique_enqueued_documents"] == 1
    assert r1.json()["orders_sent"] is False
    accounting = r1.json()["queue_accounting"]
    assert accounting["status"] == "READY"
    assert accounting["successful"] == accounting["failed"] == accounting["unknown"] == 0
    assert accounting["accounted"] == accounting["expected"] == accounting["pending"] == 1
    assert accounting["duplicate_document_identities"] == accounting["repeated_source_attachments"] == 0

    r2 = client.get("/api/v4/workbench/intraday-quote-fallback?date=20261207")
    assert r2.status_code == 200
    assert r2.json()["fetched_count"] == 254
    assert r2.json()["futu_history_calls"] == 0
    assert read_pdf_partial_enqueue_summary(iso_root, "2026-12-07") is not None
    assert read_intraday_quote_fallback_receipt(iso_root, "2026-12-07") is not None


def test_stage_fallback_execution_and_readback(tmp_path: Path) -> None:
    iso_root = tmp_path / "iso_data"
    quote_receipt = {
        "schema_version": "v4.a_share_intraday_quote_fallback.v1",
        "trade_date": "2026-12-07",
        "status": "READY",
        "captured_at": "2026-12-07T15:51:00+08:00",
        "providers_used": ["sina_hq"],
        "rows_sha256": "1" * 64,
        "futu_history_calls": 0,
        "RESEARCH_ONLY": True,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
        "rows": [
            {
                "symbol": "600004.SH",
                "name": "白云机场",
                "open": 8.0,
                "pre_close": 7.9,
                "last_price": 8.3,
                "high": 8.35,
                "low": 7.95,
                "amount": 250_000_000.0,
                "volume": 30_000_000,
                "bid_vol1": 12000.0,
                "ask_vol1": 8000.0,
                "change_pct": 5.0633,
                "provider": "sina_hq",
                "price_mode": "UNADJUSTED_PUBLIC_INTRADAY",
                "available_at": "2026-12-07T15:00:00+08:00",
            },
            {
                "symbol": "000001.SZ",
                "name": "平安银行",
                "open": 12.0,
                "pre_close": 12.0,
                "last_price": 12.1,
                "high": 12.2,
                "low": 11.9,
                "amount": 100_000_000.0,
                "volume": 8_000_000,
                "bid_vol1": 5000.0,
                "ask_vol1": 5000.0,
                "change_pct": 0.8333,
                "provider": "tencent_qt",
                "price_mode": "UNADJUSTED_PUBLIC_INTRADAY",
                "available_at": "2026-12-07T15:00:00+08:00",
            },
        ],
    }
    pool_record = {
        "publication_id": "2" * 64,
        "payload": {
            "pools": {
                "a_share_fupan_observation_pool": {
                    "market": "A",
                    "rows": [{"symbol": "600004.SH", "pool_score": 100, "pool_rank": 1, "name": "白云机场"}],
                }
            }
        },
    }
    q_dir = iso_root / "intraday_quotes" / "2026-12-07"
    q_dir.mkdir(parents=True)
    (q_dir / "a_share_fallback_latest.json").write_bytes(_canon(quote_receipt))

    summaries = execute_d1_stage_fallback_selections(
        iso_root, "2026-12-07", quote_receipt=quote_receipt, pool_record=pool_record, quote_receipt_sha256="3" * 64
    )
    assert set(summaries) == {
        "STAGE_0925",
        "STAGE_0930_0935",
        "STAGE_0935_0940",
        "STAGE_0940_0945",
        "STAGE_0945_1030",
        "STAGE_1300_1315",
        "STAGE_1445_1500",
    }
    fb = read_a_stage_fallback_selection(iso_root, "2026-12-07", "STAGE_0925")
    assert fb is not None and fb["selected_rows"] == 2
    assert fb["rows"][0]["symbol"] == "600004.SH"
    assert fb["rows"][0]["owner_selection_status"] == "WATCH_ONLY"
    assert fb["rows"][0]["orders_sent"] is False
    assert fb["rows"][0]["futu_history_calls"] == 0


def test_scoped_partial_pdf_admission_reads_back_only_registered_documents(tmp_path):
    owner, isolated = _seed_partial_owner_and_staged(tmp_path, extra_pdf=True)

    result = enqueue_staged_partial_pdfs(isolated, owner, "20261207", owner_slot="0900", file_id="99887766")
    assert result["total_unique_enqueued_documents"] == 1
    assert result["slots"][0]["pdf_reference_count"] == 2
    assert result["by_slot"] == {"0900": 1}
    assert read_pdf_partial_enqueue_summary(isolated, "20261207")["queue_accounting"]["pending"] == 1

    again = enqueue_staged_partial_pdfs(isolated, owner, "20261207", owner_slot="0900", file_id="99887766")
    assert again["by_slot"] == {"0900": 1}
    with pytest.raises(ValueError, match="PDF_ENQUEUE_OWNER_SLOT_NOT_UNIQUE"):
        enqueue_staged_partial_pdfs(isolated, owner, "20261207", owner_slot="0830", file_id="99887767")

    second = enqueue_staged_partial_pdfs(isolated, owner, "20261207", owner_slot="0900", file_id="99887767")
    assert second["by_slot"] == {"0900": 2}
    accounting = read_pdf_partial_enqueue_summary(isolated, "20261207")["queue_accounting"]
    assert (accounting["status"], accounting["pending"], accounting["accounted"]) == ("READY", 2, 2)
    assert not (owner / "external_sources" / "zsxq_hourly" / "zsxq_pdf_ingestion_index.json").exists()


def test_scoped_pdf_worker_uses_only_explicit_owner_with_exact_staged_proof(tmp_path, monkeypatch):
    owner, isolated = _seed_partial_owner_and_staged(tmp_path, extra_pdf=True)
    enqueue_staged_partial_pdfs(isolated, owner, "20261207", owner_slot="0900", file_id="99887766")
    assert zpi.pending_pdf_tasks(isolated) == []
    tasks = zpi.pending_pdf_tasks(isolated, scoped_owner_data_root=owner)
    assert [row["file_id"] for row in tasks] == ["99887766"]

    calls = []
    monkeypatch.setattr(zpi, "process_pdf_batch", lambda **kwargs: calls.append(kwargs) or {})
    zpi.process_next_pdf_task(isolated, scoped_owner_data_root=owner)
    assert len(calls) == 1
    assert calls[0]["data_root"] == owner and calls[0]["queue_data_root"] == isolated
    assert calls[0]["file_id"] == "99887766"
    manifest = calls[0]["staged_manifest_path"]
    assert calls[0]["staged_manifest_sha256"] == _sha(manifest.read_bytes()) == manifest.stem

    manifest.write_bytes(manifest.read_bytes() + b"\n")
    assert zpi.pending_pdf_tasks(isolated, scoped_owner_data_root=owner) == []
    zpi.process_next_pdf_task(isolated, scoped_owner_data_root=owner)
    assert len(calls) == 1
