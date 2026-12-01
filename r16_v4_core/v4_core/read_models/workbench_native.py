"""Read the isolated daily workbench revision consumed by the archived UI."""

from hashlib import sha256
from datetime import datetime
from pathlib import Path

from v4_core.contracts.workbench import CONTEXT_SLOT, FORMULA_LABELS, KIND, SAFETY_FLAGS, SLOT
from v4_core.contracts.workflows import ZONE
from v4_core.publications import read_json_file
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_original_chart import original_chart_marks


def read_workbench(index, source_date, revision=None):
    record = index.native.read(source_date, KIND, SLOT, publication_id=revision) if index is not None else None
    return record if record is not None and record["payload"].get("schema") == "v4.native_workbench_day.v1" else None


def day_identity(record):
    date, revision = record["trade_date"], record["publication_id"]
    return {"source_date": date, "observation_date": record["payload"]["observation_date"], "generation": revision,
            "revision": revision, "input_sha256": record["input_sha256"],
            "numeric_manifest": {"path": f"v4_core://publications/{date}/{KIND}/{SLOT}/{revision}.json",
                                 "sha256": sha256(json_bytes(record)).hexdigest()}}


def day_view(record):
    payload, identity = record["payload"], day_identity(record)
    refs = payload["source_refs"]
    selector = {"path": f"v4_core://admitted/{identity['source_date']}/selector_close", "sha256": refs["selector_close"]["sha256"]}
    snapshot = {"path": f"v4_core://admitted/{identity['source_date']}/{record['input_sha256']}", "sha256": record["input_sha256"]}
    complete = all(payload["group_counts"].values())
    rows = payload["rows"] if complete else []
    group_ref = {"path": f"v4_core://admitted/{identity['source_date']}/formula_evaluation",
                 "sha256": refs["formula_evaluation"]["sha256"]} if complete else None
    prices = payload.get("close_reference", {})
    price_basis = f"QFQ_ASOF_{identity['source_date'].replace('-', '')}"
    close_reference = {"source_date": identity["source_date"], "selector": selector, "snapshot": snapshot}
    if prices and payload.get("history_price_basis") == price_basis:
        close_reference = {**identity, **close_reference, "schema": "V4_WORKBENCH_SOURCE_CLOSE_REFERENCE_V1",
                           "status": "BOUND_SOURCE_CLOSE", "quote_role": "SOURCE_DATE_CLOSE_REFERENCE",
                           "currency": "CNY", "source_asof": None, "source_asof_precision": "DATE_ONLY",
                           "price_basis": price_basis, "amount_basis": "RAW_TURNOVER", "rows": prices, **SAFETY_FLAGS}
    return {"schema": "RESEARCH_SYSTEM_DAY_V1", **identity, "source_selector_sha256": selector["sha256"],
            "count": len(rows), "scope_count": len(rows), "rows": rows,
            "observation_date_basis": "PINNED_NATIVE_SESSION_INPUT", "formula_review": "PENDING",
            "chart_review": "UNKNOWN_NOT_REVIEWED",
            "formula_groups": {"labels": FORMULA_LABELS,  "group_counts": payload["group_counts"] if complete else dict.fromkeys(FORMULA_LABELS),
                               "formula_sha256": payload["formula_sha256"],
                               "status": "READY" if complete else "CANNOT_CONFIRM_NOT_MATERIALIZED", "artifact": group_ref},
            "workflow": [], "materials": [], "reference_links": [],
            "source_close_reference": close_reference,
            "native_evidence": {"input_refs": refs, "execution_mode": record["execution_mode"]}, **SAFETY_FLAGS}


def _read_market_context(index, day):
    record = index.native.read(day["observation_date"], KIND, CONTEXT_SLOT)
    if record:
        body = record["payload"]
        if (body.get("schema") == "v4.native_workbench_market_context.v1"
                and body.get("source_date") == day["source_date"] and body.get("observation_date") == day["observation_date"]
                and body.get("workbench_input_sha256") == day["input_sha256"]):
            return record
    return None


