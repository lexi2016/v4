"""CLI to atomically publish the single authoritative selector pointer contract.

Reads authoritative producer metadata (e.g., ``meta.json`` / ``candidate_receipt.json``)
and optionally a ``v3_shared_data`` D1 manifest plus market calendar to publish
``CURRENT_SELECTOR_READY_PANEL.json`` strictly before promoting
``CURRENT_SELECTOR_READY_PANEL.txt``. Never guesses dates from filenames.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ops.selector_pointer_contract import (
    SHANGHAI_TZ,
    SelectorContractError,
    build_selector_pointer_contract,
    compute_file_sha256,
    next_trading_day,
    normalize_trade_date,
    write_selector_pointer_contract_atomic,
)


def _resolve_cutoff(raw_cutoff: str | None, shared_manifest: dict[str, Any] | None, source_date: str) -> str:
    candidate = (raw_cutoff or "").strip()
    if not candidate and shared_manifest:
        candidate = str(shared_manifest.get("cutoff_at") or "").strip()
    if not candidate:
        raise SelectorContractError("SELECTOR_CUTOFF_REQUIRED", "pass --cutoff or --shared-manifest-json with cutoff_at")
    if "T" not in candidate:
        # Combine explicit HH:MM:SS from authoritative manifest with manifest's signal_date.
        manifest_sig = normalize_trade_date((shared_manifest or {}).get("signal_date") or source_date)
        if manifest_sig != source_date:
            raise SelectorContractError("SELECTOR_SHARED_SIGNAL_DATE_MISMATCH", f"{manifest_sig}!={source_date}")
        if len(candidate.split(":")) == 3:
            iso_date = f"{source_date[:4]}-{source_date[4:6]}-{source_date[6:8]}"
            return f"{iso_date}T{candidate}+08:00"
        raise SelectorContractError("SELECTOR_CUTOFF_INVALID", candidate)
    return candidate


def _resolve_target_trade_date(
    explicit_target: str | None,
    shared_manifest: dict[str, Any] | None,
    calendar_json: Path | None,
    source_date: str,
) -> str:
    if explicit_target:
        return normalize_trade_date(explicit_target)
    if shared_manifest and shared_manifest.get("trade_date"):
        return normalize_trade_date(shared_manifest["trade_date"])
    if calendar_json is not None:
        return next_trading_day(source_date, calendar_json)
    raise SelectorContractError(
        "SELECTOR_TARGET_TRADE_DATE_REQUIRED",
        "provide --target-trade-date, --shared-manifest-json, or --calendar-json",
    )


def publish_from_metadata(
    *,
    pointer: Path,
    meta_json: Path,
    shared_manifest_json: Path | None = None,
    calendar_json: Path | None = None,
    target_trade_date: str | None = None,
    cutoff: str | None = None,
    producer: str = "ops.publish_selector_pointer_contract",
) -> dict[str, Any]:
    """Load real producer metadata, verify against parquet, and atomically publish."""
    meta_path = Path(meta_json).expanduser().resolve(strict=True)
    meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    if not isinstance(meta, Mapping):
        raise SelectorContractError("SELECTOR_META_INVALID_TYPE", type(meta).__name__)
    if meta.get("status") != "READY" or meta.get("final_status") not in {
        "PASS_QFQ_FULL_HISTORY",
        "PASS_QFQ_FULL_HISTORY_IDEMPOTENT",
    }:
        raise SelectorContractError(
            "SELECTOR_PRODUCER_META_NOT_READY",
            f"status={meta.get('status')},final_status={meta.get('final_status')}",
        )

    selector_value = meta.get("selector") or (meta.get("candidates") or {}).get("selector")
    if not selector_value:
        raise SelectorContractError("SELECTOR_META_PATH_MISSING")
    selector_path = Path(str(selector_value))

    source_raw = meta.get("asof_date") or meta.get("latest_trade_date") or meta.get("target_date")
    source_date = normalize_trade_date(source_raw)
    generation = str(
        meta.get("generation_id") or (meta.get("authority") or {}).get("generation_id") or ""
    ).strip()
    expected_sha = str(
        (meta.get("candidate_sha256") or {}).get("selector") or ""
    ).strip().lower()

    shared_manifest: Mapping[str, Any] | None = None
    if shared_manifest_json is not None:
        sm_path = Path(shared_manifest_json).expanduser().resolve(strict=True)
        loaded_shared = json.loads(sm_path.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded_shared, Mapping):
            raise SelectorContractError("SELECTOR_SHARED_MANIFEST_INVALID_TYPE", type(loaded_shared).__name__)
        shared_manifest = loaded_shared
        prov_sha = str((shared_manifest.get("provenance") or {}).get("panel_sha256") or "").lower()
        if expected_sha and prov_sha and prov_sha != expected_sha:
            raise SelectorContractError(
                "SELECTOR_SHARED_PANEL_SHA_MISMATCH",
                f"meta={expected_sha},shared={prov_sha}",
            )

    resolved_target_date = _resolve_target_trade_date(
        target_trade_date, shared_manifest, calendar_json, source_date
    )
    if calendar_json is not None:
        cal_next = next_trading_day(source_date, calendar_json)
        if resolved_target_date != cal_next:
            raise SelectorContractError(
                "SELECTOR_CALENDAR_NEXT_DAY_MISMATCH",
                f"resolved={resolved_target_date},calendar={cal_next}",
            )

    resolved_cutoff = _resolve_cutoff(cutoff, shared_manifest, source_date)
    panel_built_at = datetime.fromtimestamp(meta_path.stat().st_mtime, SHANGHAI_TZ).isoformat()
    meta_sha = compute_file_sha256(meta_path)

    extra: dict[str, Any] = {
        "shared_manifest_path": str(shared_manifest_json.resolve()) if shared_manifest_json else "",
        "shared_manifest_sha256": (
            compute_file_sha256(shared_manifest_json.resolve()) if shared_manifest_json else ""
        ),
        "calendar_path": str(calendar_json.resolve()) if calendar_json else "",
    }
    contract = build_selector_pointer_contract(
        selector_path=selector_path,
        source_date=source_date,
        target_trade_date=resolved_target_date,
        cutoff=resolved_cutoff,
        generation=generation,
        producer=producer,
        source_manifest_path=meta_path,
        source_manifest_sha256=meta_sha,
        expected_sha256=expected_sha or None,
        panel_built_at=panel_built_at,
        extra_metadata=extra,
    )
    return write_selector_pointer_contract_atomic(pointer, selector_path, contract)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pointer", required=True, type=Path)
    parser.add_argument("--meta-json", required=True, type=Path)
    parser.add_argument("--shared-manifest-json", type=Path)
    parser.add_argument("--calendar-json", type=Path)
    parser.add_argument("--target-trade-date")
    parser.add_argument("--cutoff")
    parser.add_argument("--producer", default="ops.publish_selector_pointer_contract")
    args = parser.parse_args(argv)
    try:
        receipt = publish_from_metadata(
            pointer=args.pointer,
            meta_json=args.meta_json,
            shared_manifest_json=args.shared_manifest_json,
            calendar_json=args.calendar_json,
            target_trade_date=args.target_trade_date,
            cutoff=args.cutoff,
            producer=args.producer,
        )
        print(json.dumps({"status": "READY", **receipt}, ensure_ascii=False, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError, SelectorContractError) as exc:
        reason = getattr(exc, "reason", type(exc).__name__)
        print(
            json.dumps(
                {"status": "BLOCKED", "reason": reason, "detail": str(exc)},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
