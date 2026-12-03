"""One-shot frozen ACT-117 witness, using the existing signed historical Reader."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic

import numpy as np

from research.qgqm_act105 import local_daily
from research.qgqm_act105.engine import TRADE
from research.qgqm_act105.source import FIRST, LAST, POOL_SHA
from research.qgqm_act110b.runner import AUTHORITY, CALENDAR, CONFIG, FROZEN_LOCAL, REHAB_ROOT
from research.qgqm_act111 import engine as old_radar
from research.qgqm_act113 import engine as old_pullback
from research.qgqm_act115 import engine as old

from . import account_audit, audited_io, qgqm_v1_d2a_radar as radar, test_radar


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CONTROLLER = ROOT / "controller"
FIXTURES = CONTROLLER / "writer_fixtures.json"
PREFIX_FAILURE = CONTROLLER / "writer_prefix_failed.json"
EVIDENCE = CONTROLLER / "writer_evidence.json"
IO_EVIDENCE = CONTROLLER / "writer_real_io.json"
POOL = ROOT / "temp_cache/ACT104_CUSTODIAN_ALLOWED_POOL_AND_EXCLUSION_ATTESTATION_20261202.json"
ACT115 = Path(old.__file__).resolve().parents[3] / "deliverables/ACT115_QGQM_D2A_PAPER_ACCOUNT_SUMMARY_20261202.json"
ACT115_SHA = "bfd234ef3d337c78a52eb1896f400859282267ded9d2e08453f66592dcc40d6f"
ACT115_ENGINE_SHA = "fc458cbe3c156457f715961290ffee614cfbbb5dd98fa62d81eee1a68b166b52"
ALLOWED_POOL_SHA = "f656f2c3356cd6fe07bc29983f730598fa8a1e9d8f82ab49e797a2cc96affec3"
CALENDAR_SHA = "f29685e1538bd91c935ac05846a30de692b6d344465f1d4dde1e2ae0d39381ff"
READER_FIELDS = ("history_authority", "archive_zip", "archive_primary_members", "source_config",
                 "rehab_checkpoints", "coverage", "selected_member_fingerprints", "selected_rehab_fingerprints",
                 "daily_numeric_records_decoded", "predecode_noncalendar_records_skipped",
                 "rehab_later_rows_skipped_before_value_decode", "open_only_projection")


def signed_bytes(path, expected_sha, size=None):
    raw = path.read_bytes()
    if (size is not None and len(raw) != size) or sha256(raw).hexdigest() != expected_sha:
        raise ValueError(f"SIGNED_SOURCE_MISMATCH:{path.name}")
    return raw


def write(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)
        stream.write("\n")


def allowed_roster():
    meta = json.loads(signed_bytes(POOL, ALLOWED_POOL_SHA, 68_037))
    ids = tuple(meta["allowed_security_ids"])
    if len(ids) != 3875 or ids != tuple(sorted(set(ids))) or meta["allowed_pool_count"] != len(ids):
        raise ValueError("ALLOWLIST_COUNT_OR_ORDER_MISMATCH")
    if sha256("\n".join(ids).encode()).hexdigest() != POOL_SHA or not meta["all_intersections_zero"]:
        raise ValueError("ALLOWLIST_ATTESTATION_MISMATCH")
    if any(item["intersection_with_allowed_pool"] != 0 for item in meta["excluded_sets_attested"].values()):
        raise ValueError("ALLOWLIST_INTERSECTION_NONZERO")
    return ids


def allowed_calendar():
    raw = signed_bytes(CALENDAR, CALENDAR_SHA, 1_346_936)
    projection = re.findall(rb'"calendar_common"\s*:\s*(\[[\s0-9,"-]+\])', raw)
    if len(projection) != 1:
        raise ValueError("CALENDAR_PROJECTION_NOT_UNIQUE")
    dates = tuple(json.loads(projection[0]))
    if len(dates) != 1358 or dates != tuple(sorted(set(dates))) or (dates[0], dates[-1]) != (FIRST, LAST):
        raise ValueError("APPROVED_CALENDAR_RANGE_MISMATCH")
    return dates


def resolve_inputs(ids):
    # Parse the signed metadata for paths/hashes only; admit separate authenticated
    # payload references for allowed symbols. No alternate root is enumerated.
    authority, config, checkpoint = (json.loads(signed_bytes(path, checksum))
                                     for path, checksum in FROZEN_LOCAL.items())
    if tuple(FROZEN_LOCAL) != (AUTHORITY, CONFIG, REHAB_ROOT / "checkpoint.json"):
        raise ValueError("FROZEN_METADATA_IDENTITY_ORDER_MISMATCH")
    approved = set(ids)
    archive = Path(authority["approved_package"]["path"])
    if authority["approved_package"]["sha256"] != local_daily.ARCHIVE_SHA:
        raise ValueError("DAILY_ARCHIVE_PIN_MISMATCH")
    native = {Path(item["path"]): "native_daily" for entry in config["stocks"] if entry["code"] in approved
              for item in entry["sources"] if item["name"] == "native"}
    factor = {Path(item["response"]["path"]): "hfq_factor"
              for code, item in checkpoint["symbols"].items() if code in approved and item["status"] in ("OK", "EMPTY")}
    for paths, parent, extension in ((native, CONFIG.parent / "raw", ".day"),
                                     (factor, REHAB_ROOT / "responses", ".json")):
        if any(path.parent != parent or path.suffix != extension or not re.fullmatch("[0-9a-f]{64}", path.stem)
               for path in paths):
            raise ValueError("APPROVED_PAYLOAD_PATH_OUTSIDE_SIGNED_SCOPE")
    return {archive: "daily_archive", **native, **factor}


def prewarm():
    # NumPy is a dependency of the signed interpreter only, not the delivered radar.
    # Load any lazy numeric modules before entering data-specific audit enforcement.
    b'tdx'.decode('cp437')  # ZIP fallback filename encoding
    np.linalg.norm(np.array([1., 2.]))
    np.random.PCG64(107)
    np.quantile(np.array([1., 2.]), .5)


def source_ids():
    sources = [Path(module.__file__).resolve() for module in
               (local_daily, old_radar, old_pullback, old, radar, audited_io, account_audit, test_radar)]
    sources.append(Path(__file__).resolve())
    paths = {path.parent.name + "/" + path.name: sha256(path.read_bytes()).hexdigest() for path in sources}
    if paths["qgqm_act115/engine.py"] != ACT115_ENGINE_SHA:
        raise ValueError("SIGNED_ACT115_ENGINE_SOURCE_MISMATCH")
    return {"component_sha256": paths, "implementation_hash": paths["qgqm_act117/qgqm_v1_d2a_radar.py"],
            "ACT115_summary_sha256": ACT115_SHA, "roster_file_sha256": ALLOWED_POOL_SHA,
            "roster_id_sha256": POOL_SHA, "calendar_file_sha256": CALENDAR_SHA,
            "python": sys.executable, "numpy": np.__version__, "method_hash": radar.METHOD_HASH}


def build_histories(tape, opening, first):
    # Replay for the latest possible as-of close (one before last planned d).
    # The actual account quote reader separately uses its full historical range.
    source = (tape.opening, tape.high, tape.low, tape.close, tape.volume, tape.amount, tape.state == TRADE, opening)
    result = []
    for i in range(len(tape.ids)):
        columns = (array[:-1, i].tolist() for array in source)
        bars = map(lambda values: radar.Bar(*values), zip(*columns, strict=True))
        result.append(radar.History(bars, first, len(tape.dates) - 2))
        if (i + 1) % 500 == 0 or i + 1 == len(tape.ids):
            print(f"STANDALONE_HISTORIES={i + 1}/{len(tape.ids)}", flush=True)
    return result


def daily_identity(expected, actual):
    expected_fields = {
        "candidate_ids": tuple(map(int, expected.all)), "N": len(expected.veto) + len(expected.bottom),
        "known_ids": tuple(sorted(map(int, np.r_[expected.veto, expected.bottom]))),
        "Q5": tuple(map(int, expected.top)), "Q1": tuple(map(int, expected.bottom)),
        "D2A_TOP_PICK_order": tuple(map(int, expected.top)),
    }
    actual_fields = {"candidate_ids": actual.members, "N": len(actual.known),
                     "known_ids": tuple(sorted(actual.known)), "Q5": actual.top,
                     "Q1": actual.bottom, "D2A_TOP_PICK_order": actual.top}
    diff = [key for key in expected_fields if expected_fields[key] != actual_fields[key]]
    return expected_fields, actual_fields, diff


def witness(ids, tape, market, dates, plans, histories, first, signed):
    old_tapes, coverage = old.candidate_tapes(tape, market, plans, first, lambda msg: print(msg, flush=True))
    for event in radar.EVENTS:
        key = event + "/LOW_AMOUNT"
        if coverage[(event, "LOW_AMOUNT")] != signed["provenance"]["candidate_coverage"][key]:
            raise ValueError(f"ACT115_SIGNED_CANDIDATE_AGGREGATE_MISMATCH:{event}")
    new_tapes = {event: [] for event in radar.EVENTS}
    fingerprints = {}
    mismatches = []
    counts = Counter()
    unknown = Counter()
    for d, day in enumerate(dates[first:]):
        result = radar.evaluate_index(dates, d + first, ids, histories)
        for event in radar.EVENTS:
            expected = old_tapes[(event, "LOW_AMOUNT")][d]
            actual = result.cohorts[event]
            expected_fields, actual_fields, diff = daily_identity(expected, actual)
            if diff:
                counts.update(diff)
                mismatches.append({"planned_entry": day, "event": event, "differences": {
                    key: {"baseline": expected_fields[key], "standalone": actual_fields[key]} for key in diff}})
            expected_hash, actual_hash = radar.content_hash(expected_fields), radar.content_hash(actual_fields)
            fingerprints.setdefault(day, {})[event] = [expected_hash, actual_hash, len(actual.members),
                                                       len(actual.known), len(actual.top), len(actual.bottom)]
            new_tapes[event].append(account_audit.candidate_day(actual, result.scores))
        unknown.update(result.events)
        if (d + 1) % 100 == 0 or d + 1 == len(dates) - first:
            print(f"PREFIX_SESSIONS={d + 1}/{len(dates)-first} DIFFS={len(mismatches)}", flush=True)
    phase = {"status": "FAIL" if mismatches else "PASS", "prefix_parity_mismatch_count": len(mismatches),
             "field_mismatch_counts": dict(counts), "session_count": len(fingerprints),
             "event_session_count": len(fingerprints) * len(radar.EVENTS), "events": list(radar.EVENTS),
             "replay_first_planned_entry": dates[first], "replay_last_planned_entry": dates[-1],
             "history_first_date": dates[0], "history_warmup_detail": "2018-06..2019 are input warm-up",
             "allowed_security_count": len(ids), "input_index_identity": POOL_SHA,
             "fields": ("candidate_ids", "N", "known_ids", "Q5", "Q1", "D2A_TOP_PICK_order"),
             "fingerprint_value_columns": ("prior_oracle_sha256", "standalone_sha256", "candidate_n",
                                           "known_n", "q5_n", "q1_n"),
             "daily_fingerprints": fingerprints,
             "event_status_stock_session_counts": {
                 event if event is not None else "UNKNOWN": n for event, n in unknown.items()},
             "signed_act115_candidate_coverage": {event: coverage[event, "LOW_AMOUNT"] for event in radar.EVENTS}}
    if mismatches:
        write(PREFIX_FAILURE, {"phase": phase, "mismatches": mismatches})
        raise ValueError(f"PREFIX_PARITY_MISMATCH_COUNT:{len(mismatches)}")
    return phase, new_tapes


def samples(dates, ids, histories, first, identity, actual):
    sample_rows = []
    for d in (first, first + (len(dates) - first) // 2, len(dates) - 1):
        raw = radar.frozen_json({
            "market_values_available_through": dates[d - 1] + "T15:00:00+08:00",
            "source_revision": 1, "data_domain": "SIGNED_RESEARCH_HFQ_2018_2023",
            "signed_parent_sha256": identity["historical_manifest_sha256"],
        })
        rows = radar.rows_at(
            dates, d, ids, histories, manifest_raw=raw, manifest_sha=sha256(raw).hexdigest(),
            implementation_hash=identity["implementation_hash"], implementation_commit=None,
            created_at=datetime.now(radar.CHINA).isoformat(), run_id="ACT117_LOCAL_PREFIX",
            actual_decode_byte_ledger={key: actual[key] for key in (
                "trusted_daily_numeric_bytes", "historic_hfq_factor_json_bytes",
                "post_2023_dynamic_feature_decoded_bytes", "minute_read")},
        )
        representatives = {}
        for row in rows:
            key = (row["domain_status"], row["event_context"], row["dna_tier"])
            representatives.setdefault(key, row)
        sample_rows.extend(representatives.values())
    return sample_rows


def main():
    start = monotonic()
    fixtures = test_radar.run_fixtures()
    write(FIXTURES, fixtures)
    if (fixtures["passed"], fixtures["total"], fixtures["status"]) != (16, 16, "PASS"):
        raise ValueError("SYNTHETIC_ACCEPTANCE_FAILED")
    print("SYNTHETIC_FIXTURES=16/16", flush=True)
    line_map = account_audit.trace_lines()
    identity = source_ids()
    prewarm()

    read_paths = {path: "signed_source_metadata" for path in FROZEN_LOCAL}
    read_paths.update({POOL: "signed_pool", ACT115: "signed_act115_summary", CALENDAR: "signed_calendar_projection"})
    read_paths[Path(radar.__file__).resolve()] = "implementation_source_identity"
    access = audited_io.OpenFence(read_paths, (IO_EVIDENCE, EVIDENCE, PREFIX_FAILURE))
    access.verify_probe(ROOT / "temp_cache/intentional_nonallowlisted_probe.bin")
    if radar.implementation_digest() != identity["implementation_hash"]:
        raise ValueError("REPLAY_IMPLEMENTATION_SOURCE_SHA_MISMATCH")
    signed = json.loads(signed_bytes(ACT115, ACT115_SHA, 4_971_303))
    ids, dates = allowed_roster(), allowed_calendar()
    first = dates.index(old_radar.FIRST_EVAL)
    if tuple(signed["account_dates"]) != dates[first:] or tuple(signed["seeds"]) != old.SEEDS:
        raise ValueError("ACCOUNT_DATE_OR_SEED_MISMATCH")
    access.add_inputs(resolve_inputs(ids))
    decoder = audited_io.DecodeFence(dates, map(local_daily._member_path, ids))
    synthetic_gate = decoder.probe()
    reader_audit = {}
    with decoder.installed():
        tape, opening = old_radar.read_with_opening_view(
            dates, ids, (None,) * len(ids), AUTHORITY, CONFIG, (REHAB_ROOT,), reader_audit,
            lambda n, total, _: print(f"SIGNED_DAILY_PROJECTION={n}/{total}", flush=True),
        )
    for field in READER_FIELDS:
        if reader_audit[field] != signed["provenance"]["local_daily"][field]:
            raise ValueError(f"SIGNED_DAILY_READER_REPLAY_MISMATCH:{field}")
    actual = decoder.ledger(reader_audit, access.ledger(), synthetic_gate)
    if not actual["strict_2024_plus_zero_decode_pass"]:
        raise ValueError("REAL_DECODE_STRICT_ZERO_GATE_FAILED")
    write(IO_EVIDENCE, actual)
    print("SIGNED_DAILY_IO_LEDGER=VERIFIED", flush=True)
    identity["historical_manifest_sha256"] = radar.content_hash({
        "ACT115_signed_summary": ACT115_SHA, "calendar_sha256": CALENDAR_SHA,
        "universe_json_sha256": ALLOWED_POOL_SHA, "signed_reader_fields": {key: reader_audit[key] for key in READER_FIELDS},
    })
    market = old_radar.prepare(tape, opening)
    pullback, pb_audit = old_pullback.build_pullbacks(tape, market)
    plans = {radar.SURGE: market.plans[radar.SURGE], radar.PULLBACK: pullback}
    if {radar.SURGE: market.event_audit[radar.SURGE], radar.PULLBACK: pb_audit} != signed["provenance"]["event_plan_audit"]:
        raise ValueError("ACT115_SIGNED_EVENT_LEDGER_MISMATCH")
    histories = build_histories(tape, opening, first)
    prefix, schedules = witness(ids, tape, market, dates, plans, histories, first, signed)
    quotes = old.execution_quotes(tape, market, first)
    account_dates = dates[first:]
    primary_book = signed["books"][radar.SURGE]["LOW_AMOUNT"]["40"]
    primary_choices = old.orders(schedules[radar.SURGE])[0]
    p1_03 = account_audit.p1_03(primary_choices, quotes, ids, account_dates, line_map,
                               primary_book["arms"][old.TOP]["trial"])
    p1_05 = {}
    for event in radar.EVENTS:
        comparison = account_audit.p1_05(event, schedules[event], quotes, account_dates,
                                          signed["books"][event]["LOW_AMOUNT"]["40"])
        p1_05[event] = comparison
        print(f"FIXED_ACCOUNT_AUDIT={event} existing={comparison['signed_existing_paths_matched']} new=25", flush=True)
    prefix["signed_top_pick_account_path_sha256"] = {
        event: p1_05[event]["arms"][old.TOP]["path_sha256"] for event in radar.EVENTS}
    sample_rows = samples(dates, ids, histories, first, identity, actual)
    final_io = decoder.ledger(reader_audit, access.ledger(), synthetic_gate)
    original_files = actual["real_file_open_ledger"]
    expected_classes = dict(original_files["file_open_events_by_input_class"])
    expected_classes["implementation_source_identity"] += len({row["as_of_close"] for row in sample_rows})
    expected_io = {**actual, "real_file_open_ledger": {**original_files,
                   "file_open_events_by_input_class": expected_classes}}
    if final_io != expected_io:
        raise ValueError("UNEXPECTED_READ_BETWEEN_REPLAY_PHASES")
    payload = {"status": "REPLAY_AND_AUDITS_PASS_UNREVIEWED", "fixtures": fixtures, "prefix_parity": prefix,
               "P1_03": p1_03, "P1_05": p1_05, "real_io": final_io, "source_identity": identity,
               "replay_sample_rows": sample_rows,
               "runtime": {"wall_seconds": monotonic() - start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss},
               "qa": {"synthetic_passed": fixtures["passed"], "prefix_mismatch_count": prefix["prefix_parity_mismatch_count"],
                      "historical_input_range": [FIRST, LAST], "fit_this_round": 0, "fit_cumulative": 291,
                      "seeds": old.SEEDS, "replay_account_session_count": len(account_dates),
                      "old_40bp_paths_matched": sum(v["signed_existing_paths_matched"] for v in p1_05.values()),
                      "new_DNA_KNOWN_RAND25_paths": len(p1_05) * len(old.SEEDS)}}
    write(EVIDENCE, payload)
    print(json.dumps({"status": payload["status"], "summary": payload["qa"], "runtime": payload["runtime"]}), flush=True)


if __name__ == "__main__":
    main()
