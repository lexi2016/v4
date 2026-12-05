from __future__ import annotations

import json
import os
import subprocess
import sys
from threading import Event
from time import monotonic, sleep

import pytest

from contracts.runtime_tasks import DispatchMode, DispatchRequest
from infrastructure.data_store import _sha256
from infrastructure.owned_io import SafeRoot
from infrastructure.research_peripheral_store import ResearchPeripheralStore
from infrastructure.scheduling._executor_registry_parts import research_materials
from infrastructure.scheduling.executor_registry import FixedExecutorRegistry, _default_runner
from ops import materialize_research_peripherals as peripherals


_TRADE_DATE = "20261204"
_CHILD = "ops.materialize_research_peripherals"


def test_hourly_publishes_while_owner_child_stalls_then_reaps_it(tmp_path):
    requests = []
    source_store = ResearchPeripheralStore(tmp_path)
    before_cutoff = peripherals.build_external_finance_payload(
        _TRADE_DATE, fetched_at="2026-12-04T09:50:00+08:00", subscriptions=(),
    )
    source_store.publish(before_cutoff)
    after_cutoff = peripherals.build_ai_news_payload(
        _TRADE_DATE, fetched_at="2026-12-04T10:02:00+08:00", page_html="",
    )
    source_store.publish(after_cutoff)
    child_started = Event()
    owner_cap_seconds = 60
    canary_timeout_seconds = owner_cap_seconds if os.environ.get("ACT033B_FINANCE_REAL_TIMEOUT") == "1" else 2
    child_pid_path = tmp_path / "owner-child.pid"

    def runner(command, *, cwd, timeout_seconds, env):
        module = command[2]
        requests.append(module)
        if module == _CHILD:
            assert "--owner-refresh" in command
            assert timeout_seconds == owner_cap_seconds
            if child_started.is_set():
                return subprocess.CompletedProcess(command, 0, "{}", "")
            child_started.set()
            return _default_runner(
                [sys.executable, "-B", "-c",
                 "import os,sys,time; from pathlib import Path; "
                 "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(90)",
                 str(child_pid_path)],
                cwd=cwd, timeout_seconds=canary_timeout_seconds, env=env,
            )
        if module == "ops.collect_hourly_research_input":
            assert child_started.wait(1.0)
            assert not research_materials._peripheral_refresh.done()
            payload = {"status": "READY_WITH_RESEARCH_POOL", "row_count": 1}
        elif module == "ops.run_hourly_research":
            assert not research_materials._peripheral_refresh.done()
            payload = {"status": "READY"}
        else:
            assert module == "ops.run_zsxq_hourly_delta"
            payload = {"status": "READY"}
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    request = DispatchRequest(_TRADE_DATE, _TRADE_DATE, _TRADE_DATE, "1000", DispatchMode.LIVE)
    registry = FixedExecutorRegistry(tmp_path, runner=runner)
    started = monotonic()
    result = registry._hourly_research_materials(request)
    main_wall_seconds = monotonic() - started
    owner_future = research_materials._peripheral_refresh
    assert main_wall_seconds < 2
    assert result["status"] == "SUCCEEDED"
    assert result["peripheral_refresh"]["status"] == "STARTED"
    repeat = research_materials._start_peripheral_refresh(registry, request)
    assert repeat["status"] == "ALREADY_RUNNING"
    assert requests.count(_CHILD) == 1
    assert "ops.run_hourly_research" in requests
    sources = {source["source"]: source for source in result["degraded_inputs"]["sources"]}
    assert sources["external_finance"]["payload_sha256"] == _sha256(before_cutoff)
    assert sources["ai_news"] == {
        "source": "ai_news", "status": "CANNOT_CONFIRM", "item_count": 0,
        "cannot_confirm": ["PERIPHERAL_RECEIPT_OUTSIDE_SLOT_CUTOFF"],
    }
    assert owner_future.result(timeout=canary_timeout_seconds + 2)["status"] == "TIMEOUT"
    owner_wall_seconds = monotonic() - started
    child_pid = int(child_pid_path.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)
    recovery = research_materials._start_peripheral_refresh(registry, request)
    assert recovery["status"] == "STARTED"
    assert recovery["previous_attempt"]["status"] == "TIMEOUT"
    assert research_materials._peripheral_refresh.result(timeout=2)["status"] == "SUCCEEDED"
    print(json.dumps({
        "case": "hourly_publish_while_owner_stalled",
        "main_return_seconds": round(main_wall_seconds, 6),
        "owner_timeout_and_reap_seconds": round(owner_wall_seconds, 6),
        "owner_process_reaped": True,
        "verified_payload_sha256": sources["external_finance"]["payload_sha256"],
        "receipt_after_cutoff_excluded": True,
        "parallel_owner_calls_before_timeout": 1,
        "scheduler_owner_cap_seconds": owner_cap_seconds,
        "canary_applied_timeout_seconds": canary_timeout_seconds,
        "next_owner_attempt_status": "SUCCEEDED",
    }))


def test_peripheral_scheduler_does_not_start_live_refresh_in_replay(tmp_path):
    request = DispatchRequest(_TRADE_DATE, _TRADE_DATE, _TRADE_DATE, "1000", DispatchMode.REPLAY)
    registry = FixedExecutorRegistry(tmp_path)
    assert research_materials._start_peripheral_refresh(registry, request) == {"status": "NOT_STARTED_NONLIVE"}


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
