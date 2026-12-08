from copy import deepcopy

import pytest

from ops.v5_research import d1_to_v5_117_enqueue_bridge as b


def fixture():
    start = {"published_at_bjt": "2026-12-06T23:08:52.593+08:00",
             "published_at_utc": "2026-12-06T15:08:52.593Z",
             "group_id": b.XIAONIU_GROUP, "topic_id": "100000"}
    end = start | {"published_at_bjt": "2026-12-07T12:00:00+08:00",
                   "published_at_utc": "2026-12-07T04:00:00Z", "topic_id": "100001"}
    obj = b.SAFETY | {"schema": b.A11_SCHEMA, "selection_eligible": False,
                      "batch_id": "V5-136-D1-100000-100001", "watermark_start": start,
                      "watermark_end": end, "window": "(start,end]", "post_count": 1,
                      "posts": [end | {"post_id": "100001"}], "source_batch_counts": {"D1": 1},
                      "stock_mention_route_counts": {b.A11_DIRECT: 1},
                      "stock_mentions": [{"post_id": "100001", "status": "MAPPED", "symbols": ["000001.SZ"],
                                          "mentions": [{"symbol": "000001.SZ", "route": b.A11_DIRECT}]}],
                      "unique_stock_count": 1, "mapping_coverage": {"native_post_identities_verified": 1,
                                                                    "source_post_missing_ids": []}}
    return obj


def bundle(obj):
    obj = deepcopy(obj)
    inner = b.digest(b.canonical_a11(obj))
    raw = b.encode(obj | {"sha256": inner})
    proof = {"id": "frozen-id", "parents": [b.A11_FOLDER], "sha256": b.digest(raw), "size": len(raw)}
    pin = {"file_id": proof["id"], "batch_id": obj["batch_id"], "file_sha256": proof["sha256"],
           "manifest_sha256": inner, "watermark_start": obj["watermark_start"],
           "watermark_end": obj["watermark_end"]}
    return raw, pin, proof


def test_valid_a11_integrity():
    m, routes = b.verify_a11(*bundle(fixture()))
    assert m["post_count"] == 1
    assert routes == {"000001.SZ": {b.A11_DIRECT: {"100001"}}}


@pytest.mark.parametrize("field", ["batch_id", "file_sha256", "manifest_sha256", "watermark_start", "watermark_end"])
def test_pin_mismatch_fails_closed(field):
    raw, pin, proof = bundle(fixture())
    pin[field] = "other"
    with pytest.raises(b.BridgeError):
        b.verify_a11(raw, pin, proof)


def test_parent_must_be_controlled_a11():
    raw, pin, proof = bundle(fixture())
    proof["parents"] = ["untrusted"]
    with pytest.raises(b.BridgeError, match="folder"):
        b.verify_a11(raw, pin, proof)


def test_duplicate_post_or_missing_body_evidence_rejected():
    data = fixture()
    data["stock_mentions"].append(data["stock_mentions"][0])
    with pytest.raises(b.BridgeError, match="binding"):
        b.verify_a11(*bundle(data))
    data = fixture()
    data["stock_mentions"][0]["status"] = "SOURCE_POST_NOT_RETRIEVED"
    with pytest.raises(b.BridgeError, match="missing"):
        b.verify_a11(*bundle(data))


def test_isolation_wins_and_existing_direct_stays_review():
    direct = {b.A11_DIRECT: {"100001"}}
    routes = {"600001.SH": direct, "600002.SH": direct, "600003.SH": direct | {b.A11_ISOLATED: {"100002"}},
              "600004.SH": {b.A11_CONTEXT: {"100001"}}, "600005.SH": direct}
    prev = {"600001.SH": {"card_state": "DONE"},
            "600002.SH": {"card_state": "PENDING", "risk": {"hard": ["HARD"]}}}
    result = b.a11_outbox({}, routes, prev, {key: "测试名称" for key in routes})
    assert [x["symbol"] for x in result["isolated"]] == ["600002.SH", "600003.SH"]
    assert [x["symbol"] for x in result["review_direct"]] == ["600001.SH"]
    assert [x["symbol"] for x in result["new_direct"]] == ["600005.SH"]
    assert [x["symbol"] for x in result["context_only"]] == ["600004.SH"]


def test_same_batch_replay_gives_no_new_entries(monkeypatch):
    raw, pin, proof = bundle(fixture())
    queue = b.encode({"a11_intake": {"batch_id": pin["batch_id"], "file_sha256": pin["file_sha256"]}})
    monkeypatch.setattr(b, "check_queue", lambda *unused: (b.decode(queue), {}))
    actual, result = b.a11_canary_transaction(raw, pin, proof, b"", queue, {}, {"000001.SZ": "股票"})
    assert actual == queue
    assert result["status"] == "REPLAY_NO_NEW" and result["new_entries"] == 0


def test_followon_requires_exact_contiguous_watermark(monkeypatch):
    raw, pin, proof = bundle(fixture())
    frozen = {"a11_intake": {"phase": "FULL_RELEASED", "batch_id": "older",
                             "watermark_end": dict(fixture()["watermark_start"], topic_id="100002")}}
    monkeypatch.setattr(b, "check_queue", lambda *unused: (frozen, {}))
    with pytest.raises(b.BridgeError, match="contiguous"):
        b.a11_followon_transaction(raw, pin, proof, b"", b"queue", {}, {"000001.SZ": "测试证券"})


def test_followon_rejects_batch_id_replacement(monkeypatch):
    raw, pin, proof = bundle(fixture())
    frozen = {"a11_intake": {"phase": "FULL_RELEASED", "batch_id": pin["batch_id"],
                             "file_sha256": "b" * 64}}
    monkeypatch.setattr(b, "check_queue", lambda *unused: (frozen, {}))
    with pytest.raises(b.BridgeError, match="conflict"):
        b.a11_followon_transaction(raw, pin, proof, b"", b"queue", {}, {})


def test_followon_already_processed_returns_byte_identical_queue(monkeypatch):
    raw, pin, proof = bundle(fixture())
    frozen = {"a11_intake": {"phase": "FULL_RELEASED", "batch_id": "baseline"},
              "a11_followon_batches": [{"batch_id": pin["batch_id"], "file_sha256": b.digest(raw)}]}
    qraw = b.encode(frozen)
    monkeypatch.setattr(b, "check_queue", lambda *unused: (frozen, {}))
    fresh, result = b.a11_followon_transaction(raw, pin, proof, b"", qraw, {}, {})
    assert fresh == qraw and result["new_entries"] == 0