def context_view(day, index):
    markets = {name: {"status": "UNKNOWN", "summary": "当日市场来源未绑定 · CANNOT_CONFIRM"}
               for name in ("US", "JP", "KR")}
    record = _read_market_context(index, day)
    us_context = {"status": "US_SESSION_UNBOUND", "benchmark_reason": "FUTU_DATED_CLOSE_SOURCE_UNAVAILABLE"}
    us = None
    if record:
        body = record["payload"]
        if us := body.get("us_benchmarks"):
            markets["US"] = {"status": us["status"], "summary": "富途三大指数对应交易日收盘已绑定",
                             "provider": us["provider"], "source_asof": us["session_close_at"],
                             "recorded_at": us["recorded_at"], **SAFETY_FLAGS}
            us_context = {"status": "SESSION_BOUND", "session_completed": True,
                          "us_session_date": us["us_session_date"], "session_close_at": us["session_close_at"],
                          "capture_research_date": us["market_context_research_date"],
                          "context_cutoff_at": record["observed_at"], "calendar_ref": us["calendar_ref"]}
        quotes = body["asia"]
        if jp := quotes.get("^N225"):
            markets["JP"] = {**jp, "schema": "V4_WORKBENCH_JAPAN_V1", "status": "DATED_INDEX_OBSERVATION", "symbol": "JP..N225",
                             "observation_date": day["observation_date"], "summary": f"日本日经225 {jp['change_pct']:+.2f}%",
                             "source_time_beijing": datetime.fromisoformat(jp["source_asof"]).astimezone(ZONE).strftime("%H:%M"),
                             "provider": "Yahoo", **SAFETY_FLAGS}
        if all(code in quotes for code in ("^KS11", "^KQ11")):
            korea = [quotes[code] for code in ("^KS11", "^KQ11")]
            detail = " / ".join(f"{row['symbol']} {row['value']} ({row['change_pct']:+.2f}%)" for row in korea)
            markets["KR"] = {"status": "DATED_INDEX_OBSERVATION", "summary": f"{detail} · 后到留档",
                             "source_asof": " / ".join(row["source_asof"] for row in korea),
                             "recorded_at": max(row["recorded_at"] for row in korea), "provider": "Yahoo", "rows": korea,
                             "source": {"path": f"/publications/{day['observation_date']}/{KIND}/{CONTEXT_SLOT}/{record['publication_id']}.json",
                                        "sha256": sha256(json_bytes(record)).hexdigest()}, **SAFETY_FLAGS}
    issuers = record["payload"].get("us_issuer_observations") if record else None
    return {**day, "markets": markets, "us_context": us_context,
            **({"us_issuer_observations": issuers} if issuers else {}),
            **({"us_benchmarks": us} if us else {}), **SAFETY_FLAGS}


def observations_view(day, requested=None, *, index=None):
    keys = ("source_date", "observation_date", "generation", "input_sha256", "numeric_manifest")
    identity = {k: day.get(k) for k in keys}
    exact = requested in (None, day.get("observation_date"))
    record = _read_market_context(index, day) if exact and index is not None else None
    observation = record["payload"]["a_observation"] if record else None
    if observation:
        rows = [
            {**row, "change_percent_source": round(change, 2)}
            if type(change := row.get("change_percent_source")) in (int, float) else row
            for row in observation["rows"]
        ]
        observed = len(rows)
        expected = day["scope_count"]
        missing = expected - observed
        snapshot = {"schema": "OBSERVATION_SNAPSHOT_VIEW_V1", **identity, "source_generation": day["generation"],
                    "parent_admission_sha256": day["generation"], "daily_contract_sha256": record["input_sha256"],
                    "snapshot_sha256": record["publication_id"], "recorded_at": observation["recorded_at"],
                    "slot": datetime.fromisoformat(observation["recorded_at"]).strftime("%H%M"),
                    "analysis_admission": "NOT_GRANTED", "formula_review": "PENDING", "context": {}, "rows": rows,
                    "source_ref": observation["source_ref"], **SAFETY_FLAGS}
        coverage = {"schema": "V4_WORKBENCH_OBSERVATION_COVERAGE_V1", "scope_kind": "SOURCE_PRODUCT", **identity,
                    "status": "PARTIAL" if missing else "COMPLETE", "expected_count": expected,
                    "observed_count": observed, "valid_count": observed, "missing_count": missing,
                    "reasons": ["BOUNDED_NATIVE_FUTU_CAPTURE"] if missing else [], **SAFETY_FLAGS}
        return {**identity, "status": "STORED_ONLY", "latest": snapshot, "count": observed, "coverage": coverage, **SAFETY_FLAGS}
    reasons = ["NO_BOUND_INTRADAY_SNAPSHOT" if exact else "OBSERVATION_DATE_NOT_MATERIALIZED"]
    return {**identity, "status": "UNKNOWN_NO_BOUND_INTRADAY_SNAPSHOT", "latest": None, "count": None,
            "coverage": {"schema": "V4_WORKBENCH_OBSERVATION_COVERAGE_V1", "scope_kind": "SOURCE_PRODUCT",
                         **identity, "status": "UNKNOWN_MISSING", "expected_count": day.get("scope_count"),
                         "observed_count": None, "valid_count": None, "missing_count": None, "reasons": reasons,
                         **SAFETY_FLAGS}, **SAFETY_FLAGS}


def top200_view(record):
    payload = record["payload"]
    return {**day_identity(record), "status": "READY", "data_date": record["trade_date"].replace("-", ""),
            "source_generation": record["publication_id"], "top200": payload["top200"],
            "top200_count": len(payload["top200"]), "directory_count": payload["directory_count"],
            "valid_quote_count": payload["eligible_count"],
            "missing_quote_count": payload["directory_count"] - payload["eligible_count"],
            "historical_PIT": False, **SAFETY_FLAGS}


