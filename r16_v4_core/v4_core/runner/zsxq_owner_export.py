"""Translate committed OAuth-owner output to the existing native research intake."""
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import file_digest, sha256
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat

from v4_core.composite_manifest import PublicationUnavailable
from v4_core.config import V4Config, assert_disk_space
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workbench import KIND as WORKBENCH_KIND, SLOT as WORKBENCH_SLOT
from v4_core.contracts.workflows import HOURLY_RESEARCH_SLOTS, SAFE, SHA256, ZONE, aware_timestamp, timestamp
from v4_core.publications import NativePublications
from v4_core.runner.native_capture import (
    MEMBER_LIMIT, REAL_CAPTURE, STAGING_SCHEMA, ZSXQ_CAPTURE_OWNER, _object, _read_local,
    role_cutoff, validate_capture_member, window_staged_pin,
)
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.state import WriterBusy, json_bytes, publish_bytes, writer_lease

GROUPS = frozenset({"15555851111822", "51111814525844"})
OWNER_SLOTS = frozenset({"0830", *(f"{hour:02d}00" for hour in range(9, 24))})
KNOWN_BINARY_SHA256 = "86cd3cb3d3517f8b9ea43d3e5a4d241e69962f3a6f259b72c4c2e96fb774819d"
KNOWN_BINARY_VERSION = "0.4.9"
OWNER_MODE = "official_oauth_cli_paginated"
TOPIC_ID = re.compile(r"[0-9]{5,30}\Z")
MAX_PAGES_PER_GROUP = 20
MAX_ROWS = len(GROUPS) * MAX_PAGES_PER_GROUP * 30
A_SYMBOL = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
A_MASTER_SUFFIX = f"/{WORKBENCH_KIND}/{WORKBENCH_SLOT}"
MAX_MASTER_HISTORY_COMMITS = 512
_QUALIFIED_CODE = r"[0-9]{6}\.(?:SH|SZ|BJ)"
_PAIRED_CODE = r"[0-9]{6}(?:\.(?:SH|SZ|BJ))?"
_CODE_END = r"(?![0-9A-Za-z]|\.[0-9A-Za-z])"
_BODY_STOCK_CLAIM = re.compile(
    rf"[（(][ \t]*(?P<parenthesized>{_PAIRED_CODE})[ \t]*[）)]"
    rf"|[:：][ \t]*(?P<colon>{_PAIRED_CODE}){_CODE_END}"
    rf"|(?<![0-9A-Za-z])(?P<qualified>{_QUALIFIED_CODE}){_CODE_END}", re.IGNORECASE,
)


@dataclass(frozen=True)
class OwnerFile:
    raw: bytes
    sha256: str
    available_at: datetime


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read_owner(root: Path, relative: Path) -> OwnerFile:
    """Return one stable regular file below the existing owner root, without a lock or a fallback."""
    if relative.is_absolute() or ".." in relative.parts or not root.is_absolute() or root.resolve() != root:
        raise ValueError("ZSXQ_OWNER_READ_SCOPE")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    opened = [os.open(root, flags)]
    try:
        for component in relative.parts[:-1]:
            opened.append(os.open(component, flags, dir_fd=opened[-1]))
        fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=opened[-1])
        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(handle.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_size > MEMBER_LIMIT
                    or before.st_uid != os.getuid() or before.st_mode & 0o022):
                raise ValueError("ZSXQ_OWNER_MEMBER_UNTRUSTED")
            raw = handle.read(MEMBER_LIMIT + 1)
            after = os.fstat(handle.fileno())
        current = os.stat(relative.name, dir_fd=opened[-1], follow_symlinks=False)
        if len(raw) != before.st_size or _stamp(before) != _stamp(after) or _stamp(after) != _stamp(current):
            raise ValueError("ZSXQ_OWNER_MEMBER_CHANGED")
        available = max(before.st_mtime, getattr(before, "st_birthtime", before.st_ctime))
        return OwnerFile(raw, sha256(raw).hexdigest(), datetime.fromtimestamp(available, ZONE))
    finally:
        for fd in reversed(opened):
            os.close(fd)


