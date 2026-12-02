"""Unified single-directory CLI runner with --step ingest, 6-slot execution_ref & strict SSE completion gate."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack, nullcontext
from datetime import datetime, timedelta
import fcntl
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import sys
import time
from typing import Callable
import urllib.request
import uuid
from zoneinfo import ZoneInfo

from v4_core.config import V4Config, assert_disk_space
from v4_core.contracts.workflows import aware_timestamp, timestamp
from v4_core.ingest.daily_ingest import ingest_trade_date
from v4_core.runner.dispatch import dispatch_window
from v4_core.runner.evidence import EvidenceError
from v4_core.runner.owner_inputs import read_owner_inputs
from v4_core.runner.main_windows import STAGE_OWNER_WAIT_MINUTES, observe_stage_receipt
from v4_core.runner.review_inputs import await_linked_observation
from v4_core.runner.schedule import (
    DAILY_WINDOWS, MAIN_STAGES, NATIVE_WORKFLOW_WINDOWS, at_time, dispatch_evidence_deadline,
    evening_evidence_fingerprint, read_dispatch_inputs,
    wait_for_dispatch_evidence,
)
from v4_core.runner.slots import SIX_SLOT_DEFS, run_slot
from v4_core.runner.state import (
    WriterBusy, WriterLease, archive_torn_window, heartbeat_record, json_bytes, last_window_record, publish_bytes, publish_json,
    stale_running_reason, writer_lease,
)
from v4_core.qfq.engine import MissingAdjustmentFactorError, rebuild_qfq_for_date
from v4_core.storage.db import V4Store, normalize_iso_date
from v4_core.strategies.selection_groups import merge_selection_groups
from v4_core.strategies.top200 import build_daily_top200
from v4_core.strategies.workbench_score import score_symbol_from_bars


BEIJING = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)
DAILY_WINDOW_GRACE_SECONDS = 120
NATURAL_SCHEDULER_LABEL = "com.lexi.v4core.r21-d30-native-dispatch"
class EmptyPipelineOutputError(RuntimeError):
    """Raised when a pipeline step produces 0 records — never silently report DONE or emit SSE."""


def generate_single_plist(app_root: Path, python_bin: str, label: str = "com.lexi.v4core.api", port: int = 8873) -> bytes:
    """Generate the single-directory KeepAlive API launchd plist."""
    payload = {
        "Label": label,
        "ProgramArguments": [python_bin, "-m", "v4_core", "serve", "--port", str(port)],
        "WorkingDirectory": str(app_root.resolve()),
        "EnvironmentVariables": {
            "PYTHONPATH": str(app_root.resolve()),
            "V4_CORE_HOME": str((app_root / "v4_data").resolve()),
        },
        "RunAtLoad": True,
        "KeepAlive": True,
    }
    return plistlib.dumps(payload)


def generate_daily_scheduler_plist(
    app_root: Path,
    python_bin: str,
    label: str = "com.lexi.v4core.daily",
    schedules: list[tuple[int, int]] | None = None,
    tdx_dir: Path | None = None,
    *,
    factors_json: Path | None = None,
    selections_json: Path | None = None,
    hk_bars_json: Path | None = None,
    evidence_dir: Path | None = None,
    stage_owner_root: Path | None = None,
    v35_owner_root: Path | None = None,
    a_calendar: Path | None = None,
    a_calendar_sha256: str | None = None,
) -> bytes:
    """Generate the single-directory 6-slot natural daily schedule launchd plist."""
    windows = list(DAILY_WINDOWS) if schedules is None else schedules
    if not windows or len(windows) != len(set(windows)) or any(point not in DAILY_WINDOWS for point in windows):
        raise ValueError("Daily plist schedules must be distinct configured windows")
    root = app_root.resolve()
    env_vars = {
        "PYTHONPATH": str(root),
        "V4_CORE_HOME": str(root / "v4_data"),
        "TZ": "Asia/Shanghai",
    }
    if a_calendar_sha256 is not None:
        env_vars["V4_A_CALENDAR_SHA256"] = a_calendar_sha256
    if tdx_dir is not None:
        env_vars["V4_TDX_DIR"] = str(Path(tdx_dir).resolve())
    for key, path in (
        ("V4_FACTORS_JSON", factors_json),
        ("V4_SELECTIONS_JSON", selections_json),
        ("V4_HK_BARS_JSON", hk_bars_json),
        ("V4_R16_INPUT_DIR", evidence_dir),
        ("V4_STAGE_OWNER_ROOT", stage_owner_root),
        ("V4_V35_OWNER_ROOT", v35_owner_root),
        ("V4_A_CALENDAR", a_calendar),
    ):
        if path is not None:
            env_vars[key] = str(Path(path).resolve())
    payload = {
        "Label": label,
        "ProgramArguments": [python_bin, "-m", "v4_core", "run-slot", "--scheduled"],
        "WorkingDirectory": str(root),
        "EnvironmentVariables": env_vars,
        "StartCalendarInterval": [{"Hour": h, "Minute": m} for h, m in windows],
    }
    return plistlib.dumps(payload)


def notify_sse_completed(api_url: str, trade_date: str, summary: dict) -> bool:
    """Notify live 8873 API to broadcast workbench_completed over SSE with exact workbench lineage."""
    body = json.dumps(
        {"event": "workbench_completed", "data": {"source_date": trade_date, "trade_date": trade_date, **summary}},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{api_url.rstrip('/')}/api/v4/research/events/publish",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _load_selections_payload(trade_date: str, raw: object) -> list[dict[str, str]]:
    if isinstance(raw, list):
        return [
            {
                "trade_date": str(item.get("trade_date", trade_date)),
                "symbol": str(item["symbol"]),
                "selection_group": str(item.get("selection_group", "192")),
                "display_name": str(item.get("display_name") or item.get("name") or ""),
            }
            for item in raw
            if isinstance(item, dict) and "symbol" in item
        ]
    if isinstance(raw, dict):
        names_map = raw.get("names") if isinstance(raw.get("names"), dict) else {}
        merged = merge_selection_groups(list(raw.get("192", [])), list(raw.get("backtest", [])))
        return [
            {
                "trade_date": trade_date,
                "symbol": sym,
                "selection_group": grp,
                "display_name": str(names_map.get(sym, "")),
            }
            for sym, grp in merged.items()
        ]
    raise ValueError("Unsupported selections JSON format")


def _bind_scheduled_selections(cfg: V4Config, date: str, source: Path) -> None:
    _bind_selection_bytes(cfg, date, source.read_bytes())


def _bind_selection_bytes(cfg: V4Config, date: str, content: bytes, *, replace_replay_slice=False) -> None:
    raw = json.loads(content)
    if isinstance(raw, list):
        raw = [row for row in raw if isinstance(row, dict) and
               normalize_iso_date(str(row.get("trade_date", ""))) == date]
    elif isinstance(raw, dict) and normalize_iso_date(str(raw.get("trade_date", ""))) == date:
        raw = {**raw, "trade_date": date}
    else:
        raise ValueError("Selection input is not bound to this scheduled trading date")
    rows = _load_selections_payload(date, raw)
    if not rows:
        raise ValueError("No selections bound to this scheduled trading date")
    for row in rows:
        row["trade_date"] = date
    db = V4Store(cfg.db_path)
    if not replace_replay_slice:
        db.upsert_workbench_selections(rows)
        return
    # A retry rebinds one replay date, not a union with the previous attempt.
    # Replace names/groups too; do not touch the authority's quarantine events.
    with db.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('DELETE FROM workbench_selections WHERE trade_date=?', (date,))
        conn.execute('DELETE FROM workbench_scores WHERE trade_date=?', (date,))
        conn.executemany('INSERT INTO workbench_selections(trade_date,symbol,selection_group,display_name) '
                         'VALUES (:trade_date,:symbol,:selection_group,:display_name)', rows)


def _has_receipt(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except FileNotFoundError:
        return False


def _scheduled_provenance(launchd_cli: bool, resume_window: str | None) -> dict[str, str]:
    commit = os.environ.get("V4_CANDIDATE_COMMIT_SHA", "")
    manifest = os.environ.get("V4_RELEASE_MANIFEST_SHA256", "")
    if (commit or manifest) and not (
        re.fullmatch(r"[0-9a-f]{40}", commit) and re.fullmatch(r"[0-9a-f]{64}", manifest)
    ):
        raise ValueError("INVALID_SCHEDULED_DEPLOYMENT_SHA_BINDING")

    mode = "MANUAL_SCHEDULED" if launchd_cli else "DRY_RUN"
    if resume_window is not None:
        mode = "RESUME"
    elif (launchd_cli and commit and os.getppid() == 1
          and os.environ.get("XPC_SERVICE_NAME") == NATURAL_SCHEDULER_LABEL
          and os.environ.get("V4_NATURAL_SCHEDULER_LABEL") == NATURAL_SCHEDULER_LABEL):
        mode = "NATURAL"
    provenance = {"execution_mode": mode}
    if commit:
        provenance.update(candidate_commit_sha=commit, release_manifest_sha256=manifest)
    return provenance


@contextmanager
def _publication_lease(cfg: V4Config, workload: str, *, wait: bool):
    """Allow concurrent window waits while serializing their short publications."""
    deadline = time.monotonic() + (5 if wait else 0)
    while True:
        with ExitStack() as stack:
            try:
                lease = stack.enter_context(writer_lease(cfg.data_dir, cfg.logs_dir, workload))
            except WriterBusy:
                if time.monotonic() >= deadline:
                    raise
            else:
                yield lease
                return
        time.sleep(0.1)


EARLY_BACKFILL_WINDOWS = ("07:00", "09:25", "09:35", "09:40")


def run_early_backfill(cfg, day, clock, *, observed, stage_root, owner_root, expected_commit, expected_release):
    """Publish a bounded isolated early-window receipt without editing the natural journal."""
    day = normalize_iso_date(day)
    if (clock not in EARLY_BACKFILL_WINDOWS or cfg.api_host != "127.0.0.1" or cfg.api_port != 18874
            or cfg.base_dir != _environment_path("V4_CORE_HOME")
            or cfg.db_path.resolve() != cfg.db_path or cfg.data_dir.resolve() != cfg.data_dir
            or not re.fullmatch(r"[0-9a-f]{40}", expected_commit or "")
            or not re.fullmatch(r"[0-9a-f]{64}", expected_release or "")):
        raise ValueError("ISOLATED_EARLY_BACKFILL_BINDING_REQUIRED")
    release_path = (cfg.base_dir.parent / "release_manifest.json" if cfg.native_workflows
                    else cfg.base_dir.parent / "content_projection/formal_admission_manifest.json")
    if release_path.resolve(strict=True) != release_path or not release_path.is_file():
        raise ValueError("ISOLATED_EARLY_BACKFILL_RELEASE_UNBOUND")
    if cfg.native_workflows:
        stage_root = owner_root = None
    with release_path.open("rb") as stream:
        raw = stream.read(128 * 1024 + 1)
    if len(raw) > 128 * 1024 or sha256(raw).hexdigest() != expected_release:
        raise ValueError("ISOLATED_EARLY_BACKFILL_RELEASE_SHA_MISMATCH")
    release = json.loads(raw)
    if (release.get("track") != "r21_isolated_readonly_18874"
            or release.get("candidate_commit_sha") != expected_commit):
        raise ValueError("ISOLATED_EARLY_BACKFILL_CANDIDATE_MISMATCH")
    start = datetime.fromisoformat(f"{day}T{clock}:00").replace(tzinfo=BEIJING)
    if observed.utcoffset() is None or observed - start <= timedelta(minutes=12):
        raise ValueError("EARLY_BACKFILL_REQUIRES_EXPIRED_NATURAL_WINDOW")
    hour, minute = start.hour, start.minute
    slot, phase = DAILY_WINDOWS[hour, minute]
    main = MAIN_STAGES.get((hour, minute))
    owner_sha = None
    if cfg.native_workflows:
        from v4_core.runner.workflow_owner import WorkflowOwner

        role = f"stage/{main.stage_id}" if main else "preopen/0700"
        owner_sha = WorkflowOwner(cfg).source_digest(day, role, asof=observed)
    elif main and stage_root is not None:
        try:
            owner_file, _ = observe_stage_receipt(stage_root, start, main.stage_id, observed, repair=True)
            owner_sha = owner_file.sha256
        except EvidenceError:
            pass
    provenance = {"execution_mode": "BACKFILL", "candidate_commit_sha": expected_commit,
                  "release_manifest_sha256": expected_release}
    directory = cfg.logs_dir / "daily_windows_backfill"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{day}_{hour:02d}{minute:02d}.jsonl"
    if path.resolve() != path:
        raise ValueError("EARLY_BACKFILL_JOURNAL_PATH_ALIAS")
    with path.open("a+b") as receipt:
        fcntl.flock(receipt, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prior, _ = last_window_record(receipt)
        if (prior and prior.get("schedule_status") in {"DONE", "PARTIAL", "CANNOT_CONFIRM"}
                and prior.get("owner_receipt_sha256") == owner_sha
                and all(prior.get(key) == value for key, value in provenance.items())):
            return {**prior, "result_reused": True}

        def persist(status, **detail):
            result = {
                **provenance, "trade_date": day, "window": clock, "slot_id": slot, "phase": phase,
                "attempt_id": attempt, "run_id": attempt, "schedule_status": status,
                "scheduled_for": start.isoformat(), "observed_at": observed.isoformat(),
                "evidence_observed_through": observed.isoformat(), "owner_receipt_sha256": owner_sha,
                "natural_verified": False, **detail,
            }
            receipt.write(json_bytes(result))
            receipt.flush()
            os.fsync(receipt.fileno())
            return result

        with _publication_lease(cfg, f"backfill/{day}/{clock}", wait=True) as lease:
            attempt = lease.owner["token"]
            persist("RUNNING")
            try:
                status, workload, paired = dispatch_window(
                    cfg, start, observed, phase, slot, lease, inputs=None, inputs_gap="BACKFILL_NO_DATED_INPUTS",
                    run_slot=run_slot, hk_bars_json=None, run_a_pipeline=lambda _: {},
                    stage_owner_root=stage_root, receipt_provenance=provenance, preopen_owner_root=owner_root,
                )
            except Exception as exc:
                persist("FAILED", error=str(exc))
                raise
            return persist(status, workload=workload, paired_workloads=paired)


def _window_recoverable(status, phase, *, native, main, stage_owner):
    if status in {"RUNNING", "STALE_RUNNING_RECOVERED", "WRITER_BUSY"}:
        return True
    if native and not main and phase == "native_workflow":
        return status in {"PARTIAL", "CANNOT_CONFIRM", "FAILED"}
    return status in {"PARTIAL", "CANNOT_CONFIRM"} and (phase == "evening" or bool(main and stage_owner))


def _committed_native_window(cfg, day, start, previous):
    """Recover exact visible publications owned by the interrupted journal attempt."""
    from v4_core.publications import NativePublications
    from v4_core.runner.workflow_owner import role_window

    token, mode = previous.get("lease_token"), previous.get("execution_mode")
    if (not isinstance(previous.get("attempt_id"), str) or not isinstance(previous.get("run_id"), str)
            or not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token)
            or mode not in {"NATURAL", "RECOVERY", "BACKFILL"}):
        return None
    publications = NativePublications(cfg.data_dir, cfg.logs_dir)
    head = publications.manifests.active()
    if head is None:
        return None
    records = []
    for scope in head.references:
        source_day, role = scope.split("/", 1)
        if source_day != day or role_window(role) != start.strftime("%H%M"):
            continue
        kind, slot = role.split("/", 1)
        record = publications.read_pinned(head, day, kind, slot)
        if record and record["run_id"] == token and record["execution_mode"] == mode:
            records.append({key: record[key] for key in ("kind", "slot", "publication_id", "input_sha256", "run_id")})
    if records:
        return {"composite_publication_id": head.publication_id, "publications": records}
    return None


def run_scheduled_window(
    cfg: V4Config,
    observed_at: datetime,
    *,
    tdx_dir: Path | None = None,
    bars_json: Path | None = None,
    factors_json: Path | None = None,
    hk_bars_json: Path | None = None,
    selections_json: Path | None = None,
    sse_notifier: Callable[[str, dict], bool] | None = None,
    evidence_dir: Path | None = None,
    stage_owner_root: Path | None = None,
    v35_owner_root: Path | None = None,
    a_calendar: Path | None = None,
    a_calendar_sha256: str | None = None,
    completion_clock: Callable[[], datetime] | None = None,
    wait_for_deadlines: bool = False,
    resume_window: str | None = None,
    native_capture_pin: str | None = None,
    poll_sleep: Callable[[float], None] = time.sleep,
    _scheduled_cli: bool = False,
) -> dict:
    """Bind the current Beijing window and retain one receipt per scheduled instant."""
    if observed_at.utcoffset() is None:
        raise ValueError("Scheduled window requires an aware datetime")
    if wait_for_deadlines and completion_clock is None:
        raise ValueError("In-slot evidence waits require a progressing completion clock")
    local = observed_at.astimezone(BEIJING)
    date = local.date().isoformat()
    receipt_dir = cfg.logs_dir / "daily_windows"
    points = [
        (local.replace(hour=hour, minute=minute, second=0, microsecond=0), slot, phase)
        for (hour, minute), (slot, phase) in (NATIVE_WORKFLOW_WINDOWS if cfg.native_workflows else DAILY_WINDOWS).items()
    ]
    passed = [(start, slot, phase) for start, slot, phase in points if start <= local]
    earlier_unobserved = [
        start.strftime("%H:%M") for start, _, _ in passed
        if (local - start).total_seconds() > DAILY_WINDOW_GRACE_SECONDS
        and not _has_receipt(receipt_dir / f"{date}_{start:%H%M}.jsonl")
    ]
    binding = {"trade_date": date, "observed_at": local.isoformat(),
               "unobserved_earlier_windows": earlier_unobserved}
    if resume_window is None:
        if not passed or (local - passed[-1][0]).total_seconds() > DAILY_WINDOW_GRACE_SECONDS:
            return {**binding, "window": local.strftime("%H:%M"), "schedule_status": "NO_DUE_WORKLOADS",
                    "reason": "OUTSIDE_CONFIGURED_WINDOW_GRACE"}
        start, slot, phase = passed[-1]
    else:
        requested = next((point for point in passed if point[0].strftime("%H:%M") == resume_window), None)
        if requested is None or not _has_receipt(receipt_dir / f"{date}_{requested[0]:%H%M}.jsonl"):
            return {**binding, "window": resume_window, "schedule_status": "NO_DUE_WORKLOADS",
                    "reason": "NO_SAME_DATE_ATTEMPT_TO_RESUME"}
        start, slot, phase = requested
    main = MAIN_STAGES.get((start.hour, start.minute))
    delay = (local - start).total_seconds()
    provenance = _scheduled_provenance(_scheduled_cli, resume_window)
    if resume_window and main:
        provenance["execution_mode"] = "RECOVERY"
    binding.update(window=start.strftime("%H:%M"), scheduled_for=start.isoformat(), delay_seconds=delay,
                   timing_status="RESUME" if resume_window else "ON_TIME" if delay < 60 else "LATE_DISPATCH",
                   slot_id=slot, phase=phase, **provenance)
    root = evidence_dir or _environment_path("V4_R16_INPUT_DIR")
    stage_root = stage_owner_root or _environment_path("V4_STAGE_OWNER_ROOT")
    owner_root = v35_owner_root or _environment_path("V4_V35_OWNER_ROOT")
    if cfg.native_workflows:
        root = cfg.data_dir / "dated_inputs"
        stage_root = owner_root = None
    calendar = a_calendar or _environment_path("V4_A_CALENDAR")
    calendar_sha = a_calendar_sha256 or os.environ.get("V4_A_CALENDAR_SHA256")

    def load_current_inputs():
        explicit, gap = read_dispatch_inputs(root, date)
        if owner_root is None or (explicit is None and gap not in {"", "DATED_INPUTS_UNAVAILABLE"}):
            return explicit, gap
        owner_inputs = read_owner_inputs(explicit, date, phase, owner_root, calendar, calendar_sha)
        return owner_inputs, "" if owner_inputs is not None else gap

    if resume_window is None:
        resumed_attempts = []
        for earlier, _, earlier_phase in passed[:-1]:
            path = receipt_dir / f"{date}_{earlier:%H%M}.jsonl"
            try:
                with path.open("rb") as existing:
                    earlier_record, _ = last_window_record(existing)
            except (OSError, ValueError):
                continue
            if earlier_record is None:
                continue
            earlier_status = earlier_record["schedule_status"]
            earlier_main = MAIN_STAGES.get((earlier.hour, earlier.minute))
            if not _window_recoverable(earlier_status, earlier_phase, native=cfg.native_workflows,
                                       main=earlier_main, stage_owner=stage_root):
                continue
            try:
                resumed = run_scheduled_window(
                    cfg, local, hk_bars_json=hk_bars_json, selections_json=selections_json,
                    sse_notifier=sse_notifier, evidence_dir=root, stage_owner_root=stage_root,
                    resume_window=earlier.strftime("%H:%M"), v35_owner_root=owner_root,
                    a_calendar=calendar, a_calendar_sha256=calendar_sha,
                )
            except Exception as exc:
                window = earlier.strftime("%H:%M")
                logger.warning("Prior window recovery failed for %s %s: %s", date, window, exc, exc_info=True)
                resumed_attempts.append({"window": window, "status": "FAILED", "reason": str(exc)})
                continue
            if resumed.get("attempt_id"):
                resumed_attempts.append({"window": resumed["window"], "status": resumed["schedule_status"],
                                         "attempt_id": resumed["attempt_id"]})
        if resumed_attempts:
            binding["resumed_prior_windows"] = resumed_attempts
    cfg.ensure_dirs()
    receipt_dir.mkdir(exist_ok=True)
    receipt_path = receipt_dir / f"{date}_{start:%H%M}.jsonl"
    heartbeat_path = cfg.data_dir / "window_leases" / f"{date}_{start:%H%M}.json"
    with receipt_path.open("a+b") as receipt:
        try:
            fcntl.flock(receipt, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**binding, "schedule_status": "ALREADY_RUNNING"}
        try:
            previous, torn_offset = last_window_record(receipt)
        except ValueError:
            return {**binding, "schedule_status": "CANNOT_CONFIRM", "reason": "INVALID_SLOT_JOURNAL"}
        stale_reason = None
        if previous is not None:
            if binding["execution_mode"] == "NATURAL":
                provenance["execution_mode"] = binding["execution_mode"] = "RECOVERY"
            status = previous["schedule_status"]
            if status == "RUNNING":
                stale_reason = stale_running_reason(previous, heartbeat_path, local)
                if stale_reason is None:
                    return {**binding, "schedule_status": "ALREADY_RUNNING"}
            elif status == "STALE_RUNNING_RECOVERED":
                stale_reason = None
            elif status == "WRITER_BUSY":
                provenance["execution_mode"] = binding["execution_mode"] = "RECOVERY"
            elif (cfg.native_workflows and not main and phase == "native_workflow"
                    and status in {"PARTIAL", "CANNOT_CONFIRM", "FAILED"}):
                from v4_core.runner.native_capture import window_staged_pin
                capture_record = previous.get("native_capture") or {}
                old_pin = capture_record.get("stage_manifest_sha256") or capture_record.get("attempted_stage_manifest_sha256")
                try:
                    fresh = native_capture_pin or window_staged_pin(cfg, start, exclude=old_pin)
                except (OSError, ValueError, WriterBusy):
                    fresh = None
                if fresh is None or fresh == old_pin:
                    return {**binding, "schedule_status": "ALREADY_ATTEMPTED",
                            "reason": "NATIVE_WINDOW_SOURCE_GENERATION_UNCHANGED"}
                native_capture_pin = fresh
                provenance["execution_mode"] = binding["execution_mode"] = "RECOVERY"
            elif status in {"PARTIAL", "CANNOT_CONFIRM"} and main and stage_root:
                old_owner = (previous.get("workload") or {}).get("detail", {}).get("owner_receipt", {})
                try:
                    fresh, _ = observe_stage_receipt(stage_root, start, main.stage_id, local, repair=True)
                except EvidenceError:
                    fresh = None
                if fresh is None or fresh.sha256 == old_owner.get("sha256"):
                    return {**binding, "schedule_status": "ALREADY_ATTEMPTED",
                            "reason": "STAGE_OWNER_EVIDENCE_UNCHANGED"}
                provenance["execution_mode"] = binding["execution_mode"] = "RECOVERY"
            elif status in {"PARTIAL", "CANNOT_CONFIRM"} and phase == "evening":
                retry_inputs, _ = load_current_inputs()
                fingerprint = evening_evidence_fingerprint(retry_inputs, local)
                if fingerprint is None or fingerprint == previous.get("evening_evidence_fingerprint"):
                    return {**binding, "schedule_status": "ALREADY_ATTEMPTED",
                            "reason": "EVENING_EVIDENCE_UNCHANGED"}
            else:
                return {**binding, "schedule_status": "ALREADY_ATTEMPTED"}
        elif resume_window is not None:
            return {**binding, "schedule_status": "NO_DUE_WORKLOADS",
                    "reason": "NO_SAME_DATE_ATTEMPT_TO_RESUME"}

        def persist(status: str, **detail: object) -> dict:
            result = {**binding, "schedule_status": status, **detail}
            receipt.write(json_bytes(result))
            receipt.flush()
            os.fsync(receipt.fileno())
            return result

        current = completion_clock or (lambda: local)

        def sleep_with_heartbeat(seconds: float) -> None:
            publish_json(heartbeat_path, {
                "attempt_id": binding["attempt_id"], "lease_token": binding["lease_token"],
                **heartbeat_record(current()),
            })
            poll_sleep(seconds)

        def begin(token: str) -> None:
            attempt_id = uuid.uuid4().hex
            binding.update(pid=os.getpid(), attempt_id=attempt_id, run_id=attempt_id, lease_token=token)
            persist("RUNNING", **heartbeat_record(local))

        waiting_main = bool(wait_for_deadlines and main and resume_window is None and stale_reason is None)
        started = False
        capture = None
        stage_capture_role = None
        stage_capture = None
        principal = None
        domain_returned = False
        try:
            native_live = cfg.native_workflows and provenance["execution_mode"] == "NATURAL"
            if waiting_main:
                begin(uuid.uuid4().hex)
                started = True
            if cfg.native_workflows:
                from v4_core.runner.native_capture import (
                    bounded_error_reason, collect_window_inputs, futu_stage_role, prepare_futu_stage_snapshot,
                    role_cutoff, window_staged_pin,
                )
                if native_live and resume_window is None and os.environ.get("V4_NATIVE_FUTU_STAGE_SNAPSHOT") == "1":
                    stage_capture_role = futu_stage_role(start)
                # The exact-window call belongs before visibility verification
                # (09:37 for the 09:35 stage), and outside the domain writer lease.
                if stage_capture_role and role_cutoff(date, stage_capture_role) == start and native_capture_pin is None:
                    try:
                        existing_pin = window_staged_pin(cfg, start)
                    except (OSError, ValueError, WriterBusy) as exc:
                        stage_capture = {"status": "CANNOT_CONFIRM", "reason": bounded_error_reason(exc),
                                         "capture_performed": False}
                    else:
                        if existing_pin is None:
                            if not started:
                                begin(uuid.uuid4().hex)
                                started = True
                            stage_capture = prepare_futu_stage_snapshot(cfg, start, stage_capture_role, clock=current)
            if waiting_main:
                deadline = at_time(start, main.tasks[-1].verify_at)
                while (remaining := (deadline - current()).total_seconds()) > 0:
                    sleep_with_heartbeat(min(remaining, 60))
                if stage_root is not None:
                    owner_deadline = start + timedelta(minutes=STAGE_OWNER_WAIT_MINUTES)
                    while current() < owner_deadline:
                        try:
                            observe_stage_receipt(stage_root, start, main.stage_id, current())
                        except EvidenceError:
                            sleep_with_heartbeat(min(5, max(0, (owner_deadline - current()).total_seconds())))
                        else:
                            break

            # The owner-evidence wait must never hold the global writer lock. A window
            # that waits (16:10 a_daily in particular) keeps only the heartbeat and lets
            # later launchd windows acquire the writer lock or run concurrently.
            source_deadline = dispatch_evidence_deadline(start, phase, native_live=native_live)
            wait_within_deadline = wait_for_deadlines and (source_deadline is None or local < source_deadline)
            if wait_within_deadline and not started:
                begin(uuid.uuid4().hex)
                started = True
            if wait_within_deadline:
                inputs, inputs_gap, finished = wait_for_dispatch_evidence(
                    root or owner_root, start, phase, current, sleep_with_heartbeat, loader=load_current_inputs,
                    native_live=native_live,
                )
            else:
                inputs, inputs_gap = load_current_inputs()
                finished = current()
            if finished.utcoffset() is None:
                raise ValueError("Completion clock requires an aware datetime")
            completed_at = finished.astimezone(BEIJING)
            if completed_at < local or completed_at.date() != local.date():
                raise ValueError("Completion clock falls outside the dispatched Beijing date")
            # Manager capture has its own completion clock. Freeze the A-close evidence readback first.
            a_daily_evidence_asof = (
                min(completed_at, source_deadline)
                if native_live and phase == "a_daily" and source_deadline is not None else None
            )

            source_capture = None
            if native_live:
                from v4_core.runner.native_source_capture import capture_due_sources
                source_capture = capture_due_sources(cfg, start)
                if source_capture is not None:
                    completed_at = timestamp(current().isoformat(), date)

            captured_pin = source_capture.get("pin") if source_capture and source_capture.get("status") == "STAGED" else None
            if stage_capture and stage_capture.get("stage_manifest_sha256") and not captured_pin:
                provisional = stage_capture["stage_manifest_sha256"]
                try:
                    captured_pin = window_staged_pin(cfg, start, exclude=provisional) or provisional
                except (OSError, ValueError, WriterBusy) as exc:
                    stage_capture = {**stage_capture, "admission_blocked": bounded_error_reason(exc)}
            with _publication_lease(cfg, f"{date}/{start:%H:%M}/{phase}", wait=waiting_main) as lease:
                if stale_reason is not None:
                    archive = (archive_torn_window(receipt, torn_offset, cfg.logs_dir / "daily_window_recovery",
                                                  receipt_path.name, lease) if torn_offset is not None else {})
                    persist("STALE_RUNNING_RECOVERED", stale_reason=stale_reason, stale_pid=previous.get("pid"),
                            stale_attempt_id=previous.get("attempt_id"), stale_lease_token=previous.get("lease_token"),
                            **archive)
                    if cfg.native_workflows:
                        committed = _committed_native_window(cfg, date, start, previous)
                        if committed is not None:
                            return persist("PARTIAL", attempt_id=previous["attempt_id"], run_id=previous["run_id"],
                                lease_token=previous["lease_token"], execution_mode=previous["execution_mode"],
                                reason="NATIVE_PUBLICATIONS_RECOVERED_AFTER_INTERRUPT",
                                paired_workloads={"native_publications": committed})
                if started:
                    binding.update(lease_token=lease.owner["token"])
                    if cfg.native_workflows:
                        persist("RUNNING", **heartbeat_record(completed_at))
                else:
                    begin(lease.owner["token"])
                    started = True
                if cfg.native_workflows:
                    capture = collect_window_inputs(cfg, start, completed_at, staged_pin=native_capture_pin or captured_pin)
                    if source_capture is not None:
                        capture = {**capture, "source_capture": source_capture}
                    if stage_capture is not None:
                        capture.update(stage_acquisition=stage_capture,
                                       capture_performed=stage_capture["capture_performed"])

                def run_a_pipeline(bound_factors: dict[str, dict[str, float]]) -> dict:
                    selected = selections_json or _environment_path("V4_SELECTIONS_JSON")
                    try:
                        selection_bytes = selected.read_bytes() if selected is not None else None
                    except OSError:
                        return {"status": "CANNOT_CONFIRM", "reason": "A_SELECTION_SOURCE_UNREADABLE"}
                    return run_a_downstream(cfg, date, lease, bound_factors, selections=selection_bytes,
                                            sse_notifier=sse_notifier)

                wait_for_observation = None
                if wait_within_deadline and (root is not None or owner_root is not None) and phase == "evening":
                    deadline = dispatch_evidence_deadline(start, phase, native_live=native_live)

                    def wait_for_observation(hourly: dict) -> dict:
                        nonlocal completed_at
                        observation, finalized = await_linked_observation(
                            cfg, hourly, deadline, current, sleep_with_heartbeat, loader=load_current_inputs,
                        )
                        completed_at = finalized.astimezone(BEIJING)
                        return observation

                status, workload, paired = dispatch_window(
                    cfg, start, completed_at, phase, slot, lease, inputs=inputs, inputs_gap=inputs_gap,
                    run_slot=run_slot, hk_bars_json=hk_bars_json, run_a_pipeline=run_a_pipeline,
                    wait_for_observation=wait_for_observation, stage_owner_root=stage_root,
                    receipt_provenance=provenance, preopen_owner_root=owner_root,
                    a_daily_evidence_asof=a_daily_evidence_asof,
                )
                domain_returned = True

            retry_state = {}
            if phase == "evening":
                retry_state["evening_evidence_fingerprint"] = evening_evidence_fingerprint(inputs, completed_at)
            if capture is not None:
                retry_state["native_capture"] = capture
            detail = {"workload": workload, "paired_workloads": paired,
                      "evidence_observed_through": (a_daily_evidence_asof or completed_at).isoformat(),
                      "dated_inputs_sha256": inputs.sha256 if inputs is not None else None}
            try:
                finished = aware_timestamp(current().isoformat())
                if finished < completed_at:
                    raise ValueError("SCHEDULED_COMPLETION_CLOCK_REVERSED")
                detail["completed_at"] = finished.isoformat()
            except Exception:
                detail["completed_at"] = None
                detail["completion_clock_status"] = "CANNOT_CONFIRM"
            principal = persist(status, **detail, **retry_state)

            # Preserve the primary receipt even if an unrelated next-window
            # collector crashes or blocks after the domain lease was released.
            if cfg.native_workflows and provenance["execution_mode"] == "NATURAL" and capture is not None:
                auxiliary = {}
                try:
                    from v4_core.runner.zsxq_capture import capture_for_next_research_window
                    if next_capture := capture_for_next_research_window(cfg, start):
                        auxiliary["next_window_acquisition"] = next_capture
                except Exception as exc:
                    auxiliary["next_window_acquisition"] = {"status": "CANNOT_CONFIRM", "reason": bounded_error_reason(exc)}
                try:
                    if stage_capture_role and role_cutoff(date, stage_capture_role) > start:
                        auxiliary["next_stage_acquisition"] = prepare_futu_stage_snapshot(
                            cfg, start, stage_capture_role, clock=current,
                        )
                except Exception as exc:
                    auxiliary["next_stage_acquisition"] = {"status": "CANNOT_CONFIRM", "reason": bounded_error_reason(exc)}
                if auxiliary:
                    attempt = binding["attempt_id"]
                    try:
                        publish_json(cfg.logs_dir / "daily_window_auxiliary" / f"{date}_{start:%H%M}_{attempt}.json",
                                     {"trade_date": date, "window": binding["window"], "attempt_id": attempt,
                                      "execution_mode": binding["execution_mode"], "auxiliary": auxiliary})
                    except OSError:
                        return {**principal, "auxiliary_receipt_status": "CANNOT_CONFIRM"}
                    return {**principal, "native_capture": {**capture, **auxiliary}}
            return principal
        except WriterBusy as exc:
            if principal is not None:
                return principal
            if domain_returned:
                raise
            return persist("WRITER_BUSY", reason=str(exc), retryability="LEASE_AVAILABLE")
        except Exception as exc:
            if principal is not None:
                return {**principal, "auxiliary_receipt_status": "CANNOT_CONFIRM"}
            if domain_returned:
                # Keep the last durable RUNNING identity for publication reconciliation.
                raise
            retryable = "NEW_NATIVE_SOURCE_REQUIRED" if cfg.native_workflows and not main and phase == "native_workflow" else "NOT_ADMITTED"
            persist("FAILED", error=str(exc), retryability=retryable, **({"native_capture": capture} if capture else {}))
            raise
        finally:
            heartbeat_path.unlink(missing_ok=True)


def run_a_downstream(cfg, date, lease, bound_factors, *, selections=None, sse_notifier=None, **options):
    """The single scheduled A derivatives owner, with no implicit SSE delivery."""
    try:
        if selections is not None:
            _bind_selection_bytes(cfg, date, selections, replace_replay_slice=options.get('backfill', False))
        return {**run_pipeline(cfg, date, "all", lease=lease, include_hk=False, source_ingest=False,
                               sse_notifier=sse_notifier if sse_notifier is not None else (lambda *_: False),
                               top200_factor_map=bound_factors, **options), "status": "DONE"}
    except (MissingAdjustmentFactorError, EmptyPipelineOutputError, ValueError) as exc:
        return {"status": "CANNOT_CONFIRM", "reason": str(exc), **getattr(exc, "evidence", {})}


def _environment_path(key: str) -> Path | None:
    value = os.environ.get(key)
    return Path(value) if value else None


def materialize_workbench_for_date(
    store: V4Store,
    trade_date: str,
    *,
    selection_groups: dict[str, str] | None = None,
) -> list[dict]:
    """Score all selected symbols for trade_date using snapshot-isolated QFQ bars."""
    selections = selection_groups if selection_groups is not None else store.get_workbench_selections(trade_date)
    if not selections:
        raise EmptyPipelineOutputError(
            f"No workbench_selections found for {trade_date}; refusing to emit workbench_completed with 0 rows"
        )
    selection_names = store.get_workbench_selection_names(trade_date)
    quarantines = store.get_a_workbench_quarantines(trade_date)
    scored_rows = []
    for symbol, group in sorted(selections.items()):
        isolated = quarantines.get(symbol)
        bars = [] if isolated else store.get_symbol_bars("A", symbol, table="qfq_bars", limit=None, asof_date=trade_date)
        row = score_symbol_from_bars(trade_date, symbol, group, bars, isolation_reasons=isolated)
        resolved_name = selection_names.get(symbol) or store.resolve_security_name(trade_date, symbol)
        if resolved_name:
            detail = json.loads(row["detail_json"])
            detail["display_name"] = resolved_name
            row["detail_json"] = json.dumps(detail, ensure_ascii=False)
        scored_rows.append(row)
    store.save_workbench_scores(trade_date, scored_rows)
    return scored_rows


def run_pipeline(cfg: V4Config, trade_date: str, step: str, *, lease: WriterLease | None = None, **options) -> dict:
    """Run the established pipeline under the same writer as scheduled slots."""
    guard = nullcontext(lease) if lease else writer_lease(cfg.data_dir, cfg.logs_dir, f"{trade_date}/{step}")
    with guard:
        return _run_pipeline(cfg, trade_date, step, **options)


def _run_pipeline(
    cfg: V4Config,
    trade_date: str,
    step: str,
    *,
    factor_map: dict[str, dict[str, float]] | None = None,
    top200_factor_map: dict[str, dict[str, float]] | None = None,
    selection_groups: dict[str, str] | None = None,
    allow_unit_factors: bool = False,
    sse_notifier: Callable[[str, dict], bool] | None = None,
    tdx_dir: Path | None = None,
    bars_json: Path | None = None,
    factors_json: Path | None = None,
    hk_bars_json: Path | None = None,
    security_master_json: Path | None = None,
    include_hk: bool = True,
    source_ingest: bool = True,
    store: V4Store | None = None,
    backfill: bool = False,
) -> dict:
    cfg.ensure_dirs()
    free_gib = assert_disk_space(cfg.data_dir, cfg.min_free_gib)
    store = store if store is not None else V4Store(cfg.db_path)
    run_id = f"{trade_date}-{step}-{uuid.uuid4().hex[:8]}"
    summary: dict = {"trade_date": trade_date, "step": step, "free_gib": free_gib, "sse_notified": False}

    if backfill:
        summary.update(execution_mode='BACKFILL', natural_window_evidence=False, pit_evidence=False)
    eff_tdx = tdx_dir or (Path(os.environ["V4_TDX_DIR"]) if os.environ.get("V4_TDX_DIR") else None)
    eff_bars = bars_json or (Path(os.environ["V4_BARS_JSON"]) if os.environ.get("V4_BARS_JSON") else None)
    eff_factors = factors_json or (Path(os.environ["V4_FACTORS_JSON"]) if os.environ.get("V4_FACTORS_JSON") else None)
    eff_hk = (hk_bars_json or _environment_path("V4_HK_BARS_JSON")) if include_hk else None
    eff_sm = security_master_json or (Path(os.environ["V4_SECURITY_MASTER_JSON"]) if os.environ.get("V4_SECURITY_MASTER_JSON") else None)
    has_ingest_source = any(x is not None for x in (eff_tdx, eff_bars, eff_factors, eff_hk, eff_sm))

    store.log_task_run(run_id, trade_date, step, "RUNNING", summary)
    try:
        if source_ingest and (step == "ingest" or (step == "all" and has_ingest_source)):
            ingest_res = ingest_trade_date(
                store,
                trade_date,
                tdx_dir=eff_tdx,
                bars_json=eff_bars,
                factors_json=eff_factors,
                hk_bars_json=eff_hk,
                security_master_json=eff_sm,
            )
            summary["ingest"] = ingest_res
            if ingest_res["db_a_share_bar_count"] == 0:
                raise EmptyPipelineOutputError(
                    f"Ingest produced 0 A-share daily_bars for {trade_date}; refusing to report DONE"
                )

        if step in {"all", "qfq"}:
            qfq_res = rebuild_qfq_for_date(
                store, "A", trade_date, factor_map=factor_map, allow_unit_factors=allow_unit_factors
            )
            summary["qfq"] = qfq_res
            if qfq_res["symbols_processed"] == 0:
                raise EmptyPipelineOutputError(f"No A-share daily_bars found for {trade_date}; refusing to report DONE")

        if step in {"all", "top200"}:
            reference_gaps: list[dict] = []
            rank_factors = top200_factor_map if top200_factor_map is not None else factor_map
            top = build_daily_top200(store, trade_date, factor_map=rank_factors, reference_gaps=reference_gaps)
            summary["top200_count"] = len(top)
            summary["top200_reference_status"] = "PARTIAL" if reference_gaps else "READY"
            if reference_gaps:
                summary["top200_reference_gaps"] = reference_gaps
            if len(top) == 0:
                error = EmptyPipelineOutputError(f"Top200 produced 0 rows for {trade_date}; refusing to report DONE")
                error.evidence = {"top200_reference_status": "CANNOT_CONFIRM", "top200_reference_gaps": reference_gaps}
                raise error

        if step in {"all", "workbench"}:
            scored = materialize_workbench_for_date(store, trade_date, selection_groups=selection_groups)
            summary["workbench_count"] = len(scored)
            summary["workbench_quarantined_count"] = sum(row["status"] == "QUARANTINED" for row in scored)
            if len(scored) == 0:
                raise EmptyPipelineOutputError(f"Workbench produced 0 rows for {trade_date}; refusing to emit SSE")
            persisted = store.get_workbench_scores(trade_date)
            from v4_core.api.routes_workbench import compute_workbench_lineage

            summary.update(compute_workbench_lineage(trade_date, persisted))

        if (step in {"all", "workbench"} and summary["workbench_count"] > summary["workbench_quarantined_count"]
                and summary.get("top200_reference_status", "READY") == "READY"):
            if sse_notifier is not None:
                summary["sse_notified"] = bool(sse_notifier(trade_date, summary))
            else:
                summary["sse_notified"] = notify_sse_completed(
                    f"http://{cfg.api_host}:{cfg.api_port}", trade_date, summary
                )

        slot_rec = store.record_slot_execution(
            trade_date,
            "slot_4_a_share_daily",
            "A股日更全链(Ingest/QFQ/Top200/Workbench/SSE)",
            "15:40/16:10",
            "DONE",
            run_id,
            summary,
        )
        summary["execution_ref"] = slot_rec["execution_ref"]

        store.log_task_run(run_id, trade_date, step, "DONE", summary)
        summary_file = cfg.logs_dir / f"run_{trade_date}_{step}.json"
        text = json.dumps(summary, ensure_ascii=False, indent=2)
        if backfill:
            publish_bytes(summary_file, text.encode('utf-8'))
        else:
            summary_file.write_text(text, encoding="utf-8")
        return summary
    except Exception as exc:
        summary["error"] = str(exc)
        store.record_slot_execution(
            trade_date,
            "slot_4_a_share_daily",
            "A股日更全链(Ingest/QFQ/Top200/Workbench/SSE)",
            "15:40/16:10",
            "FAILED",
            run_id,
            {"error": str(exc), "step": step},
        )
        store.log_task_run(run_id, trade_date, step, "FAILED", summary)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="v4_core", description="Pure modular V4 single-root CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_backfill = sub.add_parser("backfill", help="Plan or execute an isolated historical rerun")
    p_backfill.add_argument("--trade-date", required=True)
    p_backfill.add_argument("--slot", choices=["all", *SIX_SLOT_DEFS], required=True)
    p_backfill.add_argument("--mode", choices=["dry-run", "execute"], default="dry-run")
    p_backfill.add_argument("--reason", default="")
    p_backfill.add_argument("--force", action="store_true")

    p_run = sub.add_parser("run", help="Run idempotent pipeline steps for a trade date")
    p_run.add_argument("--date", default=datetime.now(BEIJING).date().isoformat())
    p_run.add_argument("--step", choices=["all", "ingest", "qfq", "top200", "workbench"], default="all")
    p_run.add_argument("--home", default=None)
    p_run.add_argument("--allow-unit-factors", action="store_true")
    p_run.add_argument("--tdx-dir", default=None, help="Directory of 32-byte TDX .day files")
    p_run.add_argument("--bars-json", default=None, help="Optional JSON list of raw A-share bars")
    p_run.add_argument("--factors-json", default=None, help="Optional JSON list of {market,symbol,trade_date,adj_factor}")
    p_run.add_argument("--hk-bars-json", default=None, help="Optional JSON list of HK daily bars")
    p_run.add_argument("--security-master-json", default=None, help="Optional JSON list of security_master rows")
    p_run.add_argument("--selections-json", default=None, help="Optional JSON list or {192:[...],backtest:[...],names:{...}}")

    p_collect = sub.add_parser("collect-native-inputs", help="Package bounded actual native workflow observations")
    p_collect.add_argument("--date", required=True)
    p_collect.add_argument("--home", required=True, help="Explicit existing isolated capture home")
    p_collect.add_argument("--futu-close", action="store_true", help="Disabled: OpenD is limited to intraday stage snapshots")
    p_collect.add_argument("--futu-close-history", action="store_true",
                           help="Disabled: V4 Core cannot request historical K-line data")
    p_collect.add_argument("--hkex-announcements", action="store_true", help="Read official dated HKEX disclosure PDFs")
    p_collect.add_argument("--hkex-issuer", action="append", default=[], help="Optional five-digit issuer scope. Repeatable.")
    p_collect.add_argument("--hkex-max-documents", type=int, default=48, help="Bound the official PDF downloads")
    p_collect.add_argument("--local-drop-sha256", help="Digest of an index under the dated staged intake")
    p_collect.add_argument("--admit", action="store_true", help="Admit the packaged drop to the existing owner")
    p_collect.add_argument("--materialize", action="store_true", help="Run the existing owner at the actual time, replay admitted inputs without acquisition flags")
    p_collect.add_argument("--prepare-d1", action="store_true", help="Prepare one verified next-session D-1 pool without recording a natural run")

    p_workbench = sub.add_parser("materialize-native-workbench", help="Materialize one digest-pinned close session")
    p_workbench.add_argument("--date", required=True)
    p_workbench.add_argument("--home", required=True)
    p_workbench.add_argument("--input-sha256", required=True)

    p_market_context = sub.add_parser("materialize-native-market-context", help="Attach dated index and quote observations")
    p_market_context.add_argument("--date", required=True)
    p_market_context.add_argument("--home", required=True)
    p_market_context.add_argument("--input-sha256", required=True)

    p_native_backfill = sub.add_parser("backfill-native", help="Replay exact-date admitted data without live acquisition")
    p_native_backfill.add_argument("--date", required=True)
    p_native_backfill.add_argument("--home", required=True)
    p_native_backfill.add_argument("--role", action="append", help="Select a native role. Repeat to select several.")

    p_native_drop = sub.add_parser("admit-native-inputs", help="Admit a digest-pinned local collector drop")
    p_native_drop.add_argument("--date", required=True)
    p_native_drop.add_argument("--drop-sha256", required=True)
    p_native_drop.add_argument("--home", required=True)
    p_native_drop.add_argument("--as-of", help="Optional explicit historical review cut-off in ISO-8601")

    p_clean = sub.add_parser("cleanup", help="Prune old summary logs")
    p_clean.add_argument("--days", type=int, default=30)
    p_clean.add_argument("--home", default=None)

    p_serve = sub.add_parser("serve", help="Start the modular API server")
    p_serve.add_argument("--port", type=int, help="Override V4_API_PORT; port 8873 must be explicit")
    p_serve.add_argument("--home", default=None)

    p_slot = sub.add_parser("run-slot", help="Execute one or all of the 6 core slots and write execution_ref")
    p_slot.add_argument("--date", default=None)
    mode = p_slot.add_mutually_exclusive_group(required=True)
    mode.add_argument("--slot", choices=["all", *SIX_SLOT_DEFS.keys()])
    mode.add_argument("--scheduled", action="store_true",
                      help="Use the current configured Beijing window from the Daily plist")
    mode.add_argument("--backfill-early-window", choices=EARLY_BACKFILL_WINDOWS,
                      help="Run one expired early window on the bound isolated 18874 release")
    p_slot.add_argument("--resume-window", choices=[f"{h:02d}:{m:02d}" for h, m in NATIVE_WORKFLOW_WINDOWS],
                        help="Recover a recorded same-date stale attempt or resume a partial 19:00 attempt")
    p_slot.add_argument("--native-capture-pin", help="Optional digest selecting one exact scheduled native intake index")
    p_slot.add_argument("--home", default=None)
    p_slot.add_argument("--evidence-dir", type=Path, default=None)
    p_slot.add_argument("--stage-owner-root", type=Path, default=None)
    p_slot.add_argument("--v35-owner-root", type=Path, default=None)
    p_slot.add_argument("--a-calendar", type=Path, default=None)
    p_slot.add_argument("--a-calendar-sha256", default=None)
    p_slot.add_argument("--tdx-dir", default=None)
    p_slot.add_argument("--bars-json", default=None)
    p_slot.add_argument("--factors-json", default=None)
    p_slot.add_argument("--hk-bars-json", default=None)
    p_slot.add_argument("--selections-json", default=None)
    p_slot.add_argument("--allow-unit-factors", action="store_true")

    p_plist = sub.add_parser("gen-plist", help="Emit single-directory API or daily scheduler plist")
    p_plist.add_argument("--app-root", required=True)
    p_plist.add_argument("--role", choices=["api", "daily"], default="api")
    p_plist.add_argument("--python", default=sys.executable)
    p_plist.add_argument("--tdx-dir", default=None)
    p_plist.add_argument("--a-calendar-sha256", default=None)
    for source in ("factors-json", "selections-json", "hk-bars-json", "evidence-dir", "stage-owner-root",
                   "v35-owner-root", "a-calendar"):
        p_plist.add_argument("--" + source, type=Path, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "backfill":
        from v4_core.runner.backfill import rerun

        try:
            result = rerun(V4Config.from_env(), args.trade_date, args.slot, mode=args.mode,
                           reason=args.reason, force=args.force)
        except EvidenceError as exc:
            p_backfill.error(str(exc))
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['status'] in {'DONE', 'DRY_RUN'} else 1
    if args.cmd == "run":
        cfg = V4Config.from_env(args.home)
        with writer_lease(cfg.data_dir, cfg.logs_dir, f"{args.date}/{args.step}") as lease:
            store = V4Store(cfg.db_path)
            if args.factors_json and args.step not in {"all", "ingest"}:
                store.upsert_adj_factors(json.loads(Path(args.factors_json).read_text(encoding="utf-8")))
            if args.selections_json:
                raw_sel = json.loads(Path(args.selections_json).read_text(encoding="utf-8"))
                store.upsert_workbench_selections(_load_selections_payload(args.date, raw_sel))
            res = run_pipeline(
                cfg,
                args.date,
                args.step,
                lease=lease,
                allow_unit_factors=args.allow_unit_factors,
                tdx_dir=Path(args.tdx_dir) if args.tdx_dir else None,
                bars_json=Path(args.bars_json) if args.bars_json else None,
                factors_json=Path(args.factors_json) if args.factors_json else None,
                hk_bars_json=Path(args.hk_bars_json) if args.hk_bars_json else None,
                security_master_json=Path(args.security_master_json) if args.security_master_json else None,
            )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.cmd == "collect-native-inputs":
        from v4_core.runner.native_capture import collect_native_inputs
        from v4_core.runner.native_capture_scope import require_capture_home
        from v4_core.runner.workflow_owner import _INGRESS_ROLES

        try:
            roles = frozenset({"pool/d1"}) if args.prepare_d1 else _INGRESS_ROLES
            home = require_capture_home(args.home, args.date, roles=roles)
            cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
            if args.hkex_issuer and not args.hkex_announcements:
                raise ValueError("CAPTURE_SOURCE_SELECTOR_REQUIRED")
            result = collect_native_inputs(cfg, args.date, staged_pin=args.local_drop_sha256,
                                           futu=args.futu_close, futu_history=args.futu_close_history,
                                           hkex=args.hkex_announcements,
                                           hkex_issuers=tuple(args.hkex_issuer), hkex_max_documents=args.hkex_max_documents,
                                           admit=args.admit, materialize=args.materialize, prepare_d1=args.prepare_d1)
        except (EvidenceError, OSError, ValueError, TypeError, KeyError, WriterBusy) as exc:
            result = {"status": "CANNOT_CONFIRM", "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("drop_sha256") or result.get("admission") == "EXISTING_VERIFIED" else 2
    if args.cmd in {"materialize-native-workbench", "materialize-native-market-context"}:
        from v4_core.runner.native_capture_scope import require_capture_home
        from v4_core.runner.native_market_context import materialize_market_context
        from v4_core.runner.native_workbench import materialize_workbench

        try:
            home = require_capture_home(args.home, args.date)
            cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
            materialize = materialize_market_context if args.cmd == "materialize-native-market-context" else materialize_workbench
            result = materialize(cfg, args.date, args.input_sha256)
        except (EvidenceError, OSError, ValueError, TypeError, KeyError, WriterBusy) as exc:
            result = {"status": "CANNOT_CONFIRM", "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["status"] == "READY" else 2
    if args.cmd == "backfill-native":
        from v4_core.runner.native_capture import replay_native_inputs
        from v4_core.runner.native_capture_scope import require_capture_home
        from v4_core.runner.workflow_owner import _INGRESS_ROLES

        try:
            home = require_capture_home(args.home, args.date, roles=_INGRESS_ROLES)
            cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
            result = replay_native_inputs(cfg, args.date, executed_at=datetime.now(BEIJING),
                                          roles=frozenset(args.role) if args.role else None)
        except (EvidenceError, OSError, ValueError, TypeError, KeyError, WriterBusy) as exc:
            result = {"status": "CANNOT_CONFIRM", "reason": str(exc), "execution_mode": "BACKFILL"}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["status"] in {"READY", "PARTIAL"} else 2
    if args.cmd == "admit-native-inputs":
        from v4_core.runner.native_capture_scope import require_capture_home
        from v4_core.runner.workflow_owner import _INGRESS_ROLES, WorkflowOwner

        try:
            home = require_capture_home(args.home, args.date, roles=_INGRESS_ROLES)
            cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
            now = datetime.now(BEIJING)
            asof = datetime.fromisoformat(args.as_of) if args.as_of else now
            if asof.tzinfo is None or asof > now:
                raise ValueError("NATIVE_WORKFLOW_DROP_ASOF_INVALID")
            receipt = WorkflowOwner(cfg).admit_input_drop(
                args.date, args.drop_sha256, asof=asof,
            )
        except (EvidenceError, OSError, ValueError, WriterBusy) as exc:
            print(json.dumps({"status": "CANNOT_CONFIRM", "reason": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(receipt, ensure_ascii=False))
        return 0
    if args.cmd == "run-slot":
        cfg = V4Config.from_env(args.home)
        if args.native_capture_pin and (not args.scheduled or not cfg.native_workflows):
            p_slot.error("--native-capture-pin requires the isolated native schedule")
        if args.resume_window and not args.scheduled:
            p_slot.error("--resume-window requires --scheduled")
        if args.backfill_early_window:
            if not args.date or args.allow_unit_factors:
                p_slot.error("--backfill-early-window requires an exact date and bound isolated inputs")
            result = run_early_backfill(
                cfg, args.date, args.backfill_early_window, observed=datetime.now(BEIJING),
                stage_root=args.stage_owner_root or _environment_path("V4_STAGE_OWNER_ROOT"),
                owner_root=args.v35_owner_root or _environment_path("V4_V35_OWNER_ROOT"),
                expected_commit=os.environ.get("V4_CANDIDATE_COMMIT_SHA"),
                expected_release=os.environ.get("V4_RELEASE_MANIFEST_SHA256"),
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.scheduled:
            if args.date or args.allow_unit_factors:
                p_slot.error("--scheduled uses the current Beijing date and authoritative factors")
            result = run_scheduled_window(
                cfg, datetime.now(BEIJING),
                tdx_dir=Path(args.tdx_dir) if args.tdx_dir else None,
                bars_json=Path(args.bars_json) if args.bars_json else None,
                factors_json=Path(args.factors_json) if args.factors_json else None,
                hk_bars_json=Path(args.hk_bars_json) if args.hk_bars_json else None,
                selections_json=Path(args.selections_json) if args.selections_json else None,
                evidence_dir=args.evidence_dir, stage_owner_root=args.stage_owner_root,
                v35_owner_root=args.v35_owner_root, a_calendar=args.a_calendar,
                a_calendar_sha256=args.a_calendar_sha256,
                completion_clock=lambda: datetime.now(BEIJING),
                wait_for_deadlines=True, resume_window=args.resume_window, native_capture_pin=args.native_capture_pin,
                _scheduled_cli=True,
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0
        date = args.date or datetime.now(BEIJING).date().isoformat()
        with writer_lease(cfg.data_dir, cfg.logs_dir, f"{date}/{args.slot}") as lease:
            if args.selections_json:
                raw = json.loads(Path(args.selections_json).read_text(encoding="utf-8"))
                V4Store(cfg.db_path).upsert_workbench_selections(_load_selections_payload(date, raw))
            target_slots = list(SIX_SLOT_DEFS.keys()) if args.slot == "all" else [args.slot]
            results = {}
            for sid in target_slots:
                results[sid] = run_slot(
                    cfg,
                    date,
                    sid,
                    lease=lease,
                    tdx_dir=Path(args.tdx_dir) if args.tdx_dir else None,
                    bars_json=Path(args.bars_json) if args.bars_json else None,
                    factors_json=Path(args.factors_json) if args.factors_json else None,
                    hk_bars_json=Path(args.hk_bars_json) if args.hk_bars_json else None,
                    allow_unit_factors=args.allow_unit_factors,
                )
        print(json.dumps(results, ensure_ascii=False))
        return 0
    if args.cmd == "cleanup":
        cfg = V4Config.from_env(args.home)
        removed = V4Store.prune_old_logs(cfg.logs_dir, keep_days=args.days)
        print(json.dumps({"removed_logs": removed}))
        return 0
    if args.cmd == "gen-plist":
        if args.role == "api":
            data = generate_single_plist(Path(args.app_root), args.python)
        else:
            data = generate_daily_scheduler_plist(
                Path(args.app_root), args.python, tdx_dir=Path(args.tdx_dir) if args.tdx_dir else None,
                factors_json=args.factors_json, selections_json=args.selections_json, hk_bars_json=args.hk_bars_json,
                evidence_dir=args.evidence_dir, stage_owner_root=args.stage_owner_root,
                v35_owner_root=args.v35_owner_root, a_calendar=args.a_calendar,
                a_calendar_sha256=args.a_calendar_sha256,
            )
        sys.stdout.buffer.write(data)
        return 0
    if args.cmd == "serve":
        import uvicorn
        from v4_core.api.app import create_app

        try:
            cfg = V4Config.from_env(args.home, api_port=args.port)
        except ValueError as exc:
            parser.error(str(exc))
        if args.port is None and cfg.api_port == 8873:
            parser.error("Implicit bind on reserved port 8873 is blocked; set a different V4_API_PORT or pass --port explicitly")
        uvicorn.run(create_app(cfg), host=cfg.api_host, port=cfg.api_port)
        return 0
    return 1