def single_research_view(record, symbol):
    payload = record["payload"]
    identity = {**day_identity(record), "schema": "v4.workbench.daily_kb_research.v1", "symbol": symbol,
                "name": payload["security_names"].get(symbol), "historical_PIT": False, **SAFETY_FLAGS}
    row = payload.get("daily_scores", {}).get(symbol)
    if not row or row["cache_identity"]["history_sha256"] != payload["history_sha256"].get(symbol):
        return {**identity, "status": "CANNOT_CONFIRM", "row": None, "reason": "BOUND_SINGLE_STOCK_RESEARCH_UNAVAILABLE"}
    rules = row["cache_identity"]["rules"]
    return {**identity, "status": "MATERIALIZED", "row": row, "action_contract_sha256": rules["a_share_kb_action_v1.json"],
            "hold_score_contract_sha256": rules["a_share_kb_hold_score_v1.json"],
            "score_row_sha256": sha256(json_bytes(row)).hexdigest()}


def native_daily_chart(index, record, symbol, limit):
    payload = record["payload"]
    day = day_view(record)
    identity = day_identity(record)
    result = {**identity, "symbol": symbol, "status": "CANNOT_CONFIRM", "rows": [],
              "cannot_confirm": ["BOUND_QFQ_DAILY_CHART_UNAVAILABLE"], **SAFETY_FLAGS}
    basis = f"QFQ_ASOF_{record['trade_date'].replace('-', '')}"
    digest = payload["history_sha256"].get(symbol)
    if (day["formula_groups"]["artifact"] is None or not digest or payload["history_price_basis"] != basis
            or payload["history_volume_basis"] != "QFQ_EVENT_VOLUME"):
        return result
    filename = f"{record['trade_date']}-{record['input_sha256']}.json"
    try:
        history, observed = read_json_file(index.native.root, Path("workbench_history") / symbol / filename)
    except (OSError, ValueError):
        return result
    if observed != digest or history["symbol"] != symbol:
        return result
    full_rows = history["rows"][-120:]
    display_rows = [{**row, "trade_date": row["trade_date"].replace("-", "")}
                    for row in full_rows[-max(1, min(120, limit)):]]
    chart_bindings = {"symbol": symbol, "selector": day["source_close_reference"]["selector"],
                      "snapshot": day["source_close_reference"]["snapshot"],
                      "formula_group_sha256": day["formula_groups"]["artifact"]["sha256"], "price_basis": basis,
                      "volume_basis": "QFQ_EVENT_VOLUME"}
    original = original_chart_marks(index.native.root, record["trade_date"], payload.get("original_d35c"),
                                    symbol, full_rows, display_rows)
    return {**identity, **chart_bindings, "schema": "V4_WORKBENCH_DAILY_K_V1", "status": "READY",
            "historical_PIT": False, "rows": display_rows,
            **({"original_marks": {**identity, **chart_bindings, **original}} if original else {}), **SAFETY_FLAGS}


def read_hk_checkpoint(native, record, symbol):
    body = record["payload"]
    entry = body.get("history", {}).get(symbol)
    if not entry:
        return None
    filename = f"{body['source_date']}-{record['input_sha256']}.json"
    try:
        obj, digest = read_json_file(native.root, Path("workbench_history") / symbol / filename)
    except (OSError, ValueError):
        return None
    if (digest != entry["sha256"] or obj.get("symbol") != symbol
            or obj.get("source_date") != body["source_date"]
            or obj.get("source_input_sha256") != record["input_sha256"]
            or len(obj.get("rows", [])) != entry["count"]):
        return None
    return obj["rows"]


def native_hk_daily_chart(index, source_date, symbol, limit, revision=None):
    from v4_core.contracts.workbench import HK_DAILY_SLOT

    result = {"schema": "v4.native_workbench_hk_daily_chart.v1", "source_date": source_date,
              "symbol": symbol, "market": "HK", "status": "CANNOT_CONFIRM", "rows": [],
              "cannot_confirm": ["BOUND_HK_DAILY_CHART_UNAVAILABLE"], **SAFETY_FLAGS}
    if index is None:
        return result
    native = index.native
    for observation in native.dates_for(KIND, HK_DAILY_SLOT):
        record = native.read(observation, KIND, HK_DAILY_SLOT, publication_id=revision)
        if not record or record["payload"].get("source_date") != source_date:
            continue
        bars = read_hk_checkpoint(native, record, symbol)
        if bars:
            body = record["payload"]
            entry = body["history"][symbol]
            quarantine = entry.get("quarantined_dates", {})
            return {**result, "status": "PARTIAL" if quarantine else "READY",
                    "cannot_confirm": sorted(set(quarantine.values())), "rows": bars[-max(1, min(120, limit)):],
                    "observation_date": observation, "generation": record["publication_id"],
                    "input_sha256": record["input_sha256"], "price_basis": entry["price_basis"],
                    "volume_basis": entry["volume_basis"], "currency": "HKD", "historical_PIT": False,
                    "history": entry, "window_limit": body["window_gaps"].get(symbol)}
    return result
