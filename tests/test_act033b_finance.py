from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest

from contracts.runtime_tasks import DispatchMode, DispatchRequest
from infrastructure.data_store import _sha256
from infrastructure.owned_io import SafeRoot
from infrastructure.research_peripheral_store import ResearchPeripheralStore
from infrastructure.scheduling._executor_registry_parts import research_materials
from infrastructure.scheduling import executor_registry
from ops import materialize_research_peripherals as peripherals


_TRADE_DATE = "20261204"
_CHILD = "ops.materialize_research_peripherals"


_ONE_SHOT_RUNNER = """
import json, os, sys, time
from pathlib import Path
from contracts.runtime_tasks import DispatchMode, DispatchRequest
from infrastructure.scheduling.executor_registry import FixedExecutorRegistry

root = Path(sys.argv[1])
worker_marker = root / "owner-child.pid"
registry = FixedExecutorRegistry(root, repo_root=Path.cwd())
commands = []

def fake_foreground(module, arguments):
    commands.append(module)
    if module == "ops.collect_hourly_research_input":
        deadline = time.monotonic() + 1.5
        while not worker_marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker_marker.exists()
        payload = {"status": "READY_WITH_RESEARCH_POOL", "row_count": 1}
    else:
        payload = {"status": "READY"}
    return {"status": "SUCCEEDED", "exit_code": 0, "stdout": json.dumps(payload)}

registry._run = fake_foreground
trade_date = "20261204"
request = DispatchRequest(trade_date, trade_date, trade_date, "1000", DispatchMode.LIVE)
result = registry._hourly_research_materials(request)
print(json.dumps({"pid": os.getpid(), "commands": commands, "result": result}))
"""


_OWNER_SITE_FIXTURE = """
import os, sys, time
from pathlib import Path
arguments = sys.orig_argv
if "--supervise-owner-attempt" in arguments and os.environ.get("ACT033B_FINANCE_REAL_TIMEOUT") != "1":
    from ops._materialize_research_peripherals_parts import cli
    cli.OWNER_REFRESH_TIMEOUT_SECONDS = 2
elif "--owner-refresh" in arguments:
    from ops._materialize_research_peripherals_parts import materialization
    if os.environ.get("ACT033B_FINANCE_OWNER_STALL") == "1":
        def stall_source(scope, /, *, data_root, **kwargs):
            (Path(data_root) / "owner-child.pid").write_text(str(os.getpid()))
            time.sleep(90)
        materialization._materialize_external_finance_body = stall_source
"""


def _wait_until(predicate, seconds):
    deadline = monotonic() + seconds
    while not predicate():
        if monotonic() >= deadline:
            return False
        sleep(0.02)
    return True


