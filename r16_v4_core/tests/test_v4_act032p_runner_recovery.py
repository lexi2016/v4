from datetime import datetime, timedelta, timezone
import json

from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.publications import NativePublications
from v4_core.runner import cli, native_capture, native_source_capture, zsxq_capture
from v4_core.runner.state import json_bytes, writer_lease


START = datetime.fromisoformat("2026-12-02T20:00:00+08:00")
FIRST = "a" * 64
NEXT = "b" * 64


def test_native_partial_only_resumes_with_new_verified_stage_generation(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    monkeypatch.setattr(cli, "_scheduled_provenance", lambda *_: {"execution_mode": "NATURAL"})
    monkeypatch.setattr(native_source_capture, "capture_due_sources", lambda *_: None)
    monkeypatch.setattr(zsxq_capture, "capture_for_next_research_window", lambda *_: None)
    staged = [FIRST]
    pins = []
    monkeypatch.setattr(native_capture, "window_staged_pin", lambda *_, exclude: staged[0])

    def collect(*_, staged_pin):
        selected = staged_pin or staged[0]
        pins.append(selected)
        return {"stage_manifest_sha256": selected, "status": "PARTIAL"}

    monkeypatch.setattr(native_capture, "collect_window_inputs", collect)
    monkeypatch.setattr(cli, "dispatch_window", lambda *_, **__: (
        "PARTIAL" if pins[-1] == FIRST else "DONE", {"publication_id": pins[-1]}, {},
    ))
    first = cli.run_scheduled_window(cfg, START)
    assert (first["schedule_status"], first["execution_mode"]) == ("PARTIAL", "NATURAL")
    repeated = cli.run_scheduled_window(cfg, START + timedelta(seconds=10))
    assert repeated["reason"] == "NATIVE_WINDOW_SOURCE_GENERATION_UNCHANGED"
    staged[0] = NEXT
    recovered = cli.run_scheduled_window(cfg, START + timedelta(seconds=20))
    assert (recovered["schedule_status"], recovered["execution_mode"]) == ("DONE", "RECOVERY")
    assert pins == [FIRST, NEXT]
    journal = (cfg.logs_dir / "daily_windows" / "2026-12-02_2000.jsonl").read_text().splitlines()
    outcomes = [row for raw in journal if (row := json.loads(raw))["schedule_status"] in {"PARTIAL", "DONE"}]
    assert [(row["execution_mode"], row["workload"]["publication_id"]) for row in outcomes] == [
        ("NATURAL", FIRST), ("RECOVERY", NEXT),
    ]


def test_post_commit_clock_crosses_midnight_without_erasing_publication(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    later = START + timedelta(hours=4, seconds=1)
    times = iter((START, later))
    monkeypatch.setattr(native_capture, "collect_window_inputs", lambda *_, **__: {"status": "READY"})
    monkeypatch.setattr(cli, "dispatch_window", lambda *_, **__: (
        "DONE", {"publication_id": FIRST}, {"native_publications": {"composite_publication_id": NEXT}},
    ))
    result = cli.run_scheduled_window(cfg, START, completion_clock=lambda: next(times))
    assert result["schedule_status"] == "DONE"
    assert result["workload"]["publication_id"] == FIRST
    assert result["trade_date"] == "2026-12-02"
    assert result["completed_at"] == later.isoformat()
    journal = (cfg.logs_dir / "daily_windows" / "2026-12-02_2000.jsonl").read_text().splitlines()
    assert json.loads(journal[-1]) == result


def test_interrupted_native_commit_is_reconciled_without_replaying(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    cfg.ensure_dirs()
    lease, attempt = "1" * 32, "2" * 32
    owner = NativePublications(cfg.data_dir, cfg.logs_dir)
    day = START.date().isoformat()
    record = owner.publish(day, "research", "2000", {"status": "READY", **SAFE},
                           input_sha256=FIRST, observed_at=START.isoformat(), mode="NATURAL", run_id=lease)
    head = owner.manifests.active().publication_id
    journals = cfg.logs_dir / "daily_windows"
    journals.mkdir()
    journal = journals / f"{day}_2000.jsonl"
    journal.write_bytes(json_bytes({"schedule_status": "RUNNING", "trade_date": day, "window": "20:00",
        "observed_at": START.isoformat(), "lease_expires_at": (START + timedelta(minutes=1)).isoformat(),
        "pid": 2_000_000_000, "attempt_id": attempt, "run_id": attempt, "lease_token": lease,
        "execution_mode": "NATURAL"}))
    def forbidden(*_, **__):
        raise AssertionError("committed owner must not repeat")
    monkeypatch.setattr(cli, "dispatch_window", forbidden)
    result = cli.run_scheduled_window(cfg, START + timedelta(minutes=5), resume_window="20:00")
    assert result["reason"] == "NATIVE_PUBLICATIONS_RECOVERED_AFTER_INTERRUPT"
    assert (result["attempt_id"], result["execution_mode"], result["schedule_status"]) == (attempt, "NATURAL", "PARTIAL")
    proof = result["paired_workloads"]["native_publications"]
    assert proof["composite_publication_id"] == head
    assert proof["publications"][0]["publication_id"] == record["publication_id"]
    assert owner.manifests.active().publication_id == head


def test_manual_cli_dates_default_to_beijing_not_process_timezone(tmp_path, monkeypatch):
    utc = datetime(2026, 12, 2, 16, 1, tzinfo=timezone.utc)
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return utc.replace(tzinfo=None) if tz is None else utc.astimezone(tz)

    seen = []
    monkeypatch.setattr(cli, "datetime", Frozen)
    monkeypatch.setattr(cli, "run_pipeline", lambda _, day, *_a, **_k: seen.append(day) or {})
    monkeypatch.setattr(cli, "run_slot", lambda _, day, *_a, **_k: seen.append(day) or {})
    home = str(tmp_path)
    cli.main(["run", "--home", home, "--step", "ingest"])
    cli.main(["run-slot", "--home", home, "--slot", "slot_1_preopen_research"])
    assert seen == ["2026-12-03", "2026-12-03"]


def test_exact_stage_provider_fallback_does_not_hold_domain_writer_lease(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    start = START.replace(hour=9, minute=35)
    monkeypatch.setenv("V4_NATIVE_FUTU_STAGE_SNAPSHOT", "1")
    monkeypatch.setattr(cli, "_scheduled_provenance", lambda *_: {"execution_mode": "NATURAL"})
    monkeypatch.setattr(native_source_capture, "capture_due_sources", lambda *_: None)
    monkeypatch.setattr(zsxq_capture, "capture_for_next_research_window", lambda *_: None)
    monkeypatch.setattr(native_capture, "window_staged_pin", lambda *_: None)
    monkeypatch.setattr(native_capture, "collect_window_inputs", lambda *_, **__: {"status": "CANNOT_CONFIRM"})
    monkeypatch.setattr(cli, "dispatch_window", lambda *_, **__: ("PARTIAL", {}, {}))
    calls = []

    def capture(config, _, role, *, clock):
        with writer_lease(config.data_dir, config.logs_dir, "controlled-peer"):
            calls.append(role)
        return {"status": "CANNOT_CONFIRM", "capture_performed": False}

    monkeypatch.setattr(native_capture, "prepare_futu_stage_snapshot", capture)
    assert cli.run_scheduled_window(cfg, start)["schedule_status"] == "PARTIAL"
    assert calls == ["stage/STAGE_0930_0935"]
