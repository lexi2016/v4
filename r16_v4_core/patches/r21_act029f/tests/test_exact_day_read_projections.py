from importlib.util import module_from_spec, spec_from_file_location
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.strategies.top200 import build_daily_top200


PATCHES = Path(__file__).resolve().parents[2]
OVERLAY = PATCHES / "r21_act028/candidate/content_projection/read_overlay.py"
FORMAL = PATCHES / "r21_act029d/content_projection/formal_admission_reads.py"
SEVEN = PATCHES / "r21_seven_p0/seven_p0_reads.py"
WORKBENCH = PATCHES / "r21_act029d/content_projection/workbench_parity.py"
SAFETY = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def load_projection(name, source):
    spec = spec_from_file_location(f"content_projection.act029f_test_{name}", source)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def projection_for(app, data):
    overlay = load_projection("overlay", OVERLAY)
    candidate = overlay.ContentProjection.__new__(overlay.ContentProjection)
    candidate.app = app
    candidate.symbol_content = {}
    candidate.seven_p0_reads = load_projection("seven", SEVEN).SevenP0Reads(
        app.state.store, data, SimpleNamespace(proof={}),
    )
    candidate.formal_admission = load_projection("formal", FORMAL).FormalAdmissionReads(data, candidate.seven_p0_reads)
    return candidate


@pytest.mark.parametrize("day,previous", (("2026-11-30", "2026-11-27"), ("2026-12-04", "2026-12-03")))
def test_new_materialized_top200_uses_same_dto_for_both_date_formats(tmp_path, day, previous):
    config = V4Config.from_env(tmp_path)
    app = create_app(config=config)
    store = app.state.store
    code = "000001.SZ"
    store.upsert_daily_bars([
        {"market": "A", "symbol": code, "trade_date": date, "open": close, "high": close,
         "low": close, "close": close, "amount": 10000, "volume": 1000, "pre_close": None}
        for date, close in ((previous, 10), (day, 11))
    ])
    store.upsert_adj_factors([
        {"market": "A", "symbol": code, "trade_date": date, "adj_factor": 1} for date in (previous, day)
    ])
    assert len(build_daily_top200(store, day)) == 1

    with TestClient(projection_for(app, config.data_dir)) as client:
        for requested in (day.replace("-", ""), day):
            response = client.get("/api/v4/research/a-share/top200-hit", params={"date": requested})
            assert response.status_code == 200
            payload = response.json()
            assert payload["status"] == "READY"
            assert payload["schema_version"] == "v4.research.a_share_pool_top200.v1"
            assert payload["requested_date"] == payload["date"] == requested
            assert payload["top200"] == payload["rows"] == store.get_top200(day)
            assert len(payload["rows"]) == 1
            entry, = payload["dates"]
            assert entry["date"] == requested
            assert entry["top200"]["top_count"] == 1
            assert entry["stocks"][0]["code"] == code
            assert entry["stocks"][0]["stage_coverage_known"] is False
        empty = client.get("/api/v4/research/a-share/top200-hit", params={"date": "20261205"}).json()
        assert empty["status"] == "NOT_MATERIALIZED"
        assert empty["rows"] == empty["dates"] == []