def _running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_hourly_publishes_and_one_shot_exits_while_supervisor_owns_stalled_child(tmp_path):
    source_store = ResearchPeripheralStore(tmp_path)
    before_cutoff = peripherals.build_external_finance_payload(
        _TRADE_DATE, fetched_at="2026-12-04T09:50:00+08:00", subscriptions=(),
    )
    # The real CLI attempts refresh when the same-day valid rows have a typed
    # transient discovery gap, which this process-bound fixture needs to stall.
    before_cutoff["feed_receipts"] = [{
        "feed_id": "fixture", "url": "https://news.google.com/rss/search", "elapsed_ms": 0,
        "http_status": None, "error": "FINANCE_FEED_ROUND_DEADLINE",
        "proxy_used": False, "fallback_used": False,
    }]
    source_store.publish(before_cutoff)
    after_cutoff = peripherals.build_ai_news_payload(
        _TRADE_DATE, fetched_at="2026-12-04T10:02:00+08:00", page_html="",
    )
    source_store.publish(after_cutoff)
    startup = tmp_path / "startup"
    startup.mkdir()
    (startup / "sitecustomize.py").write_text(_OWNER_SITE_FIXTURE)
    project_root = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "PYTHONPATH": str(startup) + os.pathsep + str(project_root),
        "ACT033B_FINANCE_OWNER_STALL": "1",
    }
    production_cap = 60
    applied_timeout = production_cap if os.environ.get("ACT033B_FINANCE_REAL_TIMEOUT") == "1" else 2
    started = monotonic()
    one_shot = subprocess.run(
        [sys.executable, "-B", "-c", _ONE_SHOT_RUNNER, str(tmp_path)],
        cwd=project_root, env=env, capture_output=True, text=True, timeout=3, check=False,
    )
    main_seconds = monotonic() - started
    assert one_shot.returncode == 0, one_shot.stderr
    output = json.loads(one_shot.stdout)
    result = output["result"]
    owner = result["peripheral_refresh"]
    worker_pid = int((tmp_path / "owner-child.pid").read_text())
    supervisor_pid = owner["supervisor_pid"]
    assert main_seconds < applied_timeout
    assert not _running(output["pid"])
    assert _running(worker_pid) and _running(supervisor_pid)
    assert os.getpgid(worker_pid) == supervisor_pid == os.getpgid(supervisor_pid)
    assert result["status"] == "SUCCEEDED"
    assert owner["status"] == "STARTED"
    assert owner["child_timeout_seconds"] == production_cap
    assert "ops.run_hourly_research" in output["commands"]
    sources = {source["source"]: source for source in result["degraded_inputs"]["sources"]}
    assert sources["external_finance"]["payload_sha256"] == _sha256(before_cutoff)
    assert sources["ai_news"] == {
        "source": "ai_news", "status": "CANNOT_CONFIRM", "item_count": 0,
        "cannot_confirm": ["PERIPHERAL_RECEIPT_OUTSIDE_SLOT_CUTOFF"],
    }
    receipt_path = tmp_path / owner["receipt_path"]
    assert not receipt_path.exists()
    assert _wait_until(receipt_path.exists, applied_timeout + 3)
    receipt = json.loads(receipt_path.read_text())
    assert receipt["attempt_id"] == owner["attempt_id"]
    assert receipt["status"] == "TIMEOUT" and receipt["exit_code"] == 124
    assert receipt["timeout_seconds"] == applied_timeout and receipt["supervisor_pid"] == supervisor_pid
    assert not _running(worker_pid)
    assert _wait_until(lambda: not _running(supervisor_pid), 3)
    with SafeRoot(tmp_path).kernel_lock("research/peripherals/.scheduled-refresh.lock", timeout=0):
        pass  # The next scheduled owner can take the same durable lease.
    assert source_store.read_exact(_TRADE_DATE, "external_finance") == before_cutoff
    print(json.dumps({
        "case": "one_shot_hourly_exit_while_refresh_in_flight",
        "one_shot_pid": output["pid"],
        "supervisor_pid": supervisor_pid,
        "worker_pid": worker_pid,
        "owner_processes_alive_after_one_shot_exit": True,
        "whole_one_shot_exit_seconds": round(main_seconds, 6),
        "owner_worker_and_supervisor_reaped": True,
        "timeout_receipt": receipt,
        "same_day_verified_digest": sources["external_finance"]["payload_sha256"],
        "post_cutoff_excluded": True,
        "lease_reacquired_after_timeout": True,
    }))


def test_peripheral_scheduler_does_not_start_live_refresh_in_replay(tmp_path):
    request = DispatchRequest(_TRADE_DATE, _TRADE_DATE, _TRADE_DATE, "1000", DispatchMode.REPLAY)
    registry = executor_registry.FixedExecutorRegistry(tmp_path)
    assert research_materials._start_peripheral_refresh(vars(executor_registry), registry, request) == {
        "status": "NOT_STARTED_NONLIVE",
    }


def test_owner_cli_cannot_start_second_publisher(tmp_path, capsys, monkeypatch):
    def fail_if_fetching(*args, **kwargs):
        pytest.fail("the competing owner reached the publisher")

    monkeypatch.setattr(peripherals, "materialize_external_finance", fail_if_fetching)
    with SafeRoot(tmp_path).kernel_lock("research/peripherals/.scheduled-refresh.lock", timeout=0):
        exit_code = peripherals.main([
            "--data-root", str(tmp_path), "--trade-date", _TRADE_DATE,
            "--source", "both", "--reuse-existing", "--owner-refresh",
        ])
    assert exit_code == 3
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "PERIPHERAL_OWNER_REFRESH_ALREADY_RUNNING"
    assert receipt["production_allowed"] is False
    assert receipt["buy_gate_updated"] is False
    assert receipt["orders_sent"] is False


