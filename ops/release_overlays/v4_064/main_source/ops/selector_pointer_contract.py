"""Single authoritative selector pointer contract builder, atomic publisher, and validator.

Keeps ``CURRENT_SELECTOR_READY_PANEL.txt`` as a plain canonical path line for
existing Data Layer / QFQ readers while publishing exactly one canonical JSON
contract sidecar (``CURRENT_SELECTOR_READY_PANEL.json``) consumed by Review Core
(``review_core.macos_daily.inspect_selector_pointer``).

Invariants:
1. Never guess ``source_date`` or ``target_trade_date`` from filenames or wall clock.
2. Never backdate history with current timestamps.
3. Never create duplicate drift sidecars (``.txt.json`` or ``.metadata.json``).
4. Strictly publish ``<stem>.json`` atomically BEFORE promoting ``<name>.txt``.
5. Fail closed on missing contract, schema mismatch, date/cutoff/hash/generation
   mismatch, or symlinked pointer/target files.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping
from zoneinfo import ZoneInfo

SCHEMA_VERSION = "review_core.selector_pointer.v1"
SIGNAL_READY = "SELECTOR_READY"
_QFQ_PRODUCER = "ops.research_panel_qfq.publish_pair"
LOGICAL_PANEL_MAGIC = b"V4_LOGICAL_PANEL_V1\n"
LOGICAL_PANEL_SCHEMA = "v4.original_panel.arrow_blocks.v1"
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_QFQ_DIR_GEN_RE = re.compile(r"_qfq_([0-9a-f]{8,64})$")
_SAFETY_FLAGS = {
    "RESEARCH_ONLY": True,
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}


class SelectorContractError(ValueError):
    """Fail-closed contract error carrying a stable machine reason code."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}:{detail}" if detail else reason)


def normalize_trade_date(value: Any) -> str:
    """Normalize YYYYMMDD or YYYY-MM-DD to strict YYYYMMDD without guessing."""
    text = str(value or "").strip()
    digits = text.replace("-", "")
    if len(digits) != 8 or not digits.isdigit():
        raise SelectorContractError("SELECTOR_DATE_INVALID", text)
    try:
        datetime.strptime(digits, "%Y%m%d")
    except ValueError as exc:
        raise SelectorContractError("SELECTOR_DATE_INVALID", text) from exc
    return digits


def canonical_contract_path(pointer: Path) -> Path:
    """Return the single authoritative JSON contract path for a selector pointer."""
    pointer_path = Path(pointer)
    if pointer_path.suffix == ".json":
        return pointer_path
    return pointer_path.with_suffix(".json")


def forbidden_drift_sidecars(pointer: Path) -> tuple[Path, ...]:
    """Return legacy/duplicate sidecar paths that must not coexist and drift."""
    pointer_path = Path(pointer)
    return (
        pointer_path.with_name(pointer_path.name + ".json"),
        pointer_path.with_name(f"{pointer_path.stem}.metadata.json"),
    )


def _require_regular_file(path: Path, reason_missing: str, reason_nonregular: str) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = candidate.absolute()
    if candidate.is_symlink():
        raise SelectorContractError(reason_nonregular, f"symlink:{candidate}")
    if not candidate.exists():
        raise SelectorContractError(reason_missing, str(candidate))
    if not candidate.is_file():
        raise SelectorContractError(reason_nonregular, str(candidate))
    return candidate.resolve(strict=True)


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest from raw file bytes."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parquet_file_trade_date_bounds(path: Path) -> tuple[str, str, int]:
    """Read trade_date min/max and row count from one physical parquet file."""
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(path)
    metadata = pf.metadata
    if metadata is None or metadata.num_rows <= 0:
        raise SelectorContractError("SELECTOR_PARQUET_EMPTY", str(path))
    trade_date_idx = None
    for idx in range(len(metadata.schema)):
        if metadata.schema.column(idx).name == "trade_date":
            trade_date_idx = idx
            break
    if trade_date_idx is None:
        raise SelectorContractError("SELECTOR_PARQUET_MISSING_TRADE_DATE", str(path))
    min_date: str | None = None
    max_date: str | None = None
    stats_complete = metadata.num_row_groups > 0
    for rg_idx in range(metadata.num_row_groups):
        stats = metadata.row_group(rg_idx).column(trade_date_idx).statistics
        if stats is None or not getattr(stats, "has_min_max", False):
            stats_complete = False
            break
        if getattr(stats, "null_count", 0) not in (None, 0):
            raise SelectorContractError("SELECTOR_PARQUET_NULL_TRADE_DATE", str(path))
        rg_min = normalize_trade_date(stats.min)
        rg_max = normalize_trade_date(stats.max)
        min_date = rg_min if min_date is None or rg_min < min_date else min_date
        max_date = rg_max if max_date is None or rg_max > max_date else max_date
    if not stats_complete or max_date is None or min_date is None:
        table = pq.read_table(path, columns=["trade_date"])
        raw_vals = table.column("trade_date").to_pylist()
        normalized = [normalize_trade_date(v) for v in raw_vals]
        if not normalized:
            raise SelectorContractError("SELECTOR_PARQUET_EMPTY", str(path))
        min_date = min(normalized)
        max_date = max(normalized)
    return min_date, max_date, int(metadata.num_rows)


