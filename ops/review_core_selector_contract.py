"""Bind Review Core to an exact date and an already promoted selector generation."""
from __future__ import annotations

from datetime import date, datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from types import ModuleType
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as parquet

from infrastructure.owned_io import OwnedIOError, SafeRoot


SCHEMA = "review_core.selector_pointer.v1"
SIGNAL = "SELECTOR_READY"
OWNER_SCHEMA = "a_share_qfq_panel_v1"
OWNER_READY = {"PASS_QFQ_FULL_HISTORY", "PASS_QFQ_FULL_HISTORY_IDEMPOTENT"}
LOGICAL_MAGIC = b"V4_LOGICAL_PANEL_V1\n"
QFQ_METADATA = b"a_share_qfq_contract_v1"
SAFETY = {"RESEARCH_ONLY": True, "production_allowed": False, "orders_sent": False,
          "buy_gate_updated": False}
_SHA256 = re.compile(r"[a-f0-9]{64}")
_ISO_DATE = re.compile(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_LIMIT = 64 * 1024


class SelectorContractError(ValueError):
    """A selector binding that the reviewer must treat as unavailable."""


def _date(value: object) -> date:
    try:
        text = str(value)
        if not _ISO_DATE.fullmatch(text):
            raise ValueError
        return date.fromisoformat(text)
    except ValueError as exc:
        raise SelectorContractError("SELECTOR_DATE_INVALID") from exc


def _cutoff(value: object, source: date) -> datetime:
    try:
        instant = datetime.fromisoformat(str(value))
        if instant.utcoffset() is None or instant.astimezone(_SHANGHAI).date() != source:
            raise ValueError
        return instant
    except ValueError as exc:
        raise SelectorContractError("SELECTOR_CUTOFF_INVALID") from exc


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA256.fullmatch(value))


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _owner_proof(path: Path, expected_sha256: str) -> dict[str, Any]:
    try:
        raw = SafeRoot(path.parent).read_bytes(path.name, max_bytes=32 * 1024 * 1024)
        if not _digest(expected_sha256) or sha256(raw).hexdigest() != expected_sha256:
            raise SelectorContractError("SELECTOR_OWNER_MANIFEST_SHA_MISMATCH")
        manifest = json.loads(raw)
    except SelectorContractError:
        raise
    except (OSError, ValueError) as exc:
        raise SelectorContractError("SELECTOR_OWNER_MANIFEST_UNAVAILABLE") from exc
    if (not isinstance(manifest, dict) or manifest.get("schema") != OWNER_SCHEMA
            or manifest.get("status") != "READY" or manifest.get("final_status") not in OWNER_READY
            or any(manifest.get(key) is not value for key, value in SAFETY.items())):
        raise SelectorContractError("SELECTOR_OWNER_MANIFEST_UNVERIFIED")
    if manifest.get("pit_certified") is not True:
        raise SelectorContractError("SELECTOR_PIT_UNVERIFIED")
    authority = manifest.get("authority")
    generation = manifest.get("generation_id")
    candidate = manifest.get("candidate_sha256")
    if not isinstance(authority, dict) or authority.get("generation_id") != generation:
        raise SelectorContractError("SELECTOR_GENERATION_MISMATCH")
    return {
        "source_date": manifest.get("asof_date"),
        "target_trade_date": manifest.get("target_trade_date"),
        "cutoff": manifest.get("cutoff"),
        "generation_id": generation,
        "selector_path": manifest.get("selector"),
        "selector_sha256": candidate.get("selector") if isinstance(candidate, dict) else None,
        "pit_certified": True,
        "logical_reader_sha256": manifest.get("logical_reader_sha256"),
        "authority_sha256": expected_sha256,
    }


def _bound_metadata(proof: Mapping[str, Any], *, source_date: str, target_trade_date: str, cutoff: str,
                    generation_id: str) -> None:
    source, target = _date(source_date), _date(target_trade_date)
    if _date(proof.get("source_date")) != source:
        raise SelectorContractError("SELECTOR_SOURCE_DATE_MISMATCH")
    if target <= source or _date(proof.get("target_trade_date")) != target:
        raise SelectorContractError("SELECTOR_TARGET_TRADE_DATE_MISMATCH")
    if _cutoff(proof.get("cutoff"), source) != _cutoff(cutoff, source):
        raise SelectorContractError("SELECTOR_CUTOFF_MISMATCH")
    if not _digest(generation_id) or proof.get("generation_id") != generation_id:
        raise SelectorContractError("SELECTOR_GENERATION_MISMATCH")
    if proof.get("pit_certified") is not True:
        raise SelectorContractError("SELECTOR_PIT_UNVERIFIED")
    if any(key in proof and proof[key] is not value for key, value in SAFETY.items()):
        raise SelectorContractError("SELECTOR_RESEARCH_BOUNDARY_INVALID")


