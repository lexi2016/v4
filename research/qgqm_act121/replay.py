"""ACT-121 historical regression on the pinned ACT-117 dates, Reader and data."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from time import monotonic
import json
import sys
import platform
import sqlite3

import cryptography

import numpy as np

from research.qgqm_act117 import qgqm_v1_d2a_radar as v1, replay as prior

from . import qgqm_v1_2_d2a_forward_radar as radar
from . import qgqm_v1_2_forward_settlement as settlement
from . import qgqm_v1_2_atomic_store as atomic
from .test_v12 import run_fixtures


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CONTROL = ROOT / "controller"
POOL = ROOT / "temp_cache/ACT104_CUSTODIAN_ALLOWED_POOL_AND_EXCLUSION_ATTESTATION_20261202.json"
BASELINE_ROOT = Path(prior.__file__).resolve().parents[3]
BASELINE_EVIDENCE = BASELINE_ROOT / "controller/writer_evidence.json"
BASELINE_EVIDENCE_SHA = "59c3c4e004c141b2a6386aa17295635b11a6db4a796cb93e381be7f85afe528c"
ACT119_SUMMARY = Path.home() / ("Desktop/待删除文件夹/ACT119_QGQM_V1_1_P003_LOCK_20261203/deliverables/"
                                "ACT119_QGQM_V1_1_P003_LOCK_SUMMARY_20261203.json")
ACT119_SUMMARY_SHA = "27aa9fc3f5ebd957fff3ff8f9dd82297ddaac7a908741dc0e10fa53bcd262c1a"


def signed_roster():
    attestation = json.loads(prior.signed_bytes(POOL, prior.ALLOWED_POOL_SHA, 68_037))
    roster = tuple(attestation["allowed_security_ids"])
    if (len(roster) != 3875 or roster != tuple(sorted(set(roster))) or len(roster) != attestation["allowed_pool_count"]
            or sha256("\n".join(roster).encode()).hexdigest() != prior.POOL_SHA
            or attestation["all_intersections_zero"] is not True
            or any(record["intersection_with_allowed_pool"] != 0
                   for record in attestation["excluded_sets_attested"].values())):
        raise ValueError("SIGNED_ROSTER_ATTESTATION_DRIFT")
    return roster


def full_day_roster(rows, event, to_index):
    cohort = tuple(row for row in rows if row["low_amount_membership"] is True
                   and row["event_context"] == event)
    known = tuple(row for row in cohort if row["dna_available"] is True)
    top = sorted((row for row in known if row["dna_tier"] == "Q5"), key=lambda row: row["rank"])
    bottom = sorted((row for row in known if row["dna_tier"] == "Q1"),
                    key=lambda row: (row["raw_score"], row["security_id"]))
    indices = lambda items: tuple(to_index[row["security_id"]] for row in items)
    fields = {"candidate_ids": indices(cohort), "N": len(known), "known_ids": indices(known),
              "Q5": indices(top), "Q1": indices(bottom), "D2A_TOP_PICK_order": indices(top)}
    return fields


def file_identity(path):
    raw = path.read_bytes()
    return {"bytes": len(raw), "sha256": sha256(raw).hexdigest()}


def main():
    start = monotonic()
    tests = run_fixtures()
    prior.write(CONTROL / "writer_fixtures.json", tests)
    if tests["passed"] != 34 or tests["total"] != 34 or tests["status"] != "PASS":
        raise ValueError("34_SYNTHETIC_FIXTURES_REQUIRED")
    print("ACT121_SYNTHETIC=34/34", flush=True)
    identities = {
        Path(v1.__file__).name: file_identity(Path(v1.__file__).resolve()),
        radar.SOURCE.name: file_identity(radar.SOURCE),
        Path(settlement.__file__).name: file_identity(Path(settlement.__file__).resolve()),
        "historical_replay": file_identity(Path(__file__).resolve()),
        "synthetic_fixtures": file_identity(HERE / "test_v12.py"),
        Path(atomic.__file__).name: file_identity(Path(atomic.__file__).resolve()),
        "act119_summary_sha256": ACT119_SUMMARY_SHA,
        "python_version": platform.python_version(), "sqlite_version": sqlite3.sqlite_version,
        "cryptography_version": cryptography.__version__,
        "synthetic_settlement_output_sha256": tests["v12_synthetic_diagnostics"]["sqlite_recovery"]["settlement_sample_sha256"],
        "python_executable": sys.executable, "numpy_version": np.__version__,
        "act117_evidence_sha256": BASELINE_EVIDENCE_SHA,
        "signed_input_calendar_sha256": prior.CALENDAR_SHA,
        "signed_roster_sha256": prior.ALLOWED_POOL_SHA,
    }
    if identities[Path(v1.__file__).name]["sha256"] != radar.ACT117_SHA256:
        raise ValueError("ACT117_SOURCE_PIN_MISMATCH")
    implementation = identities[radar.SOURCE.name]["sha256"]
    prior.prewarm()
    allowed_reads = {path: "signed_source_metadata" for path in prior.FROZEN_LOCAL}
    allowed_reads.update({
        POOL: "signed_pool", prior.ACT115: "signed_act115_summary", prior.CALENDAR: "signed_calendar_projection",
        BASELINE_EVIDENCE: "signed_act117_evidence", ACT119_SUMMARY: "signed_act119_summary", radar.SOURCE: "act121_implementation_source_identity",
        Path(v1.__file__).resolve(): "act117_implementation_source_identity",
    })
    out = tuple(CONTROL / name for name in ("writer_evidence.json", "writer_io.json"))
    fence = prior.audited_io.OpenFence(allowed_reads, out)
    fence.verify_probe(ROOT / "temp_cache/intentional_nonallowlisted_probe.bin")
    if radar.implementation_digest() != implementation or v1.implementation_digest() != radar.ACT117_SHA256:
        raise ValueError("IMPLEMENTATION_SOURCE_PIN_MISMATCH")
    baseline = json.loads(prior.signed_bytes(BASELINE_EVIDENCE, BASELINE_EVIDENCE_SHA))
    prior119 = json.loads(prior.signed_bytes(ACT119_SUMMARY, ACT119_SUMMARY_SHA, 708_260))["historical_regression"]
    signed = json.loads(prior.signed_bytes(prior.ACT115, prior.ACT115_SHA, 4_971_303))
    frozen_prefix = baseline["prefix_parity"]
    pin = frozen_prefix["daily_fingerprints"]
    ids, dates = signed_roster(), prior.allowed_calendar()
    first = dates.index(prior.old_radar.FIRST_EVAL)
    if tuple(pin) != dates[first:] or tuple(signed["account_dates"]) != dates[first:]:
        raise ValueError("SIGNED_HISTORICAL_DATE_AXIS_MISMATCH")
    if prior119["daily_fingerprints"] != pin or tuple(prior119["raw_score_fingerprints_by_day"]) != dates[first:]:
        raise ValueError("ACT119_SIGNED_EVIDENCE_AXIS_MISMATCH")
    fence.add_inputs(prior.resolve_inputs(ids))

    decoder = prior.audited_io.DecodeFence(dates, map(prior.local_daily._member_path, ids))
    synthetic_gate = decoder.probe()
    reader_audit = {}
    with decoder.installed():
        tape, opening = prior.old_radar.read_with_opening_view(
            dates, ids, (None,) * len(ids), prior.AUTHORITY, prior.CONFIG, (prior.REHAB_ROOT,), reader_audit,
            lambda n, total, _: print(f"SIGNED_DAILY_PROJECTION={n}/{total}", flush=True),
        )
    for field in prior.READER_FIELDS:
        if reader_audit[field] != signed["provenance"]["local_daily"][field]:
            raise ValueError(f"SIGNED_DAILY_READER_REPLAY_MISMATCH:{field}")
    actual = decoder.ledger(reader_audit, fence.ledger(), synthetic_gate)
    if not actual["strict_2024_plus_zero_decode_pass"]:
        raise ValueError("REAL_DECODE_STRICT_ZERO_GATE_FAILED")
    prior.write(out[1], actual)
    print("ACT121_SIGNED_HISTORICAL_IO=PASS", flush=True)

    histories = prior.build_histories(tape, opening, first)
    to_index = {code: i for i, code in enumerate(ids)}
    fingerprints, score_fingerprints, mismatches = {}, {}, []
    counts, score_count, rows_count = Counter(), 0, 0
    byte_ledger = {k: actual[k] for k in ("trusted_daily_numeric_bytes", "historic_hfq_factor_json_bytes",
                                          "post_2023_dynamic_feature_decoded_bytes", "minute_read")}
    manifest_parent = baseline["source_identity"]["historical_manifest_sha256"]
    for d, day in enumerate(dates[first:], first):
        as_of = dates[d - 1]
        manifest = v1.frozen_json({"data_domain": v1.SIGNED_DATA_DOMAIN,
                                   "market_values_available_through": as_of + "T15:00:00+08:00",
                                   "signed_parent_sha256": manifest_parent, "source_revision": 1})
        rows = radar.rows_at(dates, d, ids, histories, manifest_raw=manifest,
                             manifest_sha=sha256(manifest).hexdigest(), implementation_hash=implementation,
                             implementation_commit=None, run_id="ACT121_SIGNED_HISTORY_REGRESSION",
                             created_at=as_of + "T15:00:00+08:00",
                             actual_decode_byte_ledger=byte_ledger)
        if len(rows) != len(ids) or any(row["data_domain"] != v1.SIGNED_DATA_DOMAIN
                                        or row["method_hash"] != v1.METHOD_HASH
                                        or row["implementation_hash"] != implementation
                                        or row["as_of_open_tradeability"] != "UNKNOWN" for row in rows):
            raise ValueError("HISTORICAL_ROW_IDENTITY_MISMATCH")
        baseline_day = v1.evaluate_index(dates, d, ids, histories, include_all_scores=True)
        left = tuple((ids[i], baseline_day.scores[i]) for i in sorted(baseline_day.scores))
        right = tuple((row["security_id"], row["raw_score"]) for row in rows if row["raw_score"] is not None)
        score_fingerprints[day] = (v1.content_hash(left), v1.content_hash(right), len(right))
        if left != right or list(score_fingerprints[day]) != prior119["raw_score_fingerprints_by_day"][day]:
            mismatches.append({"date": day, "kind": "RAW_SCORE"})
        score_count += len(right)
        rows_count += len(rows)
        fingerprints[day] = {}
        for event in v1.EVENTS:
            fields = full_day_roster(rows, event, to_index)
            digest = v1.content_hash(fields)
            expected = pin[day][event]
            found = [expected[0], digest, len(fields["candidate_ids"]), fields["N"],
                     len(fields["Q5"]), len(fields["Q1"])]
            fingerprints[day][event] = found
            if found != expected:
                mismatches.append({"date": day, "event": event, "kind": "FROZEN_PREFIX"})
            counts[event] += len(fields["candidate_ids"])
        if (d - first + 1) % 100 == 0 or d == len(dates) - 1:
            print(f"ACT121_PREFIX_SESSIONS={d-first+1}/{len(dates)-first} MISMATCHES={len(mismatches)}", flush=True)

    io = decoder.ledger(reader_audit, fence.ledger(), synthetic_gate)
    expected_byte_keys = ("trusted_daily_numeric_bytes", "historic_hfq_factor_json_bytes",
                          "post_2023_dynamic_feature_decoded_bytes", "minute_read",
                          "daily_numeric_records_decoded", "zip_payloads_opened", "zip_payload_names_sha256")
    if any(io[k] != baseline["real_io"][k] for k in expected_byte_keys):
        raise ValueError("ACT117_REAL_IO_SCOPE_MISMATCH")
    if not io["strict_2024_plus_zero_decode_pass"]:
        raise ValueError("REAL_DECODE_STRICT_ZERO_GATE_FAILED")
    io.update(sealed_historical_eval_bytes=0, bootstrap_warmup_bytes=0, forward_observation_bytes=0,
              bootstrap_read_reason="REAL_T0_NOT_AUTHORIZED", post_2023_unapproved_dynamic_attachment_bytes=0)
    evidence = {
        "task": "ACT-121", "historical_regression": {
            "status": "PASS" if not mismatches else "FAIL",
            "mismatch_count": len(mismatches), "mismatches": mismatches,
            "session_count": len(fingerprints), "event_session_count": len(fingerprints) * len(v1.EVENTS),
            "compared_raw_score_count": score_count, "materialized_and_compared_rows": rows_count,
            "daily_fingerprints": fingerprints, "raw_score_fingerprints_by_day": score_fingerprints,
            "source_date_start": dates[0], "source_date_end": dates[-1],
            "first_planned_entry": dates[first], "last_planned_entry": dates[-1],
            "event_candidate_counts": dict(counts), "roster_count": len(ids), "frozen_daily_fingerprint_match": not mismatches, "act117_and_act119_frozen_comparison": True,
        },
        "synthetic_tests": tests, "io": io, "source_identity": identities,
        "governance": radar.GOVERNANCE | {
            "FIT_THIS_ROUND": 0, "FIT_CUMULATIVE": 291, "PFT_V4_ZERO_CONTACT": True,
            "P0-01": "CLOSED", "P0-02": "CLOSED", "P0-03": "ENGINEERING_CANDIDATE_REAL_RELEASE_PENDING_ACT122",
        },
        "method_contract": {
            "method_sha256": v1.METHOD_HASH, "historical_method": v1.METHOD_CONTRACT,
            "column_whitelist": radar.COLUMN_WHITELIST, "column_whitelist_sha256": radar.COLUMN_WHITELIST_SHA256,
            "volume_unit": radar.VOLUME_UNIT, "data_domains": radar.DATA_DOMAINS,
            "t0_clock": "First allowed label as-of close; planned entry next session. Real T0=null.",
            "warmup": "[T0-272,T0-1]; bounded chronological ACT117 clocks seeded empty before the window; final ten sessions carry state to T0.",
            "settlement_baseline": settlement.BASELINE, "fee_buy": settlement.BUY_FEE, "fee_sell": settlement.SELL_FEE,
            "exit_offset": settlement.EXIT_OFFSET, "min_observation_sessions": settlement.MIN_LABEL_SESSIONS,
            "min_event_days": settlement.MIN_EVENT_SESSIONS, "seed": settlement.BOOTSTRAP_SEED,
            "replicates": settlement.BOOTSTRAP_REPLICATES, "block_length": settlement.BLOCK_LENGTH,
            "draw": "Complete T0-to-freeze exchange-session axis; ceil(M/20) whole noncircular blocks; shared mask and indices; linear percentile.",
            "empty_replicate": settlement.BOOTSTRAP_PAUSED,
            "closure_candidates": ["ACT120-FWD-01", "ACT120-STAT-01", "DURABLE_FORWARD_LEDGER_CAS"],
            "undefined_pair": settlement.PAIR_UNDEFINED, "runtime": "ACT-122 real release not issued; T0=null; no live load. Positive authorization tests only carry fabricated data.",
            "synthetic_provenance": ("Issuer identity and authentic payload digest chain bind immutable projections. "
                                     "Canonical issued rows and ledger bind the past-only label proof and cohort identity. "
                                     "Projection and label copies, integrity edits and future label prefixes are refused."),
        },
        "runtime_fingerprint": {key: identities[key] for key in ("python_version", "numpy_version", "sqlite_version",
            "cryptography_version", "synthetic_settlement_output_sha256")},
        "persistence": {
            "mode": "SQLite WAL + synchronous FULL; authenticated append-only journal, source digests and original labels",
            "commit_semantics": "Pure result may recompute after an interrupted uncommitted transaction. At most one durable formal result is published per frozen ID across processes and restarts.",
            "recovery": "Reverify ACT-122 release signature, scope, source signatures and exact keyed label/result chain before reissuing authority. Restore original labels without rescoring.",
            "rollback_boundary": "Whole-file rollback of a previously authentic database requires a separately trusted journal-head checkpoint; open can require that head. Ordinary payload/hash edits and missing/replaced wrong-scope files fail closed.",
            "test_evidence": tests["v12_synthetic_diagnostics"],
        },
        "runtime": {"wall_seconds": monotonic() - start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss},
    }
    prior.write(out[0], evidence)
    print(json.dumps({"historical_mismatches": len(mismatches), "score_count": score_count,
                      "rows_count": rows_count, "post_2023_dynamic_feature_decoded_bytes": io["post_2023_dynamic_feature_decoded_bytes"],
                      "runtime": evidence["runtime"]}), flush=True)
    if mismatches or score_count != 2_765_899 or len(fingerprints) != 970:
        raise ValueError("FROZEN_HISTORICAL_REGRESSION_FAILED")


if __name__ == "__main__":
    main()
