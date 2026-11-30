"""Read the isolated daily workbench revision consumed by the archived UI."""

from hashlib import sha256
from pathlib import Path

from v4_core.contracts.workbench import FORMULA_LABELS, KIND, SAFETY_FLAGS, SLOT
from v4_core.publications import read_json_file
from v4_core.runner.state import json_bytes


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
    return {"schema": "RESEARCH_SYSTEM_DAY_V1", **identity, "source_selector_sha256": selector["sha256"],
            "count": len(rows), "scope_count": len(rows), "rows": rows,
            "observation_date_basis": "PINNED_NATIVE_SESSION_INPUT", "formula_review": "PENDING",
            "chart_review": "UNKNOWN_NOT_REVIEWED",
            "formula_groups": {"labels": FORMULA_LABELS,  "group_counts": payload["group_counts"] if complete else dict.fromkeys(FORMULA_LABELS),
                               "formula_sha256": payload["formula_sha256"],
                               "status": "READY" if complete else "CANNOT_CONFIRM_NOT_MATERIALIZED", "artifact": group_ref},
            "workflow": [], "materials": [], "reference_links": [],
            "source_close_reference": {"source_date": identity["source_date"], "selector": selector, "snapshot": snapshot},
            "native_evidence": {"input_refs": refs, "execution_mode": record["execution_mode"]}, **SAFETY_FLAGS}


def context_view(day):
    markets = {name: {"status": "UNKNOWN", "summary": "当日市场来源未绑定 · CANNOT_CONFIRM"}
               for name in ("US", "JP", "KR")}
    return {**day, "markets": markets, "us_context": {"status": "US_SESSION_UNBOUND"}, **SAFETY_FLAGS}


def observations_view(day, requested=None):
    keys = ("source_date", "observation_date", "generation", "input_sha256", "numeric_manifest")
    identity = {k: day.get(k) for k in keys}
    exact = requested in (None, day.get("observation_date"))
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
    return {**identity, "schema": "V4_WORKBENCH_DAILY_K_V1", "status": "READY", "symbol": symbol,
            "selector": day["source_close_reference"]["selector"], "snapshot": day["source_close_reference"]["snapshot"],
            "formula_group_sha256": day["formula_groups"]["artifact"]["sha256"], "price_basis": basis,
            "volume_basis": "QFQ_EVENT_VOLUME", "historical_PIT": False,
            "rows": [{**row, "trade_date": row["trade_date"].replace("-", "")}
                     for row in history["rows"][-max(1, min(120, limit)):]], **SAFETY_FLAGS}
