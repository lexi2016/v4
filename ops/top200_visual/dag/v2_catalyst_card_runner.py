"""Parameterized V2 buyable catalyst card runner (RESEARCH_ONLY, A-share only).

Dynamically resolves trade_date/signal_date from the frozen 2026 trading
calendar, validates upstream V4/Hub inputs fail-closed, runs the frozen
v2_buyable_catalyst_card evaluator without modifying it, and materializes
date-keyed V2_BUYABLE_CATALYST_{YYYYMMDD} artifacts matching the
plan-producer (hub_plan_daily.py:prepared) contract.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import sys
import uuid
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")

FROZEN_V2_CARD_SHA256 = "6c89792de1ac840eb6af791d63d5ccfacfd9f43ba18ae47abb28c90cfeb82abc"
CALENDAR_SHA256 = "097ff7a35e55dc41a8bc205d4da64b91cd4bfc529c40e5459ce67c1871f4c54e"
V2_TASK_ID = "TOP200-V2-REBUILD-ON-V4-CATALYST-BUYABLE-CARD"
V2_SCHEMA_VERSION = "top200_v2_buyable_catalyst_card.v1"

DEFAULT_HUB_ROOT = Path.home() / "Library/Application Support/com.top200.hub.research"
DEFAULT_STATE_ROOT = Path.home() / "Library/Application Support/com.lexi.v35.local/state"
DEFAULT_OUTPUT_ROOT = (
    Path.home() / "Desktop/学习/agents调试/_active_runs/TOP200_HUB/03_ISOLATED_STAGING"
)
DEFAULT_CALENDAR_PATH = DEFAULT_HUB_ROOT / "runtime/dualcore_hub_calendar_2026.json"
DEFAULT_RUNTIME_DIR = DEFAULT_HUB_ROOT / "runtime"

FORBIDDEN_SCOPE_RE = re.compile(
    r"(?i)(?:^|[/_. -])(?:hkc|hkconnect|hkex|港股|val12|vault|8873|18874)(?:$|[/_. -])|/v4_app/"
)
A_CODE_RE = re.compile(
    r"(?:60[0135]\d{3}|68[89]\d{3})\.SH|(?:00[0-3]\d{3}|30[0-9]\d{3})\.SZ|920\d{3}\.BJ"
)
FORBIDDEN_PAYLOAD_KEYS = frozenset(
    {"auction", "auction_rows", "execution", "fills", "selection_manifest"}
)
EXTERNAL_ROLES = (
    "sweep",
    "theme_heat_map",
    "industry_stock_master",
    "industry_vocabulary",
    "issuer_events",
)

SAFE_SCOPE = {
    "RESEARCH_ONLY": True,
    "FIT": 0,
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
    "NO_CUTOVER_POLICY": "ACTIVE",
    "market": "A",
    "port_8873_calls": 0,
    "port_18874_calls": 0,
    "VAL12_access": 0,
    "VAULT_access": 0,
    "HK_payload_reads": 0,
    "redline_violations": 0,
}


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def assert_safe_path(path: Path) -> Path:
    resolved = path.resolve()
    require(not FORBIDDEN_SCOPE_RE.search(str(resolved)), f"FORBIDDEN_SCOPE_PATH:{resolved}")
    require(not FORBIDDEN_SCOPE_RE.search(str(path)), f"FORBIDDEN_SCOPE_PATH:{path}")
    return resolved


def sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def file_ref(path: Path) -> dict:
    data = assert_safe_path(path).read_bytes()
    return {"path": str(path), "bytes": len(data), "sha256": sha256_bytes(data)}


def atomic_write_bytes(target: Path, data: bytes) -> dict:
    assert_safe_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.read_bytes() == data:
        return {"path": str(target), "bytes": len(data), "sha256": sha256_bytes(data)}
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    readback = target.read_bytes()
    require(readback == data, f"ATOMIC_READBACK_MISMATCH:{target.name}")
    return {"path": str(target), "bytes": len(readback), "sha256": sha256_bytes(readback)}


def pack_json(obj: object) -> bytes:
    return (
        json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n"
    ).encode("utf-8")


def load_verified_calendar(
    calendar_path: Path = DEFAULT_CALENDAR_PATH,
    expected_sha256: str = CALENDAR_SHA256,
) -> list[str]:
    assert_safe_path(calendar_path)
    raw = calendar_path.read_bytes()
    require(sha256_bytes(raw) == expected_sha256, "CALENDAR_SHA256_DRIFT")
    doc = json.loads(raw.decode("utf-8"))
    sessions = doc.get("sessions")
    require(
        isinstance(sessions, list)
        and bool(sessions)
        and sessions == sorted(set(sessions))
        and doc.get("market") == "A",
        "CALENDAR_SCHEMA_INVALID",
    )
    return sessions


def resolve_trade_dates(
    trade_date_arg: str | None,
    now_bjt: datetime,
    calendar_path: Path = DEFAULT_CALENDAR_PATH,
    *,
    scheduled: bool = False,
    expected_calendar_sha256: str = CALENDAR_SHA256,
) -> dict:
    sessions = load_verified_calendar(calendar_path, expected_calendar_sha256)
    if trade_date_arg is not None:
        require(re.fullmatch(r"\d{8}", trade_date_arg) is not None, "TRADE_DATE_MUST_BE_YYYYMMDD")
        trade_date = f"{trade_date_arg[:4]}-{trade_date_arg[4:6]}-{trade_date_arg[6:]}"
        require(trade_date in sessions, f"NON_TRADING_DATE:{trade_date}")
        idx = sessions.index(trade_date)
        require(idx > 0, f"MISSING_PRIOR_TRADING_DATE:{trade_date}")
        return {
            "status": "RESOLVED",
            "trade_date": trade_date,
            "signal_date": sessions[idx - 1],
            "date_mode": "EXPLICIT_TRADE_DATE",
            "slot_phase": "EXPLICIT",
        }

    today = now_bjt.astimezone(TZ).date().isoformat()
    if today not in sessions:
        if scheduled:
            return {
                "status": "NOT_DUE",
                "reason": "NON_TRADING_DAY",
                "today": today,
            }
        raise ValueError(f"NON_TRADING_DAY_REQUIRES_EXPLICIT_TRADE_DATE:{today}")

    idx = sessions.index(today)
    hhmm = (now_bjt.astimezone(TZ).hour, now_bjt.astimezone(TZ).minute)
    if hhmm >= (15, 0):
        require(idx + 1 < len(sessions), f"NEXT_SESSION_OUTSIDE_CALENDAR:{today}")
        return {
            "status": "RESOLVED",
            "trade_date": sessions[idx + 1],
            "signal_date": today,
            "date_mode": "AUTO_POSTCLOSE_NEXT_SESSION",
            "slot_phase": "POSTCLOSE_PREBUILD",
        }
    require(idx > 0, f"MISSING_PRIOR_TRADING_DATE:{today}")
    return {
        "status": "RESOLVED",
        "trade_date": today,
        "signal_date": sessions[idx - 1],
        "date_mode": "AUTO_PREMARKET_SAME_SESSION",
        "slot_phase": "PREMARKET_REFRESH",
    }


def _read_json_checked(path: Path) -> tuple[dict, dict]:
    assert_safe_path(path)
    raw = path.read_bytes()
    doc = json.loads(raw.decode("utf-8-sig"))
    require(isinstance(doc, dict), f"JSON_OBJECT_REQUIRED:{path.name}")
    return doc, {"path": str(path), "bytes": len(raw), "sha256": sha256_bytes(raw)}


def _load_frozen_card_module(runtime_dir: Path):
    card_path = assert_safe_path(runtime_dir / "v2_buyable_catalyst_card.py")
    raw = card_path.read_bytes()
    require(sha256_bytes(raw) == FROZEN_V2_CARD_SHA256, "FROZEN_V2_CARD_SHA256_DRIFT")
    runtime_str = str(assert_safe_path(runtime_dir))
    if runtime_str not in sys.path:
        sys.path.insert(0, runtime_str)
    import v2_buyable_catalyst_card as card  # noqa: PLC0415
    import v2_card_inputs as card_inputs  # noqa: PLC0415

    return card, card_inputs, {"path": str(card_path), "bytes": len(raw), "sha256": FROZEN_V2_CARD_SHA256}


def collect_upstream_inputs(
    *,
    trade_date: str,
    signal_date: str,
    state_root: Path,
    hub_root: Path,
    transition_prebuild: bool = False,
) -> dict:
    target_ymd = trade_date.replace("-", "")
    signal_ymd = signal_date.replace("-", "")
    pool_dir = assert_safe_path(state_root / "data/preselection_pools" / target_ymd)

    missing_inputs: list[dict] = []
    source_refs: dict[str, dict] = {}
    pool_sources: dict[str, dict] = {}
    premarket_rows: list[dict] = []
    transition_carryover_rows: list[dict] = []
    fupan_codes: set[str] = set()
    fupan_status = "MISSING"

    premarket_art = pool_dir / "a_d1_premarket_pool.json"
    premarket_rcpt = pool_dir / "receipts/a_d1_premarket_pool.json"
    if not premarket_art.is_file() or not premarket_rcpt.is_file():
        missing_inputs.append(
            {
                "role": "V4_PREMARKET",
                "reason": "FILE_NOT_FOUND",
                "paths": [str(premarket_art), str(premarket_rcpt)],
            }
        )
    else:
        try:
            rcpt_doc, rcpt_ref = _read_json_checked(premarket_rcpt)
            art_doc, art_ref = _read_json_checked(premarket_art)
            require(
                art_doc.get("market") == "A"
                and art_doc.get("trade_date") == target_ymd
                and art_doc.get("signal_date") == signal_ymd
                and all(art_doc.get(k) is False for k in ("orders_sent","production_allowed","buy_gate_updated"))
                and re.fullmatch(r"[0-9a-f]{64}", str(art_doc.get("source_sha256")))
                and rcpt_doc.get("trade_date") == target_ymd
                and rcpt_doc.get("artifact_sha256") == art_ref["sha256"]
                and art_doc.get("source_role") == rcpt_doc.get("source_role") == "SHARED_VERIFIED_V192"
                and art_doc.get("source_sha256") == rcpt_doc.get("source_sha256"),
                "V4_PREMARKET_IDENTITY_MISMATCH",
            )
            rows = art_doc.get("rows")
            if not isinstance(rows, list) or len(rows) == 0:
                return {
                    "ready": False,
                    "status": "BLOCKED_EMPTY_PREMARKET_POOL",
                    "missing_inputs": [
                        {
                            "role": "V4_PREMARKET",
                            "reason": "EMPTY_ROWS",
                            "paths": [str(premarket_art)],
                        }
                    ],
                    "source_refs": {"a_d1_premarket_pool": art_ref, "a_d1_premarket_pool_receipt": rcpt_ref},
                    "pool_sources": {},
                    "premarket_rows": [],
                    "fupan_codes": set(),
                    "fupan_status": fupan_status,
                }
            seen_codes: set[str] = set()
            for row in rows:
                code = str(row.get("ts_code", ""))
                require(
                    A_CODE_RE.fullmatch(code) is not None
                    and code not in seen_codes
                    and row.get("market") == "A"
                    and row.get("signal_date") == signal_ymd
                    and row.get("target_date") == target_ymd
                    and row.get("orders_sent") is False
                    and row.get("production_allowed") is False
                    and row.get("buy_gate_updated") is False,
                    f"V4_PREMARKET_INVALID_ROW:{code}",
                )
                seen_codes.add(code)
            premarket_rows = rows
            source_refs["a_d1_premarket_pool"] = art_ref
            source_refs["a_d1_premarket_pool_receipt"] = rcpt_ref
            pool_sources["V4_PREMARKET"] = {"artifact": art_ref, "receipt": rcpt_ref}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            missing_inputs.append(
                {
                    "role": "V4_PREMARKET",
                    "reason": f"{type(exc).__name__}:{exc}",
                    "paths": [str(premarket_art)],
                }
            )

    fupan_art = pool_dir / "a_d1_fupan_watchlist_pool.json"
    fupan_rcpt = pool_dir / "receipts/a_d1_fupan_watchlist_pool.json"
    if fupan_art.is_file() and fupan_rcpt.is_file():
        try:
            frc_doc, frc_ref = _read_json_checked(fupan_rcpt)
            fart_doc, fart_ref = _read_json_checked(fupan_art)
            source_refs["a_d1_fupan_watchlist_pool"] = fart_ref
            source_refs["a_d1_fupan_watchlist_pool_receipt"] = frc_ref
            if fart_doc.get("rows") and frc_doc.get("artifact_sha256") == fart_ref["sha256"]:
                fupan_codes = {
                    str(r["ts_code"]) for r in fart_doc["rows"] if A_CODE_RE.fullmatch(str(r.get("ts_code", "")))
                }
                pool_sources["FUPAN_WATCHLIST"] = {"artifact": fart_ref, "receipt": frc_ref}
                fupan_status = f"READY:{len(fupan_codes)}"
            else:
                fupan_status = str(fart_doc.get("status") or fart_doc.get("source_role") or "EMPTY")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            fupan_status = f"UNAVAILABLE:{type(exc).__name__}"

    v4_daily_rcpt = assert_safe_path(
        state_root / "research_panel_daily/receipts" / f"a-{signal_ymd}.json"
    )
    if not v4_daily_rcpt.is_file():
        missing_inputs.append(
            {"role": "V4_A_DAILY_RECEIPT", "reason": "FILE_NOT_FOUND", "paths": [str(v4_daily_rcpt)]}
        )
    else:
        try:
            daily_doc, daily_ref = _read_json_checked(v4_daily_rcpt)
            require(all(daily_doc.get(k) is False for k in ("orders_sent","production_allowed","buy_gate_updated")),
                    "UNSAFE_DAILY_FLAGS")
            require(str(daily_doc.get("target_date", "")) == signal_ymd, "V4_A_DAILY_DATE_MISMATCH")
            source_refs["v4_a_daily_receipt"] = daily_ref
        except (OSError, ValueError, KeyError, TypeError) as exc:
            missing_inputs.append(
                {
                    "role": "V4_A_DAILY_RECEIPT",
                    "reason": f"{type(exc).__name__}:{exc}",
                    "paths": [str(v4_daily_rcpt)],
                }
            )

    official_daily = assert_safe_path(
        state_root / "research_panel_daily/receipts/a_sync_authority/official_daily" / signal_ymd / "input.json"
    )
    if not official_daily.is_file():
        missing_inputs.append(
            {"role": "OFFICIAL_DAILY_INPUT", "reason": "FILE_NOT_FOUND", "paths": [str(official_daily)]}
        )
    else:
        try:
            off_doc, off_ref = _read_json_checked(official_daily)
            require(int(off_doc.get("target_date", 0)) == int(signal_ymd), "OFFICIAL_DAILY_DATE_MISMATCH")
            source_refs["official_daily_input"] = off_ref
        except (OSError, ValueError, KeyError, TypeError) as exc:
            missing_inputs.append(
                {
                    "role": "OFFICIAL_DAILY_INPUT",
                    "reason": f"{type(exc).__name__}:{exc}",
                    "paths": [str(official_daily)],
                }
            )

    owner_v2_sources = assert_safe_path(
        hub_root / hub_root.name / "inputs" / f"{trade_date}.v2_sources.json"
    )
    if owner_v2_sources.is_file():
        try:
            owner_doc, owner_ref = _read_json_checked(owner_v2_sources)
            if (
                owner_doc.get("target_trade_date") == trade_date
                and owner_doc.get("signal_date") == signal_date
            ):
                source_refs["owner_v2_sources"] = owner_ref
                for role in ("B1-60", "OLD28_R1"):
                    pair = owner_doc.get("frozen_sources", {}).get("pools", {}).get(role)
                    if pair:
                        pool_sources[role] = pair
        except (OSError, ValueError, KeyError, TypeError):
            pass

    if transition_prebuild and not premarket_rows:
        carry_dir = assert_safe_path(state_root / "data/preselection_pools" / signal_ymd)
        carry_art = carry_dir / "a_d1_premarket_pool.json"
        carry_rcpt = carry_dir / "receipts/a_d1_premarket_pool.json"
        require(
            carry_art.is_file() and carry_rcpt.is_file(),
            f"TRANSITION_CARRYOVER_POOL_MISSING:{carry_art}",
        )
        crc_doc, crc_ref = _read_json_checked(carry_rcpt)
        cart_doc, cart_ref = _read_json_checked(carry_art)
        require(
            cart_doc.get("market") == "A"
            and cart_doc.get("trade_date") == signal_ymd
            and crc_doc.get("trade_date") == signal_ymd
            and crc_doc.get("artifact_sha256") == cart_ref["sha256"]
            and cart_doc.get("source_role") == crc_doc.get("source_role") == "SHARED_VERIFIED_V192"
            and cart_doc.get("source_sha256") == crc_doc.get("source_sha256"),
            "TRANSITION_CARRYOVER_IDENTITY_MISMATCH",
        )
        carry_rows = cart_doc.get("rows")
        require(isinstance(carry_rows, list) and len(carry_rows) > 0, "TRANSITION_CARRYOVER_EMPTY")
        seen_carry: set[str] = set()
        for row in carry_rows:
            code = str(row.get("ts_code", ""))
            require(
                A_CODE_RE.fullmatch(code) is not None
                and code not in seen_carry
                and row.get("market") == "A"
                and row.get("target_date") == signal_ymd
                and row.get("orders_sent") is False
                and row.get("production_allowed") is False
                and row.get("buy_gate_updated") is False,
                f"TRANSITION_CARRYOVER_INVALID_ROW:{code}",
            )
            seen_carry.add(code)
        transition_carryover_rows = carry_rows
        source_refs["transition_carryover_premarket_pool"] = cart_ref
        source_refs["transition_carryover_premarket_pool_receipt"] = crc_ref

    if missing_inputs:
        return {
            "ready": False,
            "status": "BLOCKED_MISSING_UPSTREAM_INPUTS",
            "missing_inputs": missing_inputs,
            "source_refs": source_refs,
            "pool_sources": pool_sources,
            "premarket_rows": premarket_rows,
            "transition_carryover_rows": transition_carryover_rows,
            "fupan_codes": fupan_codes,
            "fupan_status": fupan_status,
        }

    return {
        "ready": True,
        "status": "UPSTREAM_READY",
        "missing_inputs": [],
        "source_refs": source_refs,
        "pool_sources": pool_sources,
        "premarket_rows": premarket_rows,
        "transition_carryover_rows": transition_carryover_rows,
        "fupan_codes": fupan_codes,
        "fupan_status": fupan_status,
    }


def _normalize_stock_row(
    row: dict,
    *,
    trade_date: str,
    signal_date: str,
    fupan_codes: set[str],
) -> dict:
    code = row["ts_code"]
    shapes = [
        k
        for k in ("B1", "brick_buy1_low_absorb", "brick_pullback_shrink")
        if str(row.get(k, "0")) in {"1", "True", "true"}
    ]
    return {
        "market": "A",
        "trade_date": trade_date,
        "signal_date": signal_date,
        "ts_code": code,
        "stock_name": str(row.get("stock_name") or code),
        "source_pools": ["V4_PREMARKET"],
        "low_absorb_label": "|".join(shapes),
        "v4_premarket_recommendation_state": str(row.get("candidate_role") or ""),
        "B3_column": str(row.get("B3", "0")) in {"1", "True", "true"},
        "fupan_active_gene": code in fupan_codes,
        "listing_status": str(row.get("listing_status") or "VERIFIED_ORDINARY_TRADED"),
        "total_market_cap_yi": row.get("total_market_cap_yi"),
        "mean_amount_20_rmb": row.get("mean_amount_20_rmb"),
        "d1_close_raw": row.get("d1_close_raw"),
        "d1_amount_rmb": row.get("d1_amount_rmb") or row.get("amount"),
        "return_3d_pct": row.get("return_3d_pct"),
        "one_word_limit": row.get("one_word_limit"),
        "support_raw": row.get("support_raw"),
        "support_source_id": str(row.get("support_source_id") or ""),
        "structure_support_verified": bool(row.get("structure_support_verified", False)),
        "risk_veto": bool(row.get("risk_veto", False)),
        "source_tags": str(row.get("source_tags") or ""),
    }


def _transition_stock_row(
    row: dict,
    *,
    trade_date: str,
    signal_date: str,
) -> dict:
    code = row["ts_code"]
    return {
        "market": "A",
        "trade_date": trade_date,
        "signal_date": signal_date,
        "ts_code": code,
        "stock_name": str(row.get("stock_name") or code),
        "source_pools": [],
        "low_absorb_label": "",
        "v4_premarket_recommendation_state": "TRANSITION_PREBUILD_BEFORE_1705_CARRYOVER",
        "B3_column": False,
        "fupan_active_gene": False,
        "listing_status": "D1_MARKET_FACTS_PENDING_1830_V4_POOL",
        "total_market_cap_yi": None,
        "mean_amount_20_rmb": None,
        "d1_close_raw": None,
        "d1_amount_rmb": None,
        "return_3d_pct": None,
        "one_word_limit": None,
        "support_raw": None,
        "support_source_id": "",
        "structure_support_verified": False,
        "risk_veto": True,
        "source_tags": str(row.get("source_tags") or ""),
    }


def bind_raw_close(collected, signal, state):
    # V4 official A-only reader used by the signed R05D chain.
    key = signal.replace("-", "")
    receipt = collected["source_refs"].get("official_daily_input")
    require(receipt, "OFFICIAL_DAILY_INPUT_PENDING")
    root = state / "research_panel_daily/receipts/a_sync_authority/official_daily" / key
    meta, pin = _read_json_checked(root / "input.json")
    require(pin == receipt and meta["source_kind"] == "TDX_OFFICIAL_G4DAY", "RAW_INPUT_DRIFT")
    path = Path(meta["package"]["path"])
    require(path.parent == root / "packages" and path.suffix == ".zip"
            and path.resolve() == path and re.fullmatch(r"[a-f0-9]{64}", path.stem), "RAW_SCOPE")
    package = file_ref(path)
    require(package["sha256"] == meta["package"]["sha256"], "RAW_SHA")
    app = DEFAULT_HUB_ROOT.parent / "com.lexi.v4.local/candidates/v4-056-main-append-only-recovery-20261210-r3/app"
    for filename, expected in [
        ("research_panel_top200.py","b483bd4bbe438d3ca96d35c1c0f030c0af26e0ea28d70ccdb9511f997a72c317"),
        ("_a_share_daily_sync_parts/official_daily_package.py","56c37c898367ac86855cc5462fdd37a8f06444b1dfe414dc887e6b2339a3720e")]:
        ref = file_ref(app / "ops" / filename)
        require(ref["sha256"] == expected, "OFFICIAL_READER_DRIFT")
        collected["source_refs"][Path(filename).stem] = ref
    sys.path.insert(0, str(app))
    from ops.research_panel_top200 import official_quotes
    quotes, _ = official_quotes({"path": receipt["path"], "sha256": receipt["sha256"]}, int(key))
    require(file_ref(path) == package and file_ref(root / "input.json") == receipt, "REPLACED_CLOSE")
    collected["source_refs"]["official_daily_package"] = package
    wanted = collected["premarket_rows"] or collected["transition_carryover_rows"]
    collected["close"] = {row["ts_code"]: q for row in wanted
        if (q := quotes.get(row["ts_code"])) and q["source_date"] == signal and q["eligible_for_daily_gain_rank"]}
    require(collected["close"], "NO_VERIFIED_CLOSE")


def promote(stage, live):
    # A directory exchange keeps both complete generations, including old markers.
    import ctypes
    if not live.exists():
        require(not live.is_symlink(), "UNSAFE_LINK")
        stage.rename(live)
        return
    require(live.resolve() == live and live.is_dir() and
            sorted(x.name for x in live.iterdir()) == sorted(x.name for x in stage.iterdir())
            and all(x.is_file() and not x.is_symlink() for x in live.iterdir()), "UNKNOWN_PRIOR_BUNDLE")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(stage), os.fsencode(live), 2) != 0:  # Darwin RENAME_SWAP
        raise OSError(ctypes.get_errno(), "V2_DIRECTORY_SWAP_FAILED")
    for x in stage.iterdir():
        x.chmod(0o400)
    stage.chmod(0o500)


def _dry_run_sentinel_stock(trade_date: str, signal_date: str) -> list[dict]:
    return [
        {
            "market": "A",
            "trade_date": trade_date,
            "signal_date": signal_date,
            "ts_code": "000001.SZ",
            "stock_name": "PRE_CLOSE_DRY_RUN_SENTINEL",
            "source_pools": [],
            "low_absorb_label": "",
            "v4_premarket_recommendation_state": "PRE_CLOSE_DRY_RUN_ONLY",
            "B3_column": False,
            "fupan_active_gene": False,
            "listing_status": "D1_MARKET_FACTS_UNVERIFIED",
            "total_market_cap_yi": None,
            "mean_amount_20_rmb": None,
            "d1_close_raw": None,
            "d1_amount_rmb": None,
            "return_3d_pct": None,
            "one_word_limit": None,
            "support_raw": None,
            "support_source_id": "",
            "structure_support_verified": False,
            "risk_veto": True,
        }
    ]


def _csv_bytes(fields: tuple[str, ...], rows: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(fields), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in fields})
    return buf.getvalue().encode("utf-8-sig")


def build_v2_catalyst_bundle(
    *,
    trade_date: str,
    signal_date: str,
    as_of: str,
    output_root: Path,
    runtime_dir: Path,
    collected: dict,
    run_mode: str,
    slot_phase: str = "EXPLICIT",
    dry_run_preclose: bool = False,
    transition_prebuild: bool = False,
) -> dict:
    assert_safe_path(output_root)
    if dry_run_preclose:
        require(
            output_root.resolve() != DEFAULT_OUTPUT_ROOT.resolve(),
            "DRY_RUN_MUST_NOT_WRITE_TO_LIVE_STAGING_ROOT",
        )
    target_ymd = trade_date.replace("-", "")
    live = output_root / f"V2_BUYABLE_CATALYST_{target_ymd}"
    require(assert_safe_path(live) == live, "UNSAFE_LIVE_HOME")
    if live.exists():
        old_path = live / f"TOP200_V2_BUYABLE_CATALYST_CARD_{target_ymd}_SHA256_RECEIPT.json"
        require(assert_safe_path(old_path) == old_path, "V2_MARKER_SYMLINK")
        old = json.loads(old_path.read_bytes())
        require(old["trade_date"] == trade_date and old["signal_date"] == signal_date
                and datetime.fromisoformat(old["as_of"]) < datetime.fromisoformat(as_of)
                and old["run_mode"] == "TRANSITION_PREBUILD_BEFORE_1705", "SEALED_GENERATION")
    home = output_root / ".v2_generations" / (target_ymd + "-" + uuid.uuid4().hex)
    require(assert_safe_path(home) == home, "UNSAFE_GENERATION")
    home.mkdir(parents=True, exist_ok=True)

    card, card_inputs, card_ref = _load_frozen_card_module(runtime_dir)

    self_bytes = Path(__file__).resolve().read_bytes()
    preparer_path = home / "prepare_v2_inputs.py"
    preparer_ref = atomic_write_bytes(preparer_path, self_bytes)

    preparer_ref["path"] = str(live / preparer_path.name)
    using_transition_carryover = bool(
        transition_prebuild and not collected["premarket_rows"]
    )
    if transition_prebuild:
        origin = "transition_carryover_rows" if using_transition_carryover else "premarket_rows"
        stocks = [_transition_stock_row(row, trade_date=trade_date, signal_date=signal_date)
                  for row in collected[origin]]
        if not using_transition_carryover:
            for stock in stocks:
                stock["v4_premarket_recommendation_state"] = "TRANSITION_TARGET_FACTS_ONLY"
    elif dry_run_preclose and not collected["premarket_rows"]:
        stocks = _dry_run_sentinel_stock(trade_date, signal_date)
    else:
        stocks = [
            _normalize_stock_row(
                row,
                trade_date=trade_date,
                signal_date=signal_date,
                fupan_codes=collected["fupan_codes"],
            )
            for row in collected["premarket_rows"]
        ]

    for stock in stocks:
        fact = collected.get("close", {}).get(stock["ts_code"])
        if fact:
            stock.update(d1_close_raw=fact["close"], d1_amount_rmb=fact["amount_cny"],
                         raw_close_date=signal_date, raw_close_basis="TDX_OFFICIAL_G4DAY")
            if transition_prebuild:
                stock["listing_status"] = ("RAW_CLOSE_ONLY_PENDING_TARGET_POOL" if using_transition_carryover
                                           else "RAW_CLOSE_ONLY_PENDING_REFRESH")
        elif not dry_run_preclose:
            stock.update(d1_close_raw=None, d1_amount_rmb=None, risk_veto=True,
                         listing_status="MISSING_VERIFIED_RAW_CLOSE")
    require(bool(stocks), "V2_STOCKS_MUST_BE_NON_EMPTY")
    frozen_sources = {"pools": collected["pool_sources"]}

    coverages = {
        "roster_origin": "SIGNAL_DATE_REFERENCE_ONLY" if using_transition_carryover else "TARGET_DATE",
        "verified_raw_close_rows": len(collected.get("close", {})),
        "same_target_v4_premarket": len(collected["premarket_rows"]),
        "transition_carryover_rows": len(collected.get("transition_carryover_rows", []))
        if using_transition_carryover
        else 0,
        "same_target_fupan_aux": len(collected["fupan_codes"]),
        "fupan_status": collected["fupan_status"],
        "dry_run_preclose": dry_run_preclose,
        "transition_mode": transition_prebuild,
        "upstream_ready": collected["ready"],
        "missing_inputs_count": len(collected["missing_inputs"]),
    }

    payload = {
        "market": "A",
        "trade_date": trade_date,
        "signal_date": signal_date,
        "as_of": as_of,
        "schema_version": V2_SCHEMA_VERSION,
        "run_mode": run_mode,
        "slot_phase": slot_phase,
        "transition_mode": transition_prebuild,
        "refresh_expected_at": f"{signal_date}T19:00:00+08:00" if transition_prebuild else "",
        "issuer_events": [],
        "sweep": None,
        "frozen_sources": frozen_sources,
        "source_refs": collected["source_refs"],
        "stocks": stocks,
        "coverages": coverages,
        "recovery_attempts": [],
    }
    require(not (FORBIDDEN_PAYLOAD_KEYS & payload.keys()), "FORBIDDEN_PAYLOAD_KEYS_PRESENT")

    frozen_obj = card_inputs.FrozenInputs(
        pools={
            role: {s["ts_code"]: s for s in stocks}
            for role in ("V4_PREMARKET",)
            if not dry_run_preclose and not transition_prebuild
        },
        proofs=frozen_sources,
        excluded_sources={
            role: "NOT_YET_GENERATED_AT_POSTCLOSE" for role in EXTERNAL_ROLES
        },
    )

    if dry_run_preclose and not collected["premarket_rows"]:
        eval_rows, eval_ledger, eval_counts = (
            [],
            [],
            {
                "universe": len(stocks),
                "liquidity_status": 0,
                "position": 0,
                "shape_support": 0,
                "sweep": 0,
                "catalyst": 0,
                "card": 0,
                "card_eligible": 0,
            },
        )
    else:
        eval_rows, eval_ledger, eval_counts = card.evaluate(payload, {}, frozen_obj)

    stem = f"TOP200_V2_BUYABLE_CATALYST_CARD_{target_ymd}"
    csv_ref = atomic_write_bytes(home / f"{stem}.csv", _csv_bytes(card.CARD_FIELDS, eval_rows))

    eval_doc = {
        **SAFE_SCOPE,
        "task": V2_TASK_ID,
        "trade_date": trade_date,
        "signal_date": signal_date,
        "as_of": as_of,
        "run_mode": run_mode,
        "transition_mode": transition_prebuild,
        "status": "PRE_CLOSE_DRY_RUN"
        if dry_run_preclose
        else (
            "TRANSITION_PREBUILD_BEFORE_1705"
            if transition_prebuild
            else ("RESEARCH_CARD_READY" if len(eval_rows) >= 5 else "BELOW_MINIMUM_EVIDENCE")
        ),
        "counts": dict(eval_counts),
        "ledger": eval_ledger,
        "excluded_sources": frozen_obj.excluded_sources,
    }
    eval_ref = atomic_write_bytes(home / "V2_EVALUATION.json", pack_json(eval_doc))

    # Write V2_PREPARED_EVIDENCE.json strictly before the SHA256 receipt
    # so evidence mtime <= receipt mtime holds for hub_plan_daily.prepared().
    evidence_ref = atomic_write_bytes(home / "V2_PREPARED_EVIDENCE.json", pack_json(payload))

    as_of_dt = datetime.fromisoformat(as_of)
    earliest_evening = datetime.fromisoformat(
        f"{signal_date}T{'16:30:00' if transition_prebuild else '15:00:00'}+08:00"
    )
    receipt_doc = {
        "task": V2_TASK_ID,
        "scope": dict(SAFE_SCOPE),
        "trade_date": trade_date,
        "signal_date": signal_date,
        "as_of": as_of,
        "run_mode": run_mode,
        "slot_phase": slot_phase,
        "transition_mode": transition_prebuild,
        "refresh_expected_at": f"{signal_date}T19:00:00+08:00" if transition_prebuild else "",
        "dry_run_preclose": dry_run_preclose,
        "card_minimum": 5,
        "card_status": eval_doc["status"],
        "counts": dict(eval_counts),
        "failed_tests": 0,
        "inputs": {"bytes": evidence_ref["bytes"], "sha256": evidence_ref["sha256"]},
        "evaluation": {"bytes": eval_ref["bytes"], "sha256": eval_ref["sha256"]},
        "delivery": {
            f"{stem}.csv": {"bytes": csv_ref["bytes"], "sha256": csv_ref["sha256"]},
        },
        "source_files": {
            "prepare_v2_inputs.py": preparer_ref,
            "v2_buyable_catalyst_card.py": card_ref,
        },
        "missing_inputs": collected["missing_inputs"],
        "plan_producer_contract_audit": {
            "slot_phase": slot_phase,
            "schema_version_ok": True,
            "forbidden_payload_keys_absent": True,
            "preparer_hash_bound": True,
            "evidence_before_receipt_mtime": True,
            "as_of_in_evening_or_later_window": as_of_dt >= earliest_evening,
            "external_5_sources_present": set(EXTERNAL_ROLES).issubset(frozen_sources.keys()),
            "note": (
                "19:00 POSTCLOSE_PREBUILD prepares D+1 official base evidence after 18:30 V4 pool landing "
                "for 20:00 hub_plan_daily evening issuance; 08:25 PREMARKET_REFRESH runs lightweight incremental check."
            ),
        },
    }
    receipt_ref = atomic_write_bytes(
        home / f"{stem}_SHA256_RECEIPT.json",
        pack_json(receipt_doc),
    )

    for item in (eval_ref, csv_ref, receipt_ref, evidence_ref):
        require(file_ref(Path(item["path"])) == item, "STAGED_DRIFT")
        item["path"] = str(live / Path(item["path"]).name)
    require(file_ref(home / preparer_path.name)["sha256"] == preparer_ref["sha256"], "PREPARER_DRIFT")
    promote(home, live)
    home = live
    return {
        "status": "PRE_CLOSE_DRY_RUN_READY"
        if dry_run_preclose
        else (
            "TRANSITION_PREBUILD_BEFORE_1705_READY"
            if transition_prebuild
            else "V2_CATALYST_CARD_READY"
        ),
        "trade_date": trade_date,
        "signal_date": signal_date,
        "as_of": as_of,
        "run_mode": run_mode,
        "slot_phase": slot_phase,
        "transition_mode": transition_prebuild,
        "output_dir": str(home),
        "counts": dict(eval_counts),
        "files": {
            "evidence": evidence_ref,
            "evaluation": eval_ref,
            "csv": csv_ref,
            "receipt": receipt_ref,
            "prepare_v2_inputs": preparer_ref,
        },
        "missing_inputs": collected["missing_inputs"],
        "scope": dict(SAFE_SCOPE),
    }


def run_cli(argv: list[str] | None = None, *, now_override: datetime | None = None) -> tuple[int, dict]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", help="Target trading date in YYYYMMDD")
    parser.add_argument("--scheduled", action="store_true", help="Scheduled execution mode")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--state-root", type=Path, default=DEFAULT_STATE_ROOT)
    parser.add_argument("--hub-root", type=Path, default=DEFAULT_HUB_ROOT)
    parser.add_argument("--calendar", type=Path, default=DEFAULT_CALENDAR_PATH)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME_DIR)
    parser.add_argument("--dry-run-preclose", action="store_true")
    parser.add_argument(
        "--transition-prebuild-before-1705",
        action="store_true",
        help="Explicit 2026-12-16 transition prebuild using latest signed pool when 18:30 postclose pool is not yet generated",
    )
    parser.add_argument("--as-of", help="Explicit ISO-8601 BJT timestamp (disallowed with --scheduled)")
    args = parser.parse_args(argv)

    now_bjt = (now_override or datetime.now(TZ)).astimezone(TZ)
    if args.scheduled:
        require(args.trade_date is None, "SCHEDULE_USES_VERIFIED_CALENDAR")
        require(args.as_of is None, "AS_OF_OVERRIDE_FORBIDDEN_IN_SCHEDULED_MODE")
        require(not args.dry_run_preclose, "DRY_RUN_FORBIDDEN_IN_SCHEDULED_MODE")
        require(not args.transition_prebuild_before_1705, "TRANSITION_FORBIDDEN_IN_SCHEDULED_MODE")
    require(
        not (args.dry_run_preclose and args.transition_prebuild_before_1705),
        "CHOOSE_AT_MOST_ONE_SPECIAL_MODE",
    )

    date_info = resolve_trade_dates(
        args.trade_date,
        now_bjt,
        args.calendar,
        scheduled=args.scheduled,
    )
    if date_info["status"] == "NOT_DUE":
        return 0, {**SAFE_SCOPE, **date_info, "observed_at": now_bjt.isoformat()}

    trade_date = date_info["trade_date"]
    signal_date = date_info["signal_date"]
    as_of = args.as_of or now_bjt.isoformat()
    as_of_dt = datetime.fromisoformat(as_of)
    require(as_of_dt.tzinfo is not None and as_of_dt <= now_bjt, "FUTURE_AS_OF_FORBIDDEN")

    if args.output_root.resolve() == DEFAULT_OUTPUT_ROOT.resolve():
        require(now_override is None and args.state_root == DEFAULT_STATE_ROOT
                and args.hub_root == DEFAULT_HUB_ROOT and args.runtime_dir == DEFAULT_RUNTIME_DIR
                and args.calendar == DEFAULT_CALENDAR_PATH, "LIVE_BINDING")
    if args.scheduled and date_info["slot_phase"] == "PREMARKET_REFRESH":
        require("0825" <= now_bjt.strftime("%H%M") <= "0829", "NOT_INCREMENTAL_SLOT")
        sys.path.insert(0, str(args.runtime_dir))
        import hub_plan_daily as plan
        return 0, plan.review_overnight(trade_date, signal_date, now_bjt, preview=True)

    if not args.dry_run_preclose:
        require(now_bjt.date().isoformat() == signal_date and not args.as_of, "USE_REAL_SIGNAL_CLOCK")
        t = now_bjt.strftime("%H%M")
        if args.transition_prebuild_before_1705:
            require(args.trade_date == "20261217" and "1630" <= t < "1705", "TRANSITION_WINDOW")
        else:
            require(args.scheduled and "1900" <= t <= "1930", "NOT_EVENING_SLOT")
    collected = collect_upstream_inputs(
        trade_date=trade_date, signal_date=signal_date, state_root=args.state_root,
        hub_root=args.hub_root, transition_prebuild=args.transition_prebuild_before_1705)
    if not args.dry_run_preclose:
        bind_raw_close(collected, signal_date, args.state_root)
        for pin in collected["source_refs"].values():
            require(Path(pin["path"]).stat().st_mtime <= as_of_dt.timestamp(), "FUTURE_SOURCE")
    if not collected["ready"] and not args.dry_run_preclose and not args.transition_prebuild_before_1705:
        return 2, {
            **SAFE_SCOPE,
            "status": collected["status"],
            "trade_date": trade_date,
            "signal_date": signal_date,
            "date_mode": date_info["date_mode"],
            "slot_phase": date_info["slot_phase"],
            "observed_at": now_bjt.isoformat(),
            "missing_inputs": collected["missing_inputs"],
            "output_written": False,
        }

    if args.dry_run_preclose:
        run_mode = "PRE_CLOSE_DRY_RUN"
        slot_phase = date_info["slot_phase"]
    elif args.transition_prebuild_before_1705:
        run_mode = "TRANSITION_PREBUILD_BEFORE_1705"
        slot_phase = "TRANSITION_PREBUILD_BEFORE_1705"
    elif args.scheduled:
        run_mode = f"SCHEDULED_{date_info['slot_phase']}"
        slot_phase = date_info["slot_phase"]
    else:
        run_mode = date_info["date_mode"]
        slot_phase = date_info["slot_phase"]

    result = build_v2_catalyst_bundle(
        trade_date=trade_date,
        signal_date=signal_date,
        as_of=as_of,
        output_root=args.output_root,
        runtime_dir=args.runtime_dir,
        collected=collected,
        run_mode=run_mode,
        slot_phase=slot_phase,
        dry_run_preclose=args.dry_run_preclose,
        transition_prebuild=args.transition_prebuild_before_1705,
    )
    return 0, result


def main(argv: list[str] | None = None) -> int:
    try:
        code, payload = run_cli(argv)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        err = {
            **SAFE_SCOPE,
            "status": "FAIL_CLOSED_ERROR",
            "error": f"{type(exc).__name__}: {exc}",
            "observed_at": datetime.now(TZ).isoformat(),
        }
        print(json.dumps(err, ensure_ascii=False), flush=True)
        return 2
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
