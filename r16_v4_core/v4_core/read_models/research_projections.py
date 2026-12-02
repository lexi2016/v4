"""Frozen machine-card and clue DTOs shared by native and compatibility readers."""
from typing import Any

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE


CARD_LIMIT = 200
PREVIEW_LIMIT = 240


def _exact_card_date(value) -> str | None:
    try:
        return trade_date(value).replace("-", "")
    except ValueError:
        return None


def string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _optional_text(data: dict, field: str, default: str | None = None) -> str | None:
    value = data.get(field)
    return value if isinstance(value, str) else default


def _machine_card(row: dict, date: str) -> dict | None:
    payload = row["payload"]
    if not isinstance(payload, dict) or _exact_card_date(payload.get("research_date")) != date:
        return None
    document_id, status, title = (payload.get(k) for k in ("document_id", "status", "title"))
    if not all(isinstance(value, str) and value.strip() for value in (document_id, status, title)):
        return None
    superseded = payload.get("superseded_batch_ids")
    source, review, report = (payload.get(k) for k in ("source", "review", "report"))
    if not string_list(superseded) or not all(isinstance(obj, dict) for obj in (source, review, report)):
        return None
    if not isinstance(source.get("original_filename"), str) or not isinstance(review.get("human_reviewed"), bool):
        return None
    if not isinstance(report.get("preview"), str) or (
        payload.get("machine_generated") is not True or payload.get("read_only") is not True
    ):
        return None
    if any(payload.get(flag, False) is not False for flag in SAFE):
        return None
    group_name = source.get("source_group_name")
    if group_name is not None and not isinstance(group_name, str):
        return None
    review_status = review.get("review_status")
    report_bytes = report.get("bytes")
    return {
        "document_id": document_id,
        "research_date": date,
        "status": status,
        "title": title,
        "batch_id": _optional_text(payload, "batch_id", ""),
        "title_source": _optional_text(payload, "title_source", "CANNOT_CONFIRM"),
        "superseded_batch_ids": superseded,
        "source": {
            "source_group_name": group_name,
            "source_group_status": _optional_text(source, "source_group_status", "CANNOT_CONFIRM"),
            "original_filename": source["original_filename"],
            **{key: _optional_text(source, key, "")
               for key in ("source_directory", "source_relative_path", "source_pdf_path")},
        },
        "review": {
            **{key: _optional_text(review, key)
               for key in ("origin_status", "source_review_status", "user_acceptance_status")},
            "review_status": review_status if review_status in ("REVIEWED", "NOT_REVIEWED") else "CANNOT_CONFIRM",
            "human_reviewed": review["human_reviewed"],
            "user_accepted": review.get("user_accepted") is True,
        },
        "report": {
            "path": _optional_text(report, "path", ""),
            "receipt_path": _optional_text(report, "receipt_path", ""),
            "sha256": _optional_text(report, "sha256"),
            "bytes": report_bytes if type(report_bytes) is int and report_bytes >= 0 else None,
            "preview": report["preview"][:PREVIEW_LIMIT],
            "preview_max_chars": PREVIEW_LIMIT,
        },
        "machine_generated": True,
        "read_only": True,
        "research_only": True,
        **SAFE,
    }


def machine_cards_v1(rows, compact_date, *, mode, limit=CARD_LIMIT, capped=False):
    by_document = {}
    unresolved_documents: list[str] = []
    unresolved_count = 0
    duplicate_count = 0
    for row in rows:
        card = _machine_card(row, compact_date)
        if card is None:
            unresolved_count += 1
            raw = row["payload"]
            identity = raw.get("document_id") if isinstance(raw, dict) else None
            if isinstance(identity, str) and identity.strip():
                unresolved_documents.append(identity)
            continue
        document_id = card["document_id"]
        if document_id in by_document:
            duplicate_count += 1
        else:
            by_document[document_id] = card
    items = list(by_document.values())[:limit]
    status = "READY" if items else ("CANNOT_CONFIRM" if rows else "NOT_MATERIALIZED")
    return {
        "schema_version": "v4.pdf_research.machine_cards.v1",
        "endpoint_mode": mode,
        "research_date": compact_date,
        "status": status,
        "items": items,
        "cards": items,
        "card_count": len(items),
        "count": len(items),
        "matched_count": len(rows),
        "max_cards_per_date": limit,
        "preview_max_chars": PREVIEW_LIMIT,
        "duplicate_count": duplicate_count,
        "cannot_confirm": ["MACHINE_CARD_PAYLOAD_UNVERIFIED"] if unresolved_count else [],
        "cannot_confirm_count": unresolved_count,
        "cannot_confirm_document_ids": [],
        "unresolved_document_ids": list(dict.fromkeys(unresolved_documents)),
        "source_index_used": False,
        "truncated": capped or len(by_document) > limit,
        "write_policy": "read_only",
        "recommendation_status": "RESEARCH_ONLY",
        "research_only": True,
        "RESEARCH_ONLY": True,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }



def unavailable_stock_clues_v1(compact_date, *, mode, limit, observation_count, rejected=0,
                               confirmed=0, weak_only=0, capped=False):
    cannot_confirm = ["STOCK_CLUE_NAME_MAP_UNAVAILABLE", "STOCK_CLUE_CORPUS_UNAVAILABLE",
                      "STOCK_CLUE_SCAN_PROVENANCE_UNAVAILABLE"]
    if rejected:
        cannot_confirm.append("STOCK_CLUE_PAYLOAD_UNVERIFIED")
    if capped:
        cannot_confirm.append("STOCK_CLUE_SOURCE_LIMIT_REACHED")
    return {
        "schema_version": "v4.research.stock_clues.v1",
        "endpoint_mode": mode,
        "research_date": compact_date,
        "status": "CANNOT_CONFIRM" if observation_count else "NOT_MATERIALIZED",
        "items": [],
        "clues": [],
        "count": 0,
        "card_count": 0,
        "clue_count": 0,
        "matched_count": 0,
        "scanned_card_count": 0,
        "skipped_card_count": 0,
        "stock_count": 0,
        "confirmed_stock_count": 0,
        "weak_only_stock_count": 0,
        "corpus_report_count": 0,
        "truncated_report_count": 0,
        "clue_limit": limit,
        "limit": limit,
        "name_map_status": "CANNOT_CONFIRM",
        "name_map_path": "",
        "name_map_trade_date": "",
        "corpus_cache_status": "CANNOT_CONFIRM",
        "corpus_fingerprint": "",
        "corpus_cutoff_date": compact_date,
        "corpus_version": "v4.research.stock_clues.v1",
        "generic_filtered": [],
        "weak_items": [],
        "truncated": capped,
        "source_observations": {
            "rows_read": observation_count,
            "unverified_rows": rejected,
            "codes_with_confirmed_payload": confirmed,
            "codes_with_weak_only_payload": weak_only,
        },
        "cannot_confirm": cannot_confirm,
        "cannot_confirm_count": len(cannot_confirm),
        "write_policy": "read_only",
        "recommendation_status": "RESEARCH_ONLY",
        "research_only": True,
        "RESEARCH_ONLY": True,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
