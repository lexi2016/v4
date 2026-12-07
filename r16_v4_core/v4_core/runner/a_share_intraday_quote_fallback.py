"""Read-only non-Futu A-share intraday quote fallback (Sina HQ primary + Tencent QT fallback)."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable
import urllib.request
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
SAFE = {
    "RESEARCH_ONLY": True,
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}
RECEIPT_SCHEMA = "v4.a_share_intraday_quote_fallback.v1"
STAGE_FALLBACK_SCHEMA = "v4.a_share_stage_quote_fallback_selection.v1"
A_STAGE_IDS = (
    "STAGE_0925",
    "STAGE_0930_0935",
    "STAGE_0935_0940",
    "STAGE_0940_0945",
    "STAGE_0945_1030",
    "STAGE_1300_1315",
    "STAGE_1445_1500",
)
_A_SYMBOL = re.compile(r"^([0-9]{6})\.(SH|SZ|BJ)$")
_SINA_LINE = re.compile(r'^var hq_str_((?:sh|sz|bj)[0-9]{6})="(.*)";?$')
_TENCENT_LINE = re.compile(r'^v_((?:sh|sz|bj)[0-9]{6})="(.*)";?$')


def _opt_nonneg_float(raw: Any) -> float | None:
    try:
        val = float(raw)
        return val if val >= 0 else None
    except (TypeError, ValueError):
        return None


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _normalize_iso_day(day: str) -> str:
    clean = day.strip()
    if len(clean) == 8 and clean.isdigit():
        return f"{clean[:4]}-{clean[4:6]}-{clean[6:8]}"
    return datetime.fromisoformat(clean).date().isoformat() if "T" in clean else clean


def _to_provider_code(symbol: str) -> str | None:
    m = _A_SYMBOL.fullmatch(str(symbol).strip().upper())
    if not m:
        return None
    code, exch = m.groups()
    return f"{exch.lower()}{code}"


def _from_provider_code(code_id: str) -> str:
    prefix = code_id[:2].upper()
    num = code_id[2:]
    return f"{num}.{prefix}"


def _http_get_text(url: str, *, headers: dict[str, str], timeout: float = 5.0) -> str:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("gbk", errors="replace")


def fetch_sina_a_share_quotes(
    symbols: list[str],
    *,
    day: str,
    timeout: float = 5.0,
    batch_size: int = 80,
    http_get: Callable[[str, dict[str, str], float], str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch read-only intraday A-share quotes from Sina HQ."""
    iso_day = _normalize_iso_day(day)
    mapped = [(sym, _to_provider_code(sym)) for sym in symbols]
    codes = [code for _, code in mapped if code is not None]
    if not codes:
        return []
    getter = http_get or (lambda url, hdrs, t: _http_get_text(url, headers=hdrs, timeout=t))
    headers = {"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for offset in range(0, len(codes), batch_size):
        batch = codes[offset : offset + batch_size]
        body = getter(f"https://hq.sinajs.cn/list={','.join(batch)}", headers, timeout)
        for line in body.splitlines():
            m = _SINA_LINE.match(line.strip())
            if not m:
                continue
            code_id, payload = m.groups()
            if not payload:
                continue
            parts = payload.split(",")
            if len(parts) < 32:
                continue
            quote_date = parts[30].strip()
            quote_time = parts[31].strip()
            if quote_date != iso_day or not re.fullmatch(r"[0-9]{2}:[0-9]{2}:[0-9]{2}", quote_time):
                continue
            try:
                open_p = float(parts[1])
                pre_close = float(parts[2])
                last = float(parts[3])
                high = float(parts[4])
                low = float(parts[5])
                volume = int(float(parts[8]))
                amount = float(parts[9])
                bid_vol1 = _opt_nonneg_float(parts[10]) if len(parts) > 10 else None
                ask_vol1 = _opt_nonneg_float(parts[20]) if len(parts) > 20 else None
            except (TypeError, ValueError):
                continue
            if last <= 0 or pre_close <= 0:
                continue
            sym = _from_provider_code(code_id)
            if sym in seen:
                continue
            seen.add(sym)
            rows.append(
                {
                    "symbol": sym,
                    "market": "A",
                    "name": parts[0].strip(),
                    "trade_date": iso_day,
                    "quote_time": quote_time,
                    "available_at": f"{iso_day}T{quote_time}+08:00",
                    "open": open_p,
                    "high": high,
                    "low": low,
                    "last_price": last,
                    "pre_close": pre_close,
                    "change_pct": round((last - pre_close) / pre_close * 100.0, 4),
                    "volume": volume,
                    "amount": amount,
                    "bid_vol1": bid_vol1,
                    "ask_vol1": ask_vol1,
                    "provider": "sina_hq",
                    "price_mode": "UNADJUSTED_PUBLIC_INTRADAY",
                    "futu_history_calls": 0,
                    **SAFE,
                }
            )
    return rows


def fetch_tencent_a_share_quotes(
    symbols: list[str],
    *,
    day: str,
    timeout: float = 5.0,
    batch_size: int = 60,
    http_get: Callable[[str, dict[str, str], float], str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch read-only intraday A-share quotes from Tencent QT."""
    iso_day = _normalize_iso_day(day)
    compact_day = iso_day.replace("-", "")
    mapped = [(sym, _to_provider_code(sym)) for sym in symbols]
    codes = [code for _, code in mapped if code is not None]
    if not codes:
        return []
    getter = http_get or (lambda url, hdrs, t: _http_get_text(url, headers=hdrs, timeout=t))
    headers = {"User-Agent": "Mozilla/5.0"}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for offset in range(0, len(codes), batch_size):
        batch = codes[offset : offset + batch_size]
        body = getter(f"https://qt.gtimg.cn/q={','.join(batch)}", headers, timeout)
        for line in body.splitlines():
            m = _TENCENT_LINE.match(line.strip())
            if not m:
                continue
            code_id, payload = m.groups()
            if not payload:
                continue
            parts = payload.split("~")
            if len(parts) < 38:
                continue
            stamp = parts[30].strip()
            if len(stamp) != 14 or not stamp.isdigit() or stamp[:8] != compact_day:
                continue
            quote_time = f"{stamp[8:10]}:{stamp[10:12]}:{stamp[12:14]}"
            try:
                last = float(parts[3])
                pre_close = float(parts[4])
                open_p = float(parts[5])
                high = float(parts[33])
                low = float(parts[34])
                volume = int(float(parts[36]) * 100)
                amount = float(parts[37]) * 10000.0
                bid_vol1_lots = _opt_nonneg_float(parts[10]) if len(parts) > 10 else None
                ask_vol1_lots = _opt_nonneg_float(parts[20]) if len(parts) > 20 else None
                bid_vol1 = bid_vol1_lots * 100.0 if bid_vol1_lots is not None else None
                ask_vol1 = ask_vol1_lots * 100.0 if ask_vol1_lots is not None else None
            except (TypeError, ValueError):
                continue
            if last <= 0 or pre_close <= 0:
                continue
            sym = _from_provider_code(code_id)
            if sym in seen:
                continue
            seen.add(sym)
            rows.append(
                {
                    "symbol": sym,
                    "market": "A",
                    "name": parts[1].strip(),
                    "trade_date": iso_day,
                    "quote_time": quote_time,
                    "available_at": f"{iso_day}T{quote_time}+08:00",
                    "open": open_p,
                    "high": high,
                    "low": low,
                    "last_price": last,
                    "pre_close": pre_close,
                    "change_pct": round((last - pre_close) / pre_close * 100.0, 4),
                    "volume": volume,
                    "amount": amount,
                    "bid_vol1": bid_vol1,
                    "ask_vol1": ask_vol1,
                    "provider": "tencent_qt",
                    "price_mode": "UNADJUSTED_PUBLIC_INTRADAY",
                    "futu_history_calls": 0,
                    **SAFE,
                }
            )
    return rows


def fetch_a_share_intraday_quotes(
    symbols: list[str],
    *,
    day: str,
    providers: tuple[str, ...] = ("sina_hq", "tencent_qt"),
    fetcher: Callable[[str, list[str], str], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Fetch A-share intraday quotes with automatic provider fallback and zero Futu calls."""
    iso_day = _normalize_iso_day(day)
    ordered = list(dict.fromkeys(sym.strip().upper() for sym in symbols if _to_provider_code(sym)))
    collected: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    providers_used: list[str] = []

    def call_provider(name: str, missing: list[str]) -> list[dict[str, Any]]:
        if fetcher is not None:
            return fetcher(name, missing, iso_day)
        if name == "sina_hq":
            return fetch_sina_a_share_quotes(missing, day=iso_day)
        if name == "tencent_qt":
            return fetch_tencent_a_share_quotes(missing, day=iso_day)
        raise ValueError(f"UNKNOWN_QUOTE_PROVIDER:{name}")

    for provider in providers:
        remaining = [sym for sym in ordered if sym not in collected]
        if not remaining:
            break
        try:
            got = call_provider(provider, remaining)
        except Exception as exc:
            errors[provider] = type(exc).__name__
            continue
        if got:
            providers_used.append(provider)
            for row in got:
                sym = str(row.get("symbol") or "").upper()
                if sym in remaining and sym not in collected:
                    collected[sym] = row

    rows = [collected[sym] for sym in ordered if sym in collected]
    missing_symbols = [sym for sym in ordered if sym not in collected]
    rows_bytes = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "schema_version": RECEIPT_SCHEMA,
        "trade_date": iso_day,
        "compact_date": iso_day.replace("-", ""),
        "captured_at": datetime.now(ZONE).isoformat(),
        "status": "READY" if rows and not missing_symbols else "PARTIAL" if rows else "FAILED",
        "providers_attempted": list(providers),
        "providers_used": providers_used,
        "provider_errors": errors,
        "requested_count": len(ordered),
        "fetched_count": len(rows),
        "missing_count": len(missing_symbols),
        "missing_symbols": missing_symbols[:20],
        "futu_history_calls": 0,
        "rows_sha256": _sha256_bytes(rows_bytes),
        "rows": rows,
        **SAFE,
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".quote-fallback-", delete=False) as handle:
            tmp = Path(handle.name)
            os.fchmod(handle.fileno(), 0o644)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp and tmp.exists():
            tmp.unlink()


def latest_receipt_path(isolated_data_root: Path, day: str) -> Path:
    iso_day = _normalize_iso_day(day)
    return Path(isolated_data_root) / "intraday_quotes" / iso_day / "a_share_fallback_latest.json"


def stage_fallback_path(isolated_data_root: Path, day: str, stage_id: str) -> Path:
    iso_day = _normalize_iso_day(day)
    if stage_id not in A_STAGE_IDS:
        raise ValueError(f"UNSUPPORTED_A_STAGE_FALLBACK:{stage_id}")
    return Path(isolated_data_root) / "intraday_quotes" / iso_day / "stages" / f"{stage_id}.json"


def _pool_metadata_by_symbol(pool_record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for pool_id, group in (pool_record.get("payload", {}).get("pools") or {}).items():
        if not isinstance(group, dict) or group.get("market") != "A":
            continue
        for item in group.get("rows") or []:
            sym = str(item.get("symbol") or "").upper()
            if not sym:
                continue
            entry = meta.setdefault(sym, {"source_pools": [], "pool_score": 0.0, "pool_rank": 999999, "name": ""})
            if pool_id not in entry["source_pools"]:
                entry["source_pools"].append(pool_id)
            ps = item.get("pool_score")
            if isinstance(ps, (int, float)) and float(ps) > entry["pool_score"]:
                entry["pool_score"] = float(ps)
            pr = item.get("pool_rank") or item.get("rank")
            if isinstance(pr, int) and 0 < pr < entry["pool_rank"]:
                entry["pool_rank"] = pr
            if not entry["name"] and item.get("name"):
                entry["name"] = str(item["name"]).strip()
    return meta


def execute_d1_stage_fallback_selections(
    isolated_data_root: Path,
    day: str,
    *,
    quote_receipt: dict[str, Any] | None = None,
    pool_record: dict[str, Any] | None = None,
    quote_receipt_sha256: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Execute deterministic A-share stage ranking using non-Futu intraday fallback quotes."""
    from v4_core.publications import NativePublications
    from v4_core.strategies.stage_scoring import rank_a_stage_rows

    iso_day = _normalize_iso_day(day)
    data_root = Path(isolated_data_root)
    if quote_receipt is None:
        q_path = latest_receipt_path(data_root, iso_day)
        raw_q = q_path.read_bytes()
        quote_receipt = json.loads(raw_q.decode("utf-8"))
        quote_receipt_sha256 = _sha256_bytes(raw_q)
    elif quote_receipt_sha256 is None:
        q_bytes = json.dumps(quote_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        quote_receipt_sha256 = _sha256_bytes(q_bytes)

    if pool_record is None:
        pubs = NativePublications(data_root, data_root.parent / "logs")
        snapshot = pubs.manifests.active()
        pool_record = pubs.read_pinned(snapshot, iso_day, "pool", "d1") if snapshot else None
    pool_meta = _pool_metadata_by_symbol(pool_record) if pool_record else {}

    source_rows: list[dict[str, Any]] = []
    for q in quote_receipt.get("rows") or []:
        sym = str(q.get("symbol") or "").upper()
        if not sym:
            continue
        meta = pool_meta.get(sym, {})
        name = str(q.get("name") or meta.get("name") or sym).strip()
        source_rows.append(
            {
                "symbol": sym,
                "name": name,
                "stock_name": name,
                "open_price": q.get("open"),
                "last_price": q.get("last_price"),
                "prev_close_price": q.get("pre_close"),
                "high_price": q.get("high"),
                "low_price": q.get("low"),
                "turnover": q.get("amount"),
                "volume": q.get("volume"),
                "bid_vol1": q.get("bid_vol1"),
                "ask_vol1": q.get("ask_vol1"),
                "pool_score": meta.get("pool_score") or 0.0,
                "pool_rank": meta.get("pool_rank") or 999999,
                "source_pools": meta.get("source_pools") or [],
                "current_change_pct": q.get("change_pct"),
                "pct_chg": q.get("change_pct"),
                "stage_window_complete": True,
                "quote_provider": q.get("provider"),
                "price_mode": q.get("price_mode") or "UNADJUSTED_PUBLIC_INTRADAY",
                "data_cutoff": q.get("available_at"),
                "source_last_bar_time": q.get("available_at"),
                "futu_history_calls": 0,
            }
        )

    stage_summaries: dict[str, dict[str, Any]] = {}
    for stage_id in A_STAGE_IDS:
        ranked = rank_a_stage_rows(source_rows, stage_id, limit=min(limit, 20))
        out_rows = []
        for idx, r in enumerate(ranked, start=1):
            out_rows.append(
                {
                    **r,
                    "rank": idx,
                    "score": r["stage_score"],
                    "owner_selection_status": "WATCH_ONLY",
                    "selection_mode": "NON_FUTU_INTRADAY_QUOTE_FALLBACK",
                    "futu_history_calls": 0,
                }
            )
        rows_bytes = json.dumps(out_rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        rows_sha = _sha256_bytes(rows_bytes)
        payload = {
            "schema_version": STAGE_FALLBACK_SCHEMA,
            "trade_date": iso_day,
            "compact_date": iso_day.replace("-", ""),
            "stage_id": stage_id,
            "status": "READY" if out_rows else "CANNOT_CONFIRM",
            "execution_mode": "NON_FUTU_INTRADAY_QUOTE_FALLBACK",
            "captured_at": quote_receipt.get("captured_at"),
            "quote_status": quote_receipt.get("status"),
            "providers_used": quote_receipt.get("providers_used") or [],
            "price_mode": "UNADJUSTED_PUBLIC_INTRADAY",
            "source_rows": len(source_rows),
            "selected_rows": len(out_rows),
            "d1_composite_id": quote_receipt.get("d1_composite_id"),
            "d1_pool_publication_id": quote_receipt.get("d1_pool_publication_id"),
            "quote_receipt_sha256": quote_receipt_sha256,
            "quote_rows_sha256": quote_receipt.get("rows_sha256"),
            "rows_sha256": rows_sha,
            "futu_history_calls": 0,
            "cannot_confirm": ["NON_FUTU_PUBLIC_QUOTE_FALLBACK_NO_FUTU_L1"],
            "rows": out_rows,
            **SAFE,
        }
        out_path = stage_fallback_path(data_root, iso_day, stage_id)
        _atomic_write_json(out_path, payload)
        artifact_sha = _sha256_bytes(out_path.read_bytes())
        stage_summaries[stage_id] = {
            "selected_rows": len(out_rows),
            "source_rows": len(source_rows),
            "rows_sha256": rows_sha,
            "artifact_sha256": artifact_sha,
            "artifact_file": str(out_path),
        }
    return stage_summaries


def read_a_stage_fallback_selection(isolated_data_root: Path, day: str, stage_id: str) -> dict[str, Any] | None:
    """Read-only API helper returning verified non-Futu fallback stage selection rows."""
    if stage_id not in A_STAGE_IDS:
        return None
    path = stage_fallback_path(isolated_data_root, day, stage_id)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    iso_day = _normalize_iso_day(day)
    if (
        not isinstance(doc, dict)
        or doc.get("schema_version") != STAGE_FALLBACK_SCHEMA
        or doc.get("trade_date") != iso_day
        or doc.get("stage_id") != stage_id
        or doc.get("futu_history_calls") != 0
        or any(doc.get(k) is not v for k, v in SAFE.items())
    ):
        return None
    rows = doc.get("rows")
    if not isinstance(rows, list) or not rows:
        return None
    file_sha = _sha256_bytes(raw)
    return {
        "rows": rows,
        "status": "PARTIAL",
        "cannot_confirm": list(doc.get("cannot_confirm") or ["NON_FUTU_PUBLIC_QUOTE_FALLBACK_NO_FUTU_L1"]),
        "captured_at": doc.get("captured_at"),
        "source_rows": int(doc.get("source_rows") or len(rows)),
        "selected_rows": len(rows),
        "rows_sha256": doc.get("rows_sha256") or file_sha,
        "receipt_sha256": doc.get("quote_receipt_sha256") or file_sha,
        "providers_used": doc.get("providers_used") or [],
        "source_binding": {
            "selection": {
                "path": str(path),
                "sha256": file_sha,
                "mode": "NON_FUTU_INTRADAY_QUOTE_FALLBACK",
            },
            "raw": {
                "path": str(latest_receipt_path(isolated_data_root, iso_day)),
                "sha256": doc.get("quote_receipt_sha256") or file_sha,
                "providers_used": doc.get("providers_used") or [],
                "price_mode": doc.get("price_mode") or "UNADJUSTED_PUBLIC_INTRADAY",
                "futu_history_calls": 0,
            },
        },
    }


def run_d1_pool_intraday_quote_fallback(
    isolated_data_root: Path,
    day: str,
    *,
    fetcher: Callable[[str, list[str], str], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Fetch live non-Futu intraday quotes for today's active D1 A-share pool and write receipt."""
    from v4_core.publications import NativePublications

    iso_day = _normalize_iso_day(day)
    data_root = Path(isolated_data_root)
    pubs = NativePublications(data_root, data_root.parent / "logs")
    snapshot = pubs.manifests.active()
    pool = pubs.read_pinned(snapshot, iso_day, "pool", "d1") if snapshot else None
    if not pool:
        raise ValueError(f"D1_POOL_UNAVAILABLE:{iso_day}")
    symbols: list[str] = []
    seen: set[str] = set()
    for group in (pool.get("payload", {}).get("pools") or {}).values():
        if not isinstance(group, dict) or group.get("market") != "A":
            continue
        for item in group.get("rows") or []:
            sym = str(item.get("symbol") or "").upper()
            if sym and sym not in seen and _to_provider_code(sym) is not None:
                seen.add(sym)
                symbols.append(sym)
    if not symbols:
        raise ValueError(f"NO_A_SHARE_D1_SYMBOLS:{iso_day}")

    result = fetch_a_share_intraday_quotes(symbols, day=iso_day, fetcher=fetcher)
    receipt = {
        **result,
        "d1_composite_id": snapshot.publication_id,
        "d1_pool_publication_id": pool.get("publication_id"),
        "sample_rows": result["rows"][:5],
    }
    latest_path = latest_receipt_path(data_root, iso_day)
    stamp = datetime.now(ZONE).strftime("%H%M%S")
    _atomic_write_json(data_root / "intraday_quotes" / iso_day / f"a_share_fallback_{stamp}.json", receipt)
    _atomic_write_json(latest_path, receipt)
    receipt_sha = _sha256_bytes(latest_path.read_bytes())
    stage_executions = execute_d1_stage_fallback_selections(
        data_root,
        iso_day,
        quote_receipt=receipt,
        pool_record=pool,
        quote_receipt_sha256=receipt_sha,
    )
    return {
        **{k: v for k, v in receipt.items() if k != "rows"},
        "receipt_file": str(latest_path),
        "receipt_sha256": receipt_sha,
        "stage_executions": stage_executions,
    }


def read_intraday_quote_fallback_receipt(isolated_data_root: Path, day: str) -> dict[str, Any] | None:
    """Read-only API helper returning the latest non-Futu A-share quote fallback receipt."""
    path = latest_receipt_path(isolated_data_root, day)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get("schema_version") != RECEIPT_SCHEMA:
        return None
    if doc.get("futu_history_calls") != 0 or any(doc.get(k) is not v for k, v in SAFE.items()):
        return None
    summary = {k: v for k, v in doc.items() if k != "rows"}
    summary["receipt_file"] = str(path)
    summary["receipt_sha256"] = _sha256_bytes(raw)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isolated-data-root", type=Path, required=True)
    parser.add_argument("--date", required=True)
    args = parser.parse_args()
    summary = run_d1_pool_intraday_quote_fallback(args.isolated_data_root, args.date)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
