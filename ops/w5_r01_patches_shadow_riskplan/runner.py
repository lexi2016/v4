"""Run frozen R09 forward research against the existing W3 dated append and V4 shadow intent."""
from argparse import ArgumentParser
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import numpy as np

from evidence import canonical, digest, pinned, read, write
from shadow import (BASELINE, ARM, CONTROL, ZONE, WINDOW_START, append, clock_status, contract,
                    inspect_chain, market_clock, now, scored_legs)
from signed_inputs import BASE_SHA, R09_SHA, OPS, bound_adapters, continued, market_sources, read_history


IMPLEMENTATION_FILES = ("evidence.py", "runner.py", "settlement.py", "shadow.py",
                        "signed_inputs.py", "transparency.py")


def schedule_2026():
    rules = read(OPS.parent / "contracts/market_calendar_2026.json")["markets"]["a_share"]
    closed = [(date.fromisoformat(x["start"]), date.fromisoformat(x["end"]))
              for x in rules["holiday_periods"]]
    first = date(2026, 1, 1)
    return [d for i in range(365) if (d := first+timedelta(days=i)).weekday() < 5
            and not any(lo <= d <= hi for lo, hi in closed)]


def calendar_extension(config):
    item = config.get("official_calendar_extension")
    if not item:
        return None, []
    source = pinned(item["path"], item["sha256"])
    parsed = urlsplit(source["official_source"])
    dates = [date.fromisoformat(x) for x in source["scheduled_sessions"]]
    if (parsed.scheme != "https" or parsed.hostname not in ("sse.com.cn", "www.sse.com.cn",
                                                             "szse.cn", "www.szse.cn", "investor.szse.cn")
            or not re.fullmatch("[0-9a-f]{64}", source["calendar_evidence_sha256"])
            or not dates or any(x.year != 2027 or x.weekday() >= 5 for x in dates)
            or sorted(set(dates)) != dates):
        raise ValueError("INVALID_OFFICIAL_CALENDAR_EXTENSION")
    return source, dates


def sessions(config):
    return schedule_2026() + calendar_extension(config)[1]


def register_calendar(config, ledger, contract_sha):
    extension, dates = calendar_extension(config)
    prior = next((x for x in inspect_chain(ledger) if x["kind"] == "CALENDAR_REGISTRATION"), None)
    if extension is None:
        if prior:
            raise ValueError("REGISTERED_OFFICIAL_CALENDAR_REQUIRED")
        return
    item = config["official_calendar_extension"]
    append(ledger, {"kind": "CALENDAR_REGISTRATION", "entry_day": None,
                    "status": "OFFICIAL_CALENDAR_REGISTERED", "contract_sha256": contract_sha,
                    "source": extension["official_source"], "evidence_sha256": extension["calendar_evidence_sha256"],
                    "calendar_sha256": item["sha256"], "scheduled_sessions": list(map(str, dates))})


def study_sessions(config):
    return [day for day in sessions(config) if day >= WINDOW_START]


def paired_date(config, entry):
    dates = sessions(config)
    if entry not in dates or dates.index(entry) == 0:
        raise ValueError("MARKET_SESSION_NOT_VERIFIED")
    return dates[dates.index(entry)-1]