def _safe(payload: dict) -> bool:
    return all(payload.get(key) is value for key, value in SAFE.items())


def _count(value, limit):
    if type(value) is not int or not 0 <= value <= limit:
        raise ValueError("ZSXQ_OWNER_COUNT_INVALID")
    return value


def _group_evidence(fetch):
    groups = fetch.get("groups")
    if not isinstance(groups, list) or len(groups) != len(GROUPS):
        raise ValueError("ZSXQ_OWNER_GROUP_SCOPE")
    evidence = {}
    for group in groups:
        if not isinstance(group, dict) or group.get("group_id") not in GROUPS:
            raise ValueError("ZSXQ_OWNER_GROUP_SCOPE")
        group_id = group["group_id"]
        name = group.get("group_name")
        if group_id in evidence or not isinstance(name, str) or not 1 <= len(name) <= 80:
            raise ValueError("ZSXQ_OWNER_GROUP_SCOPE")
        if type(group.get("source_has_more")) is not bool or type(group.get("reached_since")) is not bool:
            raise ValueError("ZSXQ_OWNER_GROUP_PAGINATION_UNVERIFIED")
        pages = _count(group.get("page_count"), MAX_PAGES_PER_GROUP)
        if not pages:
            raise ValueError("ZSXQ_OWNER_GROUP_PAGINATION_UNVERIFIED")
        evidence[group_id] = {
            "source_name": name, "completed_pages": pages,
            "topic_count": _count(group.get("deduped_count"), pages * 30),
            "source_has_more": group["source_has_more"], "reached_since": group["reached_since"],
        }
    return evidence


def _parent_telemetry(fetch, groups, *, fetched, observed, pages):
    telemetry = fetch.get("provider_parent_telemetry")
    if telemetry is None:
        return {}
    if (not isinstance(telemetry, dict) or telemetry.get("schema") != "v4.zsxq_owner_parent_telemetry.v1"
            or telemetry.get("method") != "group +topics" or not _safe(telemetry)):
        raise ValueError("ZSXQ_OWNER_PARENT_TELEMETRY_UNBOUND")
    scope = telemetry.get("observation_scope")
    if scope == "CONTROLLED_RUNNER":
        return {"provider_parent_telemetry_status": "CONTROLLED_ONLY"}
    attempts, dependencies = telemetry.get("attempts"), telemetry.get("linked_dependencies")
    executable = telemetry.get("executable_sha256")
    unknown = ("descendant_exec_attempts", "internal_http_requests", "internal_network_attempts",
               "internal_futu_history_calls")
    if (scope != "PARENT_PROCESS_ATTEMPTS" or not isinstance(attempts, list) or len(attempts) != pages
            or not isinstance(dependencies, list) or len(dependencies) > 64
            or (executable is not None and not isinstance(executable, str))
            or (executable is not None and not re.fullmatch(r"[a-f0-9]{64}", executable))
            or telemetry.get("whole_tree_coverage") != "UNKNOWN" or any(telemetry.get(key) is not None for key in unknown)
            or _count(telemetry.get("attempted_page_calls"), pages) != pages
            or _count(telemetry.get("completed_page_calls"), pages) != pages
            or _count(telemetry.get("failed_page_calls"), pages) != 0
            or _count(telemetry.get("parent_retry_calls"), pages) != 0
            or _count(telemetry.get("owner_pid"), 2**31 - 1) == 0):
        raise ValueError("ZSXQ_OWNER_PARENT_TELEMETRY_UNBOUND")
    ordinals = ((g, p) for g, group in enumerate(groups.values(), start=1)
                for p in range(1, group["completed_pages"] + 1))
    last, stable, pids = fetched, True, []
    for (group, page), attempt in zip(ordinals, attempts, strict=True):
        if (not isinstance(attempt, dict) or attempt.get("group_ordinal") != group
                or attempt.get("page_ordinal") != page or attempt.get("outcome") != "PAGE_COMPLETED"
                or attempt.get("process_reaped") is not True or type(attempt.get("returncode")) is not int
                or attempt["returncode"] != 0 or not (pid := _count(attempt.get("pid"), 2**31 - 1))):
            raise ValueError("ZSXQ_OWNER_PARENT_PAGE_TELEMETRY_UNBOUND")
        started, completed = (aware_timestamp(attempt[key]) for key in ("started_at", "completed_at"))
        if not last <= started <= completed <= observed:
            raise ValueError("ZSXQ_OWNER_PARENT_PAGE_CLOCK_UNBOUND")
        last = completed
        stable &= attempt.get("launch_identity_stable") is True
        pids.append(pid)
    links = []
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            raise ValueError("ZSXQ_OWNER_PARENT_DYLIB_TELEMETRY_INVALID")
        name, digest = dependency.get("install_name"), dependency.get("sha256")
        if (not isinstance(name, str) or not re.fullmatch(r"(?:/|@[a-z_]+/)[a-zA-Z0-9_/.-]{1,250}", name)
                or (digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)))):
            raise ValueError("ZSXQ_OWNER_PARENT_DYLIB_TELEMETRY_INVALID")
        links.append({"install_name": name, "sha256": digest})
    return {"provider_parent_telemetry_status": "PARENT_PROCESS_ATTEMPTS_VERIFIED",
            "provider_attempted_calls": pages, "provider_parent_failures": 0, "provider_parent_retries": 0,
            "provider_direct_child_starts": pages, "provider_direct_child_pids": pids,
            "provider_executable_at_receipt_verified": stable and executable == KNOWN_BINARY_SHA256,
            "provider_reported_executable_sha256": executable, "provider_reported_static_dependencies": links}


