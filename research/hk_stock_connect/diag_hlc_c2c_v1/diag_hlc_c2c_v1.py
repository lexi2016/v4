"""Frozen diagnostic — exact 2026-12-04 archive smoke and synthetic C2C arithmetic."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import math
import re
import statistics
import types
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

HK = ZoneInfo("Asia/Hong_Kong")
SIGNAL_DATE = dt.date(2026, 12, 4)
BASE_COMMIT = "f7badf34a179740bec11cbd74bd0e72ccddffc1a"
BUNDLE_SHA = "b266feb0c723c8e0dc8d3044355c1e60cc49b8d8dcdf020eb2cd735713d2f8c9"
BUNDLE_BYTES = 7_341_041
PARSER_SHA = "edd948cf18cd94cfbe24f745eb23335314ea5c17a537707c738c9b1a6e1ab386"
PARSER_VERSION = "hkex-dated-quote-hlc-no-open.r1"
PARSER_PATH = Path(__file__).resolve().parent.parent / "daily_topk_path3" / "hkex_day_quote_r1.py"
MANIFEST_SCHEMA = "DIAG_HLC_C2C_V1_STEP0_INPUT_MANIFEST"
ASSET_CSV = "asset_authority_709.csv"
RAW_QUOTE = "hkex_day_quote"
RAW_RECEIPT = "hkex_day_quote.json"
SCOPE = "r1_quote_scope.json"
SNAPSHOT = "reissued_late_snapshot_4864.json.gz"
R1_WRITER_RECEIPT = "writer_receipt_R1.json"
INPUT_FILES = {ASSET_CSV, RAW_QUOTE, RAW_RECEIPT, SCOPE, SNAPSHOT, R1_WRITER_RECEIPT}
SSE, SZSE, QUOTE, SHORT = "SSE_BUYABLE", "SZSE_BUYABLE", "HKEX_CLOSE_QUOTE", "HKEX_SHORT_FULL"
JOIN_SERVICES = {SSE, SZSE, QUOTE, SHORT}
HORIZONS = (2, 3, 5)
FEE_BPS = 36.54
TOP_K = 5
TICKER = re.compile(r"[0-9]{5}")
SHA = re.compile(r"[0-9a-f]{64}")


class AssetClass(str, Enum):
    ORDINARY_EQUITY = "ORDINARY_EQUITY_CERTIFIED"
    ETF = "ETF_EXCLUDED"
    UNVERIFIED = "ORDINARY_EQUITY_UNVERIFIED"


class RankScope(str, Enum):
    SMOKE = "SMOKE_UNVERIFIED_CLASS"
    CERTIFIED = "CERTIFIED_POSITIVE_THEORETICAL"


@dataclass(frozen=True)
class Mark:
    close: float | None
    quote_status: str
    action_status: str


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def no_duplicate_json(blob):
    def object_from(pairs):
        result = dict(pairs)
        require(len(pairs) == len(result), "duplicate JSON key")
        return result
    return json.loads(blob, object_pairs_hook=object_from,
                      parse_constant=lambda _: require(False, "non-finite JSON constant"))


def safe_file(path, limit):
    require("2024_plus" not in path.absolute().parts and not path.is_symlink(), "unsafe evidence path")
    target = path.resolve(strict=True)
    require("2024_plus" not in target.parts and target.is_file() and target.stat().st_size <= limit,
            "evidence file unavailable or outside byte bound")
    return target


def read_manifest(path, pin):
    path = safe_file(path, 100_000)
    blob = path.read_bytes()
    require(isinstance(pin, str) and SHA.fullmatch(pin) and digest(blob) == pin, "input manifest SHA mismatch")
    manifest = no_duplicate_json(blob)
    require(manifest["schema"] == MANIFEST_SCHEMA and manifest["signal_date"] == SIGNAL_DATE.isoformat()
            and manifest["base_commit"] == BASE_COMMIT
            and manifest["bundle"] == {"bytes": BUNDLE_BYTES, "sha256": BUNDLE_SHA}
            and set(manifest["inputs"]) == INPUT_FILES, "manifest scope or antecedent mismatch")
    files = {}
    for name, entry in manifest["inputs"].items():
        size = entry["bytes"]
        require(type(size) is int and 0 < size <= 35_000_000, f"{name}: out-of-bound manifest size")
        target = safe_file(path.parent / name, size)
        require(target.parent == path.parent, f"{name}: evidence outside manifest directory")
        files[name] = target.read_bytes()
        require(len(files[name]) == size and digest(files[name]) == entry["sha256"], f"{name}: pinned bytes mismatch")
    return manifest, files


def parse_time(item):
    require(isinstance(item, str), "missing or invalid evidence timestamp")
    parsed = dt.datetime.fromisoformat(item)
    require(parsed.utcoffset() is not None, "evidence timestamp lacks offset")
    return parsed.astimezone(HK)


def source_clock(row, evaluation_asof, cutoff):
    require(row["requested_date"] == SIGNAL_DATE.isoformat() and row["source_date_verified"] is True,
            "source date is unverified or differs from D")
    seen = parse_time(row["first_seen_time"])
    validated = parse_time(row["validation_completed_time"])
    published = parse_time(row["source_publish_time"]) if row["source_publish_time"] is not None else None
    available = parse_time(row["available_at"]) if row["available_at"] is not None else None
    require(seen <= validated and all(x <= evaluation_asof for x in (seen, validated, published, available)
                                     if x is not None), "future or reversed evidence clock")
    exact = published is not None and available is not None and row["exact_availability_verified"] is True
    if exact:
        require(available == max(seen, validated, published), "inconsistent exact source availability")
    formal = exact and available <= cutoff and row["eligible_at_eod_close"] is True
    return seen, validated, formal


def looks_like_sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def code(value):
    return isinstance(value, str) and TICKER.fullmatch(value) is not None


def load_records(raw_snapshot, receipt, manifest, evaluation_asof):
    with gzip.GzipFile(fileobj=io.BytesIO(raw_snapshot)) as reader:
        uncompressed = reader.read(20_000_001)
    require(len(uncompressed) <= 20_000_000, "snapshot exceeds decoded size bound")
    rows = no_duplicate_json(uncompressed)
    require(isinstance(rows, list), "snapshot is not a list")
    official_cutoff = dt.datetime.combine(SIGNAL_DATE, dt.time(16, 30), HK)
    indexed = {service: {} for service in JOIN_SERVICES}
    clocks = {}
    aggregates = Counter()
    for row in rows:
        service = row["service"]
        if service not in JOIN_SERVICES:
            continue
        ticker = row["ticker"]
        if ticker is None:
            aggregates[service] += 1
            continue
        require(code(ticker) and ticker not in indexed[service], f"{service}: duplicate or invalid ticker")
        require(looks_like_sha(row["raw_sha256"]) and looks_like_sha(row["timing_receipt_sha256"])
                and type(row["raw_bytes"]) is int and row["raw_bytes"] > 0, f"{service}/{ticker}: missing source binding")
        clock = source_clock(row, evaluation_asof, official_cutoff)
        if service in (QUOTE, SHORT):
            require(row["presence"] == "DISCLOSED" and row["parser_version"] == PARSER_VERSION
                    and row["raw_sha256"] == receipt["sha256"]
                    and row["raw_bytes"] == receipt["bytes"] and row["raw_source_url"] == receipt["url"]
                    and row["timing_receipt_sha256"] == manifest["inputs"][RAW_RECEIPT]["sha256"]
                    and clock[0] == parse_time(receipt["first_seen_time"]),
                    f"{service}/{ticker}: reissued record is not bound to exact raw quote")
        else:
            source = urlsplit(row["raw_source_url"])
            endpoint = ("query.sse.com.cn","/commonQuery.do") if service == SSE else (
                "www.szse.cn","/api/report/ShowReport/data")
            require(source.scheme == "https" and (source.netloc,source.path) == endpoint,
                    f"{service}/{ticker}: lane source identity mismatch")
            require(row["presence"] == "DISCLOSED" and row["value"]["permission"] in
                    ("BUY_SELL", "SELL_ONLY", "NOT_LISTED")
                    and row["value"]["verified_scope_start"] == SIGNAL_DATE.isoformat(),
                    f"{service}/{ticker}: lane membership is not independently dated")
        indexed[service][ticker] = row
        clocks[service, ticker] = clock
    require(all(indexed[service] for service in (SSE, SZSE, QUOTE)), "required join service empty")
    return indexed, clocks, dict(sorted(aggregates.items())), len(rows)


def read_asset_coverage(blob, roster, sse_index):
    rows = csv.DictReader(io.StringIO(blob.decode("utf-8-sig"), newline=""))
    classified = {}
    for row in rows:
        ticker = row["ticker"]
        require(code(ticker) and ticker not in classified and ticker in roster
                and row["date"] == row["SSE_UPDATE_DATE"] == SIGNAL_DATE.isoformat()
                and looks_like_sha(row["SSE_exact_row_canonical_sha256"])
                and ticker in sse_index and row["SSE_raw_sha256"] == sse_index[ticker]["raw_sha256"],
                f"{ticker}: asset coverage does not bind the exact dated SSE evidence")
        declared = (row["classification_for_gate"], row["positive_ordinary_equity_certified"])
        if row["SSE_SECURITY_TYPE"] == "ETF":
            require(declared == ("ETF", "NO"), f"{ticker}: conflicting ETF asset evidence")
            classified[ticker] = AssetClass.ETF
        else:
            require(row["SSE_SECURITY_TYPE"] == "股票" and declared == ("", "NO"),
                    f"{ticker}: unauthorized positive or unknown asset-authority assertion")
            classified[ticker] = AssetClass.UNVERIFIED
    require(set(classified) == roster, "asset coverage and official BUY_SELL union differ")
    return classified


def load_pinned_parser(path, predecessor):
    path = safe_file(path, 100_000)
    require(path == PARSER_PATH and predecessor["deliverables"]["hkex_day_quote_r1.py"]["sha256"] == PARSER_SHA,
            "the adjacent R1 parser does not match pinned original bytes")
    blob = path.read_bytes()
    require(digest(blob) == PARSER_SHA, "parser bytes drifted")
    # Compile the verified bytes, avoiding interpreter bytecode cache reuse or writes.
    module = types.ModuleType("diag_pinned_hkex_quote_r1")
    exec(compile(blob, str(path), "exec"), module.__dict__)
    return module.parse


def certified_panel(manifest, files, parse_quote, evaluation_asof):
    receipt = no_duplicate_json(files[RAW_RECEIPT])
    raw_entry = manifest["inputs"][RAW_QUOTE]
    require(receipt["sha256"] == raw_entry["sha256"] and receipt["bytes"] == raw_entry["bytes"]
            and receipt["url"] == "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261204e.htm"
            and receipt["response"]["status"] == 200 and receipt["failure"] is None,
            "raw quote acquisition receipt does not bind the exact approved date and source")
    require(parse_time(receipt["request_at"]) <= parse_time(receipt["first_seen_time"]) <= evaluation_asof,
            "future or reversed raw quote receipt clock")
    responses, clocks, aggregates, total = load_records(files[SNAPSHOT], receipt, manifest, evaluation_asof)
    roster = {ticker for service in (SSE, SZSE) for ticker, row in responses[service].items()
              if row["value"]["permission"] == "BUY_SELL"}
    scope = no_duplicate_json(files[SCOPE])
    require(isinstance(scope, list) and len(scope) == len(set(scope)) and set(scope) == roster
            and set(responses[SSE]) == set(responses[SZSE]) == set(responses[QUOTE]) == roster
            and set(responses[SHORT]) <= roster, "snapshot joins or quote scope differ from dated official union")
    classes = read_asset_coverage(files[ASSET_CSV], roster, responses[SSE])
    parsed = parse_quote(files[RAW_QUOTE], SIGNAL_DATE, sorted(roster))
    require(parsed["parser_version"] == PARSER_VERSION and parsed["asof"] == SIGNAL_DATE.isoformat()
            and parsed["raw_sha256"] == receipt["sha256"], "R1 parser identity differs")
    observations = {}
    for field, service in (("quotes", QUOTE), ("shorts", SHORT)):
        derived = {row["ticker"]: row for row in parsed[field]}
        joined = {ticker: row["value"] for ticker, row in responses[service].items()}
        require(len(derived) == len(parsed[field]) and canonical(derived) == canonical(joined),
                f"{service}: exact raw versus snapshot value mismatch")
        observations[field] = derived
    provenance = {"archive_observation_cutoff": max(x[0] for x in clocks.values()).isoformat(),
                  "latest_joined_validation_completed_at": max(x[1] for x in clocks.values()).isoformat(),
                  "evaluation_asof": evaluation_asof.isoformat(),
                  "official_eligibility_cutoff": dt.datetime.combine(SIGNAL_DATE,dt.time(16,30),HK).isoformat(),
                  "formal_eligible_joined_rows": sum(x[2] for x in clocks.values()),
                  "joined_rows_by_service": {service:len(rows) for service, rows in sorted(responses.items())},
                  "joined_source_hashes_by_service": {
                      service:sorted({row["raw_sha256"] for row in rows.values()})
                      for service, rows in sorted(responses.items())},
                  "archive_aggregate_rows_not_joined": aggregates,
                  "archive_snapshot_rows": total,
                  "origin_scope": "PINNED_LATE_R1_ARCHIVE"}
    return classes, observations["quotes"], observations["shorts"], provenance


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def quote_rejections(row):
    if not row:
        return ["QUOTE_MISSING"]
    if row["quote_status"] != "TRADED":
        return [row["quote_status"] if row["quote_status"] in ("SUSPENDED","NO_TRADE_OR_INCOMPLETE")
                else "TRADED_STATUS_UNVERIFIED"]
    failures = []
    c,h,l = (row.get(field) for field in ("closing","high","low"))
    if row.get("currency") != "HKD":
        failures.append("HKD_QUOTE_UNVERIFIED")
    if not all(finite(x) for x in (c,h,l)) or not 0 < l <= c <= h:
        failures.append("HLC_INVALID_OR_MISSING")
    if finite(c) and c < 1:
        failures.append("C_BELOW_HKD_1")
    turnover = row.get("turnover_HKD")
    if not finite(turnover):
        failures.append("AMOUNT_HKD_MISSING_OR_INVALID")
    elif turnover < 10_000_000:
        failures.append("AMOUNT_BELOW_HKD_10M")
    return failures


def neg_short_fraction(quote, short):
    if short is None:
        return None
    amount = short.get("turnover_HKD")
    denominator = quote["turnover_HKD"]
    require(short.get("currency") == "HKD" and finite(amount) and 0 <= amount <= denominator,
            "disclosed short amount is invalid against D turnover")
    return -(amount / denominator)


def robust_factor(values):
    middle = statistics.median(values.values())
    mad = statistics.median(abs(value-middle) for value in values.values())
    low,high = middle-3*mad,middle+3*mad
    clipped = {ticker:min(high,max(low,value)) for ticker,value in values.items()}
    mean = statistics.fmean(clipped.values())
    sd = statistics.pstdev(clipped.values())
    z = {ticker:(value-mean)/sd if sd else 0.0 for ticker,value in clipped.items()}
    return z, {"raw_median":middle,"raw_mad":mad,"clip_lower":low,"clip_upper":high,
               "clipped_mean":mean,"clipped_population_std":sd,"flat":sd==0}


def rank(classes, quotes, shorts, scope):
    require(isinstance(scope,RankScope) and all(isinstance(value,AssetClass) for value in classes.values()),
            "ranking requires typed eligibility and asset classifications")
    details = {}
    factors = {}
    rejection_counts = Counter()
    overlap = Counter()
    for ticker, asset in sorted(classes.items()):
        quote = quotes.get(ticker)
        price_flags = quote_rejections(quote)
        if price_flags:
            rejection_counts.update(price_flags)
        class_reason = None if asset is AssetClass.ORDINARY_EQUITY else asset.value
        admitted_class = asset is AssetClass.ORDINARY_EQUITY or (
            asset is AssetClass.UNVERIFIED and scope is RankScope.SMOKE)
        details[ticker] = {
            "class_status":asset.value,"class_exclusion":class_reason,
            "archive_smoke_class_override":admitted_class and asset is AssetClass.UNVERIFIED,
            "quote_rejections":price_flags,"hard_pool_pass":admitted_class and not price_flags,
            "quote_status":quote.get("quote_status") if quote else None}
        if admitted_class:
            overlap.update(["|".join(price_flags) if price_flags else "PASS"])
        if admitted_class and not price_flags:
            close,high,low = (quote[field] for field in ("closing","high","low"))
            factors[ticker] = {"CLV":(close-low)/(high-low+1e-9),
                               "LOG_AMOUNT":math.log(quote["turnover_HKD"]),
                               "NEG_SHORT_AMOUNT_SHARE":neg_short_fraction(quote,shorts.get(ticker))}
    observed = [row["NEG_SHORT_AMOUNT_SHARE"] for row in factors.values()
                if row["NEG_SHORT_AMOUNT_SHARE"] is not None]
    missing_count = len(factors)-len(observed)
    impute = statistics.median(observed) if observed else (0.0 if factors else None)
    impute_type = ("NOT_APPLICABLE_EMPTY_POOL" if not factors else
                   "CROSS_SECTIONAL_MEDIAN" if observed else "ALL_MISSING_NEUTRAL_FLAT")
    columns = {}
    scaling = {}
    names = ("CLV","LOG_AMOUNT","NEG_SHORT_AMOUNT_SHARE")
    if factors:
        for name in names:
            values = {ticker:row[name] if row[name] is not None else impute for ticker,row in factors.items()}
            columns[name],scaling[name] = robust_factor(values)
    ranked = []
    for ticker, row in factors.items():
        z = {name:columns[name][ticker] for name in names}
        ranked.append({"ticker":ticker,"scope":scope.value,**details[ticker],
                       "CLV":row["CLV"],"log_amount":row["LOG_AMOUNT"],
                       "neg_short_amount_share_observed":row["NEG_SHORT_AMOUNT_SHARE"],
                       "neg_short_amount_share_used":row["NEG_SHORT_AMOUNT_SHARE"]
                           if row["NEG_SHORT_AMOUNT_SHARE"] is not None else impute,
                       "short_imputed":row["NEG_SHORT_AMOUNT_SHARE"] is None,
                       "z":z,"score":math.fsum(z.values())/len(names)})
    ranked.sort(key=lambda row:(-row["score"],row["ticker"]))
    for i,row in enumerate(ranked,1):
        row["rank"] = i
    top5 = ranked[:TOP_K]
    return {
        "scope":scope.value,
        "counts":{"official_union":len(classes),
                  "ETF_excluded":sum(asset is AssetClass.ETF for asset in classes.values()),
                  "unverified_class":sum(asset is AssetClass.UNVERIFIED for asset in classes.values()),
                  "positive_class_certified":sum(asset is AssetClass.ORDINARY_EQUITY for asset in classes.values()),
                  "class_scope_before_quote":sum(overlap.values()),"hard_pool":len(factors),
                  "Q5":len(top5),"Coverage_K":len(top5)/TOP_K,
                  "short_disclosed_hard_pool":len(observed),"short_missing_hard_pool":missing_count,
                  "short_coverage_hard_pool":len(observed)/len(factors) if factors else None},
        "Q5_rows":top5,"hard_pool_tickers":sorted(factors),
        "short_imputed_tickers":sorted(ticker for ticker,row in factors.items()
                                       if row["NEG_SHORT_AMOUNT_SHARE"] is None),
        "short_imputation":{"method":impute_type,"value":impute},
        "winsor_z":scaling,"all_roster_quote_reasons":dict(sorted(rejection_counts.items())),
        "class_scope_exclusive_quote_reasons":dict(sorted(overlap.items())),
        "eligibility_by_ticker":details,
    }


def c2c_label(session, ticker, days, marks, horizon, asof):
    """Synthetic label only. days are chronologically verified Connect sessions."""
    require(horizon in HORIZONS and session in days and session <= asof and list(days) == sorted(set(days)),
            "invalid Connect calendar, D or horizon")
    start = days.index(session)+1
    end = start+horizon
    result = {"ticker":ticker,"H":horizon,"status":"IMMATURE",
              "entry_session":days[start].isoformat() if start<len(days) else None,
              "exit_session":days[end].isoformat() if end<len(days) else None,
              "entry_close_HKD":None,"exit_close_HKD":None,"raw_return_pct":None,"fixed_fee_net_pct":None}
    if end >= len(days) or days[end] > asof:
        return result
    current = [marks.get((ticker,date)) for date in days[start:end+1]]
    if any(mark is not None and mark.quote_status == "SUSPENDED" for mark in current):
        return result | {"status":"CONFIRMED_SUSPENSION"}
    if any(mark is None or mark.quote_status != "TRADED" or not finite(mark.close) or mark.close <= 0
           for mark in current):
        return result | {"status":"MISSING_OR_INVALID_CLOSE_PATH"}
    if any(mark.action_status != "VERIFIED_NO_ACTION" for mark in current[1:]):
        return result | {"status":"CORPORATE_ACTION_OR_UNVERIFIED_INTERVAL"}
    entry_close,exit_close = current[0].close,current[-1].close
    ret = exit_close/entry_close-1
    return result | {"status":"MATURE_SYNTHETIC","entry_close_HKD":entry_close,"exit_close_HKD":exit_close,
                     "raw_return_pct":ret*100,"fixed_fee_net_pct":(ret-FEE_BPS/10_000)*100}


def synthetic_cohort(session, days, hard_pool, top5, marks, asof):
    require(len(set(hard_pool)) == len(hard_pool) and len(set(top5)) == len(top5)
            and len(top5)<=TOP_K and set(top5)<=set(hard_pool), "invalid frozen hard pool or Top5")
    report = {}
    for horizon in HORIZONS:
        labels = {ticker:c2c_label(session,ticker,days,marks,horizon,asof) for ticker in hard_pool}
        valid = {ticker:row["fixed_fee_net_pct"] for ticker,row in labels.items()
                 if row["status"] == "MATURE_SYNTHETIC"}
        market = statistics.fmean(valid.values()) if valid and len(valid)==len(labels) else None
        selected = statistics.fmean(valid[ticker] for ticker in top5) if len(top5)==TOP_K and set(top5)<=valid.keys() else None
        report[str(horizon)] = {"benchmark_all_frozen_N":len(hard_pool),"benchmark_valid_N":len(valid),
                               "Top5_N":len(top5),"market_equal_weight_fixed_fee_net_pct":market,
                               "Top5_equal_weight_fixed_fee_net_pct":selected,
                               "increment_fixed_fee_net_pp":selected-market if market is not None and selected is not None else None,
                               "label_status_counts":dict(sorted(Counter(row["status"] for row in labels.values()).items())),
                               "Lee_bounds":"CANNOT_CONFIRM","Manski_bounds":"CANNOT_CONFIRM",
                               "bounds_reason":"SYNTHETIC_PATH_HAS_NO_IDENTIFIED_SELECTION_OR_OUTCOME_SUPPORT",
                               "labels":labels}
    return report


def archive_report(manifest, files, manifest_pin, parse_quote, evaluation_asof):
    classes,quotes,shorts,provenance = certified_panel(manifest,files,parse_quote,evaluation_asof)
    smoke = rank(classes,quotes,shorts,RankScope.SMOKE)
    theoretical = rank(classes,quotes,shorts,RankScope.CERTIFIED)
    return {
        "schema":"DIAG_HLC_C2C_V1_STEP0_RESULT","signal_date":SIGNAL_DATE.isoformat(),
        "diagnostic_scope":"ARCHIVE_ONLY","base_commit":manifest["base_commit"],
        "input_manifest_sha256":manifest_pin,"input_sources":manifest["inputs"],
        "archive_bundle":manifest["bundle"],"parser_version":PARSER_VERSION,"parser_sha256":PARSER_SHA,
        "provenance":provenance,"archive_smoke":smoke,"certified_positive_theoretical":theoretical,
        "reconciliation":{"class_filtered":smoke["counts"]["class_scope_before_quote"],
                          "traded_status_within_smoke_class":sum(row["quote_status"] == "TRADED"
                              for row in smoke["eligibility_by_ticker"].values() if row["archive_smoke_class_override"]),
                          "non_traded_status_by_class":{ticker: {"status":row["quote_status"],"class":row["class_status"]}
                              for ticker,row in smoke["eligibility_by_ticker"].items()
                              if row["quote_status"] != "TRADED"},
                          "reference_example_662":"UNRECONCILED_NO_ADDITIONAL_NON_ETF_EXCLUSIONS_IN_RAW"},
        "synthetic_forward_contract":{"H":list(HORIZONS),"fixed_fee_total_bp":FEE_BPS,
                      "entry":"D+1_VERIFIED_RAW_CLOSE","exit":"D+1+H_VERIFIED_RAW_CLOSE",
                      "Lee_bounds":"CANNOT_CONFIRM","Manski_bounds":"CANNOT_CONFIRM",
                      "actual_forward_labels":0,"status":"NOT_RUN_STEP0"},
        "formal_rows":0,"formal_eligibility":False,"T0":None,"RESEARCH_ONLY":True,"FIT":0,
        "NO_GO":True,"orders":0,"production_allowed":False,"buy_gate_updated":False,
        "hold":"HOLD_AND_FIX","decision":"STEP0_ARCHIVE_SMOKE_ONLY"
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input-manifest",type=Path,required=True)
    cli.add_argument("--input-manifest-sha256",required=True)
    cli.add_argument("--evaluation-asof",type=parse_time,required=True)
    cli.add_argument("--parser",type=Path,required=True)
    cli.add_argument("--output",type=Path,required=True)
    args = cli.parse_args(argv)
    try:
        manifest,files = read_manifest(args.input_manifest,args.input_manifest_sha256)
        parser = load_pinned_parser(args.parser,no_duplicate_json(files[R1_WRITER_RECEIPT]))
        report = archive_report(manifest,files,args.input_manifest_sha256,parser,args.evaluation_asof)
        output = args.output.absolute()
        run_root = args.input_manifest.resolve().parent.parent
        require(output.resolve().is_relative_to(run_root) and output.parent.is_dir()
                and "2024_plus" not in output.parts and "2024_plus" not in output.resolve().parts,
                "output escapes authorized evidence paths")
        with output.open("xb") as file:
            file.write(canonical(report)+b"\n")
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        print(f"DIAG_STEP0_BLOCKED {exc}")
        return 3
    print(json.dumps({"diagnostic_scope":report["diagnostic_scope"],
                      "archive_smoke_counts":report["archive_smoke"]["counts"],
                      "certified_Q5":report["certified_positive_theoretical"]["counts"]["Q5"],
                      "formal_rows":0,"T0":None},ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
