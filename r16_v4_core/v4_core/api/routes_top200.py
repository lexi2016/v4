"""Pure V4 Top200 read-only router aligned 1:1 with active 8873 path, data_date & boolean eligibility."""
from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, HTTPException, Query

from v4_core.api.routes_workbench import require_current_workbench_revision, workbench_revision_unavailable
from v4_core.composite_manifest import PublicationUnavailable
from v4_core.read_models.workbench_native import KIND, bind_workbench, read_workbench, top200_view
from v4_core.contracts.publication import trade_date
from v4_core.storage.db import V4Store


def _to_bool_eligibility(val: object) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val or "").strip().lower()
    return s in {"1", "true", "yes", "eligible_daily_close", "eligible"}


def build_top200_router(store: V4Store, publication_index=None) -> APIRouter:
    router = APIRouter(prefix="/api/v4/research", tags=["research-top200"])

    @router.get("/workbench/days/{source_date}/top200")
    def get_top200(source_date: str, revision: str | None = Query(default=None)):
        if publication_index is not None:
            try:
                exact = trade_date(source_date) == source_date
            except ValueError:
                exact = False
            if publication_index.native.manifests.claimed():
                if not exact:
                    raise workbench_revision_unavailable(source_date, revision, reason="TOP200_REVISION_NOT_MATERIALIZED")
                try:
                    binding = bind_workbench(publication_index.native, source_date, revision)
                except PublicationUnavailable as exc:
                    raise workbench_revision_unavailable(source_date, revision, reason="TOP200_REVISION_NOT_MATERIALIZED") from exc
                if binding.record["kind"] == KIND:
                    return top200_view(binding.record, binding)
                return {"source_date": source_date, **binding.identity(), "status": "CANNOT_CONFIRM_NOT_MATERIALIZED",
                        "top200": [], "RESEARCH_ONLY": True, "production_allowed": False,
                        "buy_gate_updated": False, "orders_sent": False}
            if exact and (record := read_workbench(publication_index, source_date, revision)):
                return top200_view(record)
            if exact and publication_index.native.read(source_date, "pool", "d1", publication_id=revision):
                return {"source_date": source_date, "status": "CANNOT_CONFIRM_NOT_MATERIALIZED",
                        "top200": [], "RESEARCH_ONLY": True, "production_allowed": False,
                        "buy_gate_updated": False, "orders_sent": False}
        current_revision = require_current_workbench_revision(source_date, revision)
        rows = store.get_top200(source_date)
        if not rows:
            raise HTTPException(status_code=404, detail=f"TOP200_NOT_PUBLISHED:{source_date}")

        formatted = [
            {
                "rank": int(r["rank"]),
                "symbol": r["symbol"],
                "name": r["name"],
                "change_pct": float(r["pct_chg"]),
                "close": float(r["close"]),
                "amount_cny": float(r["amount"]),
                "daily_gain_rank_eligibility": _to_bool_eligibility(r["daily_gain_rank_eligibility"]),
            }
            for r in rows
        ]
        compact_date = source_date.replace("-", "")
        digest = hashlib.sha256(
            json.dumps({"data_date": compact_date, "rows": formatted}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return {
            "source_date": source_date,
            "data_date": compact_date,
            "revision": current_revision,
            "source_generation": digest,
            "input_sha256": digest,
            "numeric_manifest": {"path": f"v4_core://top200/{source_date}/numeric_manifest.json", "sha256": digest},
            "status": "PARTIAL_DESCRIPTIVE",
            "top200": [{**row, "source_date": source_date} for row in formatted],
            "top200_count": len(formatted),
            # The stored shortlist does not carry its full quote universe or exclusions.
            "coverage_counts_status": "CANNOT_CONFIRM",
            "directory_count": "待确认",
            "valid_quote_count": "待确认",
            "missing_quote_count": "待确认",
            "historical_PIT": False,
            "RESEARCH_ONLY": True,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }

    return router