def _load(root: Path, day: str, slot: str, before: datetime):
    day = trade_date(day)
    if slot not in OWNER_SLOTS:
        raise ValueError("ZSXQ_OWNER_SLOT_INVALID")
    compact = day.replace("-", "")
    relative = Path("research_module/runtime_outputs/zsxq_hourly", compact, slot,
                    f"v35_zsxq_hourly_status_{compact}_{slot}.json")
    status_file = _read_owner(root, relative)
    status = _object(status_file.raw)
    run = status.get("latest_run_id")
    if (status.get("schema_version") != "v3_5.zsxq_hourly_delta.v1" or status.get("trade_date") != compact
            or status.get("slot") != slot or status.get("fetch_ok") is not True
            or status.get("source") != "zsxq" or status.get("write_policy") != "read_only" or not _safe(status)
            or status.get("status") not in {"READY", "READY_EMPTY", "PARTIAL"}
            or not isinstance(run, str) or not re.fullmatch(f"{compact}_{slot}00_[0-9]{{12}}", run)):
        raise ValueError("ZSXQ_OWNER_STATUS_BINDING_INVALID")
    owner_start = role_cutoff(day, f"research/{slot}")
    fetched = timestamp(status["fetched_at"], day)
    cutoff = timestamp(status["source_cutoff"], day)
    floor = aware_timestamp(status["source_since"])
    if not floor <= cutoff == owner_start + timedelta(seconds=59) or not owner_start <= fetched <= before:
        raise ValueError("ZSXQ_OWNER_TIME_BINDING_INVALID")
    directory = Path("external_sources/zsxq_hourly", run)
    result = directory / "zsxq_recent_topics_fetch_result.json"
    topics_path = directory / "zsxq_recent_topics.json"
    paths = status.get("paths")
    if not isinstance(paths, dict) or any(paths.get(key) != str(root / expected)
            for key, expected in (("fetch_result", result), ("recent_topics", topics_path))):
        raise ValueError("ZSXQ_OWNER_STATUS_PATH_MISMATCH")
    fetch_file, topics_file = _read_owner(root, result), _read_owner(root, topics_path)
    verified_after = _read_owner(root, relative)
    if verified_after.sha256 != status_file.sha256 or verified_after.available_at != status_file.available_at:
        raise ValueError("ZSXQ_OWNER_STATUS_CHANGED")
    observed = max(fetched, status_file.available_at, fetch_file.available_at, topics_file.available_at)
    timestamp(observed.isoformat(), day)
    if observed > before:
        raise ValueError("ZSXQ_OWNER_OUTPUT_NOT_YET_OBSERVED")
    fetch, recent = _object(fetch_file.raw), _object(topics_file.raw)
    if fetch.get("mode") != OWNER_MODE or fetch.get("ok") is not True or fetch.get("success") is not True or not _safe(fetch):
        raise ValueError("ZSXQ_OWNER_PROVIDER_IDENTITY_UNBOUND")
    groups = _group_evidence(fetch)
    rows = recent.get("topics_brief")
    topics = _count(status.get("topic_count"), MAX_ROWS)
    pages = _count(status.get("page_count"), MAX_PAGES_PER_GROUP * len(GROUPS))
    if (not isinstance(rows, list) or not topics == len(rows) == fetch.get("count") == recent.get("count")
            or not pages == fetch.get("page_count") == sum(group["completed_pages"] for group in groups.values())):
        raise ValueError("ZSXQ_OWNER_EVIDENCE_COUNTS_MISMATCH")
    delivered_groups = Counter()
    for row in rows:
        group = row.get("group") if isinstance(row, dict) else None
        if not isinstance(group, dict) or group.get("group_id") not in groups:
            raise ValueError("ZSXQ_OWNER_TOPIC_GROUP_UNBOUND")
        delivered_groups[group["group_id"]] += 1
    if any(delivered_groups[key] != value["topic_count"] for key, value in groups.items()):
        raise ValueError("ZSXQ_OWNER_TOPIC_GROUP_COUNTS_MISMATCH")
    truncated = any(g["source_has_more"] and not g["reached_since"] for g in groups.values())
    evidence = {
        "trade_date": day, "owner_slot": slot, "run_id": run, "owner_status": status["status"],
        "owner_fetched_at": fetched.isoformat(), "source_cutoff": cutoff.isoformat(), "observed_at": observed.isoformat(),
        "owner_status_sha256": status_file.sha256, "owner_fetch_result_sha256": fetch_file.sha256,
        "owner_topics_sha256": topics_file.sha256, "owner_topic_count": topics, "provider_groups": list(groups.values()),
        "provider_mode": OWNER_MODE, "provider_method": "group +topics",
        "provider_method_evidence": "EXISTING_OWNER_MODE_AND_COMPLETED_PAGE_RECEIPT",
        "provider_completed_page_calls": pages, "provider_attempted_calls": None,
        "provider_executable_at_receipt_verified": False, "provider_child_exec_attempts": None,
        "provider_internal_network_attempts": None, "provider_internal_futu_history_calls": None,
        "whole_tree_coverage": "UNKNOWN", "owner_pagination_partial": truncated,
        "exporter_provider_calls": 0, "exporter_child_process_calls": 0, "exporter_network_calls": 0,
        "RESEARCH_ONLY": True, **SAFE,
    }
    evidence.update(_parent_telemetry(fetch, groups, fetched=fetched, observed=observed, pages=pages))
    return rows, groups, evidence, cutoff, observed


