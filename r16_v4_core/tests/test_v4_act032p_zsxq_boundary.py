"""Acceptance for the disabled provider and the controlled CLI identity probe."""
from datetime import datetime
import json
import os
from pathlib import Path
import runpy
import sys

import pytest

from v4_core.contracts.workflows import ZONE
from v4_core.runner import zsxq_capture


PROBE = runpy.run_path(str(Path(__file__).resolve().parents[1] / "launch" / "probe_zsxq_version.py"))


def test_candidate_default_provider_refuses_before_reading_config(monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("provider capability must refuse before reading config or spawning")

    monkeypatch.setattr(zsxq_capture, "_read_local", unexpected)
    monkeypatch.setattr(zsxq_capture.subprocess, "run", unexpected)
    start = datetime(2026, 12, 2, 19, tzinfo=ZONE)
    result = zsxq_capture.capture_for_next_research_window(None, start, config_sha="a" * 64)
    assert result["status"] == "CANNOT_CONFIRM" and result["collector_invoked"] is False
    assert result["reason"] == "NATIVE_ZSXQ_PROVIDER_CAPABILITY_UNBOUND"
    with pytest.raises(PermissionError, match=result["reason"]):
        zsxq_capture._fetch_topics("/unread-executable", "unread-group")


def test_zsxq_version_probe_rejects_an_arbitrary_executable(monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("unrecognized executable must not be launched")

    monkeypatch.setattr(PROBE["subprocess"], "run", unexpected)
    with pytest.raises(ValueError, match="ZSXQ_VERSION_EXECUTABLE_NOT_ADMITTED"):
        PROBE["probe_version"](Path("/usr/bin/true"))


@pytest.mark.skipif(sys.platform != "darwin" or not os.environ.get("V4_G11_ZSXQ_VERSION_EXECUTABLE"),
                    reason="requires explicit locally installed exact 0.4.9 CLI")
def test_exact_installed_zsxq_version_under_zero_network_policy():
    result = PROBE["probe_version"](Path(os.environ["V4_G11_ZSXQ_VERSION_EXECUTABLE"]))
    assert result["observed_version_completions"] == 1
    assert result["source_config_admitted"] is False and result["provider_fetch"] == "NOT_RUN"
    assert result["process_internal_method_counts"] == {
        "status": "UNKNOWN", "network_attempts": None, "process_attempts": None, "futu_history_calls": None,
    }
    if name := os.environ.get("V4_G11_ZSXQ_VERSION_EVIDENCE"):
        with Path(name).open("x") as handle:
            json.dump(result, handle, sort_keys=True)
