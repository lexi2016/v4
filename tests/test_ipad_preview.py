"""Offline checks for the bounded iPad preview. No market APIs or LAN needed."""
import http.client
import json
import threading
import time

import pytest

from tools import ipad_preview as pad

DAY = "20261215"


def stage():
    return dict(trade_date=DAY, stage_id=pad.STAGE, status="PARTIAL_WITH_ROWS",
                schema_version="stage_center.selection_consumer.v1", RESEARCH_ONLY=True,
                write_performed=False, response_source="SHARED_STAGE_CENTER",
                market_summaries={m: dict(status="PARTIAL_WITH_ROWS", selection_run_id="unit",
                                          selection_manifest_sha256="a"*64, selection_artifact_sha256="b"*64)
                                  for m in ("A", "HK")}, unified_rows=[
        dict(code=code, market=market, source_last_bar_time="2026-12-15 14:59:00",
             current_change_pct=0, last_price=None, account="private")
        for market, code in (("A", "SH.600000"), ("A", "HK.12345"), ("HK", "HK.12345"))
    ])


def test_market_isolation(monkeypatch):
    payload = stage()
    monkeypatch.setattr(pad, "read_api", lambda *_: payload)
    result = pad.quotes(DAY)
    assert result["A"]["partial"] and len(result["A"]["rows"]) == 1
    assert result["A"]["rows"][0]["price"] is None
    assert result["A"]["rows"][0]["change"] == 0
    assert "private" not in json.dumps(result)
    assert result["HK"]["rows"][0]["code"] == "HK.12345"
    payload["market_summaries"]["HK"]["selection_manifest_sha256"] = ""
    payload["unified_rows"][0]["source_last_bar_time"] = "2026-12-14 15:00:00"
    assert pad.quotes(DAY) == {"A": {"rows": [], "partial": True}}
    with pytest.raises(ValueError):
        pad.quotes("20261214")


def test_digest(monkeypatch):
    row = dict(archive_date=DAY, source_type="zsxq", recommendation_status="RESEARCH_ONLY",
               published_at="2026-12-15T17:15:00+08:00", source_title="产业链本周变化", evidence_sentence="private")
    data = dict(archive_date=DAY, timezone="Asia/Shanghai", status="READY", slot="1800",
                schema_version="v3_5.research_hourly_product.v1", loading_complete=True,
                recommendation_status="RESEARCH_ONLY", write_policy="read_only", source_input_sha256="c"*64,
                rows=[row, row, dict(row, source_title="联系我 user@example.com"),
                      dict(row, source_title="电话 13012345678"), dict(row, source_title="不显示上一日内容",
                       published_at="2026-12-14T14:10:00+08:00")])
    monkeypatch.setattr(pad, "read_api", lambda *_: data)
    assert pad.bulletins(DAY) == {"slot": "18:00", "rows": [("17:15", "产业链本周变化")]}
    data["write_policy"] = None
    with pytest.raises(ValueError):
        pad.bulletins(DAY)


@pytest.mark.parametrize("bind,peer,ttl", [("0.0.0.0", "10.0.0.1", 1), ("10.0.0.2", "10.0.1.5", 1),
                                            ("127.0.0.1", "127.0.0.1", 3600)])
def test_invalid_listener(bind, peer, ttl):
    with pytest.raises(ValueError):
        pad.serve(bind, peer, 18935, ttl)


def test_http(monkeypatch):
    calls = []
    monkeypatch.setattr(pad, "snapshot", lambda: calls.append(1) or b"{}")
    with pad.Preview(("127.0.0.1", 0), pad.Handler) as server:
        server.peer, server.deadline = "127.0.0.1", time.monotonic() + 10
        server.html, server.refresh_at = pad.PAGE.read_bytes(), 0
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path, headers, method, expected in [
                ("/", {}, "GET", 200), ("/snapshot", {}, "GET", 200),
                ("/snapshot", {}, "GET", 200), ("/api", {}, "GET", 404),
                ("/", {"Host": "malicious.example"}, "GET", 403), ("/", {}, "POST", 501)
            ]:
                client = http.client.HTTPConnection(*server.server_address, timeout=3)
                client.request(method, path, headers=headers)
                response = client.getresponse()
                assert response.status == expected
                if expected == 200:
                    assert response.headers["Cache-Control"] == "no-store"
                response.read()
                client.close()
            assert calls == [1]
            assert not server.verify_request(server.socket, ("127.0.0.2", 1))
            server.deadline = time.monotonic() - 1
            assert not server.verify_request(server.socket, ("127.0.0.1", 1))
        finally:
            server.shutdown()
            thread.join(2)


@pytest.mark.parametrize("title", [
    "产业观察 138 0013 8000", "研究摘要 abc＠example.com", "复盘 １３８－００１３－８０００",
    "行情回顾 138\u200b0013\u200b8000", "快讯 电 话 12345", "简报 t.me/example",
])
def test_private_title_is_excluded(title):
    assert pad.label(title, 52) == ""
