"""One-time offline export of the existing V4 owner's SHA-bound raw history.

This writes evidence and a HOLD candidate. It has no publisher, scheduler,
network access, or adjustment/eligibility inference.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq


START = 20150105
END = 20241231
BSE_OPEN = 20211115
CDR = "689009.SH"
MARKET_EVIDENCE = {
    "bse_open": "https://www.bse.cn/company/introduce.html",
    "cdr_listing": "https://www.sse.com.cn/disclosure/announcement/listing/c/c_20201027_5242851.shtml",
}
SYMBOL = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")
REPRESENTATIVES = ("600519.SH", "000001.SZ", "830779.BJ")
COLUMNS = ("trade_date", "ts_code", "open", "high", "low", "close", "amount", "vol")
SCHEMA = pa.schema([
    ("trade_date", pa.date32()), ("security_code", pa.string()), ("exchange", pa.string()),
    ("market", pa.string()), ("open", pa.float64()), ("high", pa.float64()),
    ("low", pa.float64()), ("close", pa.float64()), ("amount_raw", pa.float64()),
    ("volume_raw", pa.uint64()),
])


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def evidence(path: Path, expected: str | None = None) -> dict:
    digest = sha(path)
    if expected is not None and digest != expected:
        raise ValueError(f"SOURCE_HASH_MISMATCH: {path}")
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": digest}


def json_ref(ref: dict) -> tuple[dict, dict]:
    path = Path(ref["path"])
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != ref["sha256"]:
        raise ValueError(f"SOURCE_HASH_MISMATCH: {path}")
    return json.loads(data), {"path": str(path), "bytes": len(data), "sha256": digest}


def load_source(args):
    pair, pair_ref = json_ref({"path": args.pair, "sha256": args.pair_sha256})
    role = pair["roles"]["backtest"]
    if pair["id"] != args.pair_id or role["sha256"] != args.role_sha256:
        raise ValueError("SOURCE_ROLE_BINDING_MISMATCH")
    logical = evidence(Path(role["path"]), args.role_sha256)
    producer, producer_ref = json_ref(role["producer_receipt"])
    if producer["generation_id"] != args.generation or producer["candidates"]["backtest"] != role["path"]:
        raise ValueError("SOURCE_PRODUCER_BINDING_MISMATCH")
    snapshot_ref = producer["adjustment_snapshot"]
    if snapshot_ref != pair["identity"]["adjustment_snapshot"]:
        raise ValueError("SOURCE_SNAPSHOT_BINDING_MISMATCH")
    snapshot, snapshot_evidence = json_ref(snapshot_ref)
    owner = args.owner_root / "ops"
    owners = {
        "raw_reader": evidence(owner / "research_panel_qfq.py", producer["adapter_sha256"]),
        "logical_reader": evidence(owner / "research_panel_logical.py", producer["logical_reader_sha256"]),
        "input_adapter": evidence(owner / "research_panel_adjustment_inputs.py", producer["input_adapter_sha256"]),
        "raw_day_decoder": evidence(args.driver, producer["driver_sha256"]),
        "canonical_formula_dependency": evidence(args.formula, producer["formula_sha256"]),
    }
    sys.path.insert(0, str(args.owner_root))
    from ops import research_panel_qfq as authority

    if Path(authority.__file__) != owner / "research_panel_qfq.py":
        raise ValueError("SOURCE_READER_IMPORT_MISMATCH")
    if authority.canonical_sha(snapshot) != producer["input_sha256"]:
        raise ValueError("SOURCE_CANONICAL_INPUT_MISMATCH")
    driver, _ = authority.authorities(args.driver, args.formula)
    flat_refs = [ref for item in snapshot["symbols"].values() for ref in item["raw_files"]]
    raw_sizes = {ref["path"]: Path(ref["path"]).stat().st_size for ref in flat_refs}
    binding = {
        "pair": pair_ref, "pair_id": args.pair_id, "logical_backtest_role": logical,
        "producer_receipt": producer_ref, "generation": args.generation,
        "input_snapshot": snapshot_evidence, "canonical_snapshot_sha256": producer["input_sha256"],
        "processors": owners,
        "raw_reference_count": len(flat_refs), "raw_file_count": len(raw_sizes),
        "raw_file_bytes": sum(raw_sizes.values()),
    }
    return snapshot, authority, driver, binding


def date_from_int(value: int) -> date:
    return date(value // 10000, value // 100 % 100, value % 100)


def bars_for(code, item, authority, driver):
    if not SYMBOL.fullmatch(code) or "backtest" not in item["publish_roles"]:
        raise ValueError(f"UNBOUND_A_SHARE_IDENTITY: {code}")
    frame = authority.resolved_raw_history(code, item, END, driver)
    frame = frame.loc[frame.trade_date.between(START, END), list(COLUMNS)]
    if frame.trade_date.duplicated().any() or not frame.ts_code.eq(code).all():
        raise ValueError(f"RAW_KEY_CONFLICT: {code}")
    return frame


def record_validation(code, frame, summary) -> None:
    prices = frame[["open", "high", "low", "close"]].to_numpy()
    opening, high, low, close = prices.T
    checks = {
        "nonfinite_ohlc_rows": (~np.isfinite(prices).all(axis=1)).sum(),
        "nonpositive_ohlc_rows": (prices <= 0).any(axis=1).sum(),
        "ohlc_bounds_violation_rows": ((low > np.minimum(opening, close)) | (high < np.maximum(opening, close))).sum(),
        "invalid_amount_rows": ((~np.isfinite(frame.amount)) | frame.amount.lt(0)).sum(),
        "negative_volume_rows": frame.vol.lt(0).sum(),
    }
    summary["checks"].update({name: int(count) for name, count in checks.items()})
    if any(checks.values()):
        summary["raw_issue_codes"][code] = {name: int(count) for name, count in checks.items() if count}
    if code in REPRESENTATIVES:
        summary["samples"][code] = [
            {"trade_date": int(row.trade_date), "open": row.open, "high": row.high, "low": row.low, "close": row.close}
            for row in (frame.iloc[0], frame.iloc[-1])
        ]


def arrow_bars(code, frame, calendar):
    size = len(frame)
    return pa.Table.from_arrays([
        pa.array([calendar[int(day)] for day in frame.trade_date], type=pa.date32()),
        pa.repeat(code, size), pa.repeat(code[-2:], size), pa.repeat("A", size),
        pa.array(frame.open), pa.array(frame.high), pa.array(frame.low), pa.array(frame.close),
        pa.array(frame.amount), pa.array(frame.vol, type=pa.uint64()),
    ], schema=SCHEMA)


def load_sse_sessions(ref: dict) -> tuple[dict[int, date], dict]:
    calendar, receipt = json_ref(ref)
    days = [date.fromisoformat(day) for day in calendar["sessions"]]
    if (calendar["schema"] != "v4_closed_book_sse_calendar_evidence_v1" or
            days != sorted(set(days)) or len(days) != calendar["session_count"] or
            days[0] != date_from_int(START) or days[-1] != date_from_int(END)):
        raise ValueError("SSE_CALENDAR_BINDING_INVALID")
    return {int(day.strftime("%Y%m%d")): day for day in days}, receipt


def write_export(output: Path, snapshot, authority, driver, official_days, *, canary: bool):
    calendar = {}
    exchange_days = {exchange: set() for exchange in ("SH", "SZ", "BJ")}
    summary = {
        "rows_by_exchange": Counter(), "codes_by_exchange": Counter(), "checks": Counter(),
        "samples": {}, "raw_issue_codes": {}, "empty_range_symbol_count": 0,
        "excluded_non_a_rows": Counter(), "excluded_before_bse_open_by_code": {},
    }
    symbols = snapshot["symbols"]
    selected = REPRESENTATIVES if canary else sorted(symbols)
    with pq.ParquetWriter(output / "raw_daily.parquet", SCHEMA, compression="zstd") as writer:
        pending, pending_rows = [], 0
        for code in selected:
            frame = bars_for(code, symbols[code], authority, driver)
            exchange = code[-2:]
            if code == CDR:
                summary["excluded_non_a_rows"]["cdr"] += len(frame)
                continue
            if exchange == "BJ":
                eligible_market = frame.trade_date.ge(BSE_OPEN)
                excluded = int((~eligible_market).sum())
                if excluded:
                    summary["excluded_non_a_rows"]["before_bse_open"] += excluded
                    summary["excluded_before_bse_open_by_code"][code] = excluded
                frame = frame.loc[eligible_market]
            if frame.empty:
                summary["empty_range_symbol_count"] += 1
                continue
            dates = {int(day) for day in frame.trade_date}
            for day in dates.difference(calendar):
                calendar[day] = date_from_int(day)
            exchange_days[exchange].update(dates)
            summary["rows_by_exchange"][exchange] += len(frame)
            summary["codes_by_exchange"][exchange] += 1
            record_validation(code, frame, summary)
            pending.append(arrow_bars(code, frame, calendar))
            pending_rows += len(frame)
            if pending_rows >= 65536:
                writer.write_table(pa.concat_tables(pending))
                pending, pending_rows = [], 0
        if pending:
            writer.write_table(pa.concat_tables(pending))

    if set(calendar).difference(official_days):
        raise ValueError("RAW_ROWS_OUTSIDE_SSE_SESSION_AXIS")
    session_days = sorted(official_days)
    trading_calendar = pa.table({
        "trade_date": pa.array([official_days[day] for day in session_days], type=pa.date32()),
        "official_sse_session": [True] * len(session_days),
        **{f"observed_{name.lower()}_bar": [day in sessions for day in session_days]
           for name, sessions in exchange_days.items()},
    })
    pq.write_table(trading_calendar, output / "trading_calendar.parquet", compression="zstd")
    summary["calendar_days_by_exchange"] = {key: len(value) for key, value in exchange_days.items()}
    summary["missing_observed_sessions"] = {
        name: [day for day in session_days if day >= floor and day not in exchange_days[name]]
        for name, floor in (("SH", START), ("SZ", START), ("BJ", BSE_OPEN))
    }
    summary["date_min"] = calendar[min(calendar)].isoformat()
    summary["date_max"] = calendar[max(calendar)].isoformat()
    summary["calendar_days"] = len(session_days)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("pair", "owner-root", "driver", "formula", "sse-calendar", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    for key in ("pair-sha256", "pair-id", "role-sha256", "generation", "run-id", "code-base", "sse-calendar-sha256"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--canary", action="store_true")
    args = parser.parse_args()
    snapshot, authority, driver, binding = load_source(args)
    official_days, sse_evidence = load_sse_sessions({"path": args.sse_calendar, "sha256": args.sse_calendar_sha256})
    args.output.mkdir(exist_ok=False)
    summary = write_export(args.output, snapshot, authority, driver, official_days, canary=args.canary)
    files = {}
    for role, name, rows in (
        ("raw_prices", "raw_daily.parquet", sum(summary["rows_by_exchange"].values())),
        ("calendar", "trading_calendar.parquet", summary["calendar_days"]),
    ):
        info = evidence(args.output / name)
        files[role] = {**info, "path": name, "rows": rows,
                       "start": summary["date_min"], "end": summary["date_max"]}
    manifest = {
        "schema": "v4.closed_book_candidate.v1", "status": "HOLD_NOT_ISSUED",
        "run_id": args.run_id, "canary": args.canary, "market": "A",
        "request": {"start": "2015-01-05", "end": "2024-12-31"},
        "safety": {"RESEARCH_ONLY": True, "production_allowed": False, "orders_sent": False, "FIT": 0},
        "export_code": {"base_commit": args.code_base, "sha256": sha(Path(__file__))},
        "price_basis": "SOURCE_RAW_OHLC; amount and volume decoder values preserved",
        "identity_basis": "A-share codes bound by source snapshot; historical permanent identity not certified",
        "calendar_basis": {
            "SH": "SSE annual notices and amendments",
            "SZ": "Observed source daily bars on the SSE session axis",
            "BJ": "Observed source daily bars on the SSE session axis from BSE opening",
            "sse_calendar_evidence": sse_evidence,
        },
        "market_scope_evidence": MARKET_EVIDENCE,
        "adjustment": {"status": "CANNOT_CONFIRM_HISTORICAL_PIT", "source_anchor": snapshot["asof_date"],
                       "source_observed_at": snapshot["observed_at"], "historical_PIT": snapshot["historical_PIT"],
                       "source_methods": dict(Counter(item["source_method"] for item in snapshot["symbols"].values()))},
        "daily_eligibility": {"status": "CANNOT_CONFIRM_HISTORICAL_PIT", "rows": 0},
        "source_scope": {"snapshot_symbols": len(snapshot["symbols"]),
                         "quarantined": sorted(snapshot["quarantine_symbols"]),
                         "retained_history": sorted(snapshot["retained_history_codes"])},
        "source": binding, "summary": summary, "files": files,
    }
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