def _is_logical_panel(path: Path) -> bool:
    with Path(path).open("rb") as handle:
        return handle.read(len(LOGICAL_PANEL_MAGIC)) == LOGICAL_PANEL_MAGIC


def inspect_parquet_dates(path: Path) -> dict[str, Any]:
    """Read real ``trade_date`` bounds and row count from physical or V4 logical parquet."""
    try:
        if _is_logical_panel(path):
            raw = Path(path).read_bytes()
            payload = json.loads(raw[len(LOGICAL_PANEL_MAGIC):].decode("utf-8"))
            if not isinstance(payload, Mapping) or payload.get("schema_version") != LOGICAL_PANEL_SCHEMA:
                raise SelectorContractError("SELECTOR_LOGICAL_SCHEMA_INVALID", str(path))
            blocks = payload.get("blocks")
            if not isinstance(blocks, list) or not blocks:
                raise SelectorContractError("SELECTOR_LOGICAL_BLOCKS_EMPTY", str(path))
            total_rows = int(payload.get("rows") or 0)
            if total_rows <= 0:
                raise SelectorContractError("SELECTOR_PARQUET_EMPTY", str(path))
            min_date: str | None = None
            max_date: str | None = None
            for block in blocks:
                if not isinstance(block, Mapping) or not block.get("path"):
                    raise SelectorContractError("SELECTOR_LOGICAL_BLOCK_INVALID", str(path))
                block_path = _require_regular_file(
                    Path(str(block["path"])),
                    "SELECTOR_LOGICAL_BLOCK_MISSING",
                    "SELECTOR_LOGICAL_BLOCK_NOT_REGULAR",
                )
                b_min, b_max, _ = _parquet_file_trade_date_bounds(block_path)
                min_date = b_min if min_date is None or b_min < min_date else min_date
                max_date = b_max if max_date is None or b_max > max_date else max_date
            return {
                "rows": total_rows,
                "min_trade_date": min_date,
                "max_trade_date": max_date,
                "format": "V4_LOGICAL_PANEL_V1",
                "block_count": len(blocks),
            }

        min_date, max_date, rows = _parquet_file_trade_date_bounds(path)
        return {
            "rows": rows,
            "min_trade_date": min_date,
            "max_trade_date": max_date,
            "format": "PARQUET",
            "block_count": 1,
        }
    except SelectorContractError:
        raise
    except Exception as exc:
        raise SelectorContractError("SELECTOR_PARQUET_UNREADABLE", f"{path}:{exc}") from exc


