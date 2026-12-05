"""Exercise incremental collection against replayed CLI pages, without network."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from ops import run_zsxq_hourly_delta as owner


GROUPS = (("group-a", "A"), ("group-b", "B"))


def stamp(clock):
    return datetime.fromisoformat(f"2026-12-04T{clock}+08:00")


def topic(key, clock, body="body", **fields):
    return {"topic_id": key, "create_time": stamp(clock).isoformat(), "content": body, **fields}


class Pages:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def __call__(self, argv, **_):
        group = argv[argv.index("--group-id") + 1]
        index = self.calls.count(group)
        self.calls.append(group)
        rows, has_more = self.pages[group][index]
        return subprocess.CompletedProcess(argv, 0, json.dumps({"topics": rows, "has_more": has_more}), "")


def materialize(root, slot, pages, **kwargs):
    return owner.materialize_zsxq_hourly_delta(
        data_root=root, trade_date="20261204", slot=slot, cli=Path("/nonexistent/offline-cli"),
        now=stamp(f"{slot[:2]}:{slot[2:]}:01"), groups=GROUPS, process_runner=pages, **kwargs,
    )


def analysis(recent, *_):
    return {
        "raw_topic_count": recent["count"], "effective_topic_count": recent["count"],
        "effective_topics": [{"topic_id": row["topic_id"], "content": row["content"]}
                             for row in recent["topics_brief"]],
        "stock_lookup_health": {"ok": True}, "stock_lookup_error": "",
    }


def test_watermark_proves_cutoff_per_group_and_preserves_partial_history(tmp_path):
    seed = Pages({
        "group-a": [([topic("old-a", "17:50:00")], False)],
        "group-b": [([topic("old-b", "17:55:00")], True)],
    })
    materialize(tmp_path, "1800", seed, max_pages=1, analyzer=analysis)
    repeated_pages = {
        "group-a": [([topic("new-a", "18:45:00"), topic("old-a", "17:50:00")], True),
                    ([topic("older-a", "17:40:00")], False)],
        "group-b": [([topic("old-b", "17:55:00")], True), ([topic("older-b", "17:45:00")], False)],
    }
    exhaustive = Pages(repeated_pages)
    broad = owner.collect_paginated_topics(
        cli=Path("/nonexistent/offline-cli"), groups=GROUPS,
        as_of=stamp("19:00:59"), since=stamp("10:00:00"), process_runner=exhaustive,
    )
    expected = [
        row for row in broad["topics"]
        if row["group"]["group_id"] != "group-a" or owner._parse_time(row["create_time"]) >= stamp("18:00:01")
    ]
    delta = Pages(repeated_pages)
    result = materialize(tmp_path, "1900", delta, analyzer=analysis)
    new_rows = json.loads(Path(result["paths"]["recent_topics"]).read_bytes())["topics_brief"]
    assert new_rows == expected
    assert exhaustive.calls == ["group-a", "group-a", "group-b", "group-b"]
    assert delta.calls == ["group-a", "group-b", "group-b"]
    assert result["incremental"]["prior_group_watermarks"] == {"group-a": stamp("18:00:01").isoformat()}
    assert result["source_since"].startswith("2026-11-30")


def test_owned_fetch_digest_rejects_tampered_watermark(tmp_path):
    seed = Pages({group: [([topic(group, "17:59:00")], False)] for group, _ in GROUPS})
    first = materialize(tmp_path, "1800", seed, analyzer=analysis)
    fetch = Path(first["paths"]["fetch_result"])
    fetch.write_bytes(fetch.read_bytes() + b" ")
    live = Pages({group: [([topic(group, "17:59:00")], True),
                          ([topic(group + "-2", "17:58:00")], False)] for group, _ in GROUPS})
    result = materialize(tmp_path, "1900", live, analyzer=analysis)
    assert result["incremental"]["prior_group_watermarks"] == {}
    assert result["page_count"] == result["topic_count"] == 4


def test_exact_failed_slot_can_retry_without_using_uncommitted_history(tmp_path):
    relative = ("research_module/runtime_outputs/zsxq_hourly/20261204/1800/"
                "v35_zsxq_hourly_status_20261204_1800.json")
    status = tmp_path / relative
    status.parent.mkdir(parents=True)
    status.write_text('{"fetch_ok":false,"status":"CANNOT_CONFIRM"}')
    pages = Pages({group: [([topic(group, "17:59:00")], False)] for group, _ in GROUPS})
    result = materialize(tmp_path, "1800", pages, analyzer=analysis)
    assert result["topic_count"] == 2
    assert result["incremental"]["prior_group_watermarks"] == {}
    assert json.loads(status.read_bytes())["fetch_ok"] is True


@pytest.mark.parametrize("page", [{}, {"topics": None}, {"topics_brief": {}}, {"topics": ""}])
def test_033b_provider_missing_or_non_list_topics_cannot_publish_watermark(tmp_path, page):
    def malformed(argv, **_):
        return subprocess.CompletedProcess(argv, 0, json.dumps({**page, "has_more": False}), "")

    with pytest.raises(RuntimeError, match="ZSXQ_CLI_ROWS_INVALID"):
        materialize(tmp_path, "1800", malformed, analyzer=analysis)
    assert not (tmp_path / "research_module/runtime_outputs/zsxq_hourly").exists()
    assert not (tmp_path / "external_sources/zsxq_hourly").exists()
    attempt, = (tmp_path / "external_sources/zsxq_hourly_attempts").glob("*.json")
    receipt = json.loads(attempt.read_bytes())
    assert receipt["phase"] == "PAGE_COLLECTION" and receipt["outcome"] == "FAILED"
    assert receipt["provider_parent_telemetry"]["failed_page_calls"] == 1

    empty = Pages({group: [([], False)] for group, _ in GROUPS})
    result = materialize(tmp_path, "1900", empty, analyzer=analysis)
    assert result["status"] == "READY_EMPTY"
    assert result["incremental"]["prior_group_watermarks"] == {}
    assert result["recent_topics_sha256"] == hashlib.sha256(Path(result["paths"]["recent_topics"]).read_bytes()).hexdigest()


def test_analysis_cache_keeps_fresh_counters_and_detects_content_edits(tmp_path, monkeypatch):
    calls = []

    def measured(recent, *_):
        calls.append(recent["count"])
        return analysis(recent)

    monkeypatch.setattr(owner, "_analysis_context", lambda *_: "a" * 64)
    monkeypatch.setattr(owner, "_default_analyzer", measured)

    def refresh(slot, body="body", count=1, modified_at=None):
        row = topic("same", "17:50:00", body, counts={"readers": count},
                    files=[{"name": "report.pdf", "download_count": count}])
        if modified_at:
            row["modify_time"] = stamp(modified_at).isoformat()
        return materialize(tmp_path, slot, Pages({"group-a": [([row], True)], "group-b": [([], False)]}),
                           max_pages=1)

    first = refresh("1800")
    second = refresh("1900", count=10)
    assert second["incremental"]["analysis_reused"]
    assert second["incremental"]["analysis_input_sha256"] == first["incremental"]["analysis_input_sha256"]
    assert second["incremental"]["analysis_topics_parsed"] == 0
    raw = json.loads(Path(second["paths"]["recent_topics"]).read_bytes())["topics_brief"][0]
    assert raw["counts"]["readers"] == raw["files"][0]["download_count"] == 10
    third = refresh("2000", body="substantive edit", count=11, modified_at="19:30:00")
    assert not third["incremental"]["analysis_reused"]
    assert third["incremental"]["analysis_input_sha256"] != first["incremental"]["analysis_input_sha256"]
    assert calls == [1, 1]


def test_duplicate_topic_uses_same_group_and_allows_verifiable_revision():
    early = topic("same", "17:50:00", "first")
    changed = topic("same", "17:50:00", "new", modify_time=stamp("18:20:00").isoformat())
    duplicate = topic("same", "17:50:00", "first", counts={"readers": 100})
    pages = Pages({
        "group-a": [([early], True), ([duplicate, changed], False)],
        "group-b": [([early], False)],
    })
    out = owner.collect_paginated_topics(
        cli=Path("/nonexistent/offline-cli"), groups=GROUPS,
        as_of=stamp("19:00:59"), since=stamp("17:00:00"), process_runner=pages,
    )
    rows = {row["group"]["group_id"]: row["content"] for row in out["topics"]}
    assert rows == {"group-a": "new", "group-b": "first"}
    assert out["group_results"][0]["duplicate_content_rows"] == 1
    assert out["group_results"][0]["updated_topic_rows"] == 1