def _target(proof: Mapping[str, Any]) -> Path:
    path = Path(str(proof.get("selector_path") or ""))
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise SelectorContractError("SELECTOR_PATH_UNRESOLVED")
    return path


def _pointer_raw(io: SafeRoot, name: str, target: Path) -> bytes:
    try:
        raw = io.read_bytes(name, max_bytes=_LIMIT)
        path = Path(raw.decode("utf-8-sig").strip())
    except (OSError, ValueError) as exc:
        raise SelectorContractError("SELECTOR_POINTER_UNAVAILABLE") from exc
    if path != target:
        raise SelectorContractError("SELECTOR_POINTER_PATH_MISMATCH")
    return raw


def _dataset_reader(path: Path, proof: Mapping[str, Any], logical_reader: ModuleType | None):
    with path.open("rb") as handle:
        header = handle.read(len(LOGICAL_MAGIC))
    if header != LOGICAL_MAGIC:
        if not header.startswith(b"PAR1"):
            raise SelectorContractError("SELECTOR_ARTIFACT_FORMAT_UNSUPPORTED")
        return parquet, False
    reader_sha = proof.get("logical_reader_sha256")
    module_path = Path(getattr(logical_reader, "__file__", "") or "").resolve()
    if not _digest(reader_sha) or not module_path.is_file() or _sha256(module_path) != reader_sha:
        raise SelectorContractError("SELECTOR_LOGICAL_READER_UNBOUND")
    logical_reader.validate_closure(path)
    return logical_reader.parquet, True


def _read_exact(proof: Mapping[str, Any], columns: Iterable[str], logical_reader: ModuleType | None) -> pa.Table:
    """Project columns for one exact date through the approved selector reader."""
    if proof.get("pit_certified") is not True:
        raise SelectorContractError("SELECTOR_PIT_UNVERIFIED")
    path = _target(proof)
    expected_sha = proof.get("selector_sha256")
    try:
        before = path.stat()
        if not _digest(expected_sha) or _sha256(path) != expected_sha:
            raise SelectorContractError("SELECTOR_SHA_MISMATCH")
        reader, logical = _dataset_reader(path, proof, logical_reader)
        schema = reader.read_schema(path)
        generation_meta = (schema.metadata or {}).get(QFQ_METADATA)
        generation = proof.get("generation_id")
        source = _date(proof.get("source_date"))
        if logical or generation_meta is not None:
            metadata = json.loads(generation_meta) if generation_meta else {}
            if metadata.get("generation_id") != generation:
                raise SelectorContractError("SELECTOR_GENERATION_MISMATCH")
            if metadata.get("pit_certified") is not True:
                raise SelectorContractError("SELECTOR_PIT_UNVERIFIED")
            if _date(metadata.get("asof_date")) != source:
                raise SelectorContractError("SELECTOR_SOURCE_DATE_MISMATCH")
            if logical and metadata.get("logical_reader_sha256") != proof["logical_reader_sha256"]:
                raise SelectorContractError("SELECTOR_LOGICAL_READER_UNBOUND")
        date_type = schema.field("trade_date").type
        if pa.types.is_dictionary(date_type):
            date_type = date_type.value_type
        value: object = source
        if pa.types.is_integer(date_type):
            value = int(source.strftime("%Y%m%d"))
        elif pa.types.is_string(date_type) or pa.types.is_large_string(date_type):
            value = [source.strftime("%Y%m%d"), source.isoformat()]
        operator = "in" if isinstance(value, list) else "="
        result = reader.read_table(path, columns=list(columns), filters=[("trade_date", operator, value)])
        after = path.stat()
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            raise SelectorContractError("SELECTOR_ARTIFACT_CHANGED")
        if result.num_rows == 0:
            raise SelectorContractError("SELECTOR_EXACT_DATE_MISSING")
        return result
    except SelectorContractError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, pa.ArrowException) as exc:
        raise SelectorContractError("SELECTOR_READ_FAILED") from exc


