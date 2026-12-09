"""Exact-date and PIT source ownership at the H03 readiness and business seams."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from review_core import macos_daily as daily
from review_core import review_pipeline as pipeline


SOURCE, TARGET = "20261210", "20261211"
CUTOFF = "2026-12-10T17:30:00+08:00"
GEN = "a" * 64
SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def reader(monkeypatch):
    path = Path(os.environ["V4_H03_TEST_CANONICAL_READER"])
    monkeypatch.setenv("REVIEW_CORE_LOGICAL_SELECTOR_READER", str(path))
    spec = importlib.util.spec_from_file_location("test_canonical_selector_reader", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result, digest(path)


def make(root, reader, *, embedded_pit=True, owner_pit=True, authority=True, mismatched_owner_sha=False,
         missing_date=False):
    reader, reader_sha = reader
    owner = root / "meta.json"
    parquet = root / "block.parquet"
    target = root / "selector.parquet"
    pointer = root / "CURRENT_SELECTOR_READY_PANEL.txt"
    table = pa.table({
        "trade_date": ["20261209", SOURCE],
        "ts_code": ["000001.SZ", "000001.SZ"],
        "name": ["历史名称", "当日名称"],
        "pct_chg": [1.0, 2.0],
        "amount": [10.0, 11.0],
        "bar_close_pos": [0.5, 0.6],
        "tdx_industry_code": ["001", "001"],
        "tdx_industry_name": ["行业", "行业"],
    })
    if missing_date:
        table = table.drop(["trade_date"])
    pq.write_table(table, parquet)
    schema = table.schema.with_metadata({
        b"a_share_qfq_contract_v1": json.dumps({
            "asof_date": SOURCE, "generation_id": GEN, "pit_certified": embedded_pit,
            "logical_reader_sha256": reader_sha, "generation_manifest_path": str(owner),
        }).encode(),
    })
    target.write_bytes(reader.anchor_bytes(schema, [reader.descriptor(parquet)], rows=table.num_rows))
    target_sha = digest(target)
    owner.write_text(json.dumps({
        "schema": "a_share_qfq_panel_v1", "status": "READY", "final_status": "PASS_QFQ_FULL_HISTORY",
        "asof_date": SOURCE, "target_trade_date": TARGET, "cutoff": CUTOFF,
        "generation_id": GEN, "authority": {"generation_id": GEN},
        "selector": str(target), "candidate_sha256": {"selector": target_sha},
        "pit_certified": owner_pit, "logical_reader_sha256": reader_sha, **SAFE,
    }))
    pointer.write_text(str(target) + "\n")
    sidecar = {
        "schema_version": "review_core.selector_pointer.v1", "signal": "SELECTOR_READY",
        "selector_path": str(target), "source_date": SOURCE, "target_trade_date": TARGET,
        "cutoff": CUTOFF, "generation_id": GEN, "pit_safe": True, "temporal_cutoff_safe": True,
        "selector_sha256": target_sha, **SAFE,
    }
    if authority:
        sidecar.update(source_manifest_path=str(owner), source_manifest_sha256="c" * 64 if mismatched_owner_sha else digest(owner))
    pointer.with_suffix(".json").write_text(json.dumps(sidecar))
    return pointer, target, owner


def test_exact_owner_and_embedded_pit_are_both_required(tmp_path, reader):
    for case, settings in {
        "embedded-unverified": {"embedded_pit": False},
        "owner-unverified": {"owner_pit": False},
    }.items():
        scope = tmp_path / case
        scope.mkdir()
        pointer, *_ = make(scope, reader, **settings)
        assert daily.inspect_selector_pointer(pointer, SOURCE)["reason"] == "SELECTOR_PIT_UNVERIFIED"


@pytest.mark.parametrize("settings,reason", [
    ({"authority": False}, "SELECTOR_LOGICAL_AUTHORITY_UNBOUND"),
    ({"mismatched_owner_sha": True}, "SELECTOR_OWNER_MANIFEST_SHA_MISMATCH"),
])
def test_sidecar_cannot_certify_missing_or_changed_owner(tmp_path, reader, settings, reason):
    pointer, *_ = make(tmp_path, reader, **settings)
    assert daily.inspect_selector_pointer(pointer, SOURCE)["reason"] == reason


def test_canonical_gate_and_business_projection_agree(tmp_path, reader):
    pointer, target, owner = make(tmp_path, reader)
    result = daily.inspect_selector_pointer(pointer, SOURCE, expected_target_trade_date=TARGET, expected_cutoff=CUTOFF)
    assert result["ready"] is True
    assert result["reason"] == "SELECTOR_EXACT_PIT_READY"
    binding = result["selector_logical_binding"]
    assert binding["authority_sha256"] == digest(owner)
    rows, names = pipeline._load_selector_rows(target, SOURCE, selector_logical_binding=binding)
    assert [(r["ts_code"], r["trade_date"], r["name"]) for r in rows] == [("000001.SZ", SOURCE, "当日名称")]
    assert names == {"000001": "历史名称"}
    owner.write_text(owner.read_text() + "\n")
    with pytest.raises(pipeline.LocalReviewPipelineError, match="SELECTOR_OWNER_MANIFEST_SHA_MISMATCH"):
        pipeline._load_selector_rows(target, SOURCE, selector_logical_binding=binding)


def test_direct_business_projection_cannot_bypass_readiness(tmp_path, reader):
    _, target, _ = make(tmp_path, reader)
    with pytest.raises(pipeline.LocalReviewPipelineError, match="SELECTOR_LOGICAL_AUTHORITY_UNBOUND"):
        pipeline._load_selector_rows(target, SOURCE)


def test_real_current_owner_remains_uncertified(reader):
    # This is an explicitly registered same-generation 12/09 negative witness.
    source = os.environ.get("V4_H03_TEST_CURRENT_POINTER")
    if not source:
        pytest.skip("exact live negative witness was not authorized for this run")
    result = daily.inspect_selector_pointer(Path(source), "20261209", expected_target_trade_date="20261210")
    assert result["ready"] is False
    assert result["reason"] == "SELECTOR_PIT_UNVERIFIED"


def test_malformed_certified_projection_fails_closed(tmp_path, reader):
    pointer, *_ = make(tmp_path, reader, missing_date=True)
    result = daily.inspect_selector_pointer(pointer, SOURCE)
    assert result["ready"] is False
    assert result["reason"] == "SELECTOR_LOGICAL_READ_FAILED"


def test_unpinned_reader_is_rejected_even_when_claims_are_certified(tmp_path, reader, monkeypatch):
    pointer, *_ = make(tmp_path, reader)
    fake = tmp_path / "fake_reader.py"
    fake.write_text("raise RuntimeError('UNPINNED_READER_WAS_EXECUTED')\n")
    monkeypatch.setenv("REVIEW_CORE_LOGICAL_SELECTOR_READER", str(fake))
    assert daily.inspect_selector_pointer(pointer, SOURCE)["reason"] == "SELECTOR_LOGICAL_READER_UNBOUND"


def test_bound_owner_follows_natural_entry_through_scheduler_to_business(tmp_path, reader, monkeypatch):
    from review_core import review, scheduler

    pointer, target, owner = make(tmp_path, reader)
    public = tmp_path / "public"
    tdx = tmp_path / "tdx"
    public.mkdir()
    tdx.mkdir()
    paths = daily.DailyPaths(
        data_root=tmp_path / "data", selector_pointer=pointer, selector_path=target, public_source_root=public,
        tdx_root=tdx, receipt_root=tmp_path / "receipts", selector_target_trade_date=TARGET, selector_cutoff=CUTOFF,
        source_root=None, funasr_path=None, ffmpeg_path=None, ytdlp_path=None, python_path=None,
    )
    monkeypatch.setattr(daily, "_graph_notify", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(scheduler, "run_video", lambda *_args, **_kwargs: {"status": "BLOCKED", "network_used": False})
    seen = []

    def observe_review(trade_date, **kwargs):
        assert trade_date == SOURCE
        binding = kwargs["selector_metadata"]["selector_logical_binding"]
        assert binding["authority_sha256"] == digest(owner)
        seen.extend(pipeline._load_selector_rows(target, SOURCE, selector_logical_binding=binding)[0])
        return {"status": "BLOCKED"}

    monkeypatch.setattr(review, "run_review", observe_review)
    result = daily.run_daily(SOURCE, paths=paths, allow_network=False)
    assert [(row["trade_date"], row["ts_code"]) for row in seen] == [(SOURCE, "000001.SZ")]
    assert result["selector_validation"]["selector_logical_binding"]["generation_id"] == GEN
    assert result["production_allowed"] is result["buy_gate_updated"] is result["orders_sent"] is False


def test_selector_footer_forbids_alternate_same_bytes_owner_path(tmp_path, reader):
    pointer, _, owner = make(tmp_path, reader)
    alternate = tmp_path / "alternate.json"
    alternate.write_bytes(owner.read_bytes())
    sidecar = pointer.with_suffix(".json")
    metadata = json.loads(sidecar.read_bytes())
    metadata["source_manifest_path"] = str(alternate)
    sidecar.write_text(json.dumps(metadata))
    result = daily.inspect_selector_pointer(pointer, SOURCE)
    assert result["ready"] is False
    assert result["reason"] == "SELECTOR_OWNER_BINDING_MISMATCH"