def stage_for(config, market, adapters, *, include_open):
    lock, manifest, paths = market
    loader, factor, labels, reader = adapters
    quotes, pool, routing, generation, identities = continued(
        *read_history(paths), config["continuations"], manifest["source_generation"])
    dates = routing.trade_date.to_numpy(dtype="datetime64[D]")
    if not routing.trade_date.is_unique or not routing.trade_date.is_monotonic_increasing:
        raise ValueError("NON_CONTIGUOUS_QUOTE_DATES")
    observed = [date.fromisoformat(item["date"]) for item in identities]
    available = [x for x in sessions(config) if date.fromisoformat(str(manifest["end"])) < x]
    if observed != available[:len(observed)]:
        raise ValueError("W3_CHAIN_MISSING_MARKET_SESSION")
    regime = routing.market_regime.to_numpy(dtype=str)
    tape = loader._aligned(quotes, pool, dates, regime, 0, {"signed_immutable": True})
    stage = SimpleNamespace(tape=tape, raw_regimes=regime, industry={}, factor_module=factor,
                            start=len(dates)-1, stop=len(dates), labels=labels,
                            confirmed=reader.regime_confirmation(regime))
    if include_open:
        qd, qs = loader._axis_keys(quotes, dates, tape.codes)
        raw = {}
        for key in ("open", "high", "low", "close", "qfq_relative_factor"):
            raw[key] = np.full(tape.close.shape, np.nan)
            col = key if key == "qfq_relative_factor" else "raw_"+key
            raw[key][qd, qs] = quotes[col].to_numpy(dtype=float)
        valid = (tape.ohlc_valid & tape.volume_positive
                 & loader._bar_valid(*(raw[x] for x in ("open", "high", "low", "close"))))
        stage.legacy_limit = labels.raw_limits(dates, tape.codes, valid, raw, raw["qfq_relative_factor"],
                                               loader._opening_flags, loader._nominal_bands,
                                               loader.REFORM, tape.suspended)
        stage.entry_blocked, stage.entry_unknown, stage.exit_blocked, stage.missing = (
            reader.strict_open_flags(dates, tape.codes, valid, raw))
    return stage, generation, identities


def read_contract(path, sha, r09_lock_path):
    frozen = pinned(path, sha)
    policy = frozen["frozen"]
    if (policy["arm"] != ARM or policy["account"] != CONTROL or policy["tail"] != "OFF"
            or policy["weights"] != {"z_return": .7, "z_clean_top200": .3}
            or frozen["FIT"] != 0 or frozen["sealed_evaluation"]["start_entry_session"] != WINDOW_START.isoformat()
            or frozen["sealed_evaluation"]["count_consecutive_market_sessions"] != 60):
        raise ValueError("DAILY_FROZEN_CONTRACT_MISMATCH")
    r09 = pinned(r09_lock_path, R09_SHA)
    expected_heads = {name: bundle["refit"] for name, bundle in r09["models"].items()}
    if (policy["R09_lock_sha256"] != R09_SHA or policy["heads"] != expected_heads
            or policy["refit_parameter_sha256"] != sha256(canonical(expected_heads)).hexdigest()
            or policy["features"] != r09["features"] or policy["code_sha256"] != r09["code_sha256"]
            or policy["upstream_sha256"] != r09["upstream_sha256"] or policy["market_manifest_sha256"] != BASE_SHA
            or policy["main_cost_bp"] != 60 or policy["aux_cost_bp"] != 40
            or frozen["clock"]["2026_calendar_sha256"] != digest(OPS.parent/"contracts/market_calendar_2026.json")
            or frozen["ledger"]["relative_path"] != "shadow_ledger"):
        raise ValueError("FROZEN_CONTRACT_DOES_NOT_MATCH_EXACT_AUTHORITY")
    if set(frozen["implementation_sha256"]) != set(IMPLEMENTATION_FILES):
        raise ValueError("FROZEN_IMPLEMENTATION_MANIFEST_INCOMPLETE")
    for relative, expected in frozen["implementation_sha256"].items():
        if digest(Path(__file__).parent / relative) != expected:
            raise ValueError(f"W5_IMPLEMENTATION_SHA_MISMATCH {relative}")
    return frozen


def create_contract(config, market, path):
    base = contract(*market[:2], config)
    base["implementation_sha256"] = {
        name: digest(Path(__file__).parent / name)
        for name in IMPLEMENTATION_FILES
    }
    write(path, base)
    return base


