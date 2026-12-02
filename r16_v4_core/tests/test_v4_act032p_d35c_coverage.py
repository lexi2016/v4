"""Independent verified D35C scopes and absence versus attested zero."""

from hashlib import sha256
import json

from fastapi.testclient import TestClient
import pytest

from test_v4_act032h_native_workbench import DAY, PEER, STOCK, TARGET, _close_input, _materialize, _stage, home
from v4_core.api.app import create_app
from v4_core.contracts.workbench import SAFETY_FLAGS
from v4_core.read_models import perfect_pattern
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_original_chart import (
    ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256, ORIGINAL_MARK_SCHEMA, chart_rows_sha256,
)


WORKBENCH = f"/api/v4/research/workbench/days/{DAY}"
TOP_ONLY = "600000.SH"
PERFECT_ONLY = "600200.SH"
OUTSIDE = "600199.SH"


def _prepare_d35c(home, product, symbols):
    refs = product["source_refs"]
    price, volume = "QFQ_ASOF_20261130", "QFQ_EVENT_VOLUME"
    product.update(history_price_basis=price, history_volume_basis=volume)
    refs["history"] = {"sha256": "d" * 64, "provenance": "fixture QFQ"}
    refs["formula_evaluation"].update(numeric_generation="e" * 64, numeric_input_sha256="f" * 64,
                                     numeric_manifest_sha256="1" * 64, numeric_selector_sha256="2" * 64,
                                     parser_sha256=ORIGINAL_ENGINE_SHA256)
    for code in (TOP_ONLY, PERFECT_ONLY, OUTSIDE):
        product["history"][code] = product["history"][STOCK]
    bundle = {
        "schema": ORIGINAL_MARK_SCHEMA, "formula_sha256": ORIGINAL_FORMULA_SHA256,
        "engine_sha256": ORIGINAL_ENGINE_SHA256, "source_date": DAY, "historical_PIT": False,
        "generation": "e" * 64, "input_sha256": "f" * 64, "formula_group_sha256": "b" * 64,
        "numeric_manifest": {"sha256": "1" * 64}, "selector": {"sha256": "2" * 64},
        "snapshot": {"sha256": "a" * 64}, "price_basis": price, "volume_basis": volume,
        "roster_symbols_sha256": sha256(json.dumps(sorted(symbols), separators=(",", ":")).encode()).hexdigest(),
        "items": {}, **SAFETY_FLAGS,
    }
    day = DAY.replace("-", "")
    for code in symbols:
        bundle["items"][code] = {
            "status": "READY", "unresolved_conditions": 0, "source_kind": "DERIVED_BOUND_SELECTOR_PREFIX",
            "source_sha256": "3" * 64, "chart_rows_sha256": chart_rows_sha256(product["history"][code]),
            "marks": [], "lines": {"白线": [{"trade_date": day, "y": "10.1"}],
                                   "黄线": [{"trade_date": day, "y": "10.2"}]},
        }
    refs["original_d35c"] = {"sha256": _stage(home, bundle), "provenance": "fixture original main chart"}


