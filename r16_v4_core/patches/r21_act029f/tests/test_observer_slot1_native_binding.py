from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys

import pytest


OBSERVER = (
    Path(__file__).resolve().parents[2]
    / "r21_act029d/parallel_observation_20261128/p0-3/observe_natural_d30.py"
)


@pytest.mark.parametrize(
    "change",
    (None, {"run_id": "other-run", "execution_ref": "other-ref"}, {"status": "FAILED"}),
    ids=("missing-slot1", "wrong-execution-identity", "failed-slot1"),
)
def test_slot1_rejects_unbound_native_receipt_in_sample_and_finalization(tmp_path, monkeypatch, change):
    script = tmp_path / "v4-r21-dualtrack-20261127/parallel_observation_20261128/p0-3" / OBSERVER.name
    script.parent.mkdir(parents=True)
    script.write_bytes(OBSERVER.read_bytes())
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = spec_from_file_location("act029f_test_observer", script)
    observer = module_from_spec(spec)
    spec.loader.exec_module(observer)

    clock = "07:00"
    at = observer.moment(clock)
    commit = "c" * 40
    binding = {"source_commit": commit, "release_manifest_sha256": "a" * 64}
    work = {"status": "DONE", "run_id": "run-1", "execution_ref": "ref-1"}
    terminal = {"workload": work, "execution_mode": "NATURAL", "candidate_commit_sha": commit}
    native = {"slot_id": observer.SLOTS[0], **work}
    payloads = {
        "tasks": {"business_date": observer.STAMP,
                  "timeline_nodes": [] if change is None else [{**native, **change}]},
        "preopen_slot": {
            "execution": {**work, "execution_mode": "NATURAL", "cutoff_at": at.isoformat()},
            "counts": {"a": 1},
            "source_states": dict.fromkeys(("announcements", "morning_news", "us_market"), "READY"),
            "source_identities": {
                "announcements": {"path": "announcements.json"},
                "morning_news": {"path": "morning_news.json"},
                "us_market": {"path": "us_market.json", "market_session_date": "2026-11-27",
                              "available_at": at.isoformat()},
            },
        },
        "preopen_lane": {},
    }
    monkeypatch.setattr(observer, "now", lambda: at)
    monkeypatch.setattr(observer, "identity", lambda binding: {"status": "VERIFIED", "pid": 1})
    monkeypatch.setattr(observer, "owner_reads", lambda clock: {})
    monkeypatch.setattr(observer, "journal", lambda clock: ({}, []))
    monkeypatch.setattr(observer, "route_plan", lambda clock: {key: (key, ()) for key in payloads})
    monkeypatch.setattr(observer, "probe", lambda route, dates: ({"status": "DATE_BOUND_READBACK"}, payloads[route]))
    monkeypatch.setattr(observer, "latest_terminal", lambda *args: (terminal, []))
    monkeypatch.setattr(observer, "stage_read", lambda clock: {})
    monkeypatch.setattr(observer, "declared_inputs", lambda terminal: (tmp_path, {"status": "READY"}))
    monkeypatch.setattr(observer, "ref", lambda root, path, sha: {"path": path})
    monkeypatch.setattr(observer, "production_guard", lambda: {"status": "PASS"})

    sampled = observer.sample(clock, binding)
    assert sampled["proof"]["native_slot_receipt_readback"]["status"] == "CANNOT_CONFIRM"
    assert sampled["natural_evidence_eligible"] is False
    assert "NATIVE_SLOT_RECEIPT_READBACK_UNVERIFIED" in sampled["gaps"]
    assert "PREOPEN_NATURAL_RUN_OR_0700_SOURCE_CUTOFF_UNVERIFIED" in sampled["gaps"]

    frame = observer.HERE / "data/window_receipts/0700.json"
    frame.parent.mkdir(parents=True)
    frame.write_text(json.dumps({"launch_started_at": at.isoformat(), "window": clock,
                                 "candidate_commit_sha": commit,
                                 "release_manifest_sha256": binding["release_manifest_sha256"]}))
    sample = observer.sample
    monkeypatch.setattr(observer, "sample", lambda moment, binding: sample(moment, binding) if moment == clock else
                        {"gaps": ["OUTSIDE_0700_TEST"], "proof": {}})
    finalized = json.loads(observer.finalize(binding, checkpoint=False).read_bytes())
    assert finalized["counts"]["host_windows_observed"] == 1
    assert finalized["counts"]["windows_evidence_eligible"] == 0
    assert finalized["slots"][observer.SLOTS[0]]["eligible"] == 0
    assert finalized["windows"][clock]["natural_evidence_eligible"] is False

    payloads["tasks"]["timeline_nodes"] = [native]
    assert sample(clock, binding)["natural_evidence_eligible"] is True
