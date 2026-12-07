from contextlib import closing
import shutil
import sqlite3
import subprocess

import pytest

from ops.v5_research import d1_to_v5_117_enqueue_bridge as bridge


STAMP = "2026-12-07T12:00:00+08:00"
LATER = "2026-12-07T12:01:00+08:00"
FIRST = "100001"
SECOND = "100002"
THIRD = "100003"
NEW = "000001.SZ"
EXISTING = "600001.SH"
ISOLATED = "920001.BJ"


def cursor(topic_id, stamp=STAMP):
    return {"published_at": stamp, "topic_id": topic_id}


def files(entries):
    raw_topics, effective, noise = [], [], []
    for topic_id, stamp, codes in entries:
        topic = {"topic_id": topic_id, "create_time": stamp}
        raw_topics.append(topic)
        target = effective if codes else noise
        target.append(topic | {"companies": [{"code": code, "name": code} for code in codes]})
    window = {
        "lower_inclusive_bjt": STAMP, "upper_inclusive_bjt": LATER,
        "candidate_watermark_bjt": entries[-1][1] if entries else STAMP,
    }
    raw = bridge.encode(bridge.SAFETY | window | {
        "status": "COMPLETE", "source_confirmed_through_watermark": True, "group_id": bridge.XIAONIU_GROUP,
        "topic_count": len(entries), "topics": raw_topics,
    })
    analysis = bridge.encode(bridge.SAFETY | window | {
        "input_sha256": bridge.digest(raw), "source_group_id": bridge.XIAONIU_GROUP, "input_topic_count": len(entries),
        "analysis": {"effective_topics": effective, "noise_topics": noise},
    })
    return raw, analysis


def receipt(raw, analysis, ids, *, previous=None, end=None, total=1, event_id="evt-1"):
    return bridge.SAFETY | {
        "schema": "v5.d1.post_commit.v1", "event_id": event_id, "task_id": bridge.OWNER_TASK,
        "group_id": bridge.XIAONIU_GROUP, "status": "NATIVE_COMMITTED_AND_READ_BACK",
        "input_sha256": bridge.digest(raw), "analysis_sha256": bridge.digest(analysis),
        "native_readback_sha256": "a" * 64, "committed_at": LATER,
        "previous_cursor": previous or cursor(FIRST), "committed_cursor": end or cursor(SECOND),
        "previous_total": total, "committed_total": total + len(ids), "committed_topic_ids": ids,
    }


def ingest(db, raw, analysis, event, rows=None):
    return bridge._commit_event(db, bridge.encode(event), raw, analysis, rows or {},
                               bridge.BASE_SHA, 265, bridge.cursor_key(cursor(FIRST)), 1)


def query(db, sql):
    with closing(sqlite3.connect(db)) as conn, conn:
        return conn.execute(sql).fetchall()


def test_no_increment_preserves_native_cursor_and_enqueues_nothing(tmp_path):
    raw, analysis = files([])
    event = receipt(raw, analysis, [], end=cursor(FIRST))
    result = ingest(tmp_path / "ledger.db", raw, analysis, event)
    assert result["previous_cursor"] == result["committed_cursor"] == cursor(FIRST)
    assert result["committed_total"] == 1
    assert not any(result["outbox"].values())


def test_repeat_event_is_idempotent_and_id_conflict_is_rejected(tmp_path):
    db = tmp_path / "ledger.db"
    raw, analysis = files([(SECOND, STAMP, [NEW, NEW])])
    event = receipt(raw, analysis, [SECOND])
    first = ingest(db, raw, analysis, event)
    assert first["outbox"]["enqueue"] == [{"symbol": NEW, "name": NEW, "topic_ids": [SECOND]}]
    assert ingest(db, raw, analysis, event) == first | {"replayed": True}
    assert query(db, "SELECT * FROM v5_d1_staged") == [(NEW,)]
    with pytest.raises(bridge.BridgeError, match="event ID"):
        ingest(db, raw, analysis, event | {"native_readback_sha256": "b" * 64})


def test_existing_card_review_and_isolation_preserve_base_queue():
    rows = {
        EXISTING: {"card_state": "DONE", "risk": {"hard": ["UNLOCK"]}},
        ISOLATED: {"card_state": "PENDING", "risk": {"hard": ["DELIST"]}},
    }
    original = bridge.encode(rows)
    key = bridge.cursor_key(cursor(SECOND))
    result = bridge.classify([key], {key[1]: {code: code for code in (NEW, EXISTING, ISOLATED)}}, rows)
    assert [item["symbol"] for item in result["review"]] == [EXISTING]
    assert [item["symbol"] for item in result["isolated"]] == [ISOLATED]
    assert [item["symbol"] for item in result["enqueue"]] == [NEW]
    assert original == bridge.encode(rows)


