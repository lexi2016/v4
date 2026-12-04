from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_research_panel_entries_redirect_to_local_workbench(tmp_path, method):
    panel = tmp_path / "research-panel"
    panel.mkdir()
    (panel / "workbench.html").write_text("<h1>workbench fixture</h1>", encoding="utf-8")
    (panel / "entry.js").write_text("export const local = true;", encoding="utf-8")
    (panel / "unsealed.html").write_text("<h1>private fixture</h1>", encoding="utf-8")
    cfg = V4Config.from_env(tmp_path / "isolated", api_port=18875, enable_native_workflows=True)

    with TestClient(create_app(config=cfg, research_panel_root=panel, default_ui_compat=True)) as client:
        query = "?source_date=2026-12-04&symbol=000001.SZ&mode=current"
        for path in ("/research-panel", "/research-panel/", "/research-panel/index.html"):
            response = client.request(method, path + query, follow_redirects=False)
            assert response.status_code == 307
            assert response.headers["location"] == "/research-panel/workbench.html" + query
            assert response.headers["cache-control"] == "no-store"
        assert client.get("/research-panel/workbench.html").text == "<h1>workbench fixture</h1>"
        assert client.get("/research-panel/entry.js").content == b"export const local = true;"
        assert client.head("/research-panel/entry.js").status_code == 200
        assert client.post("/research-panel/").status_code == 405
        assert client.get("/research-panel/unsealed.html").status_code == 404


def test_preselection_export_pins_market_and_ignores_display_page(tmp_path, monkeypatch):
    import csv
    import io
    import json
    from types import SimpleNamespace

    from v4_core.api import routes_stage

    pin = "a" * 64
    fingerprint = "b" * 64
    a = [
        {"market": "A", "canonical_symbol": f"{index:06d}.SZ", "display_name": " =1+1",
         "signal_date": "2026-12-03", "source_pools": ["top200", "review"],
         "source_pool_launches": {"top200": {"input_sha256": "c" * 64, "publication_id": "d" * 64}}}
        for index in range(1, 206)
    ]
    hk = {**a[0], "market": "HK", "canonical_symbol": "00001.HK", "display_name": "香港股票"}
    unavailable = {"a_share_video_pool": {"status": "CANNOT_CONFIRM", "row_count": None, "rows": [],
                                           "cannot_confirm": ["D1_VIDEO_SECOND_REVIEW_UNAVAILABLE"]}}

    def read(_index, date, publication_id):
        assert date == "20261204" and publication_id == pin

        def pools(*, limit, offset, page):
            assert offset == 0 and page == 1 and limit > 206
            return {"trade_date": date, "input_fingerprint": fingerprint,
                    "market_totals": {"A": 205, "HK": 1},
                    "unified_rows": [a[0], hk, *a[1:], a[0]], "data_status": "PARTIAL_WITH_ROWS",
                    "unavailable_pools": unavailable}
        return SimpleNamespace(pools=pools)

    monkeypatch.setattr(routes_stage, "workflow_reads", read)
    cfg = V4Config.from_env(tmp_path, api_port=18875, enable_native_workflows=True)
    query = {"date": "20261204", "market": "A", "publication_id": pin, "input_fingerprint": fingerprint}

    with TestClient(create_app(config=cfg)) as client:
        url = "/api/v4/preselection-pools/export"
        result = client.get(url, params=query)
        assert result.headers["content-disposition"] == 'attachment; filename="d1-20261204-A.csv"'
        rows = list(csv.DictReader(io.StringIO(result.text)))
        assert [row["symbol"] for row in rows] == [row["canonical_symbol"] for row in a]
        assert {row["market"] for row in rows} == {"A"}
        assert {row["data_status"] for row in rows} == {"PARTIAL_WITH_ROWS"}
        assert rows[0]["display_name"] == "' =1+1"
        assert "unavailable_pools" not in rows[0]
        with_coverage = client.get(url, params={**query, "include_coverage": True})
        coverage_rows = list(csv.DictReader(io.StringIO(with_coverage.text)))
        assert [row["symbol"] for row in coverage_rows] == [row["canonical_symbol"] for row in a]
        assert all(json.loads(row["unavailable_pools"]) == unavailable for row in coverage_rows)
        assert {row["composite_publication_id"] for row in rows} == {pin}
        hk_csv = client.get(url, params={**query, "market": "HK"}).text
        assert [row["symbol"] for row in csv.DictReader(io.StringIO(hk_csv))] == ["00001.HK"]
        assert client.get(url, params={**query, "input_fingerprint": "e" * 64}).status_code == 404
        assert client.get(url, params={**query, "market": "ALL"}).status_code == 422
