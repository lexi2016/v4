from fastapi.testclient import TestClient

from test_v4_act032p_final_api_compat import native_app
from v4_core.api.wechat_stage_a import STAGE_A_BINDING_SCHEMA, STAGE_A_SLOT
from v4_core.decoupled.wechat_archive import (
    MENTION_COLUMNS, SAFETY, WechatResearchArchive, canonical, digest,
)


DAY = "2026-09-29"
ARTICLE_DAY = "20260928"
PATH = "/api/v4/research/wechat/materials"


def archive_record(archive, temporary_index, number):
    folder = archive / f"version-{number}"
    folder.mkdir(parents=True)
    contents = {
        "report": f"# Raw report {number}\n".encode(),
        "mentions": (",".join(MENTION_COLUMNS) + "\n"
                     "A,600000.SH,Fixture,IMAGE001,IDENTITY_REFERENCE_RESOLVED,SOURCE_NAMED,"
                     "Evidence only,ISSUER_600000_SH,Fixture,NAME_RESOLVED\n").encode(),
        "coverage": b"source_index,coverage_status\n",
        "unmapped": b"entity_id,reason\n",
        "summary": canonical({"status": "PARTIAL_WITH_UNREADABLE"}),
    }
    refs = {}
    for role, body in contents.items():
        name = f"{role}." + {"report": "md", "summary": "json"}.get(role, "csv")
        (folder / name).write_bytes(body)
        refs[role] = {"archived_filename": name, "sha256": digest(body), "bytes": len(body)}
    receipt = {"receipt_version": "wechat-chat-return-v2", "status": "REPORT_AND_STRUCTURED_ARCHIVED",
               "received_at": f"{DAY}T08:0{number}:00+08:00", "archived_files": refs,
               "binding": {"article_date": ARTICLE_DAY, "article_id": f"test-article-{number}",
                           "article_url": f"https://mp.weixin.qq.com/s/test-article-{number}",
                           "package_id": f"fixture-{number}", "source_run_id": f"run-{number}",
                           "input_digest": "d" * 64, "package_sha256_declared": "a" * 64,
                           "package_sha256_observed": "a" * 64, "package_sha256_status": "VERIFIED",
                           "package_identity_status": "VERIFIED"},
               "local_acceptance": {"input_binding_valid": True, "structured_files_complete": True}}
    raw_receipt = canonical(receipt)
    (folder / "IMPORT_RECEIPT.json").write_bytes(raw_receipt)
    return WechatResearchArchive(archive, temporary_index).prepare(
        f"{folder.name}/IMPORT_RECEIPT.json", digest(raw_receipt))


def test_exact_stage_a_pin_binds_ids_real_cursor_original_and_mentions(tmp_path):
    app = native_app(tmp_path)
    index = app.state.publication_index
    native = index.native
    root = index.data / "research" / "wechat_stage_a"
    archive = root / "archive"
    index_records = root / "index" / "records"
    index_records.mkdir(parents=True)
    # Create actual receipt/asset bytes before exposing any of them to a composite.
    records = [archive_record(archive, root / "index", n) for n in (1, 2, 3)]
    members = {}
    for record in records:
        record_id = record["record_id"]
        raw = canonical(record)
        (index_records / f"{record_id}.json").write_bytes(raw)
        members[record_id] = digest(raw)
    native.publish(DAY, "research", "1000", {"status": "READY_EMPTY", "articles": [], "stock_pool": [],
                                             "market_articles": [], "machine_cards": [], "cannot_confirm": []},
                   input_sha256="a" * 64, observed_at=f"{DAY}T10:00:00+08:00",
                   mode="NATURAL", run_id="hourly-fixture")
    unbound = native.manifests.active().publication_id
    publication_records = {record["record_id"]: members[record["record_id"]] for record in records[:2]}
    payload = {"schema": STAGE_A_BINDING_SCHEMA, "trade_date": DAY, "records": publication_records,
               "source_archive_root_sha256": digest(str(archive).encode()), **SAFETY}
    native.publish(DAY, "research", STAGE_A_SLOT, payload, input_sha256=digest(canonical(payload)),
                   observed_at=f"{DAY}T08:03:00+08:00", executed_at="2026-12-03T00:30:00+08:00",
                   mode="BACKFILL", run_id="verified-fixture-transfer")
    pin = native.manifests.active().publication_id
    query = {"date": ARTICLE_DAY, "limit": 1, "publication_id": pin}
    first = records[1]["record_id"]
    second = records[0]["record_id"]
    with TestClient(app) as client:
        missing = client.get(PATH, params={**query, "publication_id": unbound}).json()
        assert missing["status"] == "NOT_INDEXED" and missing["publication_id"] == unbound
        page_one = client.get(PATH, params=query).json()
        assert page_one["status"] == "READY" and page_one["archive_scope"] == "BOUND_ORIGINAL_RECORDS"
        assert page_one["publication_id"] == pin and page_one["total"] == 2
        assert page_one["items"][0]["record_id"] == first
        assert client.get(PATH, params={**query, "date": "20261202"}).json()["status"] == "NOT_INDEXED"
        assert client.get(PATH, params={**query, "q": "absent"}).json()["status"] == "READY"
        received = client.get(PATH, params={**query, "date": DAY, "date_basis": "received"}).json()
        assert received["query"]["date"] == DAY and received["total"] == 2
        page_two = client.get(PATH, params={**query, "cursor": page_one["next_cursor"]}).json()
        assert page_two["items"][0]["record_id"] == second and page_two["next_cursor"] is None
        assert client.get(PATH, params={**query, "q": "other", "cursor": page_one["next_cursor"]}).status_code == 422
        native.publish(DAY, "research", "1100", {"status": "READY_EMPTY", "articles": []},
                       input_sha256="b" * 64, observed_at=f"{DAY}T11:00:00+08:00",
                       mode="NATURAL", run_id="other-native-product")
        advanced_pin = native.manifests.active().publication_id
        stale = client.get(PATH, params={**query, "publication_id": advanced_pin, "cursor": page_one["next_cursor"]})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "CURSOR_STALE"
        assert client.get(PATH, params={**query, "cursor": page_one["next_cursor"]}).json() == page_two
        assert client.get(f"{PATH}/{records[2]['record_id']}", params={"publication_id": pin}).status_code == 404
        detail = client.get(f"{PATH}/{first}", params={"publication_id": pin}).json()
        assert detail["publication_id"] == pin and detail["report"]["content"] == "# Raw report 2\n"
        original = client.get(f"{PATH}/{first}/artifacts/report", params={"publication_id": pin})
        assert original.headers["x-v4-publication-id"] == pin and original.content == b"# Raw report 2\n"
        assert original.headers["content-disposition"].startswith("attachment")
        for url, params in ((f"{PATH}/{first}/mentions", {"publication_id": pin}), (f"{PATH}/mentions", query)):
            mentions = client.get(url, params=params).json()
            assert mentions["publication_id"] == pin and mentions["status"] == "READY"
            assert mentions["items"][0]["code"] == "600000.SH" and mentions["NO_BUY_GATE"] is True
        assert client.get("/api/v4/research/hourly/latest", params={"publication_id": pin}).json()["slot"] == "1000"
        record_path = index_records / f"{first}.json"
        record_path.write_bytes(record_path.read_bytes() + b"\n")
        assert client.get(f"{PATH}/{first}", params={"publication_id": pin}).status_code in (409, 503)