def preflight(config, market, adapters, frozen):
    baseline = pinned(config["incumbent"]["path"], config["incumbent"]["sha256"])
    entry = date.fromisoformat(baseline["planned_trade_date"])
    previous = paired_date(config, entry)
    stage, generation, identities = stage_for(config, market, adapters, include_open=False)
    if str(stage.tape.days[-1]) != str(previous):
        raise ValueError("DAY0_DATA_MISMATCH")
    legs, latest = scored_legs(stage, frozen["frozen"], config["incumbent"], str(previous))
    stamp = now()
    future = study_sessions(config)[0]
    return {"status": "PASS", "FIT": 0, "research_only": True,
            "mode": "READ_ONLY_DRY_SKELETON_NO_PROSPECTIVE_RECORD",
            "clock_check": {"observed_at": stamp.isoformat(), "planned_entry": str(entry),
                            "scheduled_entry_open_at": market_clock(entry)[1].isoformat(),
                            "actual_clock_status": clock_status(stamp, entry, previous),
                            "strict_pre_open_predicate_pass": clock_status(market_clock(entry)[0]-timedelta(seconds=1), entry, previous) == "FROZEN_PROSPECTIVE",
                            "opening_equality_rejected": clock_status(market_clock(entry)[1], entry, previous) == "CLOCK_VIOLATION_INVALID",
                            "auction_equality_rejected": clock_status(market_clock(entry)[0], entry, previous) == "CLOCK_VIOLATION_INVALID"},
            "tested_signal_day": str(previous), "tested_entry_day": str(entry), "same_clock_pair": True,
            "candidate_counts": {ARM: len(legs[ARM]["candidate_codes"]), BASELINE:
                                 {k:len(v["candidate_codes"]) for k,v in legs[BASELINE].items()}},
            "candidate_pool_sha256": sha256(canonical(legs)).hexdigest(),
            "pq_top10_explained": len(latest), "scored_common_pool": legs[ARM]["scored_pool"],
            "w3_same_anchor_generation": generation, "W3_inputs": identities,
            "first_registered_future_entry_day": str(future),
            "first_future_previous_close": str(paired_date(config, future)),
            "first_future_status": "WAITING_FOR_PREOPEN_CLOCK_AND_DATED_W3_V4_INPUTS",
            "appended_prospective_rows": 0, "opened_outcomes": 0, "port_accesses": 0}


def within_window(config, entry):
    days = study_sessions(config)
    return entry in days[:70]


def snapshot(config, market, adapters, frozen, contract_sha, ledger, entry):
    previous = paired_date(config, entry)
    if not within_window(config, entry):
        return {"status": "NOOP_OUTSIDE_REGISTERED_ENTRY_WINDOW", "entry_day": str(entry)}
    if any(x["kind"] == "SNAPSHOT" and x["entry_day"] == str(entry) for x in inspect_chain(ledger)):
        return {"status": "NOOP_ALREADY_RECORDED", "entry_day": str(entry)}
    record = {"kind": "SNAPSHOT", "entry_day": str(entry), "signal_day": str(previous),
              "scope": "ENTRY" if entry in study_sessions(config)[:60] else "BUFFER_SUPPORT",
              "contract_sha256": contract_sha, "legs": None, "FIT": 0}
    stamp = now()
    if stamp < datetime.combine(previous, time(15), ZONE):
        return {"status": "NOOP_PREVIOUS_CLOSE_NOT_READY", "entry_day": str(entry)}
    if clock_status(stamp, entry, previous) == "FROZEN_PROSPECTIVE":
        stage, generation, inputs = stage_for(config, market, adapters, include_open=False)
        if str(stage.tape.days[-1]) != str(previous):
            raise ValueError("SNAPSHOT_PREFIX_MUST_END_ON_PREVIOUS_MARKET_SESSION")
        incumbent = pinned(config["incumbent"]["path"], config["incumbent"]["sha256"])
        if incumbent["planned_trade_date"] != str(entry):
            raise ValueError("INCUMBENT_SCHEDULED_ENTRY_MISMATCH")
        legs, _ = scored_legs(stage, frozen["frozen"], config["incumbent"], str(previous))
        record.update(legs=legs, generation=generation,
                      input_sha256=[x["receipt_sha256"] for x in inputs],
                      incumbent_sha256=config["incumbent"]["sha256"])
    return append(ledger, record, snapshot_session=entry, previous_session=previous)