def _installed_binary_identity() -> dict:
    executable = (Path.home() / "Documents/Codex/2026-08-13/v35-019ff682/shared-research-runtime/npm/node_modules"
                  / "@zsxq/cli-darwin-arm64/bin/zsxq-cli")
    if executable.resolve() != executable or not executable.is_file():
        raise ValueError("ZSXQ_OWNER_LOCAL_BINARY_UNBOUND")
    with executable.open("rb") as handle:
        if file_digest(handle, "sha256").hexdigest() != KNOWN_BINARY_SHA256:
            raise ValueError("ZSXQ_OWNER_LOCAL_BINARY_SHA_MISMATCH")
    return {"observed_installed_cli_sha256": KNOWN_BINARY_SHA256,
            "observed_cli_version_from_pinned_prior_probe": KNOWN_BINARY_VERSION}


def _native_rows(rows_list, groups, day, cutoff, observed):
    output, seen = [], set()
    for topic in rows_list:
        topic_id = str(topic.get("topic_id"))
        body = topic.get("content")
        if not TOPIC_ID.fullmatch(topic_id) or topic_id in seen or not isinstance(body, str) or not body.strip():
            continue
        created = aware_timestamp(topic.get("create_time"))
        if created.date().isoformat() != day or created > min(cutoff, observed):
            continue
        if topic.get("modify_time") and aware_timestamp(topic["modify_time"]) > observed:
            continue
        name = groups[topic["group"]["group_id"]]["source_name"]
        seen.add(topic_id)
        output.append({
            "source_type": "zsxq", "source_name": name, "raw_id": f"zsxq-{topic_id}",
            "title": str(topic.get("title") or body.strip().splitlines()[0])[:300], "raw_text": body[:5000],
            "published_at": created.isoformat(), "first_seen_at": observed.isoformat(), "crawl_time": observed.isoformat(),
            "url": f"https://wx.zsxq.com/dweb2/index/topic_detail/{topic_id}",
        })
    return output