def test_tuple_cursor_rejects_missing_equal_time_topic_and_stale_event(tmp_path):
    db = tmp_path / "ledger.db"
    raw, analysis = files([(SECOND, STAMP, [NEW]), (THIRD, STAMP, [])])
    skipped = receipt(raw, analysis, [THIRD], end=cursor(THIRD))
    with pytest.raises(bridge.BridgeError, match="cursor/count/coverage"):
        ingest(db, raw, analysis, skipped)
    complete = receipt(raw, analysis, [SECOND, THIRD], end=cursor(THIRD))
    assert ingest(db, raw, analysis, complete)["committed_cursor"] == cursor(THIRD)
    with pytest.raises(bridge.BridgeError, match="not contiguous"):
        ingest(db, raw, analysis, complete | {"event_id": "evt-2"})


def test_committed_end_topic_must_exist_in_local_source_window(tmp_path):
    db = tmp_path / "ledger.db"
    raw, analysis = files([(SECOND, STAMP, [NEW])])
    event = receipt(raw, analysis, [THIRD], end=cursor(THIRD, LATER))
    with pytest.raises(bridge.BridgeError, match="native topic missing from source window"):
        ingest(db, raw, analysis, event)
    assert not db.exists()


def test_foreign_database_is_rejected_without_changes(tmp_path):
    db = tmp_path / "foreign.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE state (value TEXT)")
        conn.execute("INSERT INTO state VALUES ('preserve me')")
    original = db.read_bytes()
    raw, analysis = files([(SECOND, STAMP, [NEW])])
    with pytest.raises(bridge.BridgeError, match="non-bridge ledger"):
        ingest(db, raw, analysis, receipt(raw, analysis, [SECOND]))
    assert db.read_bytes() == original
    assert query(db, "SELECT value FROM state") == [("preserve me",)]


def test_failed_outbox_write_rolls_back_topics_cursor_and_allows_retry(tmp_path):
    db = tmp_path / "ledger.db"
    raw, analysis = files([(SECOND, STAMP, [NEW])])
    event = receipt(raw, analysis, [SECOND])
    initial = receipt(raw, analysis, [], end=cursor(FIRST), event_id="empty")
    ingest(db, raw, analysis, initial)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TRIGGER fail_write BEFORE INSERT ON v5_d1_events BEGIN SELECT RAISE(ABORT, 'failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="failure"):
        ingest(db, raw, analysis, event)
    assert query(db, "SELECT * FROM v5_d1_staged") == query(db, "SELECT * FROM v5_d1_topics") == []
    assert bridge.decode(query(db, "SELECT value FROM v5_d1_state")[0][0])["cursor"] == cursor(FIRST)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DROP TRIGGER fail_write")
    assert ingest(db, raw, analysis, event)["committed_cursor"] == cursor(SECOND)


def test_next_event_deduplicates_symbol_but_preserves_topic_progress(tmp_path):
    db = tmp_path / "ledger.db"
    raw, analysis = files([(SECOND, STAMP, [NEW])])
    ingest(db, raw, analysis, receipt(raw, analysis, [SECOND]))
    raw, analysis = files([(THIRD, LATER, [NEW])])
    event = receipt(raw, analysis, [THIRD], previous=cursor(SECOND), end=cursor(THIRD, LATER), total=2, event_id="evt-2")
    result = ingest(db, raw, analysis, event)
    assert result["committed_total"] == 3
    assert result["outbox"]["enqueue"] == []
    assert [item["symbol"] for item in result["outbox"]["already_queued"]] == [NEW]


def test_unsigned_or_rebound_receipt_fails_owner_verification(tmp_path):
    keygen = shutil.which("ssh-keygen")
    if keygen != "/usr/bin/ssh-keygen":
        pytest.skip("system ssh-keygen unavailable")
    key, signed, allow = (tmp_path / name for name in ("fixture_key", "event.json", "allowed_signers"))
    subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    public = key.with_suffix(".pub").read_text().strip()
    allow.write_text(f"{bridge.OWNER_PRINCIPAL} {public}\n")
    signed.write_bytes(b'{"fixture":true}')
    subprocess.run([keygen, "-Y", "sign", "-q", "-f", str(key), "-n", bridge.SIGNATURE_NAMESPACE, str(signed)], check=True)
    signature = signed.with_suffix(".json.sig")
    bridge.verify_owner(signed.read_bytes(), signature, allow)
    with pytest.raises(bridge.BridgeError, match="signature"):
        bridge.verify_owner(b'{"fixture":false}', signature, allow)
    allow.write_text(f"unrelated-owner {public}\n")
    with pytest.raises(bridge.BridgeError, match="signature"):
        bridge.verify_owner(signed.read_bytes(), signature, allow)
