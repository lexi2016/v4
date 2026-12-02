#!/usr/bin/env python3
"""Seal the signed 12/03 research bundle and attach the isolated V4.2 cold lane."""

from argparse import ArgumentParser
from collections import Counter
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import time

if __package__:
    from . import v5_84_daily_contract as contract
else:
    import v5_84_daily_contract as contract


FEATURE_DATE = "2026-12-02"
TARGET_SESSION = "2026-12-03"
BUNDLE_ID = "V5_81_A_20261203"
BUNDLE_SHA256 = "f66195ad11ca3d9f7f5691ea901dca7c936ed9e581718a1415de03730c6172fc"
MOTHER_SHA256 = "4f7b91002f2eca936428c4eae9212afe0aeb0d1bc70274bad3c2843cdcd45858"
MORNING_VERSION = "V5_85_MORNING_RERANK_FROZEN_20261203"
MORNING_SHA256 = "501ac7d388b752052f1692897cfc190fab6d919b0ee980aa52b8a8d19b4e1fae"
MORNING_DOC_ID = "1upM11yvLVW2U4L-w4U3V85nAsKuqK-KyavCLuLujAms"
FEATURES_SCHEMA = "v5.85.cold.features.v1"
FEATURES_SHA256 = "e4bda6da2888993931dc867ec07581c78e91c67892edbf5560a517984630b637"
PROBE_KEY = "V42_COLD_REGIME_TOP30"
PROBE_ID = "SHADOW_V42_COLD_REGIME"
LANE_ID = "SHADOW_V42_COLD_REGIME_TOP30"
CORE_TAGS = {"其他公用事业", "医药生物"}
COLD_BELOW = Decimal("0.20")
AMPLITUDE_MIN = Decimal("0.022")
AMPLITUDE_MAX = Decimal("0.065")
TOP_N = 30
REQUIRED_REFS = ("l2", "amplitude60", "wy", "t04", "t09")
ACT_PINS = {
    "ACT082_T04_T09": "06b7186eb985b70addf829744de281fe6d274b9b95fc1a823798917f1449f6e1",
    "ACT082_FEATURES": "62fc9557774894bb87c55d9753af897ae8123fd7b8a650829491824a0a9cd7eb",
    "ACT089_WY_MATURITY": "a13d28f2c390e4b2a284447dc129647d0c29fd50a420cd0ef90a2aed3a0feafb",
    "ACT090_AMPLITUDE": "d835a12ab48dde8bcd97b540ecaadf8c36191c3c5b001282e86e1f46edb107e2",
    "ACT091_COLD": "dfa8410bffa7630434781fca6f635c84e62fbc4284fcdfe50fdd8b907f33a777",
    "ACT093_EVO": "62d91172d7e7898a1f5aa962a5f87607ad9a9890c888c99596e7e38a46e83603",
}
V5_82_MISSED_REPORT = "1PWKKwD1KDbX7rCR-MFS_or7ohfsd3yS9z7aPLCM-AIQ"
JYS_RAW_ID = "1ed41Ds9epH61p1x0yje-n6FkMLxLG4fS"
JYS_RAW_SHA256 = "6d98717da6c4eb51055f1a90d663955d74d9125ec1f4a8327416345455aa8b27"
CUTOFF_ID = "1jjkAGKb__-ssw3r2mom7RghwpBo4V8x8"
CUTOFF_SHA256 = "3b43bb8edd52dd9e160db9cc15a67c87a70fc0944657d7cd720516929a0fadd0"
MISSED_PROJECTION_SHA256 = "bd150e62ea506c23376e3283bf1b421479517adb9f25b2b9668d92ad673f53b1"
UNKNOWN_PRIOR_REASON = "CANNOT_CONFIRM_NO_1130_TO_MOTHER_DECISION_LOG"
ARCHIVE_OBSERVATIONS = {"R02_ELIGIBLE_ABOVE_200_IN_ARCHIVE_ORDER", "R02_ARCHIVE_GATE_FALSE",
                        "R02_ELIGIBLE_WITHIN_200_STILL_ABSENT"}


def numeric(value):
    if type(value) not in (float, int):
        return None
    candidate = Decimal(str(value))
    return candidate if candidate.is_finite() else None


def source_bindings(document, context):
    bindings = document.get("source_bindings")
    contract.check(isinstance(bindings, dict) and bindings and all(
        contract.nonblank(key) and isinstance(value, dict) and contract.matches(contract.SHA256, value.get("sha256"))
        for key, value in bindings.items()), f"{context}: source SHA-256 bindings required")
    return bindings