def _publication_file_time(path: Path) -> datetime:
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("ZSXQ_MASTER_PUBLICATION_PATH_UNTRUSTED")
    return datetime.fromtimestamp(max(info.st_mtime, getattr(info, "st_birthtime", info.st_ctime)), ZONE)


class _StockMasterPinInvalid(PublicationUnavailable):
    pass


def _stock_master_at(publications: NativePublications, day: str, asof: datetime) -> tuple[dict, dict]:
    """Read names from the committed V4 A-share product available by this window."""
    manifests = publications.manifests
    head = manifests.active()
    if head is None:
        return {}, {}
    for snapshot in islice(manifests.history(head), MAX_MASTER_HISTORY_COMMITS):
        committed = _publication_file_time(manifests.directory / f"{snapshot.publication_id}.json")
        if committed <= asof:
            break
    else:
        return {}, {}
    previous = max((key.split("/", 1)[0] for key in snapshot.references
                    if key.endswith(A_MASTER_SUFFIX) and key.split("/", 1)[0] < day), default=None)
    for source_date in filter(None, (day, previous)):
        try:
            record = publications.read_pinned(snapshot, source_date, WORKBENCH_KIND, WORKBENCH_SLOT)
        except PublicationUnavailable as exc:
            if exc.args != ("NATIVE_COMPOSITE_PRODUCT_INVALID",):
                raise
            raise _StockMasterPinInvalid("NATIVE_ZSXQ_STOCK_MASTER_PIN_INVALID") from exc
        if record is None:
            continue
        payload = record["payload"]
        refs = payload.get("source_refs", {})
        master_sha = refs.get("security_master", {}).get("sha256")
        names = payload.get("security_names")
        if (payload.get("schema") != "v4.native_workbench_day.v1"
                or (source_date != day and payload.get("observation_date") != day)
                or not isinstance(master_sha, str) or not SHA256.fullmatch(master_sha)
                or not isinstance(names, dict) or not names
                or any(not A_SYMBOL.fullmatch(code) or not isinstance(name, str) or not name.strip()
                       for code, name in names.items())):
            continue
        publication_id = record["publication_id"]
        path = publications.root / "publications" / source_date / WORKBENCH_KIND / WORKBENCH_SLOT / f"{publication_id}.json"
        available = max(committed, _publication_file_time(path),
                        aware_timestamp(record.get("executed_at") or record["observed_at"]))
        if available > asof:
            continue
        return names, {
            "market": "A", "source_date": source_date, "publication_id": publication_id,
            "composite_publication_id": snapshot.publication_id, "security_master_sha256": master_sha,
            "available_at": available.isoformat(), "security_name_count": len(names),
            "scope": "V4_COMMITTED_WORKBENCH_A_SHARE_SECURITY_NAMES",
        }
    return {}, {}