def _perfect_ref(tmp_path, monkeypatch, unknown_count=1):
    root = tmp_path.joinpath(*perfect_pattern.ROOT_SUFFIX)
    script = b"# bounded fixture\n"
    script_hash = sha256(script).hexdigest()
    monkeypatch.setattr(perfect_pattern, "SCRIPT_SHA", script_hash)
    monkeypatch.setenv(perfect_pattern.ROOT_ENV, str(root))
    day, target = DAY.replace("-", ""), TARGET.replace("-", "")
    row = {"code": PERFECT_ONLY, "name": "样本", "risk_status": "UNKNOWN", "tier": "CORE_LE35",
           "white_vs_yellow": "W<Y", **dict.fromkeys(perfect_pattern.NUMBERS, 0.1)}
    unknown = [{**row, "code": f"{int(PERFECT_ONLY.split('.')[0]) + i}.SH"} for i in range(unknown_count)]
    result = {**perfect_pattern.SAFETY, "task": "ACT084-05", "requested_date": day, "used_date": day,
              "date_fallback": False, "script_sha256": script_hash, "status": "PARTIAL",
              "source": {"date": day, "generation_id": "a" * 64, "input_sha256": "b" * 64,
                         "next_trading_session": target},
              "groups": {"matches": [], "unknown": unknown, "excluded": []},
              "coverage": {"exact_date_sh_sz_stocks": 202, "risk_cleared": 0, "matches_core": 0,
                           "matches_reserve": 0, "risk_unknown": unknown_count, "risk_excluded": 0},
              "risk_evidence": {"close_date": day, "status": "NOT_AVAILABLE"}}
    originals = {"report": b"# fixture report\n", "result": json_bytes(result), "script": script}
    names = perfect_pattern._artifact_names(day)
    refs = {key: {"name": names[key], "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
            for key, raw in originals.items()}
    version = sha256(json_bytes(refs)).hexdigest()
    directory = root / day / version
    directory.mkdir(parents=True)
    for key, raw in originals.items():
        (directory / names[key]).write_bytes(raw)
    view = {**perfect_pattern.SAFETY, "schema": perfect_pattern.SCHEMA, "close_date": DAY,
            "observation_date": TARGET, "status": "PARTIAL", "source_generation": "a" * 64,
            "input_sha256": "b" * 64, "risk_status": "NOT_AVAILABLE",
            "counts": {"core": 0, "reserve": 0, "risk_unknown": unknown_count, "risk_excluded": 0, "trend_up": 0, "scanned": 202}}
    manifest = {"files": refs, "version": version, "view": view, "input_key": "c" * 64, "origin": "A_DAILY_POST_CLOSE"}
    (root / day / "latest.json").write_bytes(json_bytes(manifest))
    return {"sha256": refs["result"]["sha256"], "publication_version": version, "provenance": "verified fixture"}


def test_pinned_perfect_pattern_label_list_and_originals_ignore_valid_latest_swap(home, tmp_path, monkeypatch):
    product = _close_input()
    bound = _perfect_ref(tmp_path, monkeypatch)
    product["source_refs"]["perfect_pattern"] = bound
    _materialize(home, _stage(home, product))
    app = create_app(config=home, default_ui_compat=True)
    pin = app.state.publication_index.native.manifests.active().publication_id
    manifest_url = "/api/v4/research/workbench/perfect-pattern"
    pinned = {"close_date": DAY, "observation_date": TARGET, "revision": pin}
    with TestClient(app) as client:
        day = client.get(WORKBENCH, params={"revision": pin}).json()
        material = day["materials"][0]
        assert material["label"].endswith("1待核") and f"revision={pin}" in material["url"]
        old_manifest = client.get(manifest_url, params=pinned).json()
        assert old_manifest["revision"] == pin and old_manifest["publication_version"] == bound["publication_version"]
        urls = {kind: old_manifest["original_base"] + "/" + kind for kind in perfect_pattern.ARTIFACT_LABELS}
        files = {kind: client.get(url, params={"sha256": old_manifest["files"][kind]["sha256"], "revision": pin}).content
                 for kind, url in urls.items()}
        latest = _perfect_ref(tmp_path, monkeypatch, unknown_count=2)
        root = tmp_path.joinpath(*perfect_pattern.ROOT_SUFFIX)
        assert perfect_pattern.read(root, DAY, TARGET)["manifest"]["view"]["counts"]["risk_unknown"] == 2

        authorized_read = perfect_pattern._bounded_bytes

        def reject_latest(path, parts, limit):
            assert parts[-1] != "latest.json", "fixed views must not touch the mutable pointer"
            return authorized_read(path, parts, limit)

        monkeypatch.setattr(perfect_pattern, "_bounded_bytes", reject_latest)
        assert client.get(WORKBENCH, params={"revision": pin}).json()["materials"] == [material]
        assert client.get(manifest_url, params=pinned).json() == old_manifest
        detail = client.get(material["url"])
        assert detail.status_code == 200 and detail.text.count(f"revision={pin}") == 3
        assert "风险待核 · 1" in detail.text
        for kind, url in urls.items():
            assert client.get(url, params={"sha256": old_manifest["files"][kind]["sha256"], "revision": pin}).content == files[kind]
        assert client.get(urls["result"], params={"sha256": latest["sha256"], "revision": pin}).status_code == 412
        assert client.get(manifest_url, params={**pinned, "revision": "0" * 64}).status_code == 404
        assert client.get(manifest_url, params={**pinned, "observation_date": DAY}).json()["status"] == "CANNOT_CONFIRM"


def test_composite_without_attested_pattern_does_not_reuse_valid_latest(home, tmp_path, monkeypatch):
    candidate = _perfect_ref(tmp_path, monkeypatch)
    product = _close_input()
    _materialize(home, _stage(home, product))
    app = create_app(config=home, default_ui_compat=True)
    pin = app.state.publication_index.native.manifests.active().publication_id
    with TestClient(app) as client:
        day = client.get(WORKBENCH, params={"revision": pin}).json()
        material = day["materials"][0]
        assert material["label"].endswith("CANNOT_CONFIRM")
        assert client.get(material["url"]).status_code == 404
        list_response = client.get("/api/v4/research/workbench/perfect-pattern", params={"close_date": DAY, "revision": pin})
        assert list_response.json()["status"] == "CANNOT_CONFIRM"
        original = client.get(WORKBENCH + "/perfect-pattern/original/result",
                              params={"sha256": candidate["sha256"], "revision": pin})
        assert original.status_code == 404


@pytest.mark.parametrize(("zero_evidenced", "status"), [(False, "PARTIAL"), (True, "READY")])
def test_formula_positive_group_survives_verified_zero(home, zero_evidenced, status):
    product = _close_input()
    product["rows"][-1]["group_states"]["pb2_confirm"] = "FALSE"
    if zero_evidenced:
        product["source_refs"]["formula_evaluation"]["group_counts"] = {"b23_entry": 1, "pb2_confirm": 0}
    _prepare_d35c(home, product, {STOCK})
    _materialize(home, _stage(home, product))
    with TestClient(create_app(config=home, default_ui_compat=True)) as client:
        day = client.get(WORKBENCH).json()
        chart = client.get(f"{WORKBENCH}/formula-daily-k/{STOCK}", params={"revision": day["revision"]}).json()
    groups = day["formula_groups"]
    assert groups["status"] == status
    assert [row["symbol"] for row in day["rows"]] == [STOCK]
    assert groups["group_counts"] == {"b23_entry": 1, "pb2_confirm": 0 if zero_evidenced else None}
    assert groups["group_evidence"]["b23_entry"]["status"] == "READY"
    assert groups["group_evidence"]["pb2_confirm"]["status"] == ("READY_EMPTY" if zero_evidenced else "CANNOT_CONFIRM")
    assert chart["original_marks"]["status"] == "READY"


def test_declared_zero_cannot_replace_absent_row_evidence(home):
    product = _close_input()
    product["rows"][173]["group_states"]["pb2_confirm"] = "UNKNOWN"
    product["rows"][-1]["group_states"]["pb2_confirm"] = "UNKNOWN"
    product["source_refs"]["formula_evaluation"]["group_counts"] = {"b23_entry": 1, "pb2_confirm": 0}
    result = _materialize(home, _stage(home, product))
    assert result["status"] == "PARTIAL"
    assert "WORKBENCH_REQUIRED_FORMULA_GROUPS_UNAVAILABLE" in result["cannot_confirm"]


def test_both_attested_empty_groups_can_admit_independent_chart(home):
    product = _close_input()
    product["rows"][173]["group_states"] = {"b23_entry": "FALSE", "pb2_confirm": "FALSE"}
    product["rows"][-1]["group_states"]["pb2_confirm"] = "FALSE"
    product["source_refs"]["formula_evaluation"]["group_counts"] = {"b23_entry": 0, "pb2_confirm": 0}
    _prepare_d35c(home, product, {TOP_ONLY})
    _materialize(home, _stage(home, product))
    with TestClient(create_app(config=home, default_ui_compat=True)) as client:
        day = client.get(WORKBENCH).json()
        chart = client.get(f"{WORKBENCH}/formula-daily-k/{TOP_ONLY}", params={"revision": day["revision"]}).json()
    assert day["rows"] == []
    assert day["formula_groups"]["status"] == "READY_EMPTY"
    assert chart["d35c_coverage"]["groups"] == ["top200"]
    assert chart["original_marks"]["lines"]["白线"][0]["y"] == "10.1"


@pytest.mark.parametrize("perfect_binding", ["verified", "absent", "changed_revision"])
def test_each_chart_scope_retains_proof_without_promoting_selection(home, tmp_path, monkeypatch, perfect_binding):
    product = _close_input()
    perfect = _perfect_ref(tmp_path, monkeypatch)
    if perfect_binding != "absent":
        product["source_refs"]["perfect_pattern"] = perfect
        if perfect_binding == "changed_revision":
            perfect["publication_version"] = "d" * 64
    _prepare_d35c(home, product, {STOCK, PEER, TOP_ONLY, PERFECT_ONLY, OUTSIDE})
    ready = _materialize(home, _stage(home, product))
    assert ready["status"] == "READY"
    with TestClient(create_app(config=home, default_ui_compat=True)) as client:
        day = client.get(WORKBENCH).json()
        assert {row["symbol"] for row in day["rows"]} == {STOCK, PEER}
        coverage = day["d35c_coverage"]
        assert coverage["symbols"][STOCK]["groups"] == ["b23_entry", "top200"]
        assert coverage["symbols"][PEER]["groups"] == ["pb2_confirm", "top200"]
        assert coverage["symbols"][TOP_ONLY]["groups"] == ["top200"]
        assert OUTSIDE not in coverage["symbols"]
        assert coverage["symbols"]["600001.SH"]["reason"] == "WORKBENCH_D35C_HISTORY_UNAVAILABLE"
        assert coverage["symbols"][TOP_ONLY]["status"] == "READY"
        for code in (TOP_ONLY, PERFECT_ONLY, OUTSIDE):
            chart = client.get(f"{WORKBENCH}/formula-daily-k/{code}", params={"revision": day["revision"]}).json()
            expected = code == TOP_ONLY or (code == PERFECT_ONLY and perfect_binding == "verified")
            assert ("original_marks" in chart) is expected
            assert (chart["d35c_coverage"]["status"] == "READY") is expected
        if perfect_binding == "verified":
            assert coverage["symbols"][PERFECT_ONLY]["groups"] == ["perfect_pattern"]
            assert coverage["groups"]["perfect_pattern"]["result_sha256"] == perfect["sha256"]
        else:
            assert PERFECT_ONLY not in coverage["symbols"]
            assert coverage["groups"]["perfect_pattern"]["status"] == "CANNOT_CONFIRM"