def symbol_rows(document, context):
    rows = document.get("rows")
    contract.check(isinstance(rows, list), f"{context}: rows must be a list")
    indexed = {}
    for row in rows:
        contract.check(isinstance(row, dict) and contract.matches(contract.SYMBOL, row.get("symbol")),
                       f"{context}: invalid stock identity")
        code = row["symbol"]
        contract.check(code not in indexed, f"{context}: duplicate stock {code}")
        indexed[code] = row
    return indexed


def verify_frozen_features(document, reference):
    if document is None:
        contract.check(reference is None, "Feature reference requires its frozen projection")
        return
    contract.check(isinstance(reference, dict) and reference.get("sha256") == FEATURES_SHA256,
                   "Cold feature projection SHA-256 is not the audited 12/02 pin")
    # The original projection preserves member insertion order and ends in exactly one LF.
    raw = (json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    contract.check(len(raw) == reference.get("bytes") and contract.content_sha(raw) == FEATURES_SHA256 and
                   document.get("source_bindings") == reference.get("source_bindings"),
                   "Cold feature projection does not match its frozen bytes and source metadata")


def feature_index(document, mother, bundle, scoped_symbols):
    if document is None:
        return {}
    contract.check(document.get("schema") == FEATURES_SCHEMA and document.get("D") == FEATURE_DATE and
                   document.get("mother_sha256") == MOTHER_SHA256,
                   "Cold feature projection does not bind the signed feature date and native mother")
    bindings = source_bindings(document, "cold features")
    origins = mother["sources"]
    expected = {**ACT_PINS, "selector": origins["selector_sha256"], "paired_generation": origins["pair_sha256"],
                "producer_receipt": origins["producer_receipt_sha256"], "taxonomy": origins["sector_taxonomy_sha256"],
                "calendar": bundle["header"]["calendar_ref"]["sha256"]}
    contract.check(all(bindings.get(key, {}).get("sha256") == sha for key, sha in expected.items()),
                   "Cold projection source hashes do not match the frozen V4 and ACT lineage")
    selector = bindings["selector"]
    contract.check(selector.get("generation_id") == origins["generation_id"] and selector.get("D") == FEATURE_DATE and
                   selector.get("role") == "V4_AUTHORITY_SELECTOR" and selector.get("price_basis") == "QFQ_ASOF",
                   "Cold projection does not bind the exact dated QFQ selector generation")
    rows = symbol_rows(document, "cold features")
    contract.check(rows.keys() <= scoped_symbols, "Cold projection contains stock identities outside the frozen scope")
    for code, row in rows.items():
        selector_prefix = f"sha256:{expected['selector']}#/A/{FEATURE_DATE}/{code}"
        expected_refs = {
            "l2": f"sha256:{expected['taxonomy']}#/rows/{code}/l2",
            "amplitude60": f"{selector_prefix}/mean60_range_over_previous_close",
            "wy": f"{selector_prefix}/causal_WY_mature_by_D",
            "t04": f"{selector_prefix}/ACT082_T04_B2_CONFIRM",
            "t09": f"{selector_prefix}/ACT082_T09_PIT_FILL",
        }
        actual = row.get("evidence_refs")
        confirmed = {key: ref for key, ref in expected_refs.items() if isinstance(actual, dict) and actual.get(key) == ref}
        native_tight = f"{selector_prefix}/ACT084_native_tight_ascending"
        if isinstance(actual, dict) and actual.get("tactic_shape") == native_tight:
            confirmed["tactic_shape"] = native_tight
        rows[code] = {**row, "evidence_refs": confirmed}
    return rows


def classify_feature(row):
    """Keep absent evidence distinct from valid evidence that fails a frozen filter."""
    if row is None:
        return "UNKNOWN", None, ("row",)
    refs = row.get("evidence_refs")
    amplitude = numeric(row.get("amplitude60"))
    mature = row.get("mature60")
    stable = row.get("stabilized60")
    why = []
    if not contract.concrete(row.get("l2")):
        why.append("l2")
    if amplitude is None or amplitude < 0:
        why.append("amplitude60")
    if type(mature) is not int or type(stable) is not int or not 0 <= stable <= mature <= 60:
        why.append("wy")
    why.extend(flag for flag in ("t04", "t09", "v01_trap") if type(row.get(flag)) is not bool)
    if not isinstance(refs, dict):
        why.append("evidence_refs")
    else:
        why.extend(f"evidence_refs.{key}" for key in REQUIRED_REFS if not contract.nonblank(refs.get(key)))
    if why:
        return "UNKNOWN", None, tuple(why)
    if not AMPLITUDE_MIN <= amplitude <= AMPLITUDE_MAX:
        return "OUTSIDE_AMPLITUDE_BAND", None, ()
    active_tactics = [name.upper() for name in ("t04", "t09") if row[name]]
    if not active_tactics:
        return "NO_T04_T09_CONFIRMATION", None, ()
    if row["v01_trap"]:
        return "V01_NATIVE_TRAP", None, ()
    shape = numeric(row.get("tactic_shape")) if contract.nonblank(refs.get("tactic_shape")) else None
    return "ELIGIBLE", {"symbol": row["symbol"], "l2": row["l2"], "amplitude60": row["amplitude60"],
                        "mature60": mature, "stabilized60": stable, "t04": row["t04"], "t09": row["t09"],
                        "v01_trap": False,
                        "primary_tactic": active_tactics[0], "evidence_refs": refs,
                        "tactic_shape": float(shape) if shape is not None and shape >= 0 else None}, ()


def rank_candidates(rows):
    """Use the T04/T09 subset of the inherited tactic-first order and its cold W/Y tie."""
    groups = {}
    for row in rows:
        mature = row["mature60"]
        ratio = Fraction(row["stabilized60"], mature) if mature else Fraction()
        key = (row["primary_tactic"], mature == 0, -ratio)
        groups.setdefault(key, []).append(row)
    ranked = []
    for key in sorted(groups):
        group = groups[key]
        if all(row["tactic_shape"] is not None for row in group):
            group.sort(key=lambda row: (row["tactic_shape"], row["symbol"]))
        else:
            group.sort(key=lambda row: row["symbol"])
        ranked.extend(group)
    return ranked


def cap_l2(ranked):
    """Fill the largest feasible equal-seat cohort while retaining rank inside each L2."""
    supply = Counter(row["l2"] for row in ranked)
    for size in range(min(TOP_N, len(ranked)), 0, -1):
        cap = 3 * size // 10
        if sum(min(quantity, cap) for quantity in supply.values()) < size:
            continue
        winners = []
        groups = Counter()
        for row in ranked:
            group = row["l2"]
            if groups[group] < cap:
                winners.append(row)
                groups[group] += 1
            if len(winners) == size:
                return winners, dict(sorted(groups.items())), cap
    return [], {}, 0


def build_probe(bundle, active, indexed, projection_ref=None):
    breadth = numeric(bundle["market_regime"].get("width_ratio"))
    measure_valid = breadth is not None and 0 <= breadth <= 1
    cold = measure_valid and breadth < COLD_BELOW
    counts = Counter()
    gaps = Counter()
    eligible = []
    if cold:
        for code in sorted(active):
            reason, row, unknown_fields = classify_feature(indexed.get(code))
            counts[reason] += 1
            gaps.update(unknown_fields)
            if row is not None:
                eligible.append(row)
    selected, concentration, cap = cap_l2(rank_candidates(eligible))
    gaps_count = counts["UNKNOWN"]
    if not measure_valid:
        status = "UNKNOWN_BREADTH"
    elif not cold:
        status = "NOT_TRIGGERED"
    elif len(selected) == TOP_N:
        status = "TOP30_PARTIAL_EVIDENCE" if gaps_count else "TOP30_READY"
    elif selected:
        status = "PARTIAL_SEATS"
    elif gaps_count:
        status = "PENDING_EXACT_FEATURES"
    elif eligible:
        status = "INSUFFICIENT_L2_DIVERSITY"
    else:
        status = "NO_CONFIRMED_CANDIDATES"
    field_status = {field: Counter() for field in ("t04", "t09", "v01_trap")}
    for code in active:
        row = indexed.get(code, {})
        refs = row.get("evidence_refs", {})
        for field, coverage in field_status.items():
            value = row.get(field)
            if type(value) is not bool or (field != "v01_trap" and field not in refs):
                coverage["UNKNOWN"] += 1
            else:
                coverage["TRUE" if value else "FALSE"] += 1
    return {**contract.LOCKS, "schema": "v5.85.cold.probe.v1", "identity": PROBE_ID, "lane_id": LANE_ID,
            "mode": "SHADOW_ONLY",
            "status": status, "D": FEATURE_DATE, "target_session": TARGET_SESSION,
            "rule": {"breadth_lt": float(COLD_BELOW), "amplitude60_inclusive": [float(AMPLITUDE_MIN), float(AMPLITUDE_MAX)],
                     "amplitude_definition": "ACT090 mean of 60 traded-day (high-low) / previous traded close observations",
                     "l2_max_fraction": 0.30, "seat_limit": TOP_N,
                     "ranking": "T04 then T09, defined same-tactic W/Y stabilization, ratio descending, native tight ascending where known in every tied row, symbol",
                     "confirmation": "ACT082 T04/T09 native classifications and V01 current-close veto"},
            "breadth": {"value": float(breadth) if measure_valid else None,
                        "source_ref": bundle["market_regime"].get("source_ref"), "cold": cold if measure_valid else None},
            "universe": {"basis": "same-generation native active cohort", "size": len(active),
                         "assessed": sum(counts.values()), "projection_rows": len(set(indexed) & active),
                         "frozen_mother_sha256": MOTHER_SHA256},
            "dispositions": dict(sorted(counts.items())), "unknown_fields": dict(sorted(gaps.items())),
            "native_flag_coverage": {field: dict(sorted(counts.items())) for field, counts in field_status.items()},
            "features_ref": projection_ref, "eligible_count": len(eligible), "selected_count": len(selected),
            "l2_counts": concentration, "l2_max_per_group": cap,
            "stabilization_rate_unit": "stabilized60 / mature60, null if no mature touch",
            "rows": [{**row, "shadow_rank": i,
                      "wy_stabilization_rate": row["stabilized60"] / row["mature60"] if row["mature60"] else None}
                     for i, row in enumerate(selected, start=1)]}


def missed_index(misses):
    if misses is None:
        return {}
    contract.check(misses.get("schema") == "v5.85.cold.missed.v1" and misses.get("D") == FEATURE_DATE,
                   "Missed-case references must come from the 12/02 cohort")
    bindings = source_bindings(misses, "missed cases")
    for name, sha, drive_id in (("cutoff", CUTOFF_SHA256, CUTOFF_ID), ("jys75", JYS_RAW_SHA256, JYS_RAW_ID)):
        binding = bindings.get(name, {})
        contract.check(binding.get("sha256") == sha and binding.get("drive_id") == drive_id,
                       f"Missed cohort {name} does not match its frozen authority")
    rows = symbol_rows(misses, "missed cases")
    contract.check(len(rows) == misses.get("scope", {}).get("launch_count") == 14 and all(
        row.get("archive_observation") in ARCHIVE_OBSERVATIONS and
        row.get("native_mother_reason") == UNKNOWN_PRIOR_REASON and
        row.get("reason_ref") == f"drive:{CUTOFF_ID}#/cutoff_rows/{offset}"
        for offset, row in enumerate(rows.values())),
        "Missed rows must bind the exact observed cutoff rows and preserve unverified native causes")
    return rows


def build_diagnostic(bundle, active, indexed, misses, probe, misses_ref=None):
    by_stock = {row["ts_code"]: row for row in bundle["stocks"]}
    first_six = bundle["focus"][:6]
    contract.check(len(first_six) == 6 and all(item["ts_code"] in by_stock for item in first_six),
                   "Original six core references are incomplete")
    shadow = {row["symbol"]: row["shadow_rank"] for row in probe["rows"]}
    core = []
    for item in first_six:
        code = item["ts_code"]
        stock = by_stock[code]
        label = stock.get("industry_label")
        observed = contract.concrete(label)
        feature = indexed.get(code, {})
        feature_status, _, unknown_fields = classify_feature(indexed.get(code))
        refs = feature.get("evidence_refs", {})
        core.append({"symbol": code, "name": stock["name"], "native_rank": item["mother_rank"],
                     "industry_label": label if observed else None, "industry_basis": stock.get("industry_label_basis"),
                     "utility_or_healthcare_label": label in CORE_TAGS if observed else None,
                     "mother_reason_ref": item["source_ref"], "shadow_rank": shadow.get(code),
                     "amplitude60": feature.get("amplitude60") if "amplitude60" in refs else None,
                     "t04": feature.get("t04") if "t04" in refs else None,
                     "t09": feature.get("t09") if "t09" in refs else None,
                     "cold_feature_disposition": feature_status, "unknown_fields": list(unknown_fields)})
    missed = []
    for code, item in sorted(misses.items()):
        state, _, unknown_fields = classify_feature(indexed.get(code))
        missed.append({"symbol": code, "name": item.get("name"), "source_reason_ref": item["reason_ref"],
                       "native_prior_mother_reason": item["native_mother_reason"],
                       "archive_observation": item["archive_observation"],
                       "D_prev_white_deviation_pct": item.get("D_prev_white_deviation_pct"),
                       "official_top200_rank": item.get("official_top200_rank"),
                       "in_native_active_cohort": code in active, "in_1203_mother": code in by_stock,
                       "hypothetical_cold_feature_disposition": state, "unknown_fields": list(unknown_fields),
                       "shadow_rank": shadow.get(code)})
    return {**contract.LOCKS, "schema": "v5.85.defense.comparison.v1", "mode": "SHADOW_ONLY",
            "formal_session": TARGET_SESSION, "missed_observation_session": FEATURE_DATE,
            "core_first6": core, "core_utility_or_healthcare_label_count": sum(
                row["utility_or_healthcare_label"] is True for row in core),
            "core_industry_labels_observed": sum(row["utility_or_healthcare_label"] is not None for row in core),
            "sector_proxy_scope": "Exact original industry labels only; not a valuation or issuer-level defensive classification",
            "reported_missed_count": 14, "source_confirmed_missed_count": len(missed), "missed": missed,
            "reported_missed_source": {"drive_id": V5_82_MISSED_REPORT, "observation_date": FEATURE_DATE,
                                       "raw_jys_drive_id": JYS_RAW_ID, "raw_jys_sha256": JYS_RAW_SHA256},
            "verified_native_prior_rejection_count": 0 if missed else None,
            "archived_r02_observation_counts": dict(sorted(Counter(row["archive_observation"] for row in missed).items())),
            "missed_status": "EXACT_14" if len(missed) == 14 else ("PARTIAL" if missed else "CANNOT_CONFIRM"),
            "missed_source_ref": misses_ref,
            "missed_in_shadow_count": sum(row["shadow_rank"] is not None for row in missed) if len(missed) == 14 else None,
            "shadow_status": probe["status"], "shadow_selected_count": probe["selected_count"],
            "causal_displacement": "CANNOT_CONFIRM_SEPARATE_COHORTS_AND_SESSIONS"}


def compile_signed_bundle(bundle, mother, mother_bytes, signed_rules, adjustment, features=None,
                          features_ref=None, misses=None, misses_ref=None):
    verify_frozen_features(features, features_ref)
    header = bundle["header"]
    contract.check(header.get("bundle_id") == BUNDLE_ID and header.get("D") == FEATURE_DATE and
                   header.get("target_session") == TARGET_SESSION and mother.get("trade_date") == TARGET_SESSION,
                   "Not the exact signed 12/03 bundle identity and as-of date")
    contract.check(bundle.get("formal_score_delta") == 0 and isinstance(bundle.get("shadow_probes"), dict),
                   "Frozen formal score and existing probe container required")
    contract.check(isinstance(signed_rules, tuple) and len(signed_rules) == 2 and signed_rules[1] == MORNING_SHA256
                   and contract.content_sha(signed_rules[0]) == MORNING_SHA256,
                   "Exact V5-85 signed rules SHA-256 mismatch")
    rule_raw = contract.json_bytes(contract.canonical_rule_contract(mother, signed_rules))
    rule_sha = contract.content_sha(rule_raw)
    sealed, full_a = contract.seal_bundle(bundle, mother, MOTHER_SHA256, mother_bytes, rule_raw,
                                         rule_sha, adjustment, signed_rules)
    existing_morning = sealed["header"].get("morning_rule_ref", MORNING_VERSION)
    contract.check(existing_morning == MORNING_VERSION, "Conflicting signed morning rule version")
    sealed["header"]["morning_rule_ref"] = MORNING_VERSION
    active = {row["symbol"] for row in full_a["decisions"] if row["active_cut"] or row["status"] == "SELECTED"}
    contract.check(len(active) == full_a["active_eligible"], "Original active cohort does not match its verified denominator")
    missed = missed_index(misses)
    indexed = feature_index(features, mother, bundle, active | missed.keys())
    probe = build_probe(bundle, active, indexed, features_ref)
    previous = sealed["shadow_probes"].get(PROBE_KEY, probe)
    contract.check(previous == probe, "Refuse to overwrite an existing cold shadow lane")
    sealed["shadow_probes"] = {**sealed["shadow_probes"], PROBE_KEY: probe}
    diagnostic = build_diagnostic(bundle, active, indexed, missed, probe, misses_ref)
    diagnostic["bundle_provenance"] = {"input_bundle_sha256": BUNDLE_SHA256,
                                       "output_bundle_sha256": contract.content_sha(contract.json_bytes(sealed)),
                                       "mother_sha256": MOTHER_SHA256, "signed_rule_doc_id": MORNING_DOC_ID,
                                       "signed_rule_projection_sha256": MORNING_SHA256,
                                       "rule_sha256": rule_sha, "adjustment_ref": adjustment}
    diagnostic["canonical_rule_contract"] = json.loads(rule_raw)
    diagnostic["canonical_rule_encoding"] = (
        "UTF-8 JSON, sorted keys, unescaped Unicode, comma and colon separators without spaces, one trailing LF")
    return sealed, diagnostic, rule_raw


def read_optional(path, sha, context):
    if path is None and sha is None:
        return None, None
    contract.check(path is not None and contract.matches(contract.SHA256, sha), f"{context}: exact SHA-256 required")
    document, size = contract.read_pinned(path, sha)
    return document, {"sha256": sha, "bytes": size, "source_bindings": source_bindings(document, context)}


def main():
    wall = time.perf_counter()
    parser = ArgumentParser(description=__doc__)
    for name in ("bundle", "mother", "morning-rules", "adjustment-receipt", "output", "diagnostic", "rule-contract-output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("features", "missed"):
        parser.add_argument("--" + name, type=Path)
        parser.add_argument("--" + name + "-sha256")
    args = parser.parse_args()
    bundle, _ = contract.read_pinned(args.bundle, BUNDLE_SHA256)
    mother, mother_size = contract.read_pinned(args.mother, MOTHER_SHA256)
    morning = contract.read_native_morning_rule(args.morning_rules, MORNING_SHA256)
    adjustment = contract.verified_adjustment_ref(mother, args.adjustment_receipt)
    contract.check(args.features_sha256 in (None, FEATURES_SHA256),
                   "Cold feature projection SHA-256 is not the audited 12/02 pin")
    features, features_ref = read_optional(args.features, args.features_sha256, "cold features")
    contract.check(args.missed_sha256 in (None, MISSED_PROJECTION_SHA256),
                   "Missed projection SHA-256 is not the audited 12/02 cohort pin")
    missed, missed_ref = read_optional(args.missed, args.missed_sha256, "missed cases")
    cpu = time.process_time()
    sealed, diagnostic, rule_raw = compile_signed_bundle(bundle, mother, mother_size, morning, adjustment,
                                                        features, features_ref, missed, missed_ref)
    bundle_raw = contract.json_bytes(sealed)
    diagnostic_raw = contract.json_bytes(diagnostic)
    pure_cpu_seconds = time.process_time() - cpu
    contract.check(len(bundle_raw) <= 3_000_000, "Daily bundle exceeds 3 MB")
    destinations = (args.output, args.diagnostic, args.rule_contract_output)
    output_paths = {path.resolve() for path in destinations}
    inputs = (args.bundle, args.mother, args.morning_rules, args.adjustment_receipt, args.features, args.missed)
    contract.check(len(output_paths) == len(destinations) and
                   output_paths.isdisjoint(path.resolve() for path in inputs if path is not None),
                   "Output paths must be distinct and may not replace any input")
    payloads = (bundle_raw, diagnostic_raw, rule_raw)
    for path, raw in zip(destinations, payloads):
        contract.check(not path.is_symlink() and (not path.exists() or path.read_bytes() == raw),
                       f"Refuse to replace existing bytes: {path}")
    for path, raw in zip(destinations, payloads):
        contract.write_exact(path, raw)
    probe = sealed["shadow_probes"][PROBE_KEY]
    print(json.dumps({"bundle": {"bytes": len(bundle_raw), "sha256": contract.content_sha(bundle_raw)},
                      "diagnostic": {"bytes": len(diagnostic_raw), "sha256": contract.content_sha(diagnostic_raw)},
                      "rule_contract": {"bytes": len(rule_raw), "sha256": contract.content_sha(rule_raw)},
                      "shadow_status": probe["status"], "shadow_selected": probe["selected_count"],
                      "compute_cpu_seconds": pure_cpu_seconds, "wall_seconds": time.perf_counter() - wall},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