def _stock_evidence(rows: list[dict], names: dict[str, str], master: dict, topics_sha: str) -> tuple[list[dict], dict]:
    if not names:
        return rows, {}
    counts = Counter(names.values())
    by_name = {name: code if counts[name] == 1 else None for code, name in names.items()}
    name_lengths = sorted({len(name) for name in by_name}, reverse=True)
    used_names = {}
    enriched = []
    for row in rows:
        text = row["raw_text"].strip()
        first_line, newline, remainder = text.partition("\n")
        title_normalized = re.sub(r"[^\w]+", "", row["title"]).casefold()
        heading = title_normalized and re.sub(r"[^\w]+", "", first_line).casefold().startswith(title_normalized)
        body = remainder if newline or heading else text
        receipts = {}
        for match in _BODY_STOCK_CLAIM.finditer(body):
            raw_code = match[match.lastgroup].upper()
            code = raw_code if "." in raw_code else None
            start = match.start()
            matched_name = None
            if match.lastgroup != "qualified":
                prefix = body[:start].rstrip(" \t")
                matched_name = next((prefix[-width:] for width in name_lengths
                                     if prefix[-width:] in by_name), None)
                if matched_name is not None:
                    identity = by_name[matched_name]
                    if identity is None or raw_code not in (identity, identity.split(".", 1)[0]):
                        continue
                    code = identity
                    start = len(prefix) - len(matched_name)
            if code in receipts or code not in names:
                continue
            excerpt = body[max(0, start - 45): match.end() + 75].strip()
            proof = {"raw_id": row["raw_id"], "topics_sha256": topics_sha,
                     "stock_master_publication_id": master["publication_id"], "stock_code": code,
                     "match": body[start:match.end()], "body_offset": start, "evidence_sentence": excerpt}
            receipts[code] = {**proof, "status": "VERIFIED", "receipt_sha256": sha256(json_bytes(proof)).hexdigest()}
            used_names[code] = names[code]
        enriched.append({
            **row, "require_verified_body_entity": True, "source_evidence_level": "L2_MEDIUM",
            "source_confidence": "MEDIUM", "source_entity_receipt": list(receipts.values()),
        })
    return enriched, used_names


def _next_role(slot: str) -> str | None:
    following = next((item for item in sorted(HOURLY_RESEARCH_SLOTS) if item > slot), None)
    return f"research/{following}" if following is not None else None


def scheduled_owner_slot(day: str, now: datetime) -> str | None:
    """Run at most one owner-receipt export per planned clock, with a wake limit."""
    day = trade_date(day)
    if now.date().isoformat() != day:
        return None
    for slot in sorted(OWNER_SLOTS):
        delay = now - role_cutoff(day, f"research/{slot}")
        if _next_role(slot) and timedelta(minutes=5) <= delay < timedelta(minutes=8):
            return slot
    return None


