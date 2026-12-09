"""Fail-closed bridges connecting Stage7 3-hop chain (Hop 2 & Hop 3).

Hop 2: ``stage_center`` STAGE_1445_1500 A_SHARE verified rows -> shared store
``A_SHARE_1MIN_STAGE_1445_1500`` (`v3_shared_data/.runtime/data`).
Hop 3: ``stage7_store`` `D1_STAGE7_REPLAY_POOL_V1` -> ``preselection_inputs/<target_date>/stage7.csv``
and ``stage7.manifest.json`` (`real_d1_stage7_tail_replay`).
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

STAGE7_ROLE = "A_SHARE_1MIN_STAGE_1445_1500"
STAGE7_POOL_ROLE = "D1_STAGE7_REPLAY_POOL_V1"
SAFETY_FLAGS: tuple[str, ...] = ("production_allowed", "buy_gate_updated", "orders_sent")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_DATE_RE = re.compile(r"^\d{8}$")
_CLOCK_RE = re.compile(r"(?:(\d{4}-\d{2}-\d{2}|\d{8})[ T])?(\d{2}:\d{2}(?::\d{2})?)")
_FORBIDDEN_KEYS = frozenset(
    {
        "buy", "buy_signal", "primary_buy_signal", "secondary_buy_signal",
        "recommendation", "recommendation_status", "formal_recommendation",
        "trade_status", "selected", "stage_selected", "selection_status",
    }
)


def _validate_date8(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise ValueError(f"{label} must be YYYYMMDD")
    datetime.strptime(value, "%Y%m%d")
    return value


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_flags_false(mapping: Mapping[str, Any]) -> bool:
    nested = mapping.get("safety_flags")
    if isinstance(nested, Mapping) and any(nested.get(k) is not False for k in SAFETY_FLAGS if k in nested):
        return False
    return all(mapping.get(k) is False for k in SAFETY_FLAGS)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _clock_hms(value: Any, trade_date: str, label: str) -> str:
    match = _CLOCK_RE.search(str(value or "").strip())
    if not match:
        raise ValueError(f"STAGE7_INVALID_{label.upper()}")
    date_part, clock = match.groups()
    if date_part and date_part.replace("-", "") != trade_date:
        raise ValueError(f"STAGE7_DATE_MISMATCH_{label.upper()}")
    clock = f"{clock}:00" if len(clock) == 5 else clock
    datetime.strptime(clock, "%H:%M:%S")
    return clock


def _validate_stage7_raw_rows(trade_date: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        raise ValueError("STAGE7_RAW_ROWS_EMPTY")
    normalized: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for raw in rows:
        if not isinstance(raw, Mapping):
            raise ValueError("STAGE7_RAW_ROW_NOT_MAPPING")
        raw_td = str(raw.get("trade_date") or "").strip().replace("-", "")
        if raw_td != trade_date:
            raise ValueError("STAGE7_RAW_ROW_TRADE_DATE_MISMATCH")
        code = str(raw.get("code") or raw.get("symbol") or "").strip().upper()
        if not code or code in seen_codes:
            raise ValueError("STAGE7_RAW_ROW_CODE_INVALID_OR_DUPLICATE")
        seen_codes.add(code)
        bar_time = _clock_hms(raw.get("bar_time"), trade_date, "bar_time")
        window_end = _clock_hms(raw.get("window_end"), trade_date, "window_end")
        if not ("14:45:00" <= bar_time <= "15:00:00" and "14:45:00" <= window_end <= "15:00:00"):
            raise ValueError("STAGE7_RAW_ROW_WINDOW_OUT_OF_BOUNDS")
        if bar_time > window_end:
            raise ValueError("STAGE7_RAW_ROW_BAR_AFTER_WINDOW_END")
        tcs = raw.get("temporal_cutoff_safe")
        if not (tcs is True or (isinstance(tcs, str) and tcs.strip().lower() == "true")):
            raise ValueError("STAGE7_RAW_ROW_TEMPORAL_CUTOFF_UNSAFE")
        cleaned = {str(k): v for k, v in raw.items() if str(k).lower() not in _FORBIDDEN_KEYS}
        cleaned["code"] = code
        cleaned["trade_date"] = trade_date
        cleaned["bar_time"] = bar_time
        cleaned["temporal_cutoff_safe"] = True
        normalized.append(cleaned)
    return normalized


def publish_stage7_shared_store(
    shared_store_root: Path | str,
    trade_date: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    upstream_manifest_sha256: str = "",
    cutoff_at: str = "15:00:00",
    source_status: str = "READY",
    shared_package_root: Path | str | None = None,
) -> dict[str, Any]:
    """Hop 2: Atomically publish verified A_SHARE STAGE_1445_1500 rows to shared_data."""
    day = _validate_date8(trade_date, "trade_date")
    if cutoff_at != "15:00:00":
        raise ValueError("STAGE7_CUTOFF_INVALID")
    if source_status not in {"READY", "PARTIAL", "PARTIAL_WITH_ROWS"}:
        raise ValueError(f"STAGE7_SOURCE_STATUS_REJECTED:{source_status}")
    validated_rows = _validate_stage7_raw_rows(day, rows)

    import importlib
    import sys

    pkg_root = (
        Path(shared_package_root).expanduser().resolve()
        if shared_package_root is not None
        else Path(__file__).resolve().parents[1] / "upstreams" / "v3_shared_data"
    )
    if str(pkg_root) not in sys.path:
        sys.path.insert(0, str(pkg_root))
    allowlist_mod = importlib.import_module("shared_data.allowlist")
    store_mod = importlib.import_module("shared_data.store")

    store_root = Path(shared_store_root).expanduser().resolve()
    store_root.mkdir(parents=True, exist_ok=True)
    fieldnames = list(validated_rows[0].keys())
    for row in validated_rows[1:]:
        for k in row.keys():
            if k not in fieldnames:
                fieldnames.append(k)

    canonical_digest = hashlib.sha256(
        json.dumps(validated_rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    source_id = f"stage_center_stage7_{day}_{canonical_digest[:12]}"

    # Idempotent reuse if identical run already verified in shared store.
    store = store_mod.SafeRootStore(store_root)
    try:
        existing = store.verify_latest(day, STAGE7_ROLE)
        if existing["receipt"].get("source_id") == source_id and existing["receipt"].get("status") == "READY":
            return {"status": "READY", "idempotent": True, "run_id": existing["verification"]["run_id"], "row_count": len(validated_rows)}
    except Exception:
        pass

    fd, tmp_csv = tempfile.mkstemp(prefix="stage7_shared_", suffix=".csv", dir=store_root)
    os.close(fd)
    csv_path = Path(tmp_csv)
    try:
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in validated_rows:
                writer.writerow(row)
        spec = allowlist_mod.SourceSpec(
            source_id=source_id,
            role=STAGE7_ROLE,
            trade_date=day,
            market="A_SHARE",
            stages=("STAGE_1445_1500",),
            cutoff_at="15:00:00",
            source_path=csv_path,
            required_columns=("trade_date", "bar_time", "code", "window_end", "temporal_cutoff_safe"),
            cannot_confirm=(),
            provenance={
                "role": STAGE7_ROLE,
                "upstream_source": "stage_center",
                "upstream_status": str(source_status),
                "upstream_manifest_sha256": str(upstream_manifest_sha256 or "UNBOUND"),
                "row_count": str(len(validated_rows)),
            },
        )
        allowlist = allowlist_mod.AllowlistRegistry({(day, STAGE7_ROLE): (spec,)})
        res = store_mod.SafeRootStore(store_root, allowlist=allowlist).replay_file(
            owner="v3_shared_data",
            trade_date=day,
            role=STAGE7_ROLE,
            source_id=source_id,
            stage_id="STAGE_1445_1500",
        )
        run_id = res.get("run_id")
        run_dir = store_root / "runs" / day / STAGE7_ROLE / str(run_id)
        return {
            "status": res.get("status", "READY"),
            "role": STAGE7_ROLE,
            "idempotent": False,
            "run_id": run_id,
            "row_count": len(validated_rows),
            "artifact_path": str(run_dir / "artifact.csv"),
            "manifest_path": str(run_dir / "manifest.json"),
            "receipt_path": str(run_dir / "receipt.json"),
            "latest_path": str(store_root / "latest.json"),
        }
    finally:
        try:
            csv_path.unlink(missing_ok=True)
        except OSError:
            pass


def _resolve_under(root: Path, relative: str, label: str) -> Path:
    if not relative or Path(relative).is_absolute():
        raise ValueError(f"STAGE7_STORE_RELATIVE_INVALID:{label}")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"STAGE7_STORE_PATH_ESCAPE:{label}") from exc
    if not candidate.is_file():
        raise ValueError(f"STAGE7_STORE_MEMBER_MISSING:{label}")
    return candidate


def export_stage7_preselection_input(
    stage7_store_root: Path | str,
    preselection_inputs_root: Path | str,
    target_date: str,
) -> dict[str, Any]:
    """Hop 3: Export verified D1_STAGE7_REPLAY_POOL_V1 to preselection_inputs/<target_date>/stage7.csv + stage7.manifest.json."""
    target = _validate_date8(target_date, "target_date")
    store = Path(stage7_store_root).expanduser().resolve()
    current_path = store / "current" / target / STAGE7_POOL_ROLE / "current.json"
    if not current_path.is_file():
        return {"status": "CANNOT_CONFIRM", "target_date": target, "reason": "STAGE7_STORE_CURRENT_MISSING"}

    try:
        current = json.loads(current_path.read_bytes())
        if not isinstance(current, Mapping):
            raise ValueError("STAGE7_STORE_CURRENT_INVALID")
        if current.get("trade_date") != target or current.get("role") != STAGE7_POOL_ROLE:
            raise ValueError("STAGE7_STORE_CURRENT_IDENTITY_MISMATCH")
        if not _safe_flags_false(current):
            raise ValueError("STAGE7_STORE_CURRENT_UNSAFE_FLAGS")
        if current.get("status") not in {"READY", "READY_EMPTY"}:
            raise ValueError(f"STAGE7_STORE_NOT_READY:{current.get('status')}")

        art_rel = str(current.get("artifact_relative") or "")
        art_path = _resolve_under(store, art_rel, "artifact")
        art_bytes = art_path.read_bytes()
        expected_art_sha = str(current.get("artifact_sha256") or "").lower()
        if not _SHA_RE.fullmatch(expected_art_sha) or _sha256_bytes(art_bytes) != expected_art_sha:
            raise ValueError("STAGE7_STORE_ARTIFACT_SHA_MISMATCH")

        run_dir = art_path.parent
        man_path = _resolve_under(store, str(run_dir.relative_to(store.resolve()) / "manifest.json"), "manifest")
        rec_path = _resolve_under(store, str(run_dir.relative_to(store.resolve()) / "receipt.json"), "receipt")
        expected_man_sha = str(current.get("manifest_sha256") or "").lower()
        expected_rec_sha = str(current.get("receipt_sha256") or "").lower()
        if _sha256_bytes(man_path.read_bytes()) != expected_man_sha:
            raise ValueError("STAGE7_STORE_MANIFEST_SHA_MISMATCH")
        if _sha256_bytes(rec_path.read_bytes()) != expected_rec_sha:
            raise ValueError("STAGE7_STORE_RECEIPT_SHA_MISMATCH")

        artifact = json.loads(art_bytes)
        if not isinstance(artifact, Mapping) or artifact.get("target_date") != target:
            raise ValueError("STAGE7_STORE_ARTIFACT_TARGET_MISMATCH")
        if not _safe_flags_false(artifact):
            raise ValueError("STAGE7_STORE_ARTIFACT_UNSAFE_FLAGS")
        if artifact.get("status") not in {"READY", "READY_EMPTY"}:
            raise ValueError(f"STAGE7_STORE_ARTIFACT_STATUS:{artifact.get('status')}")

        signal_date = _validate_date8(artifact.get("signal_date"), "signal_date")
        raw_rows = artifact.get("rows")
        if not isinstance(raw_rows, list) or len(raw_rows) != current.get("row_count"):
            raise ValueError("STAGE7_STORE_ROW_COUNT_MISMATCH")

        out_dir = Path(preselection_inputs_root).expanduser().resolve() / target
        stage7_csv = out_dir / "stage7.csv"
        stage7_manifest_path = out_dir / "stage7.manifest.json"

        fieldnames = [
            "rank", "market", "code", "symbol", "name",
            "signal_date", "target_date", "bar_time", "window_end",
            "last_price", "volume", "source_merge_role",
        ]
        normalized_csv_rows: list[dict[str, Any]] = []
        for idx, row in enumerate(raw_rows, 1):
            if not isinstance(row, Mapping):
                raise ValueError("STAGE7_STORE_ROW_INVALID")
            if str(row.get("signal_date") or "") != signal_date:
                raise ValueError("STAGE7_STORE_ROW_SIGNAL_DATE_MISMATCH")
            if any(str(k).lower() in _FORBIDDEN_KEYS for k in row):
                raise ValueError("STAGE7_STORE_ROW_FORBIDDEN_KEY")
            code = str(row.get("code") or "").strip()
            sym = str(row.get("symbol") or "").strip()
            if not sym and code:
                sym = f"A.{code}"
            normalized_csv_rows.append(
                {
                    "rank": row.get("rank", idx),
                    "market": "A",
                    "code": code,
                    "symbol": sym,
                    "name": str(row.get("name") or ""),
                    "signal_date": signal_date,
                    "target_date": target,
                    "bar_time": str(row.get("bar_time") or ""),
                    "window_end": str(row.get("window_end") or ""),
                    "last_price": row.get("last_price", ""),
                    "volume": row.get("volume", ""),
                    "source_merge_role": "SOURCE_ONLY",
                }
            )

        import io
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for r in normalized_csv_rows:
            writer.writerow(r)
        csv_bytes = buf.getvalue().encode("utf-8")

        manifest_payload = {
            "schema_version": "v4.preselection_stage7_input_manifest.v1",
            "status": "STAGE7_TAIL_POOL_READY",
            "target_date": target,
            "signal_date": signal_date,
            "source_role": "real_d1_stage7_tail_replay",
            "row_count": len(normalized_csv_rows),
            "csv_sha256": _sha256_bytes(csv_bytes),
            "cannot_confirm": list(artifact.get("cannot_confirm") or []),
            "upstream_manifest": {
                "trade_date": signal_date,
                "stage_id": "STAGE_1445_1500",
                "run_id": current.get("run_id"),
                "artifact_sha256": expected_art_sha,
                "manifest_sha256": expected_man_sha,
                "receipt_sha256": expected_rec_sha,
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            },
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }
        manifest_bytes = (json.dumps(manifest_payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")

        # Write CSV before manifest so consumers checking manifest see valid CSV.
        _atomic_write_bytes(stage7_csv, csv_bytes)
        _atomic_write_bytes(stage7_manifest_path, manifest_bytes)
        return {
            "status": "READY",
            "target_date": target,
            "signal_date": signal_date,
            "row_count": len(normalized_csv_rows),
            "stage7_csv": str(stage7_csv),
            "stage7_manifest": str(stage7_manifest_path),
            "csv_sha256": manifest_payload["csv_sha256"],
        }
    except Exception as exc:
        return {
            "status": "CANNOT_CONFIRM",
            "target_date": target,
            "reason": str(exc),
        }


def publish_stage7_chain_from_stage1445(
    shared_store_root: Path | str,
    stage7_store_root: Path | str | None,
    preselection_inputs_root: Path | str | None,
    trade_date: str,
    target_date: str | None,
    rows: Sequence[Mapping[str, Any]],
    *,
    upstream_manifest_sha256: str = "",
    cutoff_at: str = "15:00:00",
    source_status: str = "READY",
    shared_package_root: Path | str | None = None,
    review_core_package_root: Path | str | None = None,
) -> dict[str, Any]:
    """Weld Hop 2 (shared store) -> Hop 2.5 (stage7_store) -> Hop 3 (preselection_inputs)."""
    hop2 = publish_stage7_shared_store(
        shared_store_root,
        trade_date,
        rows,
        upstream_manifest_sha256=upstream_manifest_sha256,
        cutoff_at=cutoff_at,
        source_status=source_status,
        shared_package_root=shared_package_root,
    )
    out: dict[str, Any] = {
        "status": hop2.get("status", "CANNOT_CONFIRM"),
        "trade_date": _validate_date8(trade_date, "trade_date"),
        "hop2_shared_store": hop2,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    if hop2.get("status") != "READY" or not stage7_store_root or not target_date:
        return out
    target = _validate_date8(target_date, "target_date")
    out["target_date"] = target
    import importlib
    import sys

    pkg_root = (
        Path(review_core_package_root).expanduser().resolve()
        if review_core_package_root is not None
        else Path(__file__).resolve().parents[1] / "upstreams"
    )
    if str(pkg_root) not in sys.path:
        sys.path.insert(0, str(pkg_root))
    sp_root = (
        Path(shared_package_root).expanduser().resolve()
        if shared_package_root is not None
        else Path(__file__).resolve().parents[1] / "upstreams" / "v3_shared_data"
    )
    os.environ["V3_SHARED_DATA_PACKAGE_ROOT"] = str(sp_root)
    os.environ["V3_SHARED_DATA_STORE_ROOT"] = str(Path(shared_store_root).expanduser().resolve())
    stage7_pool_mod = importlib.import_module("review_core.stage7_pool")
    hop25 = stage7_pool_mod.publish_stage7_replay_pool(
        stage7_store_root,
        trade_date,
        target,
        shared_store_root,
    )
    out["hop25_stage7_pool"] = hop25
    if hop25.get("status") not in {"READY", "READY_EMPTY"}:
        out["status"] = "CANNOT_CONFIRM"
        return out
    if preselection_inputs_root:
        hop3 = export_stage7_preselection_input(stage7_store_root, preselection_inputs_root, target)
        out["hop3_preselection_input"] = hop3
        if hop3.get("status") != "READY":
            out["status"] = "CANNOT_CONFIRM"
            return out
    return out
