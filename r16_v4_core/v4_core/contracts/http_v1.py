"""Serialization at the retained r9 HTTP contract boundary."""

from hashlib import sha256
import json


_A_REVIEW_ARRAYS = ("big_picture", "mainlines", "core_stocks", "observation_pool",
                    "next_day_trigger_tree", "quality_gate")
_READ_ONLY = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}

class InvalidStageEnvelope(ValueError):
    """A computed stage DTO violates the frozen timeline contract."""


def stage_a_count_v1(assessed_count: int | None) -> int:
    """The v1 transport requires a number. Market summaries retain unknown counts."""
    if assessed_count is None:
        return 0
    if type(assessed_count) is not int or not 0 <= assessed_count <= 2**53 - 1:
        raise InvalidStageEnvelope("INVALID_STAGE_A_TRANSPORT_COUNT")
    return assessed_count


def stage_timeline_summary_v1(payload: dict) -> dict:
    markets, stage = payload.get("markets"), payload.get("stage")
    if (not isinstance(stage, dict) or not isinstance(markets, dict)
            or any(not isinstance(summary, dict) for summary in markets.values())):
        raise InvalidStageEnvelope("INVALID_STAGE_TIMELINE_SHAPE")
    hk_count = payload["selected_hk_rows"]
    if hk_count is not None:
        stage_a_count_v1(hk_count)
    return {
        "trade_date": payload["trade_date"],
        "stage": stage,
        "status": payload["status"],
        "selected_a_rows": stage_a_count_v1(payload["selected_a_rows"]),
        "selected_hk_rows": hk_count,
        "markets": {
            market: {key: value for key, value in summary.items() if key != "rows"}
            for market, summary in markets.items()
        },
        **({"execution_evidence": payload["execution_evidence"]} if "execution_evidence" in payload else {}),
    }


def review_v1(report: dict, *, trade_date: str) -> dict:
    """Fill required section arrays while retaining evidence and source uncertainty."""
    markets = report.get("market_reviews")
    markets = markets if isinstance(markets, dict) else {}
    review = markets.get("A")
    a = dict(review) if isinstance(review, dict) else {}
    gaps = a.get("cannot_confirm")
    gaps = [item for item in gaps if isinstance(item, str)] if isinstance(gaps, list) else []
    for field in _A_REVIEW_ARRAYS:
        rows = a.get(field)
        if not isinstance(rows, list):
            a[field] = []
            gaps.append(f"A_REVIEW_FIELD_UNAVAILABLE:{field}")
        elif not all(isinstance(row, dict) for row in rows):
            a[field] = [row for row in rows if isinstance(row, dict)]
            gaps.append(f"A_REVIEW_INVALID_ROWS:{field}")
    if any(gap.startswith(("A_REVIEW_FIELD_UNAVAILABLE:", "A_REVIEW_INVALID_ROWS:")) for gap in gaps):
        if a.get("status") in {"READY", "GENERATED", "DONE", "READY_EMPTY"}:
            a["status"] = "PARTIAL"
    a.update({"cannot_confirm": list(dict.fromkeys(gaps)), "trade_date": trade_date, **_READ_ONLY})
    a.setdefault("status", "NOT_MATERIALIZED")
    review_hk = markets.get("HK")
    hk = dict(review_hk) if isinstance(review_hk, dict) else {}
    hk.setdefault("status", "NOT_MATERIALIZED")
    return {**report, "trade_date": trade_date, **_READ_ONLY,
            "market_reviews": {**markets, "A": a, "HK": {**hk, "trade_date": trade_date, **_READ_ONLY}}}


def us_mapping_row_id_v1(row: dict, *, trade_date: str) -> str:
    """Address a saved relationship independent of list order or display filtering."""
    owner_id = row.get("row_id")
    if isinstance(owner_id, str) and owner_id.strip():
        return owner_id
    evidence = row.get("evidence_ids")
    evidence = sorted({item for item in evidence if isinstance(item, str)}) if isinstance(evidence, list) else []
    identity = [trade_date, row["symbol"], row.get("us_symbol"), row.get("relation_type"),
                row.get("record_role"), row.get("catalog_relation_id"), evidence]
    return "us_mapping_v1_" + sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
