"""Serialize repair of each dated research-panel runtime receipt."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from infrastructure.owned_io import SafeRoot

_STATUS_RANK = {"CANNOT_CONFIRM": 0, "PARTIAL": 1, "READY": 2}
_LANE_NODES = {"A": "ashare_research_panel", "HK": "hkconnect_research_panel"}
_SCHEMA = "v3_5.runtime_graph.research_panel_status.v1"
_SAFETY_FIELDS = ("production_allowed", "buy_gate_updated", "orders_sent")


def _matches_identity(payload: Mapping, *, node: str, date: str) -> bool:
    return (payload.get("schema_version") == _SCHEMA and payload.get("node_id") == node
            and payload.get("business_date") == date)


def _read_current(
    store: SafeRoot, name: str, canonical_sha: Callable[[Mapping], str],
) -> tuple[dict, str] | None:
    try:
        raw = store.read_bytes(name, max_bytes=256 * 1024)
    except FileNotFoundError:
        return None
    payload = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(payload, dict) or payload.get("canonical_sha256") != canonical_sha(payload):
        raise ValueError("CURRENT_CANONICAL_SHA256_MISMATCH")
    return payload, hashlib.sha256(raw).hexdigest()


def lane_supersedes(
    data_root: Path, date: str, canonical_sha: Callable[[Mapping], str],
) -> dict[str, str]:
    """Snapshot admissible predecessors. The owner repeats CAS under its lock."""
    store = SafeRoot(data_root / "runtime_graph" / "evidence" / "research_panel_status" / date)
    result = {}
    for lane, node in _LANE_NODES.items():
        try:
            observed = _read_current(store, f"{node}.json", canonical_sha)
        except (OSError, UnicodeError, ValueError):
            continue
        if observed is not None:
            payload, _ = observed
            if (_matches_identity(payload, node=node, date=date)
                    and payload.get("status") in {"CANNOT_CONFIRM", "PARTIAL"}
                    and payload.get("effective_status") == payload["status"]):
                result[lane] = payload["canonical_sha256"]
    return result


def accepted_lane_statuses(payload: Mapping, date: str) -> tuple[str, str] | None:
    lanes = payload.get("lanes")
    if (payload.get("schema_version") != _SCHEMA or payload.get("business_date") != date
            or any(payload.get(flag) is not False for flag in _SAFETY_FIELDS)
            or not isinstance(lanes, Mapping) or set(lanes) != set(_LANE_NODES)):
        return None
    statuses = []
    for lane in _LANE_NODES:
        evidence = lanes[lane]
        if not isinstance(evidence, Mapping) or not _matches_identity(evidence, node=_LANE_NODES[lane], date=date):
            return None
        status = evidence.get("status")
        row_count, coverage = evidence.get("row_count"), evidence.get("coverage_rate")
        if (type(row_count) is not int or row_count <= 0 or type(coverage) not in (int, float)
                or not 0 < coverage <= 1):
            return None
        if (not isinstance(status, str) or status not in {"READY", "PARTIAL"}
                or evidence.get("effective_status") != status
                or evidence.get("publication_status") not in ("PUBLISHED", "NOOP")
                or any(evidence.get(flag) is not False for flag in _SAFETY_FIELDS)
                or any(evidence.get(flag, False) is not False for flag in (
                    "degradation_rejected", "conflict_rejected", "supersession_rejected",
                ))):
            return None
        statuses.append(status)
    return statuses[0], statuses[1]


def commit_lane(
    destination: Path,
    attempted: Mapping[str, Any],
    *,
    supersedes_sha256: str | None,
    canonical_sha: Callable[[Mapping], str],
    atomic_json: Callable[[Path, Mapping], None],
) -> dict[str, Any]:
    candidate = dict(attempted)
    candidate_status = candidate["status"]
    candidate.update(
        canonical_sha256=canonical_sha(candidate),
        attempt_status=candidate_status,
        degradation_rejected=False,
        conflict_rejected=False,
        supersession_rejected=False,
        no_op=False,
    )
    store = SafeRoot(destination.parent)
    with store.kernel_lock(f".{destination.name}.lock"):
        try:
            observed = _read_current(store, destination.name, canonical_sha)
        except (ValueError, UnicodeError):
            return dict(candidate, conflict_rejected=True, publication_status="CONFLICT_REJECTED",
                        reason="CONFLICT_REJECTED:EXISTING_RECEIPT_DIGEST_INVALID")
        if observed is None:
            if supersedes_sha256 is not None:
                return dict(candidate, supersession_rejected=True, publication_status="SUPERSESSION_REJECTED",
                            reason="SUPERSESSION_REJECTED:PREDECESSOR_MISSING")
        else:
            existing, byte_sha = observed
            current_status = existing.get("status")
            if (not _matches_identity(existing, node=candidate["node_id"], date=candidate["business_date"])
                    or current_status not in _STATUS_RANK or existing.get("effective_status") != current_status):
                return dict(candidate, conflict_rejected=True, publication_status="CONFLICT_REJECTED",
                            reason="CONFLICT_REJECTED:EXISTING_RECEIPT_IDENTITY_INVALID")
            if existing["canonical_sha256"] == candidate["canonical_sha256"]:
                if supersedes_sha256 is None or supersedes_sha256 in (
                    existing["canonical_sha256"], byte_sha, existing.get("supersedes_sha256"),
                ):
                    return dict(candidate, no_op=True, publication_status="NOOP")
                return dict(candidate, supersession_rejected=True, publication_status="SUPERSESSION_REJECTED",
                            reason="SUPERSESSION_REJECTED:REPLAY_PREDECESSOR_MISMATCH")
            current = dict(candidate, status=current_status, effective_status=current_status)
            candidate_rank = _STATUS_RANK[candidate_status]
            current_rank = _STATUS_RANK[current_status]
            if candidate_rank < current_rank:
                return dict(current, degradation_rejected=True, publication_status="DEGRADATION_REJECTED",
                            reason=f"DEGRADATION_REJECTED:{candidate['reason']}")
            if candidate_rank == current_rank:
                return dict(current, conflict_rejected=True, publication_status="CONFLICT_REJECTED",
                            reason=f"CONFLICT_REJECTED:{candidate['reason']}")
            if supersedes_sha256 not in {existing["canonical_sha256"], byte_sha}:
                return dict(current, supersession_rejected=True, publication_status="SUPERSESSION_REJECTED",
                            reason=f"SUPERSESSION_REJECTED:{candidate['reason']}")
            candidate["supersedes_sha256"] = supersedes_sha256
        candidate["publication_status"] = "PUBLISHED"
        atomic_json(destination, candidate)
        return candidate
