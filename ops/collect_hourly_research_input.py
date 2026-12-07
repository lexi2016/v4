"""Build one V3.5-owned hourly research source from already-landed inputs.

This is a bounded port of V3's ``run_hourly_research.py`` input path.  The
business normalizer is the frozen V3 implementation in
``domains.research_hourly``; this module only discovers an owned ZSXQ status,
applies the original item-quality rules, and atomically publishes the frozen
source consumed by ``ops.run_hourly_research``.

Oracle SHA-256 (V3 producer):
850FFFDF16B7C0127852CBE9CC374AED353E8D7CB1C2BA73D2EFF880C95D022E
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from domains.research_hourly import build_research_lane_snapshot
from domains.research_source_validation import (
    MORNING_AGGREGATE_TIME_BASIS,
    collector_source_cutoff,
    strict_source_receipt_time,
)
from infrastructure.owned_path import resolve_owned_path
from infrastructure.shared_morning_news_reader import SharedMorningNewsReader
from infrastructure.research_source_evidence import (
    ZsxqSlotEvidence,
    read_zsxq_slot_evidence,
)


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SLOTS = ("0830", *(f"{hour:02d}00" for hour in range(7, 24)))
_VOLATILE_IDENTITY_KEYS = frozenset(
    {"generated_at", "crawl_time", "first_seen_at", "last_checked_at", "observed_at"}
)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return dict(payload) if isinstance(payload, Mapping) else {}


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(
        payload, ensure_ascii=False, indent=2, sort_keys=True
    ).encode("utf-8")
    if path.is_file():
        if path.read_bytes() == encoded:
            return path
        try:
            existing = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            existing = {}
        if _canonical_identity(existing) == _canonical_identity(payload):
            return path
        existing_rows = (
            existing.get("stock_research_timeline")
            if isinstance(existing, Mapping)
            else None
        )
        new_rows = payload.get("stock_research_timeline")
        gaps = payload.get("cannot_confirm")
        explicit_late_recovery = isinstance(gaps, list) and any(
            isinstance(gap, Mapping)
            and gap.get("reason") == "ZSXQ_RECOVERY_FETCHED_AFTER_SLOT"
            for gap in gaps
        )
        if (
            isinstance(new_rows, list)
            and new_rows
            and (not existing_rows or explicit_late_recovery)
        ):
            superseded_sha = hashlib.sha256(path.read_bytes()).hexdigest()
            recovery_payload = dict(payload)
            recovery_payload.setdefault("retry_of_sha256", superseded_sha)
            # The destination bytes are the only authoritative supersession
            # target; a caller-provided label must not be able to point the
            # recovery artifact at a different same-slot input.
            recovery_payload["supersedes"] = superseded_sha
            manifest = dict(
                recovery_payload.get("source_manifest")
                if isinstance(recovery_payload.get("source_manifest"), Mapping)
                else {}
            )
            business_date = str(
                recovery_payload.get("trade_date")
                or manifest.get("trade_date")
                or ""
            )
            slot = str(
                recovery_payload.get("slot")
                or manifest.get("hourly_slot")
                or ""
            )
            pit_cutoff = str(
                recovery_payload.get("pit_cutoff")
                or manifest.get("pit_cutoff")
                or ""
            )
            if not pit_cutoff and re.fullmatch(r"\d{8}", business_date) and re.fullmatch(r"\d{4}", slot):
                pit_cutoff = _cutoff(business_date, slot).isoformat(timespec="seconds")
            raw_receipts = recovery_payload.get("source_receipts")
            if raw_receipts is None:
                raw_receipts = manifest.get("source_receipts")
            source_receipts = (
                [str(item) for item in raw_receipts if str(item)]
                if isinstance(raw_receipts, (list, tuple))
                else ([str(raw_receipts)] if raw_receipts else [])
            )
            manifest.setdefault("pit_cutoff", pit_cutoff)
            manifest.setdefault("source_receipts", source_receipts)
            recovery_payload["source_manifest"] = manifest
            recovery_payload["recovery_metadata"] = {
                "retry_of_sha256": str(recovery_payload["retry_of_sha256"]),
                "supersedes": str(recovery_payload["supersedes"]),
                "pit_cutoff": pit_cutoff,
                "source_receipts": source_receipts,
            }
            encoded = json.dumps(
                recovery_payload, ensure_ascii=False, indent=2, sort_keys=True
            ).encode("utf-8")
            digest = hashlib.sha256(encoded).hexdigest()[:16]
            recovery = path.with_name(f"{path.stem}.recovery-{digest}{path.suffix}")
            if recovery.is_file():
                if recovery.read_bytes() == encoded:
                    return recovery
                raise ValueError(
                    f"conflicting hourly research recovery input: {recovery.name}"
                )
            temporary = recovery.with_name(
                f".{recovery.name}.{os.getpid()}.tmp"
            )
            temporary.write_bytes(encoded)
            os.replace(temporary, recovery)
            return recovery
        raise ValueError(f"conflicting hourly research input: {path.name}")
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_bytes(encoded)
    os.replace(temporary, path)
    return path


def _canonical_identity(value: Any, path: tuple[str, ...] = ()) -> Any:
    """Remove only volatile observation timestamps from same-slot identity."""
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_identity(item, (*path, str(key)))
            for key, item in value.items()
            if key not in _VOLATILE_IDENTITY_KEYS
            and not (key == "published_at" and path == ("source_manifest",))
            and not (key == "available_at" and path == ("source_manifest",)
                     and value.get("publication_time_basis") == MORNING_AGGREGATE_TIME_BASIS)
            and not (key == "bound_as_of" and path == ("morning_news", "source_binding"))
        }
    if isinstance(value, list):
        return [_canonical_identity(item, path) for item in value]
    return value


def _normalize_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    digits = "".join(character for character in text if character.isdigit())
    return digits[-6:] if len(digits) >= 6 else digits


def _clean_name(value: Any) -> str:
    return re.sub(r"[（(].*?[）)]", "", str(value or "")).replace(" ", "").strip()


def _zsxq_topic_url(topic_id: Any) -> str:
    """Build a ZSXQ topic URL only from an exact 17-digit ASCII topic id."""
    if isinstance(topic_id, bool):
        return ""
    if isinstance(topic_id, int):
        candidate = str(topic_id)
    elif isinstance(topic_id, str):
        candidate = topic_id
    else:
        return ""
    if not re.fullmatch(r"[0-9]{17}", candidate):
        return ""
    return f"https://wx.zsxq.com/dweb2/index/topic_detail/{candidate}"


def _compact(*values: Any, limit: int = 5000) -> str:
    text = re.sub(r"\s+", " ", " ".join(str(value or "") for value in values)).strip()
    return text[:limit]


def _as_time(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=_SHANGHAI)
    return parsed.astimezone(_SHANGHAI)


def _strict_as_time(value: Any) -> datetime | None:
    """Parse a source-receipt timestamp only when its timezone is explicit."""
    return strict_source_receipt_time(value)


def _cutoff(business_date: str, slot: str) -> datetime:
    return collector_source_cutoff(business_date, slot)


def _latest_zsxq_status(
    data_root: Path, business_date: str, slot: str
) -> tuple[Path, dict[str, Any]] | None:
    evidence = read_zsxq_slot_evidence(data_root, business_date, slot)
    if evidence is None:
        return None
    return evidence.status_path, evidence.status


def _source_quality(
    *, body: str, code: str, theme: str, source_type: str, cannot_confirm: list[str]
) -> tuple[str, str]:
    # Exact V3 build_item weights for the ZSXQ lane.
    score = 48.0
    if len(body) >= 120:
        score += 15
    if code:
        score += 15
    if theme:
        score += 6
    if "研报" in body or "research" in body.lower() or source_type in {"research", "report"}:
        score += 6
    score = min(100.0, score)
    level = "HIGH" if score >= 80 else "MEDIUM" if score >= 55 else "LOW"
    evidence = (
        "L2_MEDIUM"
        if cannot_confirm
        else "L3_STRONG"
        if score >= 80
        else "L2_MEDIUM"
        if score >= 55
        else "L1_WEAK"
    )
    return level, evidence


def _zsxq_rows(
    data_root: Path, business_date: str, slot: str, *, allow_ready_empty: bool = False,
    evidence: ZsxqSlotEvidence | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    evidence = evidence or read_zsxq_slot_evidence(data_root, business_date, slot)
    if evidence is None:
        return [], ["ZSXQ_STATUS_NOT_AVAILABLE_BY_SLOT"]
    status_path, status = evidence.status_path, evidence.status
    fetched_at = _as_time(status.get("fetched_at"))
    cutoff = _cutoff(business_date, slot)
    if fetched_at is None:
        return [], ["ZSXQ_STATUS_NOT_POINT_IN_TIME_SAFE"]
    late_recovery = fetched_at > cutoff
    if late_recovery:
        source_cutoff = _as_time(status.get("source_cutoff"))
        if source_cutoff is None or source_cutoff > cutoff:
            return [], ["ZSXQ_STATUS_NOT_POINT_IN_TIME_SAFE"]
    summary = evidence.summary
    if status.get("status") == "READY_EMPTY":
        if allow_ready_empty:
            return [], []
        return [], ["ZSXQ_READY_EMPTY_REQUIRES_MANUAL_RECOVERY"]
    boundary = [
        str(value)
        for value in status.get("cannot_confirm") or []
        if str(value).strip()
    ]
    if late_recovery:
        boundary.append("ZSXQ_RECOVERY_FETCHED_AFTER_SLOT")
    if summary.get("primary_refetch_failed") is True:
        boundary.append("ZSXQ_PRIMARY_REFETCH_FAILED_FALLBACK_USED")
    rows: list[dict[str, Any]] = []
    stock_master: dict[str, dict[str, Any]] = {}
    for topic in summary.get("effective_topics") or []:
        if not isinstance(topic, Mapping):
            continue
        published = _as_time(topic.get("create_time"))
        if published is None or published > cutoff:
            continue
        themes = topic.get("themes") if isinstance(topic.get("themes"), list) else []
        theme = " / ".join(
            str(item.get("theme") or "").strip()
            for item in themes
            if isinstance(item, Mapping) and str(item.get("theme") or "").strip()
        )
        companies_raw = topic.get("companies")
        companies = (
            [companies_raw]
            if isinstance(companies_raw, Mapping)
            else [item for item in companies_raw if isinstance(item, Mapping)]
            if isinstance(companies_raw, list)
            else []
        )
        for company in companies:
            code = _normalize_code(company.get("code"))
            if not code:
                continue
            name = _clean_name(company.get("name")) or code
            title = str(topic.get("title") or topic.get("evidence") or "知识星球研报")
            body = str(topic.get("content_head") or topic.get("evidence") or title)
            topic_id = topic.get("topic_id")
            group_id = topic.get("group_id")
            topic_group = topic.get("group")
            if group_id is None and isinstance(topic_group, Mapping):
                group_id = topic_group.get("group_id")
            topic_url = _zsxq_topic_url(topic_id)
            source_cannot_confirm = [*boundary]
            if not topic_url and "URL_REQUIRED" not in source_cannot_confirm:
                source_cannot_confirm.append("URL_REQUIRED")
            confidence, evidence_level = _source_quality(
                body=body,
                code=code,
                theme=theme,
                source_type="zsxq",
                cannot_confirm=source_cannot_confirm,
            )
            raw_id = hashlib.sha256(
                f"{business_date}|zsxq|{topic_id}|{code}".encode("utf-8")
            ).hexdigest()[:16]
            observed = fetched_at.isoformat(timespec="seconds")
            rows.append(
                {
                    "raw_id": raw_id,
                    "trade_date": business_date,
                    "source_type": "zsxq",
                    "source_name": "知识星球",
                    "source_path": (
                        f"research_module/runtime_outputs/zsxq_hourly/"
                        f"{business_date}/{status.get('slot')}/{status_path.name}"
                    ),
                    "url": topic_url,
                    "topic_id": topic_id,
                    "group_id": group_id,
                    "title": title,
                    "raw_text": _compact(body, title),
                    "published_at": published.isoformat(timespec="seconds"),
                    "crawl_time": observed,
                    "source_published_at": published.isoformat(timespec="seconds"),
                    "first_seen_at": observed,
                    "last_checked_at": observed,
                    "display_event_time": published.isoformat(timespec="seconds"),
                    "is_new_since_last_slot": True,
                    "is_recheck_duplicate": False,
                    "source_evidence_level": evidence_level,
                    "source_confidence": confidence,
                    "source_cannot_confirm": source_cannot_confirm,
                    "themes": [theme] if theme else [],
                    "mentioned_stock_candidates": [name, code],
                    "stock": name,
                    "stock_code": code,
                    "stock_name": name,
                    "slot": slot,
                }
            )
            stock_master[code] = {"name": name, "aliases": [name, code]}
    return rows, boundary


def bind_morning_news(
    snapshot: dict[str, Any], *, shared_root: Path, business_date: str, slot: str, observed_at: datetime
) -> dict[str, Any]:
    """Bind the ready original to the hourly aggregate on its own observation clock."""
    _verify_morning_aggregate_window(business_date, slot, observed_at)
    payload = SharedMorningNewsReader(shared_root).read(business_date, as_of=observed_at)
    if payload is None:
        raise ValueError("MORNING_NEWS_EXACT_DATE_MISSING")
    projection = {
        "status": payload["status"],
        "articles": payload["articles"],
        "articles_count": payload["article_count"],
        "stock_mentions": payload["stock_mentions"],
        "mention_count": payload["mention_count"],
        "source_binding": payload["source_binding"],
        "cannot_confirm_items": payload.get("cannot_confirm", []),
        **({"candidate_registry_status": payload["candidate_registry_status"]}
           if "candidate_registry_status" in payload else {}),
    }
    snapshot["morning_news"].update(projection)
    return projection


def _verify_morning_aggregate_window(business_date: str, slot: str, clock: datetime) -> None:
    start = datetime.strptime(business_date + ("0833" if slot == "0830" else "0900"), "%Y%m%d%H%M")
    start = start.replace(tzinfo=_SHANGHAI)
    if not start <= clock < start.replace(hour=9, minute=15):
        raise ValueError("MORNING_AGGREGATE_PUBLICATION_OUTSIDE_STAGE_WINDOW")


def build_hourly_research_input(
    *, data_root: Path, business_date: str, slot: str,
    manual_recovery: bool = False,
    morning_news_root: Path | None = None,
    morning_aggregate: bool = False,
) -> dict[str, Any]:
    if slot not in _SLOTS:
        raise ValueError("hourly research slot must be 0830 or 0700 through 2300")
    datetime.strptime(business_date, "%Y%m%d")
    if manual_recovery and slot != "1700":
        raise ValueError("manual empty recovery is limited to the reviewed 17:00 slot")
    evidence = read_zsxq_slot_evidence(Path(data_root), business_date, slot)
    status = evidence.status if evidence is not None else {}
    fetched_at = _strict_as_time(status.get("fetched_at"))
    manual_empty_proof = bool(
        manual_recovery
        and evidence is not None
        and status.get("status") == "READY_EMPTY"
        and fetched_at is not None
        and fetched_at.strftime("%Y%m%d") == business_date
        and fetched_at <= _cutoff(business_date, slot)
        and datetime.now(_SHANGHAI) >= _cutoff(business_date, slot)
    )
    rows, gaps = _zsxq_rows(
        Path(data_root), business_date, slot,
        allow_ready_empty=manual_empty_proof,
        evidence=evidence,
    )
    stock_master = {
        str(row["stock_code"]): {
            "name": str(row["stock_name"]),
            "aliases": [str(row["stock_name"]), str(row["stock_code"])],
        }
        for row in rows
    }
    snapshot = build_research_lane_snapshot(business_date, rows, stock_master)
    observed_at = datetime.now(_SHANGHAI)
    aggregate = slot in {"0830", "0900"} and (morning_aggregate or morning_news_root is not None)
    materialized_at = observed_at
    if aggregate:
        _verify_morning_aggregate_window(business_date, slot, observed_at)
        try:
            if morning_news_root is None:
                raise ValueError("MORNING_NEWS_ROOT_UNCONFIGURED")
            bind_morning_news(snapshot, shared_root=morning_news_root, business_date=business_date,
                              slot=slot, observed_at=observed_at)
        except (OSError, ValueError, KeyError, TypeError) as error:
            detail = f"MORNING_NEWS_BIND_FAILED:{error}"
            snapshot["morning_news"].update(
                status="CANNOT_CONFIRM", articles=[], articles_count=0,
                stock_mentions=[], mention_count=0, cannot_confirm_items=[detail],
            )
            gaps.append(detail)
        materialized_at = datetime.now(_SHANGHAI)
        _verify_morning_aggregate_window(business_date, slot, materialized_at)
    morning_binding = snapshot["morning_news"].get("source_binding")
    generated_at = materialized_at if manual_empty_proof or aggregate else min(
        materialized_at, _cutoff(business_date, slot),
    )
    generated_text = generated_at.isoformat(timespec="microseconds" if aggregate else "seconds")
    snapshot["source_manifest"].update(
        {
            "generated_at": generated_text,
            "published_at": generated_text,
            "hourly_slot": slot,
            "producer": "ops.collect_hourly_research_input",
            "producer_oracle_sha256": "850fffdf16b7c0127852cbe9cc374aed353e8d7cb1c2ba73d2eff880c95d022e",
            **(
                {
                    "trade_date": business_date,
                    "publication_time_basis": MORNING_AGGREGATE_TIME_BASIS,
                    "available_at": generated_text,
                    "pit_cutoff": _cutoff(business_date, slot).isoformat(timespec="seconds"),
                    "source_cutoff": _cutoff(business_date, slot).isoformat(timespec="seconds"),
                    "morning_news_status": snapshot["morning_news"]["status"],
                    **({"morning_news_payload_sha256": morning_binding["payload_sha256"]}
                       if morning_binding else {}),
                }
                if aggregate else {}
            ),
            **(
                {
                    "trade_date": business_date,
                    "source_receipts": [str(status["status_path"])],
                    "source_receipt_sha256": evidence.status_sha256,
                    "fetched_at": str(status["fetched_at"]),
                    "source_cutoff": str(status["source_cutoff"]),
                    "pit_cutoff": str(status["source_cutoff"]),
                    "capture_origin": "ORIGINAL_SLOT",
                    "original_time_capture": True,
                    "materialization_origin": "MANUAL_RECOVERY",
                    "materialized_at": materialized_at.isoformat(timespec="seconds"),
                    "available_at": materialized_at.isoformat(timespec="seconds"),
                    "natural_execution_verified": False,
                    "ready_empty_source_proof": {
                        "schema_version": "v3_5.zsxq_ready_empty.v1",
                        "trade_date": business_date,
                        "slot": slot,
                        "status": "READY_EMPTY",
                        "source_receipt_path": str(status["status_path"]),
                        "source_receipt_sha256": evidence.status_sha256,
                        "summary_sha256": evidence.summary_sha256,
                        "fetch_result_sha256": evidence.fetch_result_sha256,
                        "fetch_ok": status.get("fetch_ok"),
                        "fetch_success": evidence.fetch_result.get("success"),
                        "page_count": status.get("page_count"),
                        "topic_count": status.get("topic_count"),
                        "effective_topic_count": status.get("effective_topic_count"),
                        "fetched_at": str(status["fetched_at"]),
                        "source_cutoff": str(status["source_cutoff"]),
                        "capture_origin": "ORIGINAL_SLOT",
                        "materialization_origin": "MANUAL_RECOVERY",
                        "materialized_at": materialized_at.isoformat(timespec="seconds"),
                        "available_at": materialized_at.isoformat(timespec="seconds"),
                        "natural_execution_verified": False,
                    },
                }
                if manual_empty_proof
                else {}
            ),
        }
    )
    snapshot["cannot_confirm"] = [
        *snapshot.get("cannot_confirm", []),
        *({"module": "research_intelligence", "reason": gap} for gap in gaps),
    ]
    snapshot["hourly_research"] = {
        "schema_version": "hourly_research_dashboard.v1",
        "trade_date": business_date,
        "latest_slot": slot,
        "latest_research_slot": slot,
        "slot_count": 1,
        "status": "READY_WITH_RESEARCH_POOL" if rows else "READY_EMPTY",
        "row_count": len(rows),
    }
    snapshot["slot"] = slot
    if manual_empty_proof or aggregate:
        snapshot["pit_cutoff"] = snapshot["source_manifest"]["pit_cutoff"]
    if manual_recovery and not manual_empty_proof:
        return {
            "schema_version": "v3_5.hourly_research_input_run.v1",
            "status": "INPUT_MISSING",
            "business_date": business_date,
            "slot": slot,
            "row_count": 0,
            "cannot_confirm": ["READY_EMPTY_SOURCE_PROOF_INVALID"],
            "natural_execution_verified": False,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }
    if not rows and not manual_empty_proof:
        return {
            "schema_version": "v3_5.hourly_research_input_run.v1",
            "status": "INPUT_MISSING",
            "business_date": business_date,
            "slot": slot,
            "row_count": 0,
            "cannot_confirm": [
                item.get("reason", "RESEARCH_SOURCE_NOT_READY")
                if isinstance(item, Mapping)
                else str(item)
                for item in snapshot.get("cannot_confirm", [])
            ] or ["RESEARCH_SOURCE_NOT_READY"],
            "natural_execution_verified": False,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }
    destination = resolve_owned_path(
        data_root, f"research/incoming/{business_date}/{slot}.json"
    )
    published_path = _atomic_json(destination, snapshot)
    source_path = published_path.relative_to(Path(data_root)).as_posix()
    attached_morning_receipt = {}
    if aggregate:
        admitted = _read_json(published_path)
        admitted_morning = admitted["morning_news"]
        attached_morning_receipt.update(
            morning_news_status=admitted_morning["status"],
            morning_news_articles_count=admitted_morning["articles_count"],
            morning_news_source_binding=admitted_morning.get("source_binding"),
            morning_news_cannot_confirm_items=admitted_morning.get("cannot_confirm_items", []),
            available_at=admitted["source_manifest"]["available_at"],
        )
    return {
        "schema_version": "v3_5.hourly_research_input_run.v1",
        "status": "READY_WITH_RESEARCH_POOL" if rows else "READY_EMPTY",
        "business_date": business_date,
        "slot": slot,
        "row_count": len(rows),
        "source_path": source_path,
        "source_sha256": hashlib.sha256(published_path.read_bytes()).hexdigest(),
        **attached_morning_receipt,
        "recovery": published_path != destination,
        "capture_origin": "ORIGINAL_SLOT",
        "execution_origin": "MANUAL_RECOVERY" if manual_empty_proof else "ORIGINAL_SLOT",
        "materialized_at": materialized_at.isoformat(timespec="seconds"),
        **(
            {
                "available_at": materialized_at.isoformat(timespec="seconds"),
                "source_receipt_sha256": evidence.status_sha256,
                "summary_sha256": evidence.summary_sha256,
                "fetch_result_sha256": evidence.fetch_result_sha256,
                "source_cutoff": str(status["source_cutoff"]),
                "fetched_at": str(status["fetched_at"]),
            }
            if manual_empty_proof and evidence is not None
            else {}
        ),
        "natural_execution_verified": False,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect one V3.5 hourly research input")
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--slot", required=True)
    parser.add_argument("--manual-recovery", action="store_true")
    parser.add_argument("--morning-news-root", type=Path)
    parser.add_argument("--morning-aggregate", action="store_true")
    args = parser.parse_args()
    result = build_hourly_research_input(
        data_root=args.data_root,
        business_date=args.date,
        slot=args.slot,
        manual_recovery=args.manual_recovery,
        morning_news_root=args.morning_news_root,
        morning_aggregate=args.morning_aggregate,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("status") in {
        "READY_WITH_RESEARCH_POOL",
        "READY_EMPTY",
    } else 2


if __name__ == "__main__":
    raise SystemExit(main())
