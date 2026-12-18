"""Derive minute membership exclusively from the registered daily owners."""
import hashlib
import json
import os
import re
from pathlib import Path
from contracts.trading_calendar import load_market_calendar, resolve_market_states, TradingDayState


def check(ok, key):
    if not ok:
        raise ValueError(key)


def digest(p):
    p = Path(p)
    check(p.resolve(strict=True) == p and p.is_file(), "UNSAFE_PATH")
    with p.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def raw(p):
    p = Path(p)
    check(p.resolve(strict=True) == p and p.is_file() and p.stat().st_size < 128 << 20, "UNSAFE_INPUT")
    return p.read_bytes()


def read(p, pin):
    data = raw(p)
    check(hashlib.sha256(data).hexdigest() == pin, "DRIFT")
    return json.loads(data)


def session(day, lane):
    key = {"A": "a_share", "HK": "hk_connect"}[lane]
    state = resolve_market_states(load_market_calendar(), day)[key]
    check(state != TradingDayState.UNKNOWN, "UNKNOWN_CALENDAR")
    return state != TradingDayState.NON_TRADING_DAY, state == TradingDayState.HALF_TRADING_DAY_AM


def a_scope(day):
    ptr = Path(os.environ["V4_SELECTOR_POINTER"]).with_suffix(".json")
    before = raw(ptr)
    head = json.loads(before)
    check(head["source_date"] == head["selector_max_trade_date"] == day, "A_NOT_READY")
    doc = read(head["source_manifest_path"], head["source_manifest_sha256"])
    coverage = doc["daily_symbol_coverage"]
    codes = coverage["accepted_target_codes"]
    check(doc["status"] == "CANDIDATE_READY" and doc["RESEARCH_ONLY"] is True and
          head["selector_sha256"] == doc["candidate_sha256"]["selector"] == digest(head["selector_path"])
          and head["generation_id"] == doc["generation_id"] and str(doc["target_date"]) == day
          and str(coverage["target_date"]) == day and raw(ptr) == before, "A_AUTHORITY")
    excluded = set(coverage["raw_quarantined_target_codes"]) | set(coverage["factor_excluded_target_codes"])
    check(len(codes) == len(set(codes)) == doc["counts"]["selector"]["target_date_symbols"] > 0
          and all(re.fullmatch(r"[0-9]{6}[.](SH|SZ|BJ)", s) for s in codes)
          and not excluded.intersection(codes), "A_UNIVERSE")
    return sorted(codes), dict(panel_sha256=head["selector_sha256"], owner=head["source_manifest_sha256"],
                               pointer_sha256=hashlib.sha256(before).hexdigest(), excluded_by_owner=len(excluded))


def hk_scope(day):
    import pyarrow.parquet as pq
    root = Path(os.environ["V4_RESEARCH_PANEL_HK_ASSET_ROOT"])
    ptr = root / "panel_latest.json"
    before = raw(ptr)
    receipt = Path(os.environ["V4_RESEARCH_PANEL_RECEIPT_ROOT"]) / ("hk-" + day + ".json")
    proof = raw(receipt)
    rec = json.loads(proof)
    a = rec["authority"]
    check(rec["status"] == a["status"] == "READY" and rec["lane"] == "HK" and
          rec["target_date"] == a["through_date"] == a["target_date"] == day
          and a["manifest_relative"] == json.loads(before)["manifest_relative"], "HK_NOT_READY")
    p = root / a["manifest_relative"]
    check(p.resolve().is_relative_to(root), "HK_ROOT")
    md = raw(p)
    doc = json.loads(md)
    asset = root / doc["panel_relative"]
    check(asset.parent == p.parent and str(doc["panel_max_date"]) == day
          and a["panel_sha256"] == doc["panel_sha256"] == digest(asset), "HK_AUTHORITY")
    codes = pq.read_table(asset, columns=["code_norm"], filters=[("trade_date_compact", "=", day)],
                          use_threads=False)["code_norm"].to_pylist()
    check(len(codes) == len(set(codes)) == a["through_date_code_count"] == doc["through_date_code_count"] > 0
          and all(re.fullmatch(r"HK[.][0-9]{5}", s) for s in codes)
          and raw(ptr) == before and raw(p) == md and raw(receipt) == proof, "HK_UNIVERSE")
    return sorted(codes), dict(panel_sha256=doc["panel_sha256"], owner=hashlib.sha256(md).hexdigest(),
                               pointer_sha256=hashlib.sha256(before).hexdigest())


def scope(day, lane):
    return {"A": a_scope, "HK": hk_scope}[lane](day)
