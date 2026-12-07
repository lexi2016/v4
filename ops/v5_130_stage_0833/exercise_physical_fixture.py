"""Exercise the actual Stage observation consumer with an isolated two-dispatch fixture."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from zoneinfo import ZoneInfo

from prepare_candidate import MAIN_ID, binding_for, encode, seal_stage, sha


DATE = "20261208"
REAL_DATE = "20261207"
ZONE = ZoneInfo("Asia/Shanghai")
FLAGS = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
WORKLOAD = "zsxq_0830"


def when(clock: str) -> datetime:
    return datetime.strptime(DATE + clock, "%Y%m%d%H:%M:%S").replace(tzinfo=ZONE)


def write(path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(encode(value))
    return path


def replace_date(value):
    if isinstance(value, str):
        return value.replace("20261207", DATE).replace("2026-12-07", "2026-12-08")
    if isinstance(value, list):
        return [replace_date(item) for item in value]
    if isinstance(value, dict):
        return {key: replace_date(item) for key, item in value.items()}
    return value


def produce_fixture(data: Path, ledger_path: Path, main: Path, real: Path) -> dict[str, Path]:
    sys.path.insert(0, str(main / "app"))
    from contracts.runtime_tasks import DispatchMode, DispatchRequest
    from domains.research import build_research_archive
    from infrastructure import manager_input_attestation, research_source_evidence
    from infrastructure.research_store import HourlyResearchStore
    from infrastructure.scheduling.execution_ledger import ExecutionLedger

    class FixtureClock(datetime):
        instant = when("08:34:00")

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz is not None else cls.instant.replace(tzinfo=None)

    research_source_evidence.datetime = FixtureClock
    manager_input_attestation.datetime = FixtureClock
    real_status_ref = f"research_module/runtime_outputs/zsxq_hourly/{REAL_DATE}/0830/v35_zsxq_hourly_status_{REAL_DATE}_0830.json"
    actual_status = json.loads((real / real_status_ref).read_bytes())
    status = replace_date(actual_status)
    run_dir = status["paths"]["run_dir"]
    for kind, name in (("summary", "zsxq_summary.json"), ("fetch_result", "zsxq_recent_topics_fetch_result.json")):
        actual = Path(actual_status["paths"][kind])
        if not actual.is_absolute():
            actual = real / actual
        expected = real / actual_status["paths"]["run_dir"] / name
        if actual.resolve() != expected or not expected.is_relative_to(real):
            raise ValueError("exact nonsealed source path required")
        fixture_path = write(data / run_dir / name, replace_date(json.loads(expected.read_bytes())))
        status["paths"][kind] = str(fixture_path)
        status[f"{kind}_sha256"] = sha(fixture_path.read_bytes())
    status["paths"]["recent_topics"] = str(data / run_dir / "zsxq_recent_topics.json")
    path = write(data / status["status_path"], status)
    source = replace_date(json.loads((real / f"research/incoming/{REAL_DATE}/0830.json").read_bytes()))
    manifest = source["source_manifest"]
    source_time = when("08:33:05").isoformat()
    manifest.update(
        generated_at=source_time, available_at=source_time, published_at=source_time,
        source_cutoff=status["source_cutoff"], collector_identity_sha256=sha(
            (main / "app/ops/collect_hourly_research_input.py").read_bytes()
        ),
        research_hourly_domain_identity_sha256=sha((main / "app/domains/research_hourly.py").read_bytes()),
        publication_time_basis="ACTUAL_MORNING_AGGREGATE_COMPANION_BOUND",
        morning_news_status="CANNOT_CONFIRM",
        zsxq_status_sha256=sha(path.read_bytes()), zsxq_summary_sha256=status["summary_sha256"],
        zsxq_fetch_result_sha256=status["fetch_result_sha256"],
    )
    source["morning_news"] = {"status": "CANNOT_CONFIRM", "articles_count": 0, "articles": [],
                              "mention_count": 0, "stock_mentions": [],
                              "cannot_confirm_items": ["MORNING_NEWS_BIND_FAILED:ISOLATED_FIXTURE"]}
    input_file = write(data / f"research/incoming/{DATE}/0830.json", source)
    input_sha = sha(input_file.read_bytes())
    manager_input_attestation.publish_attestation(
        input_file, data_root=data, owner_root=main / "app", available_at=when("08:33:06"),
    )
    witness = data / f"research/hourly/source/{input_sha}.json"
    witness.parent.mkdir(parents=True, exist_ok=True)
    witness.write_bytes(input_file.read_bytes())
    archive_payload = build_research_archive(source, source_input_sha256=input_sha)
    HourlyResearchStore(data).publish(archive_payload, slot="0830", mode="LIVE")
    publication = manager_input_attestation.publish_hourly_attestation(
        data_root=data, owner_root=main / "app", date=DATE, slot="0830", mode="LIVE",
    )
    store = ExecutionLedger(ledger_path)
    paths = {}
    for slot, phase, modules, authority, finish in (
        ("0830", "FETCH_0830", ["ops.run_zsxq_hourly_delta"], status, "08:30:59"),
        ("0833", "AGGREGATE_0833", ["ops.collect_hourly_research_input", "ops.run_hourly_research"],
         dict(schema_version="v3_5.hourly_research_run.v1", status="SUCCEEDED", capture_origin="ORIGINAL_SLOT",
              business_date=DATE, target_date=DATE, slot="0830", mode="LIVE",
              payload_path=publication["artifact_ref"], payload_sha256=sha(
                  manager_input_attestation.encoded(archive_payload)[:-1]
              ), external_source_sha256=input_sha, hourly_publication=publication, **FLAGS), "08:34:01"),
    ):
        run_id = slot * 8
        request = DispatchRequest(DATE, DATE, DATE, slot, DispatchMode.LIVE)
        receipt_path = store.receipt_relative(request, run_id=run_id)
        result = {"workload_id": WORKLOAD, "dispatch_phase": phase, "modules": modules, "exit_code": 0,
                  "status": "SUCCEEDED", "_authoritative_payload": authority, **FLAGS}
        if slot == "0833":
            result["aggregate_source_slot"] = "0830"
        store.write_receipt(receipt_path, dict(
            schema_version="v3_5.dispatch.v1", status="SUCCEEDED", run_id=run_id,
            scheduled_date=DATE, business_date=DATE, target_date=DATE, slot=slot, mode="LIVE",
            release_id=MAIN_ID, receipt_path=receipt_path, finished_at=when(finish).isoformat(),
            selected_workload_ids=[WORKLOAD], invoked_workload_ids=[WORKLOAD], started_workload_ids=[WORKLOAD],
            succeeded_workload_ids=[WORKLOAD], workload_results=[result], **FLAGS,
        ))
        paths[slot] = ledger_path / receipt_path
    return paths


def exercise_transaction() -> None:
    """Model async launchd removal without operating any real GUI job."""
    import tempfile
    import cutover
    import rollback

    alive = subprocess.CompletedProcess([], 0)
    reaped = subprocess.CompletedProcess([], 1)
    state = "\n\tpid = 123\n"
    with (patch.object(rollback, "state_of", side_effect=[state, state, None, None]),
          patch.object(rollback, "launchctl", return_value=alive) as launch,
          patch.object(rollback.subprocess, "run", side_effect=[alive, alive, reaped]) as ps,
          patch.object(rollback.time, "sleep") as sleep):
        rollback.unload_and_wait(rollback.MAIN_LABEL)
        assert launch.call_count == 1 and ps.call_count == 3 and sleep.call_count == 2
        assert launch.call_args.args[0] == "bootout"
        assert launch.call_args.args[1] == f"gui/{os.getuid()}/{rollback.MAIN_LABEL}"
    with (patch.object(rollback, "state_of", return_value=state),
          patch.object(rollback, "launchctl", return_value=alive),
          patch.object(rollback.subprocess, "run", return_value=alive),
          patch.object(rollback.time, "monotonic", side_effect=[0, 13])):
        try:
            rollback.unload_and_wait(rollback.MAIN_LABEL)
        except RuntimeError as error:
            assert "still present" in str(error)
        else:
            raise AssertionError("retirement timeout did not fail closed")

    with tempfile.TemporaryDirectory(prefix="v5-130-rollback-fixture-") as folder:
        root = Path(folder)
        old_bytes = b"original frozen plist bytes"
        active = root / "active.plist"
        backup = root / "backup.plist"
        active.write_bytes(b"candidate plist")
        backup.write_bytes(old_bytes)
        plan = {"label": rollback.MAIN_LABEL, "active": active, "backup": backup,
                "restore_app": "/fixture/original/app", "restore_release": "original-fixture",
                "restore_manifest_sha": "a" * 64, "saved_sha256": sha(old_bytes), "restore_needed": True}
        old_state = (
            "\n\tpid = 124\n"
            "\tworking directory = /fixture/original/app\n"
            "\tV4_RELEASE_ID => original-fixture\n"
            f"\tV4_RELEASE_MANIFEST_SHA256 => {plan['restore_manifest_sha']}\n"
        )
        with (patch.object(rollback, "state_of", side_effect=[state, state, None, old_state]),
              patch.object(rollback, "launchctl", return_value=alive) as launch,
              patch.object(rollback.subprocess, "run", side_effect=[alive, reaped]) as ps,
              patch.object(rollback.time, "sleep")):
            rollback.apply_rollback([plan])
            assert [action.args[0] for action in launch.call_args_list] == ["bootout", "bootstrap"]
            assert ps.call_count == 2
            assert active.read_bytes() == old_bytes

        launch_item = {"label": rollback.MAIN_LABEL, "staged": root / "not-copied",
                       "target": root / "not-installed", "role": "main", "manifest_sha256": "a" * 64,
                       "forward_sha": "b" * 64, "active": active, "original_mode": 0o600}
        for reuse in (False, True):
            with (patch.object(cutover, "verify_manifest"), patch.object(cutover.subprocess, "run", return_value=alive) as copy,
                  patch.object(cutover, "unload_and_wait") as wait,
                  patch.object(cutover, "atomic_restore"), patch.object(cutover, "launchctl"),
                  patch.object(cutover, "wait_bindings"), patch.object(cutover, "registration"),
                  patch.object(cutover, "board_replay", side_effect=RuntimeError("isolated board failure")),
                  patch.object(cutover, "verified_restore_plan", return_value=[plan]),
                  patch.object(cutover, "apply_rollback") as restore):
                result = cutover.activate(root, [launch_item], {"old_main_pid": 123}, reuse=reuse)
                wait.assert_called_once_with(rollback.MAIN_LABEL)
                restore.assert_called_once_with([plan])
                assert result["status"] == "ROLLED_BACK_VERIFIED"
                assert copy.call_count == (0 if reuse else 1)
    print(json.dumps({"status": "PASS", "checked": ["wait_label_and_pid", "retirement_timeout",
                                                   "rollback_async_retirement", "board_failure_rollback",
                                                   "retry_reuses_installed_packages"]}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--attempt", choices=["first", "second", "third", "fourth"])
    parser.add_argument("--exercise-transaction", action="store_true")
    args = parser.parse_args()
    if args.exercise_transaction:
        exercise_transaction()
        return
    if args.run_dir is None or args.attempt is None:
        parser.error("--run-dir and --attempt are required for the physical fixture")
    paths = args.run_dir
    fixture = paths / f"physical-fixture-{args.attempt}"
    fixture.mkdir(mode=0o700)
    data = fixture / "data"
    data.mkdir(mode=0o700)
    ledger = fixture / "ledger"
    ledger.mkdir(mode=0o700)
    candidate = json.loads((paths / "receipt/CANDIDATE.json").read_bytes())
    baseline = json.loads((paths / "receipt/BACKUP.json").read_bytes())["services"]["com.lexi.stage-center.scheduler"]
    main_candidate = Path(candidate["main_candidate_path"])
    main = fixture / "main"
    subprocess.run(["/bin/cp", "-cRp", main_candidate, main], check=True)
    copied_manifest = main / "startup-manifest.json"
    shadow = json.loads(copied_manifest.read_bytes())
    shadow.update(app_root=str(main / "app"), v5_130_fixture_mode=True)
    copied_manifest.write_bytes(encode(shadow))
    stage = fixture / "stage"
    seal_stage(Path(baseline["app_root"]).parent, stage, stage,
               (paths / "backup/com.lexi.stage-center.scheduler.plist").read_bytes(),
               binding_for(shadow, copied_manifest.read_bytes()), fixture_roots=(data, ledger))
    receipts = produce_fixture(
        data, ledger, main,
        Path.home() / "Library/Application Support/com.lexi.v35.local/state/data",
    )
    verify = [sys.executable, "-B", str(Path(__file__).with_name("verify_stage.py")),
              "--stage-root", str(stage), "--date", DATE, "--cutoff", "08:40:00"]
    observed = subprocess.run(verify, text=True, capture_output=True)
    (fixture / "STAGE_POSITIVE.json").write_text(observed.stdout)
    if observed.returncode:
        raise RuntimeError(observed.stderr or observed.stdout)
    result = json.loads(observed.stdout)
    print(json.dumps({"status": result["status"], "slot": result["slot"], "rows": result["research_row_count"],
                      "physical": result["provenance"]["v4_hourly_physical_dispatch_slot"]}))
    candidates = (
        ("wrong_aggregate_modules", "0833", ["workload_results", 0, "modules"],
         ["ops.run_zsxq_hourly_delta", "ops.collect_hourly_research_input", "ops.run_hourly_research"],
         "HOURLY_COMPLETION_WITNESS_MISSING"),
        ("wrong_fetch_phase", "0830", ["workload_results", 0, "dispatch_phase"],
         "AGGREGATE_0833", "HOURLY_SPLIT_MORNING_FETCH_WITNESS_MISSING"),
        ("wrong_aggregate_release", "0833", ["release_id"], "different-release", "HOURLY_COMPLETION_WITNESS_MISSING"),
        ("aggregate_after_as_of", "0833", ["finished_at"], when("08:40:01").isoformat(), "ACTUAL_PUBLICATION_AFTER_CUTOFF"),
        ("fetch_after_aggregate_start", "0830", ["finished_at"], when("08:33:01").isoformat(),
         "HOURLY_SPLIT_MORNING_FETCH_CLOCK_INVALID"),
        ("aggregate_wrong_payload_path", "0833", ["workload_results", 0, "_authoritative_payload", "payload_path"],
         "research/hourly/live/20261208/0833.json", "HOURLY_COMPLETION_WITNESS_MISSING"),
        ("aggregate_wrong_source_sha", "0833", ["workload_results", 0, "_authoritative_payload", "external_source_sha256"],
         "0" * 64, "HOURLY_COMPLETION_WITNESS_MISSING"),
        ("fetch_authority_does_not_match_source", "0830", ["workload_results", 0, "_authoritative_payload", "summary_sha256"],
         "0" * 64, "HOURLY_SPLIT_MORNING_FETCH_WITNESS_MISSING"),
        ("aggregate_wrong_receipt_path", "0833", ["receipt_path"],
         "receipts/live/20261208/0830/08330833083308330833083308330833.dispatch-receipt.json",
         "HOURLY_COMPLETION_LEDGER_INVALID"),
    )
    negative = {}
    for name, slot, keys, changed, expected in candidates:
        path = receipts[slot]
        before = path.read_bytes()
        value = json.loads(before)
        location = value
        for key in keys[:-1]:
            location = location[key]
        location[keys[-1]] = changed
        del value["ledger_sha256"]
        value["ledger_sha256"] = sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                                 separators=(",", ":")).encode())
        try:
            path.write_bytes(encode(value))
            failed = subprocess.run(verify, text=True, capture_output=True)
            status = json.loads(failed.stdout)
            if failed.returncode != 1 or status["status"] != "FAIL" or expected not in status["error"]:
                raise RuntimeError(f"{name} unexpected result: {failed.returncode}, {status['error']}")
            negative[name] = {"exit_code": failed.returncode, "reason": expected}
            print(name, expected)
        finally:
            path.write_bytes(before)
    write(fixture / "STAGE_NEGATIVE.json", negative)


if __name__ == "__main__":
    main()