def write_record(folder, payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    digest = sha256(raw).hexdigest()
    path = folder / f"{digest}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"path": str(path), "sha256": digest}


def test_d27_single_research_cold_read_resolves_bound_local_owner_without_network(tmp_path, monkeypatch):
    day, compact, symbol, gap_symbol = "2026-11-27", "20261127", "000039.SZ", "000001.SZ"
    generation, input_sha, selector = "a" * 64, "b" * 64, "c" * 64
    projected_manifest = {"path": "/isolated/manifest.json", "sha256": "d" * 64}
    identity = {
        "source_date": day, "observation_date": "2026-11-30", "generation": generation,
        "input_sha256": input_sha, "revision": generation, "numeric_manifest": projected_manifest,
        "source_selector_sha256": selector,
    }
    rank_path = tmp_path / "owner"
    manifest = rank_path / "versions" / compact / generation / ("e" * 64) / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({
        "data_date": compact, "source_generation": generation, "input_sha256": input_sha, **SAFETY,
    }))
    manifest_ref = {"path": str(manifest), "sha256": sha256(manifest.read_bytes()).hexdigest()}
    rules = {"a_share_kb_action_v1.json": "1" * 64, "a_share_kb_hold_score_v1.json": "2" * 64}
    price = {"price_basis": "QFQ_ASOF", "asof_date": int(compact),
             "volume_basis": "QFQ_EVENT_VOLUME", "amount_basis": "RAW_TURNOVER"}
    authoritative = {"symbol": symbol, "trade_date": compact, "historical_PIT": False,
                     "status": "MATERIALIZED", "hold_score": {"score": 60}, "action": {"action": "WATCH"},
                     "cache_identity": {"symbol": symbol, "trade_date": compact, "rules": rules,
                                        "price_basis": price},
                     **SAFETY}
    item = write_record(rank_path / "score_action/records", authoritative)
    index = write_record(rank_path / "score_action/indexes", {
        "schema": "v4.workbench.daily_score_action.v1", "data_date": compact, "source_generation": generation,
        "input_sha256": input_sha, "source_selector_sha256": selector, "historical_PIT": False,
        "numeric_manifest": manifest_ref, "rules": rules, "price_basis": price, "items": {symbol: item}, **SAFETY,
    })
    module = load_projection("workbench", WORKBENCH)
    monkeypatch.setattr(module, "_SCORE_OWNER", rank_path)
    monkeypatch.setattr(module, "_D27_SCORE_INDEX_SHA256", index["sha256"], raising=False)
    connections = []

    def blocked(connection, *args, **kwargs):
        connections.append((getattr(connection, "host", None), getattr(connection, "port", None)))
        raise OSError("network unavailable")

    monkeypatch.setattr(HTTPConnection, "request", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    config = V4Config.from_env(tmp_path / "application")
    app = create_app(config=config)
    projection = projection_for(app, config.data_dir)
    projection.app = module.WorkbenchParity(app, config.data_dir)
    roster = "f" * 64
    monkeypatch.setattr(module, "read_formula_day", lambda root, date: {
        **identity, "formula_groups": {"artifact": {"sha256": roster}},
        "rows": [{"symbol": code, "eligible_candidate": True} for code in (symbol, gap_symbol)],
    })
    gap = {"schema": "v4.workbench.daily_kb_research.v1", "source_date": day, "generation": generation,
           "input_sha256": input_sha, "numeric_manifest": projected_manifest, "status": "UNKNOWN",
           "reason": "SYMBOL_NOT_MATERIALIZED_FOR_DATE", "row": None, **SAFETY}
    projection.app.documents[day] = {
        "identity": identity, "formula_roster_sha256": roster,
        "source_close_reference": {**identity, "quote_role": "SOURCE_DATE_CLOSE_REFERENCE",
                                   "selector": {"sha256": selector}, "rows": {}, **SAFETY},
        "per_symbol": {code: {"single-research": {**gap, "symbol": code}} for code in (symbol, gap_symbol)},
    }
    path = f"/api/v4/research/workbench/days/{day}/single-research"
    with TestClient(projection) as client:
        response = client.get(f"{path}/{symbol}", params={"revision": generation})
        assert response.status_code == 200
        assert connections == []
        value = response.json()
        assert value["status"] == "MATERIALIZED"
        assert value["row"] == authoritative
        assert value["numeric_manifest"] == projected_manifest
        assert value["score_index_sha256"] == index["sha256"]
        assert value["score_row_sha256"] == item["sha256"]
        assert value["score_source"]["kind"] == "V4_LOCAL_OWNER_EXACT_DAY_READ_ONLY"
        assert value["score_source"]["numeric_manifest"] == manifest_ref
        absent = client.get(f"{path}/{gap_symbol}", params={"revision": generation}).json()
        assert absent["status"] == "UNKNOWN" and absent["row"] is None
        Path(item["path"]).write_text("{}")
        changed = client.get(f"{path}/{symbol}", params={"revision": generation}).json()
        assert changed["status"] == "UNKNOWN" and changed["row"] is None
    assert connections == []