def test_owner_refresh_publishes_healthy_ai_during_finance_timeout_and_enrichment(tmp_path, capsys, monkeypatch):
    finance_owner = peripherals.materialize_external_finance
    ai_owner = peripherals.materialize_ai_news
    store = ResearchPeripheralStore(tmp_path)
    fixture_time = "2026-12-04T09:40:00+08:00"
    good_url = peripherals.google_rss_url(peripherals.DEFAULT_SUBSCRIPTIONS[0]["query"], 2)
    publisher_url = "https://www.scmp.com/business/article/3367000/china-ai-expansion"
    rss = f"""<rss><channel><item><title>Fresh China AI announcement</title>
    <link>{publisher_url}</link><pubDate>Fri, 04 Dec 2026 01:30:00 GMT</pubDate>
    <description>New company launch.</description>
    <source url="https://www.scmp.com">South China Morning Post</source>
    </item></channel></rss>""".encode()
    timings = {}

    def feed(url, timeout):
        if url == good_url:
            return rss
        # Model a filled proxy socket budget followed by an equally slow direct fallback.
        sleep(timeout * 2)
        raise TimeoutError("OFFLINE_PROXY_AND_FALLBACK")

    def resolve_original(url, timeout):
        assert store.read_exact(_TRADE_DATE, "ai_news")["status"] == "READY_EMPTY"
        assert timings["ai_published_seconds"] < 3
        sleep(1.1)
        return publisher_url

    def translate_title(title, timeout):
        sleep(1.0)
        return "中国人工智能新产品发布"

    def refresh_finance(**kwargs):
        item = finance_owner(
            **kwargs, fetch_rss=feed, fetched_at=fixture_time,
            resolve_original_url=resolve_original, translate_text=translate_title,
        )
        timings["finance_published_seconds"] = round(monotonic() - started, 6)
        return item

    def fetch_ai(url, timeout):
        sleep(1.5)
        return b""

    def refresh_ai(**kwargs):
        item = ai_owner(**kwargs, fetch_html=fetch_ai, fetched_at=fixture_time)
        timings["ai_published_seconds"] = round(monotonic() - started, 6)
        return item

    monkeypatch.setattr(peripherals, "materialize_external_finance", refresh_finance)
    monkeypatch.setattr(peripherals, "materialize_ai_news", refresh_ai)
    started = monotonic()
    assert peripherals.main([
        "--data-root", str(tmp_path), "--trade-date", _TRADE_DATE,
        "--source", "both", "--reuse-existing", "--owner-refresh", "--timeout", "2",
    ]) == 0
    outputs = json.loads(capsys.readouterr().out)["outputs"]
    assert [(item["source"], item["status"], item["item_count"]) for item in outputs] == [
        ("external_finance", "READY", 1), ("ai_news", "READY_EMPTY", 0),
    ]
    finance = store.read_exact(_TRADE_DATE, "external_finance")
    ai = store.read_exact(_TRADE_DATE, "ai_news")
    assert finance["details"][0]["original_url"] == publisher_url
    assert finance["details"][0]["translation_status"] == "READY"
    assert sum(row["error"] is not None for row in finance["feed_receipts"]) == 7
    assert all(not payload[flag] for payload in (finance, ai)
               for flag in ("production_allowed", "buy_gate_updated", "orders_sent"))
    # This positive legitimately needs more than the former 9-second owner lifetime.
    assert timings["ai_published_seconds"] < 3 < 9 < timings["finance_published_seconds"] < 15
    print(json.dumps({
        "case": "parallel_owner_health_with_stalled_finance_feeds_and_live_enrichment_contract",
        **timings,
        "finance_items": 1,
        "finance_incomplete_feeds": 7,
        "finance_payload_sha256": _sha256(finance),
        "ai_items": 0,
        "ai_status": "READY_EMPTY",
        "ai_payload_sha256": _sha256(ai),
    }))


def test_owner_refresh_records_source_exception_and_preserves_successful_sibling(tmp_path, capsys, monkeypatch):
    ai_owner = peripherals.materialize_ai_news

    def fail_finance(**kwargs):
        raise ValueError("invalid fixture source")

    def refresh_ai(**kwargs):
        return ai_owner(**kwargs, fetch_html=lambda *_: b"", fetched_at="2026-12-04T09:40:00+08:00")

    monkeypatch.setattr(peripherals, "materialize_external_finance", fail_finance)
    monkeypatch.setattr(peripherals, "materialize_ai_news", refresh_ai)
    assert peripherals.main([
        "--data-root", str(tmp_path), "--trade-date", _TRADE_DATE,
        "--source", "both", "--reuse-existing", "--owner-refresh",
    ]) == 2
    finance, ai = json.loads(capsys.readouterr().out)["outputs"]
    assert finance["status"] == "CANNOT_CONFIRM"
    assert finance["failure_code"] == "PERIPHERAL_SOURCE_REFRESH_FAILED"
    assert finance["payload_path"] is None
    assert ai["status"] == "READY_EMPTY"
    store = ResearchPeripheralStore(tmp_path)
    assert store.read_exact(_TRADE_DATE, "external_finance") is None
    assert store.read_exact(_TRADE_DATE, "ai_news")["status"] == "READY_EMPTY"


