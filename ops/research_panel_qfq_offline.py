"""Bound, research-only carry and cash-dividend append for an offline daily repair."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import struct

from ops.research_panel_factor_cache import (
    QfqGateError, RESEARCH_CARRY_LABEL, RESEARCH_CARRY_SCHEMA,
    _event_rows, _provider_original, _source, canonical_sha,
)
from ops.research_panel_tdx_adjustment_inputs import load_event_detector

OFFLINE_CASH = "RESEARCH_OFFICIAL_TDX_CASH_APPEND"
OFFLINE_UNBOUND = "RESEARCH_OFFLINE_FACTOR_UNBOUND"
SCOPE_SCHEMA = "a_qfq_offline_research_scope_v1"
FLAGS = dict(RESEARCH_ONLY=True, production_allowed=False, buy_gate_updated=False, orders_sent=False)
TERM_COLUMNS = (
    "hongli_panqianliutong", "peigujia_qianzongguben",
    "songgu_qianzongguben", "peigu_houzongguben",
)


def configured_scope(target):
    selected = os.environ.get("V4_A_QFQ_OFFLINE_TARGET")
    path = os.environ.get("V4_A_QFQ_OFFLINE_SCOPE_PATH")
    digest = os.environ.get("V4_A_QFQ_OFFLINE_SCOPE_SHA256")
    if not any((selected, path, digest)):
        return None
    if selected != str(target) or not path or not digest or not Path(path).is_absolute():
        raise QfqGateError("OFFLINE_RESEARCH_SCOPE_ENVIRONMENT_UNBOUND")
    return dict(path=path, sha256=digest)


def _dated_rows(descriptor, codes, cutoff):
    import pandas as pd

    path = _source(descriptor["derived_parquet"], owner="offline official source rows")
    columns = ["market", "code", "datetime", "category", *TERM_COLUMNS]
    frame = pd.read_parquet(path, columns=columns)
    markets = {0: "SZ", 1: "SH", 2: "BJ"}
    frame = frame.loc[frame["datetime"].le(cutoff)].copy()
    frame["symbol"] = frame["code"].astype(str).str.zfill(6) + "." + frame["market"].map(markets)
    return {
        code: Counter(group[columns[2:]].itertuples(index=False, name=None))
        for code, group in frame.loc[frame["symbol"].isin(codes)].groupby("symbol")
    }


def _price_rows(rows, until):
    # Original parser category 5 is a capital structure observation. Preserve
    # all other categories, including unknown ones, for fail-closed equality.
    return Counter({row: count for row, count in rows.items() if row[0] <= until and row[1] != 5})


def _cash_event(rows, target, approved):
    if sum(rows.values()) != 1 or not isinstance(approved, dict) or not approved.get("notice"):
        return None
    day, category, raw_cash, subscription_price, bonus, rights = next(iter(rows))
    if (day, category, subscription_price, bonus, rights) != (target, 1, 0, 0, 0):
        return None
    try:
        _source(approved["notice"], owner="issuer cash dividend notice")
        term = approved["cash_per_10"]
        if not isinstance(term, str) or approved.get("ex_date") != target:
            return None
        cash = Decimal(term)
        if not cash.is_finite() or cash <= 0 or cash > Decimal("100000"):
            return None
        if struct.pack("<f", float(cash)) != struct.pack("<f", raw_cash):
            return None
    except (KeyError, ValueError, TypeError, OSError, InvalidOperation, OverflowError, struct.error, QfqGateError):
        return None
    # Cash only leaves units outstanding and historical share-volume unchanged.
    return dict(ex_date=target, a=1.0, b=float(-cash / 10), volume_a=1.0)


class OfflineScope:
    def __init__(self, ref, config, prior, target):
        self.ref = ref
        self.value = json.loads(_source(ref, owner="offline research scope").read_bytes())
        self.start = prior
        self.target = target
        codes = self.value.get("refresh_codes")
        dividends = self.value.get("cash_dividends")
        older = self.value.get("older_prior_metadata", {})
        if (self.value.get("schema") != SCOPE_SCHEMA or self.value.get("target_date") != target
                or self.value.get("prior_date") != prior
                or any(self.value.get(k) is not v for k, v in FLAGS.items())
                or not isinstance(codes, list) or not codes or len(codes) != len(set(codes))
                or not isinstance(dividends, dict) or not set(dividends).issubset(codes)
                or not isinstance(older, dict) or not set(older).issubset(codes)):
            raise QfqGateError("OFFLINE_RESEARCH_SCOPE_INVALID")
        self.codes = set(codes)
        self.previous_rows = _dated_rows(config["prior_detector"], self.codes, prior)
        self.current_rows = _dated_rows(config["current_detector"], self.codes, target)
        self.dividends = dividends
        self.older = older

    def older_anchor(self, code, identity):
        ref = self.older.get(code)
        if ref is None:
            return None
        metadata = json.loads(_source(ref, owner="offline older cache").read_bytes())
        start = metadata.get("asof_date")
        row = metadata.get("symbols", {}).get(code, {})
        if (type(start) is not int or start >= self.start or metadata.get("schema") != RESEARCH_CARRY_SCHEMA
                or metadata.get("status") != "READY_RESEARCH_CACHE" or row.get("status") != RESEARCH_CARRY_LABEL
                or any(metadata.get(k) is not v for k, v in FLAGS.items())
                or row.get("target_date") != start or row.get("ts_code") != code
                or row.get("identity_binding") != identity
                or row.get("configuration") != metadata.get("configuration")
                or row.get("verification", {}).get("current_detector_binding") != metadata.get("detector_binding")
                or row.get("provider_revision_coverage") != "CANNOT_CONFIRM"
                or row.get("provider_queried_for_this_record") is not False or row.get("historical_PIT") is not False):
            raise QfqGateError("OFFLINE_OLDER_ANCHOR_UNBOUND:" + code)
        config = json.loads(_source(metadata["configuration"], owner="offline older cache configuration").read_bytes())
        if (config.get("target_date") != start or config.get("observed_provider_only_exceptions") != []
                or metadata.get("detector_binding") != canonical_sha(config["current_detector"])):
            raise QfqGateError("OFFLINE_OLDER_DETECTOR_UNBOUND:" + code)
        descriptor = config["current_detector"]
        load_event_detector(descriptor, start, wanted_codes=(code,))
        prior_rows = _dated_rows(descriptor, {code}, start).get(code, Counter())
        original = _provider_original(row["original_provider_receipt"], code)
        if (original["asof_date"] > start or original["capture_date"] > start
                or row.get("original_provider_response") != original["response"]
                or any(row.get("original_" + k) != original[k] for k in ("capture_date", "asof_date", "queried_at"))):
            raise QfqGateError("OFFLINE_OLDER_PROVIDER_UNBOUND:" + code)
        provider_rows = json.loads(_source(original["response"], owner="offline older provider").read_bytes())["rows"]
        if _event_rows(provider_rows, self.target, start):
            raise QfqGateError("OFFLINE_OLDER_PROVIDER_EVENT_WINDOW:" + code)
        return start, prior_rows, original, ref

    def decision(self, code, reasons, original, identity):
        if code not in self.codes:
            raise QfqGateError("OFFLINE_REFRESH_OUTSIDE_AUTHORIZED_SCOPE:" + code)
        start = self.start
        previous_rows = self.previous_rows.get(code, Counter())
        previous_ref = None
        failure = set(reasons) - {"OFFICIAL_FULL_ROW_CHANGE", "OFFICIAL_EVENT_EFFECTIVE_WINDOW"}
        if code in self.older and failure == {"CACHE_MISSING_OR_INVALID"} and identity:
            try:
                older = self.older_anchor(code, identity)
            except (OSError, KeyError, TypeError, ValueError, QfqGateError):
                return None, "OFFLINE_OLDER_FACTOR_PROOF_UNBOUND"
            if older is not None:
                start, previous_rows, original, previous_ref = older
                failure.clear()
        if failure:
            return None, ",".join(sorted(failure))
        current_rows = self.current_rows.get(code, Counter())
        past = _price_rows(previous_rows, start)
        if past != _price_rows(current_rows, start):
            return None, "OFFICIAL_EFFECTIVE_PAST_ROWS_CHANGED"
        window = _price_rows(current_rows, self.target) - past
        if not window:
            return dict(original=original, prior_date=start, previous_ref=previous_ref, event=None), None
        event = _cash_event(window, self.target, self.dividends.get(code))
        if event is None:
            return None, "OFFICIAL_EFFECTIVE_WINDOW_UNBOUND"
        return dict(original=original, prior_date=start, previous_ref=previous_ref, event=event), None


def offline_events(receipt, code, target, start):
    original = _provider_original(receipt["original_provider_receipt"], code)
    if receipt["original_provider_response"] != original["response"]:
        raise QfqGateError("OFFLINE_PROVIDER_RESPONSE_DRIFT:" + code)
    response = json.loads(_source(original["response"], owner="offline original provider").read_bytes())
    events = _event_rows(response["rows"], receipt["prior_valid_through"], start)
    if receipt.get("status") == OFFLINE_CASH and receipt["official_cash_event"]["ex_date"] == target and target > start:
        events.append(receipt["official_cash_event"])
    return events
