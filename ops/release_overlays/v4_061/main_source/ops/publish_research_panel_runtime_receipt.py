"""Project verified A/H research-panel receipts into the V4 runtime graph.

Only dated producer receipts and explicitly supplied pointer/close-review
evidence are read.  The output contains lineage metadata and hashes, never the
business rows or a copy of an upstream payload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import signal
import stat
import sys
import tempfile
import time
from collections.abc import Mapping
from datetime import date as date_type
from datetime import datetime
from pathlib import Path
from typing import Any


from ops.research_panel_runtime_cas import accepted_lane_statuses, commit_lane
from ops.research_panel_runtime_coverage import verify_a_qfq_coverage


SCHEMA = "v3_5.runtime_graph.research_panel_status.v1"
SAFETY_FLAGS = {
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_DATE = re.compile(r"^\d{8}$")
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
_CAS_FIELDS = frozenset(
    {
        "canonical_sha256",
        "supersedes_sha256",
        "attempt_status",
        "publication_status",
        "no_op",
        "degradation_rejected",
        "conflict_rejected",
        "supersession_rejected",
    }
)
_MISSING = object()
# The dispatcher gives this child 300s. Reserve time for diagnostics and exit.
_A_EVIDENCE_SECONDS = 115
_HK_EVIDENCE_SECONDS = 30
_COMMIT_SECONDS = 20


class EvidenceError(ValueError):
    """Raised when an explicitly supplied evidence chain is not provable."""


class EvidencePhaseTimeout(RuntimeError):
    def __init__(self, phase: str, seconds: float):
        self.phase = phase
        self.seconds = seconds
        super().__init__(f"RUNTIME_EVIDENCE_PHASE_TIMEOUT:{phase}")


def _run_cli_phase(phase, seconds, operation, *args, **kwargs):
    """Bound a phase in this one-shot CLI process; publish timing on stderr."""
    def expired(_signum, _frame):
        raise EvidencePhaseTimeout(phase, seconds)

    started = time.monotonic()
    previous = signal.signal(signal.SIGALRM, expired)
    status = "FAILED"
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        result = operation(*args, **kwargs)
        status = "COMPLETE"
        return result
    except EvidencePhaseTimeout:
        status = "TIMEOUT"
        raise
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        print(json.dumps({
            "event": "RESEARCH_PANEL_RUNTIME_EVIDENCE_PHASE",
            "phase": phase,
            "status": status,
            "duration_seconds": round(time.monotonic() - started, 3),
            "timeout_seconds": seconds,
        }, sort_keys=True), file=sys.stderr, flush=True)


def _path_text(value: Path | str) -> str:
    try:
        text = os.fspath(value)
    except TypeError as error:
        raise EvidenceError("PATH_UNSAFE") from error
    if isinstance(text, bytes):
        raise EvidenceError("PATH_UNSAFE")
    if "\\" in text or _WINDOWS_DRIVE.match(text):
        raise EvidenceError("PATH_UNSAFE")
    return text


def _absolute_unresolved(value: Path | str) -> Path:
    text = os.path.expanduser(_path_text(value))
    path = Path(os.path.abspath(text))
    lowered = {part.casefold() for part in path.parts}
    if "desktop" in lowered or "windows" in lowered:
        raise EvidenceError("PATH_UNSAFE")
    _assert_no_symlink_ancestors(path)
    return path


def _assert_no_symlink_ancestors(path: Path) -> None:
    absolute = Path(os.path.abspath(str(path)))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            metadata = os.lstat(current)
        except FileNotFoundError:
            continue
        except OSError as error:
            raise EvidenceError("PATH_UNSAFE") from error
        if stat.S_ISLNK(metadata.st_mode):
            raise EvidenceError("PATH_UNSAFE")


def _within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath((str(path), str(root))) == str(root)
    except ValueError:
        return False


def _is_documents_candidate_path(path: Path) -> bool:
    base = Path("/Users/lexi/Documents/Codex/2026-08-13")
    try:
        relative = path.relative_to(base)
    except ValueError:
        return False
    return bool(relative.parts) and relative.parts[0].startswith("v35-stage-selection-")


def _formal_data_root() -> Path:
    return Path.home() / "Library" / "Application Support" / "com.lexi.v4.local" / "state" / "data"


def _formal_app_root() -> Path:
    return _formal_data_root().parents[1]


def _formal_v35_state_root() -> Path:
    return Path.home() / "Library" / "Application Support" / "com.lexi.v35.local" / "state"


def _allowed_data_root(value: Path | str) -> Path:
    path = _absolute_unresolved(value)
    if not (_within(path, _formal_data_root()) or _within(path, _formal_v35_state_root() / "data")
            or _is_documents_candidate_path(path)):
        raise EvidenceError("PATH_UNSAFE")
    return path


def _allowed_input_path(value: Path | str) -> Path:
    path = _absolute_unresolved(value)
    if not (_within(path, _formal_app_root()) or _within(path, _formal_v35_state_root())
            or _is_documents_candidate_path(path)):
        raise EvidenceError("PATH_UNSAFE")
    return path


def _date(value: Any) -> str:
    text = str(value or "")
    if not _DATE.fullmatch(text):
        raise EvidenceError("DATE_INVALID")
    try:
        datetime.strptime(text, "%Y%m%d")
    except ValueError as error:
        raise EvidenceError("DATE_INVALID") from error
    return text


def _read_json(path: Path) -> dict[str, Any]:
    _assert_no_symlink_ancestors(path)
    if path.is_symlink() or not path.is_file():
        raise EvidenceError(f"EVIDENCE_FILE_UNAVAILABLE:{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise EvidenceError(f"EVIDENCE_JSON_UNREADABLE:{path}") from error
    if not isinstance(payload, Mapping):
        raise EvidenceError(f"EVIDENCE_JSON_NOT_OBJECT:{path}")
    return dict(payload)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as error:
        raise EvidenceError(f"EVIDENCE_FILE_UNREADABLE:{path}") from error
    return digest.hexdigest()


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    _assert_no_symlink_ancestors(path.parent)
    if path.is_symlink():
        raise EvidenceError(f"OUTPUT_PATH_UNSAFE:{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _safe_false(payload: Mapping[str, Any]) -> bool:
    return all(payload.get(name) is False for name in SAFETY_FLAGS)


def _exact_producer_receipt(root: Path | str, lane: str, business_date: str) -> Path:
    base = _allowed_input_path(root)
    path = _allowed_input_path(base / f"{lane.lower()}-{business_date}.json")
    if path.is_symlink() or not path.is_file():
        raise EvidenceError(f"PRODUCER_RECEIPT_MISSING:{lane}:{business_date}")
    return path


_DATE_FIELDS = frozenset(("trade_date", "target_date", "business_date", "signal_date"))


def _normalise_artifact_date(value: Any) -> str:
    if isinstance(value, (datetime, date_type)):
        text = value.isoformat()
    else:
        text = str(value).strip()
    compact = re.sub(r"[^0-9]", "", text)
    candidate = compact[:8]
    if not _DATE.fullmatch(candidate):
        raise EvidenceError("POINTER_DATE_INVALID")
    try:
        datetime.strptime(candidate, "%Y%m%d")
    except ValueError as error:
        raise EvidenceError("POINTER_DATE_INVALID") from error
    return candidate


def _logical_trade_date_values(reader):
    """Project exact visible dates from logical UPSERT blocks without resolving row values.

    A newer block can only replace the same (symbol, trade_date) key. Block
    symbol scopes and anchor exclusions determine whether a date has any
    visible key. If a block key type requires alignment, use the full reader
    because physical and aligned keys can compare differently.
    """
    import pyarrow as pa
    import pyarrow.compute as pc
    from ops.research_panel_logical import KEYS

    excluded = reader.value.get("excluded_symbols", [])
    if (not isinstance(reader.value.get("projection", {}), Mapping)
            or not isinstance(excluded, list) or any(not isinstance(code, str) for code in excluded)):
        return None
    key_types = tuple(reader.schema_arrow.field(name).type for name in KEYS)
    dates = set()
    for index, block in enumerate(reader.blocks):
        with reader._file(index) as handle:
            if any(name not in handle.schema_arrow.names or handle.schema_arrow.field(name).type != field_type
                   for name, field_type in zip(KEYS, key_types, strict=True)):
                return None
            for batch in handle.iter_batches(columns=KEYS, batch_size=500_000):
                table = reader._scope(pa.Table.from_batches([batch]), block)
                if excluded:
                    symbols = table["ts_code"]
                    if pa.types.is_dictionary(symbols.type):
                        symbols = pc.cast(symbols, symbols.type.value_type)
                    table = table.filter(pc.invert(pc.is_in(symbols, value_set=pa.array(excluded, type=symbols.type))))
                dates.update(value for value in pc.unique(table["trade_date"]).to_pylist() if value is not None)
    return dates


def _artifact_dates(path: Path) -> set[str]:
    """Read all valid date-column values from a pointed artifact."""

    if path.suffix.lower() == ".parquet":
        try:
            import pyarrow.compute as pc
            from ops.research_panel_logical import LogicalFile, parquet

            parquet_file = parquet.ParquetFile(path)
            schema_names = set(parquet_file.schema.names)
            date_column = next(
                (name for name in ("trade_date", "target_date", "business_date", "signal_date") if name in schema_names),
                None,
            )
            if date_column is None:
                return set()
            if date_column == "trade_date" and isinstance(parquet_file, LogicalFile):
                values = _logical_trade_date_values(parquet_file)
                if values is not None:
                    return {_normalise_artifact_date(value) for value in values}
            seen: set[str] = set()
            for batch in parquet_file.iter_batches(columns=[date_column], batch_size=500_000):
                for value in pc.unique(batch.column(0)).to_pylist():
                    if value is not None:
                        seen.add(_normalise_artifact_date(value))
            return seen
        except EvidencePhaseTimeout:
            raise
        except Exception as error:
            raise EvidenceError(f"POINTER_ARTIFACT_UNREADABLE:{path}") from error
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise EvidenceError(f"POINTER_ARTIFACT_UNREADABLE:{path}") from error
    values: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                if key in _DATE_FIELDS and child not in (None, ""):
                    if isinstance(child, list):
                        values.update(_normalise_artifact_date(item) for item in child if item not in (None, ""))
                    else:
                        values.add(_normalise_artifact_date(child))
                if isinstance(child, Mapping | list):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload)
    return values


def _pointer_evidence(pointer: Path | str | None, business_date: str, role: str) -> dict[str, Any]:
    if pointer is None:
        raise EvidenceError(f"{role.upper()}_POINTER_MISSING")
    try:
        pointer_path = _allowed_input_path(pointer)
    except EvidenceError as error:
        try:
            lexical_pointer = Path(os.path.abspath(os.path.expanduser(_path_text(pointer))))
        except (EvidenceError, TypeError, ValueError):
            lexical_pointer = None
        if lexical_pointer is not None and lexical_pointer.is_symlink():
            raise EvidenceError(f"{role.upper()}_POINTER_UNAVAILABLE") from error
        raise EvidenceError(f"{role.upper()}_POINTER_UNSAFE") from error
    if pointer_path.is_symlink() or not pointer_path.is_file():
        raise EvidenceError(f"{role.upper()}_POINTER_UNAVAILABLE")
    try:
        raw = pointer_path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as error:
        raise EvidenceError(f"{role.upper()}_POINTER_UNREADABLE") from error
    target_text = raw
    if raw.startswith("{"):
        try:
            pointer_payload = json.loads(raw)
        except json.JSONDecodeError as error:
            raise EvidenceError(f"{role.upper()}_POINTER_MALFORMED") from error
        if not isinstance(pointer_payload, Mapping):
            raise EvidenceError(f"{role.upper()}_POINTER_MALFORMED")
        target_text = str(
            pointer_payload.get("artifact_path")
            or pointer_payload.get("path")
            or pointer_payload.get("target")
            or ""
        )
    if not target_text:
        raise EvidenceError(f"{role.upper()}_POINTER_TARGET_MISSING")
    try:
        target = Path(target_text).expanduser()
        if not target.is_absolute():
            target = pointer_path.parent / target
        target = _allowed_input_path(target)
    except (EvidenceError, TypeError, ValueError) as error:
        raise EvidenceError(f"{role.upper()}_POINTER_TARGET_UNSAFE") from error
    if target.is_symlink() or not target.is_file():
        raise EvidenceError(f"{role.upper()}_POINTER_TARGET_UNAVAILABLE")
    dates = _artifact_dates(target)
    if not dates:
        raise EvidenceError(f"{role.upper()}_POINTER_DATE_COLUMN_MISSING")
    minimum, maximum = min(dates), max(dates)
    if maximum > business_date:
        raise EvidenceError(
            f"{role.upper()}_POINTER_DATE_AFTER_TARGET:min={minimum}:max={maximum}:count={len(dates)}"
        )
    if maximum < business_date:
        raise EvidenceError(
            f"{role.upper()}_POINTER_DATE_BEFORE_TARGET:min={minimum}:max={maximum}:count={len(dates)}"
        )
    return {
        "pointer_path": str(pointer_path),
        "artifact_path": str(target),
        "artifact_sha256": _sha256(target),
        "artifact_date": business_date,
    }


def _finite_number(value: Any, field: str, *, minimum: float = 0.0, maximum: float | None = None, integer: bool = False) -> int | float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise EvidenceError(f"{field}_NUMERIC_INVALID")
    number = float(value)
    if not math.isfinite(number) or number < minimum or (maximum is not None and number > maximum):
        raise EvidenceError(f"{field}_NUMERIC_INVALID")
    if integer and number != math.floor(number):
        raise EvidenceError(f"{field}_NUMERIC_INVALID")
    return int(number) if integer else number


def _a_row_count(receipt: Mapping[str, Any]) -> tuple[int, str, int | None]:
    if "row_count" in receipt and receipt.get("row_count") is not None:
        return int(_finite_number(receipt.get("row_count"), "A_ROW_COUNT", integer=True)), "receipt.row_count", None
    formula = receipt.get("formula")
    sync = receipt.get("sync")
    authority = formula.get("authority") if isinstance(formula, Mapping) else None
    selector_rows = authority.get("selector_increment_rows") if isinstance(authority, Mapping) else None
    file_count = sync.get("target_date_file_count") if isinstance(sync, Mapping) else None
    if selector_rows is not None and file_count is not None:
        projected = int(_finite_number(selector_rows, "A_SELECTOR_INCREMENT_ROWS", integer=True))
        verified_files = int(_finite_number(file_count, "A_TARGET_DATE_FILE_COUNT", integer=True))
        if verified_files > 0:
            return projected, "formula.authority.selector_increment_rows", verified_files
    return 0, "unavailable", None


def _validate_date_fields(payload: Mapping[str, Any], expected: str, *, prefix: str) -> None:
    for field in ("through_date", "target_date", "date"):
        if field in payload and str(payload[field]) != expected:
            raise EvidenceError(f"{prefix}_DATE_MISMATCH:{field}")


def _validate_hash_fields(payload: Mapping[str, Any], *, prefix: str, allow_empty: bool = False) -> None:
    for field in ("sha256", "source_sha256", "panel_sha256"):
        if field not in payload:
            continue
        if not isinstance(payload[field], str):
            raise EvidenceError(f"{prefix}_HASH_INVALID:{field}")
        if allow_empty and payload[field] == "":
            continue
        if not _SHA256.fullmatch(payload[field]):
            raise EvidenceError(f"{prefix}_HASH_INVALID:{field}")


def _canonical_sha(payload: Mapping[str, Any]) -> str:
    canonical = {key: value for key, value in payload.items() if key not in _CAS_FIELDS}
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _nested_rebuild_reason(value: Any) -> str:
    if isinstance(value, Mapping):
        if value.get("authority_status") == "REBUILD_REQUIRED":
            return "SYNC_AUTHORITY_REBUILD_REQUIRED"
        if value.get("quarantined_rebuild_symbols") not in (None, 0, "0"):
            return "SYNC_QUARANTINED_REBUILD_SYMBOLS"
        if value.get("rebuild_candidates_promoted") is False:
            return "SYNC_REBUILD_CANDIDATES_NOT_PROMOTED"
        for key, child in value.items():
            reason = _nested_rebuild_reason(child)
            if reason:
                return reason
    elif isinstance(value, list):
        for child in value:
            reason = _nested_rebuild_reason(child)
            if reason:
                return reason
    return ""


def _base(node_id: str, business_date: str, source: Path, source_sha: str, *, status: str, reason: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA,
        "node_id": node_id,
        "business_date": business_date,
        "status": status,
        "effective_status": status,
        "reason": reason,
        "source_receipt_path": str(source),
        "source_receipt_sha256": source_sha,
        "row_count": 0,
        "coverage_rate": 0.0,
        **SAFETY_FLAGS,
    }


def _publish_a(
    business_date: str,
    producer_receipt_root: Path | str,
    selector_pointer: Path | str | None,
    backtest_pointer: Path | str | None,
) -> dict[str, Any]:
    try:
        source = _exact_producer_receipt(producer_receipt_root, "A", business_date)
        source_sha = _sha256(source)
        receipt = _read_json(source)
        if receipt.get("target_date") != business_date:
            raise EvidenceError("A_RECEIPT_DATE_MISMATCH")
        producer_status = str(receipt.get("status") or "").upper()
        if producer_status not in {"READY", "PARTIAL"}:
            raise EvidenceError(f"A_PRODUCER_NOT_READY:{receipt.get('status')}")
        if not _safe_false(receipt):
            raise EvidenceError("A_RECEIPT_SAFETY_MISMATCH")
        _validate_date_fields(receipt, business_date, prefix="A_RECEIPT")
        _validate_hash_fields(receipt, prefix="A_RECEIPT", allow_empty=True)
        selector = _pointer_evidence(selector_pointer, business_date, "selector")
        backtest = _pointer_evidence(backtest_pointer, business_date, "backtest")
        reason = _nested_rebuild_reason(receipt.get("sync", receipt)) or _nested_rebuild_reason(receipt)
        if producer_status == "PARTIAL":
            if not reason:
                raise EvidenceError("A_PRODUCER_PARTIAL_REASON_MISSING")
            accepted_files = receipt.get("accepted_target_date_file_count")
            if isinstance(accepted_files, bool) or (
                accepted_files is not None and (not isinstance(accepted_files, int) or accepted_files <= 0)
            ):
                raise EvidenceError("A_PRODUCER_PARTIAL_EMPTY_ACCEPTED")
        status = "PARTIAL" if reason else "READY"
        result = _base("ashare_research_panel", business_date, source, source_sha, status=status, reason=reason or "READY")
        row_count, row_count_source, row_count_authority_file_count = _a_row_count(receipt)
        coverage_unavailable = "coverage_rate" not in receipt or receipt.get("coverage_rate") is None
        coverage_rate = (
            0.0
            if coverage_unavailable
            else _finite_number(receipt.get("coverage_rate"), "A_COVERAGE_RATE", maximum=1.0)
        )
        if producer_status == "PARTIAL":
            if row_count <= 0:
                raise EvidenceError("A_PRODUCER_PARTIAL_EMPTY_ROWS")
            if not coverage_unavailable and coverage_rate <= 0.0:
                raise EvidenceError("A_PRODUCER_PARTIAL_ZERO_COVERAGE")
        if ((row_count_source != "unavailable" and row_count <= 0)
                or (not coverage_unavailable and coverage_rate <= 0)):
            raise EvidenceError("A_PRODUCER_EMPTY_OUTPUT")
        qfq = verify_a_qfq_coverage(
            receipt, business_date=business_date, row_count=row_count, coverage_rate=coverage_rate,
            artifact_hashes={role: evidence["artifact_sha256"] for role, evidence in
                             (("selector", selector), ("backtest", backtest))},
            allowed_input_path=_allowed_input_path,
        )
        if row_count <= 0 or coverage_unavailable or coverage_rate < 1 or (
            qfq and qfq["qfq_accepted_coverage_rate"] < 1
        ):
            result.update(status="PARTIAL", effective_status="PARTIAL",
                          reason=reason or "A_ACCEPTED_COVERAGE_PARTIAL")
        result.update(qfq)
        if row_count_source == "unavailable":
            result["reason"] = f"{result['reason']};A_ROW_COUNT_UNAVAILABLE"
        if coverage_unavailable:
            result["reason"] = f"{result['reason']};A_COVERAGE_UNAVAILABLE"
        result.update(
            {
                "row_count": row_count,
                "coverage_rate": coverage_rate,
                "row_count_source": row_count_source,
                "selector_pointer_path": selector["pointer_path"],
                "selector_artifact_path": selector["artifact_path"],
                "selector_artifact_sha256": selector["artifact_sha256"],
                "backtest_pointer_path": backtest["pointer_path"],
                "backtest_artifact_path": backtest["artifact_path"],
                "backtest_artifact_sha256": backtest["artifact_sha256"],
                "sync_authority_status": (receipt.get("sync") or {}).get("authority_status") if isinstance(receipt.get("sync"), Mapping) else None,
            }
        )
        if row_count_authority_file_count is not None:
            result["row_count_authority_file_count"] = row_count_authority_file_count
        return result
    except (EvidenceError, TypeError, ValueError) as error:
        try:
            source = _exact_producer_receipt(producer_receipt_root, "A", business_date)
            source_sha = _sha256(source)
        except EvidenceError:
            source = Path(os.path.abspath(os.path.expanduser(str(producer_receipt_root)))) / f"a-{business_date}.json"
            source_sha = ""
        return _base("ashare_research_panel", business_date, source, source_sha, status="CANNOT_CONFIRM", reason=str(error))


def _close_review_evidence(
    business_date: str,
    review_path: Path | str | None,
    receipt_path: Path | str | None,
) -> dict[str, Any]:
    if review_path is None or receipt_path is None:
        raise EvidenceError("HK_CLOSE_REVIEW_RECEIPT_MISSING")
    review = _allowed_input_path(review_path)
    receipt = _allowed_input_path(receipt_path)
    payload = _read_json(review)
    if payload.get("trade_date") != business_date:
        raise EvidenceError("HK_CLOSE_REVIEW_DATE_MISMATCH")
    review_status = payload.get("status")
    if review_status not in {"MODEL_REVIEW_READY", "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE"}:
        raise EvidenceError(f"HK_CLOSE_REVIEW_NOT_READY:{review_status}")
    if not _safe_false(payload):
        raise EvidenceError("HK_CLOSE_REVIEW_SAFETY_MISMATCH")
    review_sha = _sha256(review)
    receipt_payload = _read_json(receipt)
    if (
        receipt_payload.get("trade_date") != business_date
        or receipt_payload.get("source_sha256") != review_sha
        or Path(str(receipt_payload.get("payload_path") or "")).name != review.name
    ):
        raise EvidenceError("HK_CLOSE_REVIEW_RECEIPT_MISMATCH")
    cannot_confirm = (
        ["HK_CLOSE_REVIEW_PARTIAL_STAGE_EVIDENCE"]
        if review_status == "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE"
        else []
    )
    return {
        "close_review_status": review_status,
        "close_review_cannot_confirm": cannot_confirm,
        "close_review_path": str(review),
        "close_review_sha256": review_sha,
        "close_review_receipt_path": str(receipt),
        "close_review_receipt_sha256": _sha256(receipt),
    }


def _publish_hk(
    business_date: str,
    producer_receipt_root: Path | str,
    close_review_path: Path | str | None,
    close_review_receipt_path: Path | str | None,
) -> dict[str, Any]:
    try:
        source = _exact_producer_receipt(producer_receipt_root, "HK", business_date)
        source_sha = _sha256(source)
        receipt = _read_json(source)
        if receipt.get("target_date") != business_date:
            raise EvidenceError("HK_RECEIPT_DATE_MISMATCH")
        if receipt.get("status") != "READY":
            raise EvidenceError(f"HK_PRODUCER_NOT_READY:{receipt.get('status')}")
        if not _safe_false(receipt):
            raise EvidenceError("HK_RECEIPT_SAFETY_MISMATCH")
        _validate_date_fields(receipt, business_date, prefix="HK_RECEIPT")
        _validate_hash_fields(receipt, prefix="HK_RECEIPT")
        authority = receipt.get("authority")
        if authority is not None:
            if not isinstance(authority, Mapping):
                raise EvidenceError("HK_AUTHORITY_INVALID")
            _validate_date_fields(authority, business_date, prefix="HK_AUTHORITY")
            _validate_hash_fields(authority, prefix="HK_AUTHORITY")
        row_count = int(_finite_number(receipt.get("row_count"), "HK_ROW_COUNT", integer=True))
        coverage_rate = _finite_number(receipt.get("coverage_rate"), "HK_COVERAGE_RATE", maximum=1.0)
        digest = next(
            (str(receipt.get(field)) for field in ("sha256", "panel_sha256", "source_sha256") if receipt.get(field) not in (None, "")),
            "",
        )
        if row_count <= 0 or coverage_rate <= 0.0 or not _SHA256.fullmatch(digest):
            raise EvidenceError("HK_PRODUCER_ARTIFACT_NOT_READY")
        close = _close_review_evidence(business_date, close_review_path, close_review_receipt_path)
        partial_reasons = close.pop("close_review_cannot_confirm", [])
        lane_status = "PARTIAL" if partial_reasons else "READY"
        lane_reason = partial_reasons[0] if partial_reasons else "READY"
        result = _base("hkconnect_research_panel", business_date, source, source_sha, status=lane_status, reason=lane_reason)
        if partial_reasons:
            result["cannot_confirm"] = partial_reasons
        result.update({"row_count": row_count, "coverage_rate": coverage_rate, "producer_artifact_sha256": digest, **close})
        return result
    except (EvidenceError, TypeError, ValueError) as error:
        try:
            source = _exact_producer_receipt(producer_receipt_root, "HK", business_date)
            source_sha = _sha256(source)
        except EvidenceError:
            source = Path(os.path.abspath(os.path.expanduser(str(producer_receipt_root)))) / f"hk-{business_date}.json"
            source_sha = ""
        return _base("hkconnect_research_panel", business_date, source, source_sha, status="CANNOT_CONFIRM", reason=str(error))


def _supersedes_for_lane(value: str | Mapping[str, Any] | None, lane: str) -> str | None:
    if isinstance(value, Mapping):
        raw = value.get(lane)
    else:
        raw = value
    if raw in (None, ""):
        return None
    if not isinstance(raw, str) or not _SHA256.fullmatch(raw):
        raise EvidenceError("SUPERSEDES_SHA256_INVALID")
    return raw.lower()


def _commit_lane(
    destination: Path,
    attempted: Mapping[str, Any],
    *,
    supersedes_sha256: str | None,
) -> dict[str, Any]:
    return commit_lane(
        destination, attempted, supersedes_sha256=supersedes_sha256,
        canonical_sha=_canonical_sha, atomic_json=_atomic_json,
    )


def publish_research_panel_status(
    *,
    business_date: str,
    data_root: Path | str,
    producer_receipt_root: Path | str,
    selector_pointer: Path | str | None,
    backtest_pointer: Path | str | None,
    close_review_path: Path | str | None = None,
    close_review_receipt_path: Path | str | None = None,
    supersedes_sha256: str | Mapping[str, Any] | None = None,
    _bounded_cli: bool = False,
) -> dict[str, Any]:
    def evidence_phase(name, seconds, operation, *args, **kwargs):
        if _bounded_cli:
            return _run_cli_phase(name, seconds, operation, *args, **kwargs)
        return operation(*args, **kwargs)

    date = _date(business_date)
    root = _allowed_data_root(data_root)
    output_dir = root / "runtime_graph" / "evidence" / "research_panel_status" / date
    a_status = evidence_phase(
        "A_EVIDENCE", _A_EVIDENCE_SECONDS, _publish_a, date, producer_receipt_root, selector_pointer, backtest_pointer,
    )
    hk_status = evidence_phase(
        "HK_EVIDENCE", _HK_EVIDENCE_SECONDS, _publish_hk, date, producer_receipt_root, close_review_path, close_review_receipt_path,
    )
    destinations = {
        "A": output_dir / "ashare_research_panel.json",
        "HK": output_dir / "hkconnect_research_panel.json",
    }
    a_supersedes = _supersedes_for_lane(supersedes_sha256, "A")
    hk_supersedes = _supersedes_for_lane(supersedes_sha256, "HK")
    a_status = evidence_phase("A_COMMIT", _COMMIT_SECONDS, _commit_lane, destinations["A"], a_status, supersedes_sha256=a_supersedes)
    hk_status = evidence_phase("HK_COMMIT", _COMMIT_SECONDS, _commit_lane, destinations["HK"], hk_status, supersedes_sha256=hk_supersedes)
    return {
        "schema_version": SCHEMA,
        "business_date": date,
        "lanes": {"A": a_status, "HK": hk_status},
        "paths": {lane: str(path) for lane, path in destinations.items()},
        **SAFETY_FLAGS,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish research-panel runtime evidence metadata")
    parser.add_argument("--date", required=True)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--producer-receipt-root", required=True, type=Path)
    parser.add_argument("--selector-pointer", required=True, type=Path)
    parser.add_argument("--backtest-pointer", required=True, type=Path)
    parser.add_argument("--close-review-path", type=Path)
    parser.add_argument("--close-review-receipt", dest="close_review_receipt_path", type=Path)
    parser.add_argument("--supersedes-sha256")
    parser.add_argument("--a-recovery-receipt", type=Path)
    parser.add_argument("--a-recovery-sha256")
    try:
        args = parser.parse_args(argv)
        supersedes_arg: str | Mapping[str, Any] | None = args.supersedes_sha256
        if isinstance(supersedes_arg, str) and supersedes_arg.strip().startswith("{"):
            parsed_supersedes = json.loads(supersedes_arg)
            if not isinstance(parsed_supersedes, Mapping) or set(parsed_supersedes) - {"A", "HK"}:
                raise EvidenceError("SUPERSEDES_SHA256_INVALID")
            supersedes_arg = parsed_supersedes
        if args.a_recovery_receipt is not None or args.a_recovery_sha256 is not None:
            if args.a_recovery_receipt is None or args.a_recovery_sha256 is None:
                raise EvidenceError("A_RECOVERY_RECEIPT_AND_SHA_REQUIRED")
            from ops.a_qfq_recovery_cas import publish as publish_recovery

            result = publish_recovery(
                sys.modules[__name__], date=args.date, source=args.a_recovery_receipt,
                source_sha=args.a_recovery_sha256, root=args.data_root,
                producer_root=args.producer_receipt_root, selector=args.selector_pointer,
                backtest=args.backtest_pointer, supersedes=supersedes_arg,
            )
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        result = publish_research_panel_status(
            business_date=args.date,
            data_root=args.data_root,
            producer_receipt_root=args.producer_receipt_root,
            selector_pointer=args.selector_pointer,
            backtest_pointer=args.backtest_pointer,
            close_review_path=args.close_review_path,
            close_review_receipt_path=args.close_review_receipt_path,
            supersedes_sha256=supersedes_arg,
            _bounded_cli=True,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0 if accepted_lane_statuses(result, args.date) is not None else 2
    except EvidencePhaseTimeout as error:
        print(json.dumps({"schema_version": SCHEMA, "status": "CANNOT_CONFIRM",
                          "reason": str(error), "phase": error.phase,
                          "timeout_seconds": error.seconds, **SAFETY_FLAGS}, sort_keys=True))
        return 2
    except Exception as error:
        print(json.dumps({"schema_version": SCHEMA, "status": "CANNOT_CONFIRM", "reason": str(error), **SAFETY_FLAGS}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