def export_owner(root: Path, day: str, slot: str, now: datetime, *, cfg: V4Config | None = None):
    """Observe real owner data. Optionally publish only for the next unexpired native slot."""
    now = aware_timestamp(now.isoformat())
    day = trade_date(day)
    rows, groups, evidence, cutoff, observed = _load(root, day, slot, now)
    evidence.update(_installed_binary_identity())
    converted = _native_rows(rows, groups, day, cutoff, observed)
    role = _next_role(slot)
    record = {**evidence, "next_role": role, "exact_day_bounded_rows": len(converted),
              "capture_performed": False, "status": "ARCHIVE_VERIFIED_NO_LIVE_PROMOTION"}
    if cfg is None:
        return record
    if role is None:
        return {**record, "status": "CANNOT_CONFIRM", "reason": "ZSXQ_NO_LATER_SAME_DAY_ROLE"}
    deadline = role_cutoff(day, role)
    if now.date().isoformat() != day or not deadline - timedelta(minutes=65) <= observed <= now < deadline:
        return {**record, "status": "CANNOT_CONFIRM", "reason": "ZSXQ_NATIVE_SLOT_OUTSIDE_FRESH_OWNER_WINDOW"}
    if not converted:
        return {**record, "status": "CANNOT_CONFIRM", "reason": "ZSXQ_OWNER_NO_EXACT_DAY_TOPICS"}
    require_capture_config(cfg, day, roles=frozenset({role}))
    gaps = []
    try:
        names, master = _stock_master_at(NativePublications(cfg.data_dir, cfg.logs_dir), day, now)
    except _StockMasterPinInvalid as exc:
        names, master = {}, {}
        gaps.append(str(exc))
        converted = [{**row, "require_verified_body_entity": True} for row in converted]
    converted, stocks = _stock_evidence(converted, names, master, evidence["owner_topics_sha256"])
    bound = max(observed, aware_timestamp(master["available_at"])) if master else observed
    if not master:
        gaps.append("NATIVE_ZSXQ_STOCK_MASTER_NOT_BOUND")
    elif not stocks:
        gaps.append("NATIVE_ZSXQ_BODY_STOCK_EVIDENCE_UNAVAILABLE")
    source = {
        "role": role, "trade_date": day, "capture_mode": REAL_CAPTURE, "status": "PARTIAL_WITH_ROWS",
        "observed_at": bound.isoformat(), "source_timestamp": bound.isoformat(), "source_rows": converted,
        "stock_master": stocks, "pool_rows": [], "upstream_evidence": {
            **evidence, "export_mode": "OWNER_OUTPUT_REUSE", "exact_day_bounded_rows": len(converted),
            "stock_master_binding": master or None, "stock_master_projected_count": len(stocks),
        },
        "cannot_confirm": gaps, "RESEARCH_ONLY": True, **SAFE,
    }
    validate_capture_member(source, day, role, now)
    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    staged = cfg.data_dir / "native_inputs" / day / "staged"
    raw = json_bytes(source)
    if len(raw) > MEMBER_LIMIT:
        raise ValueError("ZSXQ_NATIVE_MEMBER_TOO_LARGE")
    data_sha = sha256(raw).hexdigest()
    index = json_bytes({
        "schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE, "capture_owner": ZSXQ_CAPTURE_OWNER,
        "sources": {role: {"path": f"{data_sha}.json", "sha256": data_sha}}, **SAFE,
    })
    pin = sha256(index).hexdigest()
    with writer_lease(staged, cfg.logs_dir, f"native-zsxq-owner-export-{day}-{slot}"):
        if window_staged_pin(cfg, deadline, roles=frozenset({role}), exclude=pin) is not None:
            return {**record, "status": "CANNOT_CONFIRM", "reason": "ZSXQ_NATIVE_SLOT_ALREADY_BOUND"}
        for digest, content in ((data_sha, raw), (pin, index)):
            target = staged / f"{digest}.json"
            if target.exists():
                _read_local(staged, target.name, digest)
            else:
                publish_bytes(target, content)
    return {**record, "status": "STAGED_EXISTING_OWNER_CAPTURE", "stage_manifest_sha256": pin, "source_sha256": data_sha,
            "stock_master_binding": master or None, "stock_master_projected_count": len(stocks),
            "cannot_confirm": gaps}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--owner-slot", choices=sorted(OWNER_SLOTS), help="read one bounded owner receipt")
    mode.add_argument("--scheduled", action="store_true", help="prepare the next role from its clock-matched owner")
    parser.add_argument("--stage-home", type=Path)
    args = parser.parse_args()
    now = datetime.now(ZONE)
    if args.scheduled and not args.stage_home:
        parser.error("--scheduled requires an admitted --stage-home")
    # The owner process is separate from the sealed web/scheduler. It has no
    # ability to invoke the OAuth CLI or pass its credential environment.
    root = Path.home() / "Library/Application Support/com.lexi.v35.local/state/data"
    try:
        slot = scheduled_owner_slot(args.date, now) if args.scheduled else args.owner_slot
        if slot is None:
            result = {"status": "NOT_RUN", "reason": "ZSXQ_OWNER_EXPORT_OUTSIDE_EXACT_CLOCK", **SAFE}
        else:
            cfg = V4Config.from_env(args.stage_home, api_port=18874,
                                    enable_native_workflows=True) if args.stage_home else None
            result = export_owner(root, args.date, slot, now, cfg=cfg)
    except (OSError, ValueError, KeyError, TypeError, WriterBusy) as error:
        code = str(error) if isinstance(error, ValueError) and str(error).startswith("ZSXQ_") else type(error).__name__
        result = {"status": "CANNOT_CONFIRM", "reason": code, "capture_performed": False,
                  "whole_tree_coverage": "UNKNOWN", **SAFE}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