def test_scheduled_finance_recovers_typed_503_gaps_without_hiding_verified_rows(tmp_path, capsys, monkeypatch):
    from urllib.error import HTTPError

    finance_owner = peripherals.materialize_external_finance
    ai_owner = peripherals.materialize_ai_news
    store = ResearchPeripheralStore(tmp_path)
    finance_urls = [peripherals.google_rss_url(row["query"], 2) for row in peripherals.DEFAULT_SUBSCRIPTIONS]
    feed_started = Event()
    attempts = []

    def article(title, slug):
        return f"""<rss><channel><item><title>{title}</title>
        <link>https://www.scmp.com/business/article/3367000/{slug}</link>
        <pubDate>Fri, 04 Dec 2026 01:30:00 GMT</pubDate><description>Public research lead.</description>
        <source url="https://www.scmp.com">South China Morning Post</source>
        </item></channel></rss>""".encode()

    def refresh_finance(**kwargs):
        attempt = len(attempts)
        attempts.append(attempt)

        def feed(url, timeout):
            if attempt == 0 and url == finance_urls[0]:
                feed_started.set()
                return article("Fresh China AI announcement", "china-ai-announcement")
            if attempt < 2:
                assert feed_started.wait(timeout=1)
                raise HTTPError(url, 503, "offline fixture", None, None)
            if url == finance_urls[0]:
                return article("Fresh China AI announcement", "china-ai-announcement")
            if url == finance_urls[1]:
                return article("Fresh Hong Kong IPO announcement", "hong-kong-ipo-announcement")
            return b"<rss><channel></channel></rss>"

        return finance_owner(
            **kwargs, fetch_rss=feed,
            fetched_at=f"2026-12-04T{9 + attempt:02d}:40:00+08:00",
            resolve_original_url=None, translate_text=None,
        )

    def refresh_ai(**kwargs):
        return ai_owner(**kwargs, fetch_html=lambda *_: b"", fetched_at="2026-12-04T09:40:00+08:00")

    monkeypatch.setattr(peripherals, "materialize_external_finance", refresh_finance)
    monkeypatch.setattr(peripherals, "materialize_ai_news", refresh_ai)
    ordinary = ["--data-root", str(tmp_path), "--trade-date", _TRADE_DATE, "--source", "both", "--reuse-existing"]
    scheduled = [*ordinary, "--owner-refresh"]
    assert peripherals.main(scheduled) == 0
    first = store.read_exact(_TRADE_DATE, "external_finance")
    assert first["status"] == "READY" and first["item_count"] == 1
    codes = {row["error"] for row in first["feed_receipts"]}
    assert {"HTTP_503_CIRCUIT_TRIPPED", "HTTP_503_CIRCUIT_OPEN"} <= codes
    assert peripherals.main(ordinary) == 0 and attempts == [0]
    assert peripherals.main(scheduled) == 0 and attempts == [0, 1]
    assert store.read_exact(_TRADE_DATE, "external_finance") == first
    assert peripherals.main(scheduled) == 0 and attempts == [0, 1, 2]
    recovered = store.read_exact(_TRADE_DATE, "external_finance")
    assert recovered["status"] == "READY" and recovered["item_count"] == 2
    assert all(row["error"] is None for row in recovered["feed_receipts"])
    assert peripherals.main(scheduled) == 0 and attempts == [0, 1, 2]
    capsys.readouterr()
    print(json.dumps({
        "case": "partial_ready_503_retried_on_next_owner_round",
        "first_items": first["item_count"],
        "first_digest": _sha256(first),
        "failed_refresh_retained_first_digest": True,
        "recovered_items": recovered["item_count"],
        "recovered_digest": _sha256(recovered),
        "terminal_reuse_without_new_attempt": True,
    }))
