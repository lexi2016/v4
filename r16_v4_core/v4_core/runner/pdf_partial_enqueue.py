"""Staged PARTIAL ZSXQ PDF queue admission (isolated queue root, read-only owner source)."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
SAFE = {
    "RESEARCH_ONLY": True,
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}
RECEIPT_SCHEMA = "v4.pdf_partial_enqueue_receipt.v1"


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pdf-enqueue-", delete=False) as handle:
            tmp = Path(handle.name)
            os.fchmod(handle.fileno(), 0o644)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp and tmp.exists():
            tmp.unlink()


def _normalize_iso_day(day: str) -> str:
    clean = day.strip()
    if len(clean) == 8 and clean.isdigit():
        return f"{clean[:4]}-{clean[4:6]}-{clean[6:8]}"
    return datetime.fromisoformat(clean).date().isoformat() if "T" in clean else clean


def receipt_path_for_day(isolated_data_root: Path, day: str) -> Path:
    iso_day = _normalize_iso_day(day)
    return Path(isolated_data_root) / "external_sources" / "zsxq_hourly" / f"pdf_partial_enqueue_receipt_{iso_day}.json"


def discover_staged_partial_research_manifests(isolated_data_root: Path, day: str) -> list[dict[str, Any]]:
    iso_day = _normalize_iso_day(day)
    staged_dir = Path(isolated_data_root) / "native_inputs" / iso_day / "staged"
    if not staged_dir.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for candidate in sorted(staged_dir.glob("*.json")):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            raw = candidate.read_bytes()
            doc = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if (
            not isinstance(doc, dict)
            or doc.get("schema") != "v4.native_capture_staging.v1"
            or doc.get("capture_mode") != "REAL_OBSERVATION"
            or doc.get("trade_date") != iso_day
            or doc.get("production_allowed") is not False
            or doc.get("buy_gate_updated") is not False
            or doc.get("orders_sent") is not False
        ):
            continue
        sources = doc.get("sources")
        if not isinstance(sources, dict):
            continue
        for role, ref in sources.items():
            if not (isinstance(role, str) and role.startswith("research/") and isinstance(ref, dict)):
                continue
            rel = str(ref.get("path") or "")
            expected_sha = str(ref.get("sha256") or "")
            if not rel or "/" in rel or "\\" in rel:
                continue
            payload_path = staged_dir / rel
            if not payload_path.is_file() or payload_path.is_symlink():
                continue
            payload_raw = payload_path.read_bytes()
            if _sha256_bytes(payload_raw) != expected_sha:
                continue
            try:
                payload = json.loads(payload_raw.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                continue
            upstream = payload.get("upstream_evidence") if isinstance(payload, dict) else None
            if not isinstance(upstream, dict):
                continue
            owner_slot = str(upstream.get("owner_slot") or "")
            run_id = str(upstream.get("run_id") or "")
            if not owner_slot or not run_id:
                continue
            found.append(
                {
                    "manifest_path": candidate,
                    "manifest_sha256": _sha256_bytes(raw),
                    "role": role,
                    "owner_slot": owner_slot,
                    "source_run_id": run_id,
                    "payload_path": payload_path,
                    "payload_sha256": expected_sha,
                }
            )
    found.sort(key=lambda item: (item["owner_slot"], item["source_run_id"]))
    return found


def enqueue_staged_partial_pdfs(
    isolated_data_root: Path,
    owner_data_root: Path,
    day: str,
    *,
    now: Any = None,
    owner_slot: str | None = None,
    file_id: str | None = None,
) -> dict[str, Any]:
    """Enqueue verified staged PARTIAL research material, optionally for one file."""
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from infrastructure import zsxq_pdf_ingestion as zpi
    from infrastructure.owned_io import SafeRoot

    iso_day = _normalize_iso_day(day)
    compact_day = iso_day.replace("-", "")
    manifests = discover_staged_partial_research_manifests(isolated_data_root, iso_day)
    if not manifests:
        raise ValueError(f"NO_STAGED_PARTIAL_RESEARCH_MANIFESTS:{iso_day}")
    if (owner_slot is None) != (file_id is None):
        raise ValueError("PDF_ENQUEUE_SCOPE_REQUIRES_SLOT_AND_FILE_ID")
    selected_manifests = manifests
    if owner_slot is not None:
        selected_manifests = [item for item in manifests if item["owner_slot"] == owner_slot]
        if len(selected_manifests) != 1:
            raise ValueError("PDF_ENQUEUE_OWNER_SLOT_NOT_UNIQUE")

    slot_results: list[dict[str, Any]] = []
    clock_fn = now if now is not None else (lambda: datetime.now(ZONE))
    for item in selected_manifests:
        batch = zpi.process_pdf_batch(
            data_root=Path(owner_data_root),
            queue_data_root=Path(isolated_data_root),
            trade_date=compact_day,
            slot=item["owner_slot"],
            source_run_id=item["source_run_id"],
            staged_manifest_path=item["manifest_path"],
            enqueue_only=True,
            file_id=file_id,
            now=clock_fn,
        )
        slot_record = {
            "owner_slot": item["owner_slot"],
            "role": item["role"],
            "source_run_id": item["source_run_id"],
            "staged_manifest_sha256": item["manifest_sha256"],
            "status": batch["status"],
            "source_coverage": batch["source_coverage"],
            "pdf_reference_count": batch["pdf_reference_count"],
            "processing_run_id": batch["processing_run_id"],
            "receipt_path": batch["receipt_path"],
            "cannot_confirm": batch.get("cannot_confirm", []),
        }
        slot_results.append(slot_record)

    with SafeRoot(isolated_data_root).kernel_lock(f"external_sources/zsxq_hourly/.pdf-enqueue-{iso_day}.lock"):
        return _write_enqueue_summary(isolated_data_root, iso_day, manifests, slot_results, recorded_at=clock_fn())


def _write_enqueue_summary(isolated_data_root, iso_day, manifests, slot_results, *, recorded_at):
    root = Path(isolated_data_root).resolve()
    index_path = root / "external_sources" / "zsxq_hourly" / "zsxq_pdf_ingestion_index.json"
    index_raw = index_path.read_bytes()
    index_doc = json.loads(index_raw.decode("utf-8"))
    compact_day = iso_day.replace("-", "")
    prior = read_pdf_partial_enqueue_summary(root, iso_day) or {}
    valid = {(item["source_run_id"], item["owner_slot"], item["manifest_sha256"]) for item in manifests}
    slots = {
        rec["source_run_id"]: rec
        for rec in prior.get("slots", [])
        if prior.get("queue_data_root") == str(root) and prior.get("trade_date") == iso_day
        and isinstance(rec, dict)
        and (rec.get("source_run_id"), rec.get("owner_slot"), rec.get("staged_manifest_sha256")) in valid
    }
    slots.update({rec["source_run_id"]: rec for rec in slot_results})
    day_docs = [row for row in index_doc.get("documents", {}).values()
                if isinstance(row, dict) and isinstance(row.get("source"), dict)
                and row["source"].get("trade_date") == compact_day and row["source"].get("source_run_id") in slots]
    counts = Counter(row["source"]["source_run_id"] for row in day_docs)
    by_slot: Counter[str] = Counter()
    for source_run_id, rec in slots.items():
        rec["enqueued_document_keys"] = counts[source_run_id]
        by_slot[rec["owner_slot"]] += counts[source_run_id]
    receipt = {
        "schema_version": RECEIPT_SCHEMA,
        "trade_date": iso_day,
        "compact_date": compact_day,
        "recorded_at": recorded_at.isoformat(),
        "status": "PARTIAL_ENQUEUED" if day_docs else "EMPTY",
        "owner_data_root_mutated": False,
        "queue_data_root": str(root),
        "queue_index_path": str(index_path),
        "queue_index_sha256": _sha256_bytes(index_raw),
        "total_unique_enqueued_documents": len(day_docs),
        "engine_binding_pending_count": sum(row.get("engine_binding_pending") is True for row in day_docs),
        "slots": list(slots.values()),
        "by_slot": dict(by_slot),
        **SAFE,
    }
    out_path = receipt_path_for_day(root, iso_day)
    _atomic_write_json(out_path, receipt)
    return receipt


def _read_queue_accounting(root: Path, day: str, receipt: dict[str, Any]) -> dict[str, Any]:
    """Read the current private consumer index without touching its owner sources."""
    from v4_core.composite_manifest import read_json_file

    index_rel = Path("external_sources/zsxq_hourly/zsxq_pdf_ingestion_index.json")
    day = _normalize_iso_day(day).replace("-", "")
    try:
        index, digest = read_json_file(root, index_rel)
        scope = {slot["source_run_id"] for slot in receipt["slots"]}
        if not scope or receipt.get("queue_data_root") != str(root):
            raise ValueError("PDF_QUEUE_ACCOUNTING_SCOPE_UNBOUND")
        docs = index["documents"]
        if not isinstance(docs, dict):
            raise ValueError("PDF_QUEUE_ACCOUNTING_INDEX_INVALID")
        counts: Counter[str] = Counter()
        identities: set[tuple[str, ...]] = set()
        attachment_file_ids: set[str] = set()
        matched = 0
        for key, row in docs.items():
            source = row.get("source")
            if (not isinstance(source, dict) or source.get("trade_date") != day
                    or source.get("source_run_id") not in scope):
                continue
            matched += 1
            identity = tuple(source[name] for name in ("source_run_id", "group_id", "topic_id", "file_id"))
            if not all(isinstance(value, str) and value for value in identity):
                raise ValueError("PDF_QUEUE_ACCOUNTING_SOURCE_INVALID")
            identities.add(identity)
            attachment_file_ids.add(identity[-1])
            if not re.fullmatch(r"[a-f0-9]{64}", key) or source.get("document_key") != key:
                raise ValueError("PDF_QUEUE_ACCOUNTING_DOCUMENT_KEY_INVALID")
            runs = row.get("engine_runs") or {}
            if not isinstance(runs, dict):
                raise ValueError("PDF_QUEUE_ACCOUNTING_ENGINE_INVALID")
            latest = max(
                ((ident, run) for ident, run in runs.items() if isinstance(run, dict)),
                key=lambda item: (str(item[1].get("updated_at") or item[1].get("completed_at")
                                      or item[1].get("created_at") or ""), item[0]), default=None,
            )
            state = latest[1].get("status") if latest else "PENDING" if row.get("engine_binding_pending") is True else None
            counts[state if state in {"READY", "FAILED", "PENDING", "PROCESSING", "PARTIAL"} else "UNKNOWN"] += 1
        expected = receipt["total_unique_enqueued_documents"]
        return {
            "status": "READY" if matched == expected and not counts["UNKNOWN"] and matched == len(identities)
            else "CANNOT_CONFIRM",
            "expected": expected, "accounted": matched,
            "successful": counts["READY"], "failed": counts["FAILED"],
            "pending": counts["PENDING"] + counts["PROCESSING"] + counts["PARTIAL"],
            "partial": counts["PARTIAL"], "unknown": counts["UNKNOWN"],
            "duplicate_document_identities": matched - len(identities),
            "repeated_source_attachments": matched - len(attachment_file_ids),
            "current_index_sha256": digest,
        }
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return {"status": "CANNOT_CONFIRM", "reason": "PDF_QUEUE_ACCOUNTING_INDEX_UNAVAILABLE_OR_INVALID"}


def read_pdf_partial_enqueue_summary(isolated_data_root: Path, day: str) -> dict[str, Any] | None:
    """Read-only API helper: return verified PDF PARTIAL enqueue summary for day if present."""
    path = receipt_path_for_day(isolated_data_root, day)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get("schema_version") != RECEIPT_SCHEMA:
        return None
    if any(doc.get(k) is not v for k, v in SAFE.items()):
        return None
    return {
        **doc,
        "receipt_file": str(path),
        "receipt_sha256": _sha256_bytes(raw),
        "queue_accounting": _read_queue_accounting(Path(isolated_data_root), day, doc),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isolated-data-root", type=Path, required=True)
    parser.add_argument("--owner-data-root", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--owner-slot")
    parser.add_argument("--file-id")
    args = parser.parse_args()
    result = enqueue_staged_partial_pdfs(args.isolated_data_root, args.owner_data_root, args.date,
                                        owner_slot=args.owner_slot, file_id=args.file_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
