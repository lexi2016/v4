"""Collect bounded, paginated ZSXQ deltas into V3.5-owned hourly storage.

The official OAuth CLI is read-only.  Shared research source code remains
untouched; this adapter only reuses its deterministic topic analyser against a
V3.5-owned, point-in-time filtered topic set.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import struct
import subprocess
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4
from zoneinfo import ZoneInfo

from infrastructure.data_store import NativeDataStore
from infrastructure.isolated_package_loader import load_isolated_package_module
from infrastructure.owned_path import resolve_owned_path
from infrastructure.zsxq_pdf_ingestion import (
    process_next_pdf_task,
    process_pdf_batch,
    process_pdf_continuation,
    recover_one_pdf,
)
from infrastructure.zsxq_pdf_local import submit_local_pdf_batch


SHANGHAI = ZoneInfo("Asia/Shanghai")
DEFAULT_GROUPS = (
    ("15555851111822", "小牛研报纪要"),
    ("51111814525844", "乐晴行业观察"),
)
DEFAULT_CLI = Path(
    "/Users/lexi/Documents/Codex/2026-08-13/v35-019ff682/"
    "shared-research-runtime/npm/node_modules/.bin/zsxq-cli"
)
DEFAULT_REFETCH_ROOT = Path(
    __file__
).resolve().parents[1] / "upstreams"
DEFAULT_SELECTOR_PANEL = Path(
    "/Users/lexi/Library/Application Support/com.lexi.research.shared/"
    "security/a_share_security_master_latest.parquet"
)
SAFETY = {
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}
Runner = Callable[..., subprocess.CompletedProcess[str]]
Analyzer = Callable[[dict[str, Any], Path, Path], dict[str, Any]]
_PROVIDER_TELEMETRY_SCHEMA = "v4.zsxq_owner_parent_telemetry.v1"
_MACHO_DYLIB_COMMANDS = {0xC, 0x18, 0x1F, 0x20, 0x23}


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _identity_matches(path, marker) -> bool:
    try:
        return _fingerprint(path.stat()) == marker
    except OSError:
        return False


def _macho_link_names(stream) -> list[str] | None:
    header = stream.read(32)
    if len(header) != 32 or header[:4] != b"\xcf\xfa\xed\xfe":
        return None
    commands, size = struct.unpack_from("<II", header, 16)
    if commands > 1_024 or size > 128 * 1024:
        return None
    data = stream.read(size)
    if len(data) != size:
        return None
    names, offset = [], 0
    for _ in range(commands):
        if offset + 8 > size:
            return None
        command, length = struct.unpack_from("<II", data, offset)
        if length < 8 or offset + length > size:
            return None
        if (command & 0x7fffffff) in _MACHO_DYLIB_COMMANDS:
            name_at = struct.unpack_from("<I", data, offset + 8)[0] if length >= 24 else length
            if not 24 <= name_at < length:
                return None
            name, nul, _ = data[offset + name_at:offset + length].partition(b"\0")
            if not name or not nul:
                return None
            names.append(name.decode("utf-8", errors="strict"))
        offset += length
    return sorted(set(names)) if offset == size else None


def _file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > 64 * 1024 * 1024:
            raise ValueError("ZSXQ_EXECUTABLE_HASH_SCOPE")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if _fingerprint(os.fstat(stream.fileno())) != _fingerprint(before):
            raise ValueError("ZSXQ_EXECUTABLE_CHANGED_DURING_HASH")
    return digest


def _provider_observation(cli, runner):
    scoped = runner is None
    executable, digest, names, marker = Path(cli), None, None, None
    if scoped:
        try:
            resolved = executable.resolve(strict=True)
            preimage = _fingerprint(resolved.stat())
            digest = _file_hash(resolved)
            with resolved.open("rb") as stream:
                names = _macho_link_names(stream)
            if _fingerprint(resolved.stat()) != preimage:
                raise ValueError("ZSXQ_EXECUTABLE_CHANGED_DURING_HASH")
            executable, marker = resolved, preimage
        except (OSError, ValueError):
            digest, names = None, None
    dependencies = []
    for name in names or ():
        path, linked_sha = Path(name), None
        if path.is_relative_to("/usr/lib") or path.is_relative_to("/System/Library"):
            try:
                linked_sha = _file_hash(path.resolve(strict=True))
            except (OSError, ValueError):
                pass
        dependencies.append({"install_name": name, "sha256": linked_sha,
                             "identity": "STATIC_FILE_SHA256" if linked_sha else "UNAVAILABLE_SYSTEM_IMAGE"})
    telemetry = {"schema": _PROVIDER_TELEMETRY_SCHEMA, "method": "group +topics",
        "observation_scope": "PARENT_PROCESS_ATTEMPTS" if scoped else "CONTROLLED_RUNNER",
        "owner_pid": os.getpid() if scoped else None,
        "executable_sha256": digest, "linked_dependencies": dependencies,
        "dependency_scope": "MACHO_STATIC_LOAD_COMMANDS" if names is not None else "UNKNOWN",
        "attempted_page_calls": 0, "completed_page_calls": 0, "failed_page_calls": 0,
        "parent_retry_calls": 0, "attempts": [], "whole_tree_coverage": "UNKNOWN",
        "descendant_exec_attempts": None, "internal_http_requests": None,
        "internal_network_attempts": None, "internal_futu_history_calls": None, **SAFETY}
    return executable, marker, telemetry


def _observed_cli_page(command, *, timeout, capture_output, check, **options):
    if not capture_output or check:
        raise ValueError("ZSXQ_CLI_PAGE_OPTIONS_UNBOUND")
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
    try:
        stdout, stderr = child.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        try:
            child.kill()
            child.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        error.pid, error.reaped = child.pid, child.returncode is not None
        raise
    finally:
        child.stdout.close()
        child.stderr.close()
    result = subprocess.CompletedProcess(command, child.returncode, stdout, stderr)
    result.pid, result.reaped = child.pid, True
    return result


def _read_provider_page(command, runner, telemetry, marker, group_number, page_number):
    observed = telemetry["observation_scope"] == "PARENT_PROCESS_ATTEMPTS"
    start = monotonic()
    attempt = {"group_ordinal": group_number, "page_ordinal": page_number,
               "started_at": datetime.now(SHANGHAI).isoformat(),
               "pid": None, "process_reaped": None, "returncode": None, "outcome": "PROCESS_START_FAILED",
               "launch_identity_stable": None}
    telemetry["attempted_page_calls"] += 1
    telemetry["attempts"].append(attempt)
    executable = Path(command[0])
    try:
        if marker is not None and not _identity_matches(executable, marker):
            attempt["outcome"] = "EXECUTABLE_IDENTITY_CHANGED"
            raise ValueError("ZSXQ_CLI_EXECUTABLE_IDENTITY_CHANGED")
        completed = runner(command, timeout=30, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", check=False, shell=False)
        attempt["returncode"] = completed.returncode
        if observed:
            attempt["pid"], attempt["process_reaped"] = completed.pid, completed.reaped
        if completed.returncode != 0:
            attempt["outcome"] = "NONZERO_EXIT"
            raise RuntimeError(f"ZSXQ_CLI_GROUP_FAILED:{group_number}:exit={completed.returncode}")
        try:
            payload = json.loads((completed.stdout or "").lstrip("\ufeff"))
        except json.JSONDecodeError as error:
            attempt["outcome"] = "INVALID_JSON"
            raise RuntimeError(f"ZSXQ_CLI_JSON_INVALID:{group_number}") from error
        rows = (payload.get("topics_brief") or payload.get("topics") or []) if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            attempt["outcome"] = "INVALID_ROWS"
            raise RuntimeError(f"ZSXQ_CLI_ROWS_INVALID:{group_number}")
        if marker is not None:
            attempt["launch_identity_stable"] = _identity_matches(executable, marker)
            if not attempt["launch_identity_stable"]:
                attempt["outcome"] = "EXECUTABLE_IDENTITY_CHANGED"
                raise ValueError("ZSXQ_CLI_EXECUTABLE_IDENTITY_CHANGED")
        attempt["outcome"] = "PAGE_COMPLETED"
        return payload, rows
    except subprocess.TimeoutExpired as error:
        attempt["outcome"] = "TIMEOUT"
        if observed:
            attempt["pid"], attempt["process_reaped"] = getattr(error, "pid", None), getattr(error, "reaped", None)
        raise
    finally:
        if marker is not None and attempt["pid"] is not None and attempt["launch_identity_stable"] is None:
            attempt["launch_identity_stable"] = _identity_matches(executable, marker)
        attempt["completed_at"] = datetime.now(SHANGHAI).isoformat()
        attempt["duration_ms"] = max(0, round((monotonic() - start) * 1_000))
        outcome = "completed_page_calls" if attempt["outcome"] == "PAGE_COMPLETED" else "failed_page_calls"
        telemetry[outcome] += 1


def _parse_time(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=SHANGHAI)
    return parsed.astimezone(SHANGHAI)


def _topic_key(group_id: str, row: Mapping[str, Any]) -> str:
    topic_id = str(row.get("topic_id") or row.get("id") or "").strip()
    if topic_id:
        return f"{group_id}:{topic_id}"
    body = json.dumps(dict(row), ensure_ascii=False, sort_keys=True)
    return f"{group_id}:sha256:{hashlib.sha256(body.encode('utf-8')).hexdigest()}"


def collect_paginated_topics(
    *,
    cli: Path,
    groups: Iterable[tuple[str, str]],
    as_of: datetime,
    since: datetime,
    page_limit: int = 30,
    max_pages: int = 20,
    process_runner: Runner | None = None,
    provider_telemetry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if as_of.tzinfo is None or since.tzinfo is None:
        raise ValueError("ZSXQ pagination boundaries must be timezone-aware")
    if since > as_of:
        raise ValueError("ZSXQ pagination lower boundary exceeds cutoff")
    limit = max(1, min(30, int(page_limit)))
    page_cap = max(1, int(max_pages))
    executable, marker, observation = _provider_observation(cli, process_runner)
    if provider_telemetry is not None:
        provider_telemetry.update(observation)
        observation = provider_telemetry
    runner = _observed_cli_page if process_runner is None else process_runner
    collected: dict[str, dict[str, Any]] = {}
    group_results: list[dict[str, Any]] = []
    bounded_has_more = False
    total_pages = 0
    for group_number, (group_id, group_name) in enumerate(groups, start=1):
        cursor = ""
        pages = 0
        group_keys: set[str] = set()
        source_has_more = False
        reached_since = False
        while pages < page_cap:
            command = [
                str(executable),
                "group",
                "+topics",
                "--group-id",
                group_id,
                "--limit",
                str(limit),
                "--json",
            ]
            if cursor:
                command.extend(["--end-time", cursor])
            payload, rows = _read_provider_page(command, runner, observation, marker, group_number, pages + 1)
            pages += 1
            total_pages += 1
            page_times: list[tuple[datetime, str]] = []
            before_count = len(group_keys)
            for raw in rows:
                if not isinstance(raw, Mapping):
                    continue
                row = dict(raw)
                raw_time = str(row.get("create_time") or "")
                created_at = _parse_time(raw_time)
                if created_at is None:
                    continue
                page_times.append((created_at, raw_time))
                if created_at > as_of:
                    continue
                if created_at < since:
                    reached_since = True
                    continue
                key = _topic_key(group_id, row)
                if key in collected:
                    continue
                row["group"] = {"group_id": group_id, "name": group_name}
                collected[key] = row
                group_keys.add(key)
            source_has_more = bool(payload.get("has_more"))
            if not rows or not source_has_more or reached_since:
                break
            if not page_times:
                break
            next_cursor = min(page_times, key=lambda item: item[0])[1]
            if not next_cursor or next_cursor == cursor:
                break
            if len(group_keys) == before_count and cursor:
                break
            cursor = next_cursor
        if source_has_more and not reached_since and pages >= page_cap:
            bounded_has_more = True
        group_results.append(
            {
                "group_id": group_id,
                "group_name": group_name,
                "page_count": pages,
                "deduped_count": len(group_keys),
                "source_has_more": source_has_more,
                "reached_since": reached_since,
            }
        )
    topics = sorted(
        collected.values(),
        key=lambda row: str(row.get("create_time") or ""),
        reverse=True,
    )
    return {
        "topics": topics,
        "group_results": group_results,
        "page_count": total_pages,
        "bounded_has_more": bounded_has_more,
        "provider_parent_telemetry": observation,
    }


def _default_analyzer(
    recent: dict[str, Any], selector_panel: Path, refetch_root: Path
) -> dict[str, Any]:
    root = Path(refetch_root).resolve()
    expected_root = Path(__file__).resolve().parents[1] / "upstreams"
    if root != expected_root:
        raise ValueError(
            "V4 analyzer root must be the canonical upstreams package"
        )
    v3 = load_isolated_package_module(
        root,
        package_directory="shared_research",
        module_leaf="v3_zsxq_adapter",
        namespace_prefix="v35_shared_research_adapter",
    )

    if not selector_panel.is_file():
        raise FileNotFoundError(f"Mac selector panel missing: {selector_panel}")
    with _selector_environment(selector_panel):
        return dict(v3.analyze_recent_topics(recent))


@contextmanager
def _selector_environment(selector_panel: Path):
    """Bind the analyzer to one explicit selector panel for this call."""

    key = "V3_SHARED_SELECTOR_PANEL"
    previous = os.environ.get(key)
    os.environ[key] = str(Path(selector_panel).expanduser().resolve())
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def _previous_success_time(data_root: Path, trade_date: str, slot: str) -> datetime | None:
    root = resolve_owned_path(
        data_root, f"research_module/runtime_outputs/zsxq_hourly/{trade_date}"
    )
    if not root.is_dir():
        return None
    candidates: list[datetime] = []
    for path in root.glob("*/v35_zsxq_*_status_*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        raw_slot = str(payload.get("slot") or path.parent.name)
        if not raw_slot.isdigit() or int(raw_slot) >= int(slot):
            continue
        if payload.get("fetch_ok") is not True:
            continue
        parsed = _parse_time(payload.get("fetched_at"))
        if parsed is not None:
            candidates.append(parsed)
    return max(candidates) if candidates else None


def materialize_zsxq_hourly_delta(
    *,
    data_root: Path,
    trade_date: str,
    slot: str,
    cli: Path = DEFAULT_CLI,
    selector_panel: Path = DEFAULT_SELECTOR_PANEL,
    refetch_root: Path = DEFAULT_REFETCH_ROOT,
    groups: Iterable[tuple[str, str]] = DEFAULT_GROUPS,
    page_limit: int = 30,
    max_pages: int = 20,
    lookback_days: int = 4,
    process_runner: Runner | None = None,
    analyzer: Analyzer | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    datetime.strptime(trade_date, "%Y%m%d")
    if slot != "0830" and slot not in tuple(f"{hour:02d}00" for hour in range(9, 24)):
        raise ValueError("ZSXQ delta slot must be 0830 or 0900 through 2300")
    status_relative = (
        f"research_module/runtime_outputs/zsxq_hourly/{trade_date}/{slot}/"
        f"v35_zsxq_hourly_status_{trade_date}_{slot}.json"
    )
    status_path = resolve_owned_path(data_root, status_relative)
    if status_path.is_file():
        existing = json.loads(status_path.read_text(encoding="utf-8"))
        if existing.get("fetch_ok") is True and existing.get("status") in {"READY", "READY_EMPTY"}:
            return {**existing, "reused": True}
    observed = now or datetime.now(SHANGHAI)
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=SHANGHAI)
    else:
        observed = observed.astimezone(SHANGHAI)
    as_of = datetime.strptime(trade_date + slot, "%Y%m%d%H%M").replace(
        tzinfo=SHANGHAI, second=59
    )
    floor = as_of - timedelta(days=max(1, int(lookback_days)))
    previous = _previous_success_time(Path(data_root), trade_date, slot)
    since = max(floor, previous) if previous is not None else floor
    run_id = observed.strftime(f"{trade_date}_{slot}00_%H%M%S%f")
    store = NativeDataStore(data_root)
    telemetry: dict[str, Any] = {}
    phase = "PAGE_COLLECTION"
    try:
        fetched = collect_paginated_topics(
            cli=Path(cli), groups=groups, as_of=as_of, since=since, page_limit=page_limit, max_pages=max_pages,
            process_runner=process_runner, provider_telemetry=telemetry,
        )
        phase = "ANALYZER"
        recent = {
            "success": bool(fetched["topics"]),
            "count": len(fetched["topics"]),
            "has_more": bool(fetched["bounded_has_more"]),
            "topics_brief": fetched["topics"],
        }
        summary = (analyzer or _default_analyzer)(recent, Path(selector_panel), Path(refetch_root))
    except Exception as error:
        if telemetry:
            relative = f"external_sources/zsxq_hourly_attempts/{run_id}-{uuid4().hex}.json"
            try:
                store._write(relative, {"trade_date": trade_date, "slot": slot, "run_id": run_id,
                    "phase": phase, "outcome": "FAILED", "error_type": type(error).__name__,
                    "provider_parent_telemetry": telemetry, **SAFETY})
            except OSError as write_error:
                error.add_note(f"ZSXQ_OWNER_TELEMETRY_WRITE_FAILED:{type(write_error).__name__}")
        raise
    output_relative = f"external_sources/zsxq_hourly/{run_id}"
    output_dir = resolve_owned_path(data_root, output_relative)
    output_dir.mkdir(parents=True, exist_ok=False)
    fetch_result = {
        "ok": True,
        "success": True,
        "mode": "official_oauth_cli_paginated",
        "count": len(fetched["topics"]),
        "page_count": fetched["page_count"],
        "groups": fetched["group_results"],
        "provider_parent_telemetry": telemetry,
        **SAFETY,
    }
    NativeDataStore(data_root)._write(
        f"{output_relative}/zsxq_recent_topics_fetch_result.json", fetch_result
    )
    NativeDataStore(data_root)._write(
        f"{output_relative}/zsxq_recent_topics.json", recent
    )
    summary_payload = {
        "ok": True,
        "action": "v35_paginated_hourly_delta",
        "mode": "recent_effective_supplement",
        "source_mode": "official_oauth_cli_paginated",
        "recent_fetch": fetch_result,
        **summary,
        **SAFETY,
    }
    NativeDataStore(data_root)._write(
        f"{output_relative}/zsxq_summary.json", summary_payload
    )
    cannot_confirm = (
        ["ZSXQ_PAGINATION_BOUNDED_HAS_MORE"]
        if fetched["bounded_has_more"]
        else []
    )
    status = "READY" if fetched["topics"] else "READY_EMPTY"
    payload = {
        "schema_version": "v3_5.zsxq_hourly_delta.v1",
        "trade_date": trade_date,
        "slot": slot,
        "window": f"PAGINATED_DELTA_AS_OF_{slot[:2]}:{slot[2:]}",
        "source": "zsxq",
        "source_label": "知识星球",
        "latest_run_id": run_id,
        "fetched_at": observed.isoformat(timespec="seconds"),
        "source_since": since.isoformat(timespec="seconds"),
        "source_cutoff": as_of.isoformat(timespec="seconds"),
        "status": status,
        "topic_count": len(fetched["topics"]),
        "effective_topic_count": int(summary.get("effective_topic_count") or 0),
        "page_count": int(fetched["page_count"]),
        "fetch_ok": True,
        "risk_boundary": "research-only official OAuth CLI; no push or trading",
        "write_policy": "read_only",
        "default_status": "RESEARCH_ONLY",
        "buy_gate_effect": "none",
        "live_order_effect": "none",
        "push_attempted": False,
        "paths": {
            "run_dir": output_relative,
            "fetch_result": str(output_dir / "zsxq_recent_topics_fetch_result.json"),
            "recent_topics": str(output_dir / "zsxq_recent_topics.json"),
            "summary": str(output_dir / "zsxq_summary.json"),
        },
        "cannot_confirm": cannot_confirm,
        "status_path": status_relative,
        "reused": False,
        **SAFETY,
    }
    store._write(status_relative, payload)
    store._write(
        "research_module/runtime_outputs/zsxq_hourly/latest_zsxq_hourly_status.json",
        payload,
    )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--date")
    parser.add_argument("--slot")
    parser.add_argument(
        "--pdf-only",
        action="store_true",
        help="Process PDFs from the exact existing hourly run without fetching topics.",
    )
    parser.add_argument(
        "--pdf-enqueue-only",
        action="store_true",
        help="Verify and enqueue PDFs from one completed hourly run without OCR work.",
    )
    parser.add_argument(
        "--pdf-queue-tick",
        action="store_true",
        help="Advance one already-enumerated PDF from the owned queue.",
    )
    parser.add_argument(
        "--pdf-local-batch",
        action="store_true",
        help="Hash and submit one explicit read-only local PDF batch; performs no extraction or model call.",
    )
    parser.add_argument(
        "--pdf-recover-one",
        action="store_true",
        help="Start one offline-authorized recovery for the exact exhausted document key.",
    )
    parser.add_argument(
        "--pdf-recovery-continue",
        action="store_true",
        help="Continue one safe checkpoint under its already-claimed authorization.",
    )
    parser.add_argument("--source-run-id", help="Exact latest_run_id from the existing hourly status.")
    parser.add_argument("--pdf-limit", type=int, default=1)
    parser.add_argument("--pdf-file-id", help="Process one attachment id from topics_brief.files.")
    parser.add_argument("--pdf-document-key", help="Full 64-character source-bound PDF document key.")
    parser.add_argument("--pdf-authorization-id", help="One-time recovery authorization ID.")
    parser.add_argument(
        "--pdf-local-root",
        type=Path,
        help="Explicit read-only local PDF directory for the existing queue tick.",
    )
    parser.add_argument("--pdf-local-canary-sha256", help="Optional exact SHA-256 to gate the first local batch item.")
    parser.add_argument("--pdf-classification-queue-root", type=Path, help="Explicit existing announcement/queue root for shared model serialization.")
    parser.add_argument("--pdf-time-budget-seconds", type=int, default=180)
    parser.add_argument("--cli", type=Path, default=DEFAULT_CLI)
    parser.add_argument("--selector-panel", type=Path, default=DEFAULT_SELECTOR_PANEL)
    parser.add_argument("--refetch-root", type=Path, default=DEFAULT_REFETCH_ROOT)
    parser.add_argument("--page-limit", type=int, default=30)
    parser.add_argument("--max-pages", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        if (args.pdf_document_key or args.pdf_authorization_id) and not (args.pdf_recover_one or args.pdf_recovery_continue):
            raise ValueError("PDF document key and authorization ID require an explicit recovery mode")
        if args.pdf_local_batch:
            if (
                args.pdf_only or args.pdf_enqueue_only or args.pdf_queue_tick or args.pdf_recover_one or args.pdf_recovery_continue
                or args.date or args.slot or args.source_run_id or args.pdf_file_id or args.pdf_document_key or args.pdf_authorization_id
                or not args.pdf_local_root or args.pdf_classification_queue_root
            ):
                raise ValueError("--pdf-local-batch requires only --data-root and --pdf-local-root, with optional canary SHA")
            result = submit_local_pdf_batch(args.data_root, args.pdf_local_root, canary_sha256=args.pdf_local_canary_sha256)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if args.pdf_local_canary_sha256:
            raise ValueError("--pdf-local-canary-sha256 requires --pdf-local-batch")
        if args.pdf_classification_queue_root and (not args.pdf_queue_tick or not args.pdf_local_root):
            raise ValueError("--pdf-classification-queue-root requires --pdf-queue-tick and --pdf-local-root")
        if args.pdf_recover_one or args.pdf_recovery_continue:
            if args.pdf_recover_one and args.pdf_recovery_continue:
                raise ValueError("choose only one PDF recovery mode")
            if (
                args.pdf_only
                or args.pdf_enqueue_only
                or args.pdf_queue_tick
                or args.slot
                or args.pdf_file_id
                or args.pdf_limit != 1
            ):
                raise ValueError("PDF recovery cannot be combined with queue or batch selection")
            if not args.date or not args.source_run_id or not args.pdf_document_key or not args.pdf_authorization_id:
                raise ValueError("PDF recovery requires date, source run ID, full document key, and authorization ID")
            result = recover_one_pdf(
                data_root=args.data_root,
                trade_date=args.date,
                source_run_id=args.source_run_id,
                document_key=args.pdf_document_key,
                authorization_id=args.pdf_authorization_id,
                cli=args.cli,
                time_budget_seconds=args.pdf_time_budget_seconds,
                continue_existing=args.pdf_recovery_continue,
            )
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if args.pdf_queue_tick:
            if args.pdf_only or args.pdf_enqueue_only or args.date or args.slot or args.source_run_id or args.pdf_file_id or args.pdf_document_key or args.pdf_authorization_id:
                raise ValueError("--pdf-queue-tick cannot be combined with a source run or other PDF mode")
            result = process_next_pdf_task(
                data_root=args.data_root,
                local_pdf_root=args.pdf_local_root,
                announcement_queue_root=args.pdf_classification_queue_root,
                cli=args.cli,
                time_budget_seconds=args.pdf_time_budget_seconds,
            )
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if args.pdf_local_root is not None or args.pdf_classification_queue_root is not None:
            raise ValueError("--pdf-local-root requires --pdf-queue-tick")
        if args.pdf_enqueue_only:
            if not args.date or not args.slot or not args.source_run_id or args.pdf_file_id:
                raise ValueError("--pdf-enqueue-only requires exact date, slot, and source run")
            result = process_pdf_batch(
                data_root=args.data_root,
                trade_date=args.date,
                slot=args.slot,
                source_run_id=args.source_run_id,
                cli=args.cli,
                limit=1,
                enqueue_only=True,
                time_budget_seconds=args.pdf_time_budget_seconds,
            )
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if args.pdf_only:
            if not args.date or not args.slot or not args.source_run_id:
                raise ValueError("--pdf-only requires --source-run-id")
            if args.pdf_file_id:
                result = process_pdf_batch(
                    data_root=args.data_root,
                    trade_date=args.date,
                    slot=args.slot,
                    source_run_id=args.source_run_id,
                    cli=args.cli,
                    limit=1,
                    file_id=args.pdf_file_id,
                    max_pages_per_document=1,
                    time_budget_seconds=args.pdf_time_budget_seconds,
                )
            else:
                result = process_pdf_continuation(
                    data_root=args.data_root,
                    trade_date=args.date,
                    slot=args.slot,
                    source_run_id=args.source_run_id,
                    cli=args.cli,
                    max_documents=args.pdf_limit,
                    time_budget_seconds=args.pdf_time_budget_seconds,
                )
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            # PDF work is supplemental. Valid pending/partial/failed states are
            # progress receipts and must not fail the main hourly research run.
            return 0
        if not args.date or not args.slot:
            raise ValueError("--date and --slot are required for hourly materialization")
        result = materialize_zsxq_hourly_delta(
            data_root=args.data_root,
            trade_date=args.date,
            slot=args.slot,
            cli=args.cli,
            selector_panel=args.selector_panel,
            refetch_root=args.refetch_root,
            page_limit=args.page_limit,
            max_pages=args.max_pages,
        )
    except Exception as error:
        print(json.dumps({"status": "CANNOT_CONFIRM", "reason": f"{type(error).__name__}: {error}", **SAFETY}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] in {"READY", "READY_EMPTY"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