def next_trading_day(source_date: str, calendar_path: Path, *, market: str = "a_share") -> str:
    """Resolve the next trading day strictly > source_date from an explicit calendar JSON."""
    source = normalize_trade_date(source_date)
    cal_file = _require_regular_file(
        Path(calendar_path),
        "SELECTOR_CALENDAR_MISSING",
        "SELECTOR_CALENDAR_NOT_REGULAR",
    )
    try:
        cal = json.loads(cal_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SelectorContractError("SELECTOR_CALENDAR_INVALID", str(exc)) from exc
    market_cfg = (cal.get("markets") or {}).get(market)
    if not isinstance(market_cfg, Mapping):
        raise SelectorContractError("SELECTOR_CALENDAR_MARKET_MISSING", market)
    holidays: list[tuple[str, str]] = []
    for period in market_cfg.get("holiday_periods") or []:
        holidays.append(
            (normalize_trade_date(period["start"]), normalize_trade_date(period["end"]))
        )
    explicit_holidays = {normalize_trade_date(d) for d in (market_cfg.get("holidays") or [])}
    year_limit = int(cal.get("year") or int(source[:4]))

    cursor = datetime.strptime(source, "%Y%m%d")
    for _ in range(40):
        cursor += timedelta(days=1)
        if cursor.year > year_limit + 1:
            break
        if cursor.weekday() >= 5:
            continue
        ymd = cursor.strftime("%Y%m%d")
        if ymd in explicit_holidays or any(start <= ymd <= end for start, end in holidays):
            continue
        return ymd
    raise SelectorContractError("SELECTOR_NEXT_TRADING_DAY_UNRESOLVED", source)


def normalize_cutoff_timestamp(cutoff: str, expected_source_date: str) -> str:
    """Validate an explicit ISO-8601 cutoff timestamp matching source_date."""
    text = str(cutoff or "").strip()
    if "T" not in text:
        raise SelectorContractError("SELECTOR_CUTOFF_INVALID", text)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SelectorContractError("SELECTOR_CUTOFF_INVALID", text) from exc
    if parsed.tzinfo is None:
        raise SelectorContractError("SELECTOR_CUTOFF_TZ_MISSING", text)
    cutoff_date = parsed.astimezone(SHANGHAI_TZ).strftime("%Y%m%d")
    if cutoff_date != expected_source_date:
        raise SelectorContractError(
            "SELECTOR_CUTOFF_MISMATCH",
            f"cutoff_date={cutoff_date},source_date={expected_source_date}",
        )
    return text


def _validate_generation(generation: Any, selector_path: Path) -> str:
    gen_text = str(generation or "").strip()
    if not gen_text:
        raise SelectorContractError("SELECTOR_GENERATION_MISSING")
    match = _QFQ_DIR_GEN_RE.search(selector_path.parent.name)
    if match:
        dir_prefix = match.group(1)
        if not gen_text.lower().startswith(dir_prefix.lower()):
            raise SelectorContractError(
                "SELECTOR_GENERATION_MISMATCH",
                f"generation={gen_text},dir_prefix={dir_prefix}",
            )
    return gen_text


def _bound_qfq_manifest(panel: Path, manifest_path: Path | None, manifest_sha: str | None, *,
                        generation: str, source_date: str, selector_sha: str) -> tuple[Path, str]:
    from ops.research_panel_logical import META, parquet

    try:
        raw_metadata = (parquet.ParquetFile(panel).schema_arrow.metadata or {}).get(META)
        footer = json.loads(raw_metadata) if raw_metadata else None
    except (OSError, TypeError, ValueError) as exc:
        raise SelectorContractError("SELECTOR_QFQ_METADATA_INVALID") from exc
    if (not isinstance(footer, Mapping) or footer.get("generation_id") != generation
            or normalize_trade_date(footer.get("asof_date")) != source_date):
        raise SelectorContractError("SELECTOR_QFQ_METADATA_INVALID")
    reference = footer.get("generation_manifest_path")
    expected = None
    if isinstance(reference, Mapping):
        expected = reference.get("sha256")
        if not isinstance(expected, str) or not _HEX64_RE.fullmatch(expected):
            raise SelectorContractError("SELECTOR_BOUND_SOURCE_MANIFEST_SHA_MISSING")
        reference = reference.get("path")
    if not isinstance(reference, str) or not reference or not Path(reference).is_absolute():
        raise SelectorContractError("SELECTOR_BOUND_SOURCE_MANIFEST_MISSING")
    bound = _require_regular_file(Path(reference), "SELECTOR_SOURCE_MANIFEST_MISSING",
                                  "SELECTOR_SOURCE_MANIFEST_NOT_REGULAR")
    if manifest_path is not None and _require_regular_file(
            manifest_path, "SELECTOR_SOURCE_MANIFEST_MISSING", "SELECTOR_SOURCE_MANIFEST_NOT_REGULAR") != bound:
        raise SelectorContractError("SELECTOR_BOUND_SOURCE_MANIFEST_PATH_MISMATCH")
    actual = compute_file_sha256(bound)
    for declared in (expected, manifest_sha):
        if declared is not None and actual != str(declared).lower():
            raise SelectorContractError("SELECTOR_SOURCE_MANIFEST_SHA_MISMATCH")
    if expected is None:
        # The deployed string form binds the manifest path. Verify the file in
        # turn owns this exact artifact before signing its digest in the sidecar.
        try:
            with bound.open("rb") as stream:
                raw = stream.read(32 * 1024 * 1024 + 1)
            owner = json.loads(raw) if len(raw) <= 32 * 1024 * 1024 else None
        except (OSError, TypeError, ValueError) as exc:
            raise SelectorContractError("SELECTOR_BOUND_SOURCE_MANIFEST_INVALID") from exc
        sha_matches = hashlib.sha256(raw).hexdigest() == actual
        candidates = owner.get("candidates") if isinstance(owner, Mapping) else None
        hashes = owner.get("candidate_sha256") if isinstance(owner, Mapping) else None
        if (not sha_matches or not isinstance(owner, Mapping) or owner.get("schema") != "a_share_qfq_panel_v1"
                or owner.get("generation_id") != generation or normalize_trade_date(owner.get("asof_date")) != source_date
                or not isinstance(candidates, Mapping) or candidates.get("selector") != str(panel)
                or not isinstance(hashes, Mapping) or hashes.get("selector") != selector_sha):
            raise SelectorContractError("SELECTOR_BOUND_SOURCE_MANIFEST_INVALID")
    return bound, actual


def build_selector_pointer_contract(
    *,
    selector_path: Path,
    source_date: str,
    target_trade_date: str,
    cutoff: str,
    generation: str,
    producer: str,
    source_manifest_path: Path | None = None,
    source_manifest_sha256: str | None = None,
    expected_sha256: str | None = None,
    panel_built_at: str | None = None,
    published_at: str | None = None,
    extra_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build and strictly validate a ``review_core.selector_pointer.v1`` contract."""
    resolved_panel = _require_regular_file(
        Path(selector_path),
        "SELECTOR_PATH_MISSING",
        "SELECTOR_PATH_NOT_REGULAR",
    )
    src_date = normalize_trade_date(source_date)
    tgt_date = normalize_trade_date(target_trade_date)
    if tgt_date <= src_date:
        raise SelectorContractError(
            "SELECTOR_TARGET_TRADE_DATE_NOT_FORWARD",
            f"target_trade_date={tgt_date},source_date={src_date}",
        )
    valid_cutoff = normalize_cutoff_timestamp(cutoff, src_date)
    valid_generation = _validate_generation(generation, resolved_panel)
    if not str(producer or "").strip():
        raise SelectorContractError("SELECTOR_PRODUCER_MISSING")

    actual_sha = compute_file_sha256(resolved_panel)
    if expected_sha256 is not None:
        exp = str(expected_sha256).strip().lower()
        if not _HEX64_RE.fullmatch(exp) or actual_sha != exp:
            raise SelectorContractError(
                "SELECTOR_SHA_MISMATCH",
                f"expected={exp},actual={actual_sha}",
            )
    actual_size = resolved_panel.stat().st_size
    if actual_size <= 0:
        raise SelectorContractError("SELECTOR_FILE_EMPTY", str(resolved_panel))

    pq_info = inspect_parquet_dates(resolved_panel)
    if pq_info["max_trade_date"] != src_date:
        raise SelectorContractError(
            "SELECTOR_PARQUET_MAX_DATE_MISMATCH",
            f"parquet_max={pq_info['max_trade_date']},source_date={src_date}",
        )

    manifest_path_str = ""
    manifest_sha_str = ""
    if str(producer).strip() == _QFQ_PRODUCER:
        bound, manifest_sha_str = _bound_qfq_manifest(
            resolved_panel, source_manifest_path, source_manifest_sha256,
            generation=valid_generation, source_date=src_date, selector_sha=actual_sha,
        )
        manifest_path_str = str(bound)
    elif source_manifest_path is not None:
        resolved_manifest = _require_regular_file(
            Path(source_manifest_path),
            "SELECTOR_SOURCE_MANIFEST_MISSING",
            "SELECTOR_SOURCE_MANIFEST_NOT_REGULAR",
        )
        manifest_path_str = str(resolved_manifest)
        actual_manifest_sha = compute_file_sha256(resolved_manifest)
        if source_manifest_sha256 is not None and actual_manifest_sha != str(source_manifest_sha256).lower():
            raise SelectorContractError("SELECTOR_SOURCE_MANIFEST_SHA_MISMATCH")
        manifest_sha_str = actual_manifest_sha
    elif source_manifest_sha256:
        raise SelectorContractError("SELECTOR_SOURCE_MANIFEST_PATH_MISSING")

    built_ts = panel_built_at or datetime.fromtimestamp(
        resolved_panel.stat().st_mtime, SHANGHAI_TZ
    ).isoformat()
    pub_ts = published_at or datetime.now(SHANGHAI_TZ).isoformat()

    contract: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "signal": SIGNAL_READY,
        "selector_path": str(resolved_panel),
        "source_date": src_date,
        "target_trade_date": tgt_date,
        "cutoff": valid_cutoff,
        "cutoff_at": valid_cutoff,
        "pit_safe": True,
        "temporal_cutoff_safe": True,
        "generation": valid_generation,
        "generation_id": valid_generation,
        "selector_sha256": actual_sha,
        "selector_size": int(actual_size),
        "selector_rows": int(pq_info["rows"]),
        "selector_min_trade_date": pq_info["min_trade_date"],
        "selector_max_trade_date": pq_info["max_trade_date"],
        "producer": str(producer).strip(),
        "panel_built_at": built_ts,
        "published_at": pub_ts,
        "source_manifest_path": manifest_path_str,
        "source_manifest_sha256": manifest_sha_str,
        **_SAFETY_FLAGS,
    }
    if extra_metadata:
        for key, value in extra_metadata.items():
            if key not in contract:
                contract[key] = value
    return contract


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def write_selector_pointer_contract_atomic(
    pointer: Path,
    target: Path,
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    """Publish contract JSON strictly before atomically promoting the plain pointer.

    Raises ``SelectorContractError`` before mutating any file if validation
    fails or if duplicate drift sidecars (``.txt.json`` / ``.metadata.json``)
    are present.
    """
    pointer_path = Path(pointer).expanduser().absolute()
    if pointer_path.suffix.lower() == ".json":
        raise SelectorContractError("SELECTOR_POINTER_CANNOT_BE_JSON_SIDECAR", str(pointer_path))
    if pointer_path.is_symlink():
        raise SelectorContractError("SELECTOR_POINTER_SYMLINK_FORBIDDEN", str(pointer_path))
    contract_path = canonical_contract_path(pointer_path)
    if contract_path.is_symlink():
        raise SelectorContractError("SELECTOR_CONTRACT_SYMLINK_FORBIDDEN", str(contract_path))
    for drift in forbidden_drift_sidecars(pointer_path):
        if drift.exists() or drift.is_symlink():
            raise SelectorContractError("SELECTOR_DRIFT_SIDECAR_PRESENT", str(drift))

    resolved_target = _require_regular_file(
        Path(target),
        "SELECTOR_PATH_MISSING",
        "SELECTOR_PATH_NOT_REGULAR",
    )
    declared_target = _require_regular_file(
        Path(str(contract.get("selector_path") or "")),
        "SELECTOR_CONTRACT_PATH_UNRESOLVED",
        "SELECTOR_CONTRACT_PATH_NOT_REGULAR",
    )
    if declared_target != resolved_target:
        raise SelectorContractError("SELECTOR_POINTER_PATH_MISMATCH")

    validated = build_selector_pointer_contract(
        selector_path=resolved_target,
        source_date=str(contract.get("source_date") or ""),
        target_trade_date=str(contract.get("target_trade_date") or ""),
        cutoff=str(contract.get("cutoff") or ""),
        generation=str(contract.get("generation") or contract.get("generation_id") or ""),
        producer=str(contract.get("producer") or ""),
        source_manifest_path=(
            Path(str(contract["source_manifest_path"]))
            if contract.get("source_manifest_path")
            else None
        ),
        source_manifest_sha256=contract.get("source_manifest_sha256") or None,
        expected_sha256=str(contract.get("selector_sha256") or ""),
        panel_built_at=contract.get("panel_built_at"),
        published_at=contract.get("published_at"),
        extra_metadata={
            k: v
            for k, v in contract.items()
            if k not in {
                "schema_version", "signal", "selector_path", "source_date",
                "target_trade_date", "cutoff", "cutoff_at", "pit_safe",
                "temporal_cutoff_safe", "generation", "generation_id",
                "selector_sha256", "selector_size", "selector_rows",
                "selector_min_trade_date", "selector_max_trade_date",
                "producer", "panel_built_at", "published_at",
                "source_manifest_path", "source_manifest_sha256",
                *_SAFETY_FLAGS.keys(),
            }
        },
    )

    contract_bytes = (
        json.dumps(validated, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    pointer_bytes = (str(resolved_target) + "\n").encode("utf-8")

    # Strict ordering invariant: contract MUST hit disk first, pointer second.
    _atomic_write_bytes(contract_path, contract_bytes)
    _atomic_write_bytes(pointer_path, pointer_bytes)

    readback = validate_selector_pointer_contract(
        pointer_path,
        expected_source_date=validated["source_date"],
        expected_target_trade_date=validated["target_trade_date"],
        expected_sha256=validated["selector_sha256"],
        expected_generation=validated["generation"],
    )
    if not readback.get("ready"):
        raise SelectorContractError(
            str(readback.get("reason") or "SELECTOR_READBACK_FAILED")
        )
    return {
        "pointer_path": str(pointer_path),
        "pointer_sha256": hashlib.sha256(pointer_bytes).hexdigest(),
        "contract_path": str(contract_path),
        "contract_sha256": hashlib.sha256(contract_bytes).hexdigest(),
        "selector_path": str(resolved_target),
        "selector_sha256": validated["selector_sha256"],
        "source_date": validated["source_date"],
        "target_trade_date": validated["target_trade_date"],
        "cutoff": validated["cutoff"],
        "generation": validated["generation"],
        "readback": readback,
    }


def validate_selector_pointer_contract(
    pointer: Path,
    *,
    expected_source_date: str | None = None,
    expected_target_trade_date: str | None = None,
    expected_sha256: str | None = None,
    expected_generation: str | None = None,
) -> dict[str, Any]:
    """Fail-closed validation of the single canonical selector pointer + JSON contract."""

    def fail(reason: str, **extra: Any) -> dict[str, Any]:
        return {"ready": False, "reason": reason, **extra}

    pointer_path = Path(pointer).expanduser().absolute()
    if pointer_path.is_symlink():
        return fail("SELECTOR_POINTER_SYMLINK_FORBIDDEN", pointer=str(pointer_path))
    if not pointer_path.is_file():
        return fail("SELECTOR_POINTER_MISSING", pointer=str(pointer_path))

    try:
        pointer_text = pointer_path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as exc:
        return fail("SELECTOR_POINTER_UNREADABLE", error=str(exc))
    if not pointer_text:
        return fail("SELECTOR_POINTER_EMPTY")

    contract_path = canonical_contract_path(pointer_path)
    if contract_path.is_symlink():
        return fail("SELECTOR_CONTRACT_SYMLINK_FORBIDDEN", contract=str(contract_path))
    if not contract_path.is_file():
        return fail("SELECTOR_POINTER_METADATA_MISSING", path=pointer_text)
    for drift in forbidden_drift_sidecars(pointer_path):
        if drift.exists() or drift.is_symlink():
            return fail("SELECTOR_DRIFT_SIDECAR_PRESENT", drift=str(drift))

    try:
        document = json.loads(contract_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return fail("SELECTOR_CONTRACT_INVALID_JSON", error=str(exc))
    if not isinstance(document, Mapping):
        return fail("SELECTOR_CONTRACT_INVALID_TYPE")
    if document.get("schema_version") != SCHEMA_VERSION:
        return fail("SELECTOR_POINTER_SCHEMA_MISMATCH", schema_version=str(document.get("schema_version") or ""))
    if document.get("signal") != SIGNAL_READY:
        return fail("SELECTOR_SIGNAL_NOT_READY", signal=str(document.get("signal") or ""))

    try:
        raw_pointer = Path(pointer_text).expanduser()
        if not raw_pointer.is_absolute():
            raw_pointer = pointer_path.parent / raw_pointer
        pointed = _require_regular_file(
            raw_pointer,
            "SELECTOR_PATH_UNRESOLVED",
            "SELECTOR_PATH_NOT_REGULAR",
        )
        raw_declared = Path(str(document.get("selector_path") or "")).expanduser()
        if not raw_declared.is_absolute():
            raw_declared = pointer_path.parent / raw_declared
        declared = _require_regular_file(
            raw_declared,
            "SELECTOR_CONTRACT_PATH_UNRESOLVED",
            "SELECTOR_CONTRACT_PATH_NOT_REGULAR",
        )
    except SelectorContractError as exc:
        return fail(exc.reason, detail=exc.detail)
    if pointed != declared:
        return fail(
            "SELECTOR_POINTER_PATH_MISMATCH",
            pointer_target=str(pointed),
            sidecar_target=str(declared),
        )

    try:
        src_date = normalize_trade_date(document.get("source_date"))
        tgt_date = normalize_trade_date(document.get("target_trade_date"))
    except SelectorContractError as exc:
        return fail(exc.reason, detail=exc.detail)

    if tgt_date <= src_date:
        return fail("SELECTOR_TARGET_TRADE_DATE_NOT_FORWARD", source_date=src_date, target_trade_date=tgt_date)
    if expected_source_date is not None:
        exp_src = normalize_trade_date(expected_source_date)
        if src_date != exp_src:
            return fail("SELECTOR_SOURCE_DATE_MISMATCH", source_date=src_date, expected_source_date=exp_src)
    if expected_target_trade_date is not None:
        exp_tgt = normalize_trade_date(expected_target_trade_date)
        if tgt_date != exp_tgt:
            return fail("SELECTOR_TARGET_TRADE_DATE_MISMATCH", target_trade_date=tgt_date, expected_target_trade_date=exp_tgt)

    try:
        cutoff = normalize_cutoff_timestamp(str(document.get("cutoff") or ""), src_date)
    except SelectorContractError as exc:
        return fail(exc.reason, detail=exc.detail)

    if document.get("pit_safe") is not True or document.get("temporal_cutoff_safe") is not True:
        return fail("SELECTOR_PIT_UNVERIFIED")
    if any(document.get(flag) is not val for flag, val in _SAFETY_FLAGS.items()):
        return fail("SELECTOR_SAFETY_FLAGS_UNSAFE")

    try:
        generation = _validate_generation(document.get("generation") or document.get("generation_id"), pointed)
    except SelectorContractError as exc:
        return fail(exc.reason, detail=exc.detail)
    if expected_generation is not None and generation != expected_generation:
        return fail("SELECTOR_GENERATION_MISMATCH", generation=generation, expected_generation=expected_generation)

    declared_sha = str(document.get("selector_sha256") or "").lower()
    if not _HEX64_RE.fullmatch(declared_sha):
        return fail("SELECTOR_SHA_MISSING_OR_INVALID")
    if expected_sha256 is not None and declared_sha != str(expected_sha256).lower():
        return fail("SELECTOR_SHA_NOT_EXPECTED", selector_sha256=declared_sha)
    actual_sha = compute_file_sha256(pointed)
    if actual_sha != declared_sha:
        return fail("SELECTOR_SHA_MISMATCH", selector_sha256=declared_sha, actual_sha256=actual_sha)

    try:
        pq_info = inspect_parquet_dates(pointed)
    except SelectorContractError as exc:
        return fail(exc.reason, detail=exc.detail)
    if pq_info["max_trade_date"] != src_date:
        return fail("SELECTOR_PARQUET_MAX_DATE_MISMATCH", actual_max_date=pq_info["max_trade_date"], source_date=src_date)

    if document.get("producer") == _QFQ_PRODUCER and (
            document.get("source_manifest_path") or document.get("source_manifest_sha256")):
        try:
            manifest_path = document.get("source_manifest_path")
            manifest_sha = document.get("source_manifest_sha256")
            if not isinstance(manifest_path, str) or not manifest_path or not isinstance(manifest_sha, str) or not _HEX64_RE.fullmatch(manifest_sha):
                raise SelectorContractError("SELECTOR_BOUND_SOURCE_MANIFEST_MISSING")
            _bound_qfq_manifest(pointed, Path(manifest_path), manifest_sha,
                                generation=generation, source_date=src_date, selector_sha=actual_sha)
        except SelectorContractError as exc:
            return fail(exc.reason, detail=exc.detail)

    return {
        "ready": True,
        "reason": "SELECTOR_EXACT_PIT_READY",
        "path": str(pointed),
        "contract_path": str(contract_path),
        "selector_sha256": actual_sha,
        "source_date": src_date,
        "target_trade_date": tgt_date,
        "cutoff": cutoff,
        "generation": generation,
        "pit_safe": True,
        "rows": pq_info["rows"],
    }


__all__ = [
    "SCHEMA_VERSION",
    "SIGNAL_READY",
    "SelectorContractError",
    "build_selector_pointer_contract",
    "canonical_contract_path",
    "compute_file_sha256",
    "forbidden_drift_sidecars",
    "inspect_parquet_dates",
    "next_trading_day",
    "normalize_cutoff_timestamp",
    "normalize_trade_date",
    "validate_selector_pointer_contract",
    "write_selector_pointer_contract_atomic",
]
