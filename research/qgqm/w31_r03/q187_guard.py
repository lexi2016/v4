"""
QGQM-187 Governance, Read-Only Source Backup & Immutable-Input Guard.
Called at entry and exit of every QGQM-187 script. Exits with code 2 on any violation.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

from q187_paths import D179_DIR
from q187_paths import D180_DIR
from q187_paths import D183_DIR
from q187_paths import D184_DIR
from q187_paths import D185_DIR
from q187_paths import OUT_DIR, BASE

DATA_BACKUP_ROOT = Path(str(Path.home()) + "/股票数据备份/1T固态盘_20261217_1908")
BACKUP_PARQUET_BATCHES = DATA_BACKUP_ROOT / "Parquet面板" / "全量回测数据_20261109" / "batches"
BACKUP_PYTDX_20261216 = DATA_BACKUP_ROOT / "A股量价补充_20261216" / "finalized_a_share_20260907_20261216"
BACKUP_PYTDX_20261217 = DATA_BACKUP_ROOT / "A股量价增量_20261217"

USB_ROOT = Path("/Volumes/Ventoy")

from q187_paths import D178_DIR
FUTU_FINAL_PATH = D178_DIR / "QGQM_20261217_FUTU_FINAL.txt"
EXPECTED_FUTU_SIZE = 77
EXPECTED_FUTU_SHA256 = "fb03472406509c8fd66d18572b9762749963751214f5126c4a9478a175ace69e"

SELECTOR_PARQUET = Path(
    str(Path.home()) + "/Library/Application Support/com.lexi.v35.local/state/workspace/数据/"
    "selector_ready_panels/data_layer_daily_formula_increment_update_v1/"
    "selector_ready_current_to_20261216_qfq_c6b1ffb198ddbc84/"
    "selector_ready_current_to_20261216.parquet"
)
EXPECTED_SELECTOR_SHA256 = "41b722c38195327ee872de313de2e25f74704f8579fbf782801d0f6572473cc8"

SELECTOR_20261217 = Path(
    str(Path.home()) + "/Library/Application Support/com.lexi.v35.local/state/workspace/数据/"
    "selector_ready_panels/data_layer_daily_formula_increment_update_v1/"
    "selector_ready_current_to_20261217_qfq_35e839e4f4b8d3ec/"
    "selector_ready_current_to_20261217.parquet"
)
EXPECTED_SELECTOR_20261217_SHA256 = "6b715840094114ee5f6ac986decadeca2d7620b52a3e0ac15a991727350742dc"

QFQ_ADJ_JSON = Path(
    str(Path.home()) + "/Library/Application Support/com.lexi.v35.local/state/workspace/数据/"
    "runtime/cache/data_layer_daily_formula_increment_update_v1/qfq_adjustment_input.json"
)

GOV_CONSTANTS = {
    "RESEARCH_ONLY": True,
    "FIT_ON_RETURNS": 0,
    "SEALED_POOLS": "0B",
    "orders_sent": False,
    "production_allowed": False,
    "buy_gate_updated": False,
    "ports_8873_18874": 0,
    "usb_bytes_written": 0,
    "source_bytes_written": 0,
}


def sha256_file(p: Path) -> str:
    """Compute hex SHA-256 of a file."""
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_no_pycache() -> int:
    """Fail if any __pycache__ or .pyc file exists in OUT_DIR or upstream run dirs."""
    bad: list[str] = []
    for root in (OUT_DIR, D185_DIR, D184_DIR, D183_DIR, D180_DIR, D179_DIR):
        if not root.exists():
            continue
        for p in root.rglob("*.pyc"):
            bad.append(str(p))
        for p in root.rglob("__pycache__"):
            bad.append(str(p))
    if bad:
        print(f"[GUARD FAIL] Found __pycache__/.pyc artifacts: {bad}", file=sys.stderr)
        sys.exit(2)
    return 0


def check_futu_immutable() -> dict:
    """Verify frozen QGQM_20261217_FUTU_FINAL.txt byte count and SHA-256."""
    if not FUTU_FINAL_PATH.exists():
        print(f"[GUARD FAIL] Missing {FUTU_FINAL_PATH}", file=sys.stderr)
        sys.exit(2)
    sz = FUTU_FINAL_PATH.stat().st_size
    sha = sha256_file(FUTU_FINAL_PATH)
    if sz != EXPECTED_FUTU_SIZE or sha != EXPECTED_FUTU_SHA256:
        print(f"[GUARD FAIL] Futu immutable check failed: size={sz}, sha={sha}", file=sys.stderr)
        sys.exit(2)
    return {"path": str(FUTU_FINAL_PATH), "bytes": sz, "sha256": sha}


def check_cache_size_gb(max_gb: float = 1.0) -> float:
    """Return total GB under OUT_DIR/private/cache and fail if > max_gb."""
    cdir = OUT_DIR / "private" / "cache"
    if not cdir.exists():
        return 0.0
    tot_b = sum(p.stat().st_size for p in cdir.rglob("*") if p.is_file())
    tot_gb = tot_b / (1024.0 ** 3)
    if tot_gb > max_gb:
        print(f"[GUARD FAIL] Cache size {tot_gb:.3f} GB exceeds {max_gb:.2f} GB limit", file=sys.stderr)
        sys.exit(2)
    return round(tot_gb, 6)


def enforce_guard(
    require_sources: bool = True,
    verify_selector_sha: bool = False,
    verify_selector_1217_sha: bool = False,
) -> dict:
    """Run all governance, bytecode, backup-source, corporate-action ledger, and immutable-input guards."""
    if sys.dont_write_bytecode is not True:
        print("[GUARD FAIL] PYTHONDONTWRITEBYTECODE=1 / -B is required", file=sys.stderr)
        sys.exit(2)
    check_no_pycache()
    futu_meta = check_futu_immutable()
    if require_sources and (
        not BACKUP_PARQUET_BATCHES.exists()
        or not BACKUP_PYTDX_20261216.exists()
        or not BACKUP_PYTDX_20261217.exists()
    ):
        print(f"[GUARD FAIL] Local backup minute sources missing under {DATA_BACKUP_ROOT}", file=sys.stderr)
        sys.exit(2)
    if not QFQ_ADJ_JSON.exists():
        print(f"[GUARD FAIL] Missing corporate-action ledger {QFQ_ADJ_JSON}", file=sys.stderr)
        sys.exit(2)
    sel_meta = {"path": str(SELECTOR_PARQUET), "exists": SELECTOR_PARQUET.exists()}
    if verify_selector_sha:
        sha_s = sha256_file(SELECTOR_PARQUET)
        if sha_s != EXPECTED_SELECTOR_SHA256:
            print(f"[GUARD FAIL] Selector 20261216 parquet SHA mismatch: {sha_s}", file=sys.stderr)
            sys.exit(2)
        sel_meta["sha256"] = sha_s
    sel17_meta = {"path": str(SELECTOR_20261217), "exists": SELECTOR_20261217.exists()}
    if verify_selector_1217_sha and SELECTOR_20261217.exists():
        sha_17 = sha256_file(SELECTOR_20261217)
        if sha_17 != EXPECTED_SELECTOR_20261217_SHA256:
            print(f"[GUARD FAIL] Selector 20261217 parquet SHA mismatch: {sha_17}", file=sys.stderr)
            sys.exit(2)
        sel17_meta["sha256"] = sha_17
    cache_gb = check_cache_size_gb(1.0)
    return {
        "status": "PASS",
        "gov": dict(GOV_CONSTANTS),
        "futu": futu_meta,
        "usb_mounted": USB_ROOT.exists(),
        "backup_root_exists": DATA_BACKUP_ROOT.exists(),
        "selector": sel_meta,
        "selector_20261217": sel17_meta,
        "qfq_adj_json_exists": True,
        "cache_gb": cache_gb,
        "pyc_count": 0,
    }


if __name__ == "__main__":
    import json

    res = enforce_guard(require_sources=True, verify_selector_sha=True, verify_selector_1217_sha=True)
    print(json.dumps(res, indent=2, ensure_ascii=False))