def observe(config, market, adapters, frozen, contract_sha, ledger, entry):
    original = [x for x in inspect_chain(ledger) if x["kind"] == "SNAPSHOT"
                and x["entry_day"] == str(entry) and x["status"] == "FROZEN_PROSPECTIVE"]
    if not original:
        return {"status": "NOOP_NO_TIMELY_FREEZE", "entry_day": str(entry)}
    if now() <= datetime.combine(entry, time(15), ZONE):
        return {"status": "NOOP_DAILY_QUOTE_NOT_MATURE", "entry_day": str(entry)}
    row = original[0]
    stage, _, ids = stage_for(config, market, adapters, include_open=True)
    if (row["contract_sha256"] != contract_sha
            or row["input_sha256"] != [x["receipt_sha256"] for x in ids][:len(row["input_sha256"])]):
        raise ValueError("OBSERVATION_PREFIX_NOT_THE_FROZEN_PREFIX")
    days = stage.tape.days.astype(str).tolist()
    if str(entry) not in days:
        return {"status": "NOOP_DAILY_QUOTE_NOT_AVAILABLE", "entry_day": str(entry)}
    d = days.index(str(entry))
    positions = {str(code): i for i, code in enumerate(stage.tape.codes)}

    def describe(codes):
        result = []
        for code in codes:
            i = positions[code]
            status = ("REJECT_MISSING_OR_SUSPENDED_OPEN" if stage.missing[d, i] else
                      "REJECT_UP_OPEN" if stage.entry_blocked[d, i] else
                      "REJECT_UNKNOWN_OPEN" if stage.entry_unknown[d, i] else "QUOTE_ACCEPTABLE")
            result.append({"code": code, "strict_open": status})
        return result

    return append(ledger, {"kind": "OBSERVATION", "entry_day": str(entry), "contract_sha256": contract_sha,
                           "frozen_record_id": row["record_id"], "status": "STRICT_QUOTE_DIAGNOSTIC_POST_CLOSE",
                           "observed_inputs": ids, "FIT": 0,
                           "diagnostics": {ARM: describe(row["legs"][ARM]["candidate_codes"]), BASELINE:
                                           {key: describe(leg["candidate_codes"])
                                            for key, leg in row["legs"][BASELINE].items()}}})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("day0", "snapshot", "observe", "settle", "correct"))
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--contract-sha256")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--entry", type=date.fromisoformat)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--supersedes")
    parser.add_argument("--note")
    args = parser.parse_args()
    config = read(args.inputs)
    if args.phase != "day0" and not (args.contract_sha256 and args.ledger):
        parser.error("live commands require pinned --contract-sha256 and --ledger")
    if args.phase in ("snapshot", "observe", "correct") and not args.entry:
        parser.error("dated commands require --entry")
    if args.phase != "day0":
        frozen = read_contract(args.contract, args.contract_sha256, config["r09_lock"])
        if args.ledger.resolve() != (args.contract.parent / frozen["ledger"]["relative_path"]).resolve():
            parser.error("ledger must match the frozen relative path")
        if args.phase != "correct":
            register_calendar(config, args.ledger, args.contract_sha256)
    if args.phase == "correct":
        if not args.supersedes or not args.note:
            parser.error("correction requires --supersedes and --note")
        result = append(args.ledger, {"kind": "CORRECTION", "entry_day": str(args.entry),
                                     "supersedes_record_id": args.supersedes, "note": args.note})
    else:
        market = market_sources(config)
        adapters = bound_adapters(market[0])
        if args.phase == "day0":
            if not args.output:
                parser.error("day0 requires --output")
            frozen = create_contract(config, market, args.contract)
            result = preflight(config, market, adapters, frozen)
            result["contract_sha256"] = digest(args.contract)
            write(args.output, result)
        else:
            if args.phase == "settle":
                from settlement import settle
                result = settle(config, market, adapters, frozen, args.contract_sha256,
                                args.ledger, args.output)
            else:
                function = snapshot if args.phase == "snapshot" else observe
                result = function(config, market, adapters, frozen, args.contract_sha256,
                                  args.ledger, args.entry)
    print(json.dumps({key: result[key] for key in ("status", "FIT", "record_id", "entry_day")
                      if key in result}, ensure_ascii=False))
    return result["status"] in ("CLOCK_VIOLATION_INVALID", "WINDOW_INTEGRITY_INCOMPLETE")


if __name__ == "__main__":
    try:
        sys.exit(2 if main() else 0)
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc), "FIT": 0}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
