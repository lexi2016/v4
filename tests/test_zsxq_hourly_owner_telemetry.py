"""Use local fixtures for owner telemetry without opening the provider."""
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import pytest

from ops import run_zsxq_hourly_delta as owner
from v4_core.runner.zsxq_owner_export import _parent_telemetry


OBSERVED = datetime.fromisoformat("2026-12-02T19:00:01+08:00")


def _load(path: Path):
    return json.loads(path.read_bytes())


def test_real_local_fixture_records_each_page_identity_and_reaped_pid(tmp_path):
    cli = tmp_path / "offline-cli"
    cli.write_text("""#!/bin/sh
test "$1 $2" = 'group +topics' || exit 65
if [ "$#" -eq 7 ]; then
  printf '%s\n' '{"topics":[{"topic_id":"10010","create_time":"2026-12-02T18:59:00+08:00"}],"has_more":true}'
else
  printf '%s\n' '{"topics":[{"topic_id":"10020","create_time":"2026-12-02T18:58:00+08:00"}],"has_more":false}'
fi
""")
    cli.chmod(0o700)
    store = tmp_path / "data"
    store.mkdir()
    result = owner.materialize_zsxq_hourly_delta(data_root=store, trade_date="20261202", slot="1900",
        cli=cli, groups=[("fixture-a", "A"), ("fixture-b", "B")], now=OBSERVED,
        analyzer=lambda *_: {"effective_topic_count": 4})
    fetch = _load(Path(result["paths"]["fetch_result"]))
    trace = fetch["provider_parent_telemetry"]
    assert (result["status"], result["page_count"], result["topic_count"]) == ("READY", 4, 4)
    assert trace["executable_sha256"] == sha256(cli.read_bytes()).hexdigest()
    assert trace["observation_scope"] == "PARENT_PROCESS_ATTEMPTS"
    assert trace["owner_pid"] == os.getpid()
    assert (trace["attempted_page_calls"], trace["completed_page_calls"], trace["failed_page_calls"],
            trace["parent_retry_calls"]) == (4, 4, 0, 0)
    assert trace["whole_tree_coverage"] == "UNKNOWN"
    assert trace["internal_http_requests"] is None and trace["descendant_exec_attempts"] is None
    files = trace["attempts"]
    assert [(entry["group_ordinal"], entry["page_ordinal"]) for entry in files] == [(1, 1), (1, 2), (2, 1), (2, 2)]
    for entry in files:
        assert entry["process_reaped"] and entry["launch_identity_stable"]
        assert entry["returncode"] == 0 and entry["outcome"] == "PAGE_COMPLETED"
        with pytest.raises(ChildProcessError):
            os.waitpid(entry["pid"], os.WNOHANG)
    verified = _parent_telemetry(fetch, {"A": {"completed_pages": 2}, "B": {"completed_pages": 2}},
        fetched=datetime.fromisoformat(files[0]["started_at"]),
        observed=datetime.fromisoformat(files[-1]["completed_at"]), pages=4)
    assert verified["provider_attempted_calls"] == verified["provider_direct_child_starts"] == 4
    assert verified["provider_executable_at_receipt_verified"] is False
    assert verified["provider_direct_child_pids"] == [entry["pid"] for entry in files]
    damaged = deepcopy(fetch)
    damaged["provider_parent_telemetry"]["attempts"][-1]["process_reaped"] = False
    with pytest.raises(ValueError, match="PAGE_TELEMETRY_UNBOUND"):
        _parent_telemetry(damaged, {"A": {"completed_pages": 2}, "B": {"completed_pages": 2}},
            fetched=datetime.fromisoformat(files[0]["started_at"]),
            observed=datetime.fromisoformat(files[-1]["completed_at"]), pages=4)
    statuses = owner.materialize_zsxq_hourly_delta(data_root=store, trade_date="20261202", slot="1900",
        process_runner=lambda *_a, **_kw: pytest.fail("reuse must not acquire"))
    assert statuses["reused"] is True


def test_failure_retains_sanitized_attempt_without_success_publication(tmp_path):
    calls = []

    def fake(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            return subprocess.CompletedProcess(command, 0,
                '{"topics":[{"id":"10010","create_time":"2026-12-02T18:59:00+08:00"}],"has_more":true}', "")
        assert kwargs["timeout"] == 30
        return subprocess.CompletedProcess(command, 7, "", "secret fixture token must never be persisted")

    with pytest.raises(RuntimeError, match="ZSXQ_CLI_GROUP_FAILED"):
        owner.materialize_zsxq_hourly_delta(data_root=tmp_path, trade_date="20261202", slot="1900",
            groups=[("fixture", "A")], process_runner=fake, now=OBSERVED,
            analyzer=lambda *_: pytest.fail("analyzer called after failed acquisition"))
    receipt, = (tmp_path / "external_sources" / "zsxq_hourly_attempts").glob("*.json")
    raw = receipt.read_bytes()
    assert b"secret fixture token" not in raw
    saved = json.loads(raw)
    assert (saved["outcome"], saved["phase"]) == ("FAILED", "PAGE_COLLECTION")
    trace = saved["provider_parent_telemetry"]
    assert trace["observation_scope"] == "CONTROLLED_RUNNER"
    assert (trace["attempted_page_calls"], trace["completed_page_calls"], trace["failed_page_calls"],
            trace["parent_retry_calls"]) == (2, 1, 1, 0)
    assert trace["attempts"][-1]["outcome"] == "NONZERO_EXIT"
    assert trace["attempts"][-1]["returncode"] == 7 and trace["attempts"][-1]["pid"] is None
    assert not (tmp_path / "research_module").exists()


def test_local_timeout_reaps_only_observed_direct_process():
    child = ["/bin/sleep", "3"]
    with pytest.raises(subprocess.TimeoutExpired) as stopped:
        owner._observed_cli_page(child, timeout=0.1, capture_output=True, check=False, text=True)
    assert stopped.value.reaped is True
    with pytest.raises(ChildProcessError):
        os.waitpid(stopped.value.pid, os.WNOHANG)
