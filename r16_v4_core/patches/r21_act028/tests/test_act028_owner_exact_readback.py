"""Exact archived readbacks and their date, identity, and safety boundaries."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

CANDIDATE = Path(__file__).resolve().parent.parent / "candidate/content_projection"
SAFETY = dict.fromkeys(("production_allowed", "buy_gate_updated", "orders_sent"), False)


def test_stage_home_uses_navigation_date_and_preserves_explicit_dates(monkeypatch):
    spec = spec_from_file_location("content_projection.act029d_test_overlay", CANDIDATE / "read_overlay.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)

    app = FastAPI()
    navigation_unavailable = False

    @app.get("/api/v1/runs/date-list")
    def date_list():
        if navigation_unavailable:
            raise RuntimeError("navigation catalog unavailable")
        return {"navigation_date": "20261130", "latest_date": "20261127"}

    class FixedDateTime(module.datetime):
        @classmethod
        def now(cls, tz):
            assert tz.key == "Asia/Shanghai"
            return cls(2026, 12, 1, tzinfo=tz)

    monkeypatch.setattr(module, "datetime", FixedDateTime)
    projection = module.ContentProjection.__new__(module.ContentProjection)
    projection.app = app
    projection.html = "<html><body>Stage Center</body></html>"
    with TestClient(projection) as client:
        for path, target in (("/", "/?date=20261130"), ("/?view=stage", "/?view=stage&date=20261130")):
            response = client.get(path, follow_redirects=False)
            assert response.status_code == 307
            assert response.headers["location"] == target
        for date, day in (("20261127", "2026-11-27"), ("20261130", "2026-11-30")):
            response = client.get(f"/?view=stage&date={date}", follow_redirects=False)
            assert response.status_code == 200
            assert f"隔离只读快照 · {day} ·" in response.text
        navigation_unavailable = True
        fallback = client.get("/?view=stage", follow_redirects=False)
        assert fallback.status_code == 307
        assert fallback.headers["location"] == "/?view=stage&date=20261201"


@pytest.fixture(scope="module")
def reader():
    root = os.environ.get("V4_ACT028_SNAPSHOT_ROOT")
    if not root:
        pytest.skip("requires isolated ACT-028 snapshot root")
    spec = spec_from_file_location("content_projection.act028_test_owner", CANDIDATE / "owner_exact_readback.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, module.OwnerExactReadback(Path(root).resolve(strict=True))


@pytest.mark.parametrize("day,articles,stocks", [
    ("20261124", 505, 329), ("20261125", 459, 302), ("20261127", 607, 394),
])
def test_owner_articles_preserve_exact_day_and_complete_archived_payload(reader, day, articles, stocks):
    _, owner = reader
    payload = owner.articles({"archive_date": [day]})
    assert payload["archive_date"] == day
    assert payload["schema_version"] == "v3_5.research_articles.v1"
    assert payload["endpoint_mode"] == "EXACT"
    assert len(payload["articles"]) == payload["article_count"] == articles
    assert len(payload["stock_pool"]) == payload["stock_pool_count"] == stocks
    assert owner.articles({"archive_date": ["20261130"]}) is None
    assert owner.articles({"archive_date": [day, "20261130"]}) is None
    assert owner.articles({"archive_date": [day], "latest": ["true"]}) is None


@pytest.mark.parametrize("day,raw,first,second,a_total", [
    ("20261124", 472, 367, 105, 414), ("20261125", 591, 445, 146, 445),
])
def test_old_independent_pools_complete_with_legacy_page_shape(reader, day, raw, first, second, a_total):
    _, owner = reader
    payloads = [owner.historical_pools(f"date={day}&limit=200&offset={n}") for n in (0, 200, 400)]
    assert [len(page["rows"]) for page in payloads] == [first, second, 0]
    assert all(page["trade_date"] == day and page["row_count"] == raw for page in payloads)
    assert sum(len(page["a_all_pool_rows"]) for page in payloads) == a_total
    for page in payloads:
        assert page["rows"] == [row for pool in page["pools"] for row in pool["rows"]]
        for source, flag in (("unified_rows", "unified_rows_complete"), ("a_all_pool_rows", "a_all_pool_complete"),
                             ("a_source_only_rows", "a_source_only_rows_complete")):
            assert page[flag] == page["pagination"]["arrays"][source]["complete"]
        assert page["natural_verified"] is False and page["execution_verified"] is False
        assert all(row["formal_eligible"] is False and row["tradable"] is False for row in page["rows"])
    assert owner.historical_pools("date=20261130&limit=200&offset=0") is None


def test_same_entity_d27_display_and_stage_action_leave_metrics_and_native_boundary_unchanged(reader):
    module, owner = reader
    facts = owner.documents["pool-names-20261127"]["a_all_pool_rows"]
    fact_key, fact = next((key, row) for key, row in facts.items() if row["display_name"] != row["stock_name"])
    original = {"symbol": fact_key, "pool_rank": 2, "pool_score": 30.5, "display_name": fact_key}
    payload = {**SAFETY, "trade_date": "20261127", "rows": [], "pools": [],
               "a_all_pool_rows": [original], "a_source_only_rows": [], "unified_rows": []}
    new = owner.pool_names(payload)
    assert new["a_all_pool_rows"] == [{**original, **fact}]
    assert owner.pool_names({**payload, "trade_date": "20261130"})["a_all_pool_rows"][0] == original

    stage_key, stage_facts = next(iter(owner.documents["stage-20261127"].items()))
    symbol, expected = next(iter(stage_facts.items()))
    row = {"symbol": symbol, "rank": expected["rank"], "stock_name": symbol}
    stage = {**SAFETY, "trade_date": "20261127", "stage": stage_key, "rows": [row],
             "execution_verified": False, "formal_eligible_row_count": 0, "natural_verified": False}
    result = owner.stage(stage, "20261127", stage_key)
    assert result["rows"][0]["action_level"] == expected["action_level"]
    assert result["rows"][0]["action_level"] in {"NO_BUY", "WATCH_ONLY"}
    for flag in (*SAFETY, "execution_verified", "formal_eligible_row_count", "natural_verified"):
        assert result[flag] == stage[flag]
    assert owner.stage(stage, "20261125", stage_key) is stage
    drift = {**stage, "rows": [{**row, "rank": -1}]}
    assert owner.stage(drift, "20261127", stage_key)["rows"] == drift["rows"]
    assert set(module.SAFETY).issubset(result)


def test_workbench_classification_requires_complete_exact_identity_to_restore_catalogs(reader):
    _, owner = reader
    bound = owner.documents["classification-20261124"]
    dto = {**SAFETY, **bound["identity"], "rows": [
        {"symbol": symbol, "group_states": fact["group_states"], "classification": {"classification": None}}
        for symbol, fact in bound["rows"].items()
    ]}
    conflict = next(r for r in dto["rows"] if bound["rows"][r["symbol"]]["classification"]["identity_status"]
                    == "IDENTITY_CONFLICT_NAME")
    conflict["classification"]["identity_status"] = "IDENTITY_CONFLICT_NAME"
    projected = owner.classification(dto)
    assert len(projected["rows"]) == 110
    assert all(row["classification"] == bound["rows"][row["symbol"]]["classification"] for row in projected["rows"])
    assert projected["classification_status"] == "PARTIAL_RECEIVED_NOT_DATA_CERTIFIED"
    assert projected["classification_identity_counts"] == {"BOUND_EXACT_CODE_NAME": 105, "IDENTITY_CONFLICT_NAME": 5}
    assert projected["classification_catalogs"] == bound["metadata"]["classification_catalogs"]
    incomplete = {**dto, "rows": dto["rows"][:-1]}
    assert "classification_identity_counts" not in owner.classification(incomplete)
    assert next(r for r in projected["rows"] if r["symbol"] == conflict["symbol"])["classification"]["classification"] is None
    conflict["classification"]["identity_status"] = "UNMATCHED_NATIVE_IDENTITY"
    assert "classification_readback" not in owner.classification(dto)
    changed = {**dto, "source_selector_sha256": "0" * 64}
    assert owner.classification(changed) is changed


def test_pinned_manifest_tampering_fails_closed(reader, tmp_path):
    module, _ = reader
    snapshot = Path(os.environ["V4_ACT028_SNAPSHOT_ROOT"]).resolve(strict=True)
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes((snapshot / "manifest.json").read_bytes() + b" ")
    with pytest.raises(ValueError, match="ACT028_SNAPSHOT_MANIFEST_SHA_MISMATCH"):
        module.OwnerExactReadback(tmp_path)