def publish_selector_contract(pointer: Path, authority_manifest: Path, *, authority_sha256: str,
                              source_date: str, target_trade_date: str, cutoff: str, generation_id: str,
                              logical_reader: ModuleType | None = None) -> Path:
    """Atomically commit one Review Core JSON contract for the bound plain pointer."""
    proof = _owner_proof(authority_manifest, authority_sha256)
    _bound_metadata(proof, source_date=source_date, target_trade_date=target_trade_date,
                    cutoff=cutoff, generation_id=generation_id)
    target = _target(proof)
    contract_path = pointer.with_suffix(".json")
    if not pointer.is_absolute() or pointer.suffix != ".txt":
        raise SelectorContractError("SELECTOR_POINTER_PATH_INVALID")
    io = SafeRoot(pointer.parent)
    with io.kernel_lock(".review-core-selector-contract.lock", timeout=5):
        before = _pointer_raw(io, pointer.name, target)
        _read_exact(proof, ("trade_date",), logical_reader)
        if _pointer_raw(io, pointer.name, target) != before:
            raise SelectorContractError("SELECTOR_POINTER_CHANGED")
        source = _date(source_date)
        contract = {
            "source_date": source.strftime("%Y%m%d"),
            "target_trade_date": _date(target_trade_date).strftime("%Y%m%d"),
            "cutoff": _cutoff(cutoff, source).astimezone(_SHANGHAI).isoformat(),
            "generation_id": generation_id,
            "selector_sha256": proof["selector_sha256"],
            "pit_certified": True,
            "authority_sha256": authority_sha256,
        }
        if proof["logical_reader_sha256"] is not None:
            contract["logical_reader_sha256"] = proof["logical_reader_sha256"]
        contract.update(schema_version=SCHEMA, status=SIGNAL, selector_path=str(target), pit_safe=True, **SAFETY)
        raw = (json.dumps(contract, sort_keys=True, separators=(",", ":")) + "\n").encode()
        io.write_bytes(contract_path.name, raw)
    return contract_path


def validate_selector_contract(pointer: Path, authority_manifest: Path, *, authority_sha256: str,
                               source_date: str, target_trade_date: str, cutoff: str, generation_id: str,
                               logical_reader: ModuleType | None = None) -> dict[str, Any]:
    """Read the same published contract and reject a stale or incomplete binding."""
    io = SafeRoot(pointer.parent)
    try:
        raw = io.read_bytes(pointer.with_suffix(".json").name, max_bytes=_LIMIT)
        contract = json.loads(raw)
    except (OSError, OwnedIOError, ValueError) as exc:
        raise SelectorContractError("SELECTOR_CONTRACT_UNAVAILABLE") from exc
    if not isinstance(contract, dict) or contract.get("schema_version") != SCHEMA:
        raise SelectorContractError("SELECTOR_POINTER_SCHEMA_MISMATCH")
    if (contract.get("status") != SIGNAL or contract.get("pit_safe") is not True
            or any(contract.get(key) is not value for key, value in SAFETY.items())):
        raise SelectorContractError("SELECTOR_CONTRACT_NOT_READY")
    _bound_metadata(contract, source_date=source_date, target_trade_date=target_trade_date, cutoff=cutoff,
                    generation_id=generation_id)
    before = _pointer_raw(io, pointer.name, _target(contract))
    read_selector_exact(contract, ("trade_date",), authority_manifest, authority_sha256=authority_sha256,
                        logical_reader=logical_reader)
    if _pointer_raw(io, pointer.name, _target(contract)) != before:
        raise SelectorContractError("SELECTOR_POINTER_CHANGED")
    return contract


def read_selector_exact(contract: Mapping[str, Any], columns: Iterable[str], authority_manifest: Path, *,
                        authority_sha256: str, logical_reader: ModuleType | None = None) -> pa.Table:
    """Read a pinned contract's exact-date column projection through the approved reader."""
    proof = _owner_proof(authority_manifest, authority_sha256)
    if any(contract.get(key) != proof[key] for key in ("generation_id", "selector_path", "selector_sha256",
                                                       "logical_reader_sha256", "authority_sha256")):
        raise SelectorContractError("SELECTOR_OWNER_BINDING_MISMATCH")
    _bound_metadata(proof, source_date=contract.get("source_date"), target_trade_date=contract.get("target_trade_date"),
                    cutoff=contract.get("cutoff"), generation_id=contract.get("generation_id"))
    return _read_exact(proof, columns, logical_reader)
