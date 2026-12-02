#!/usr/bin/env python3
"""Local file contracts for the V5 research bundle, replay evidence and ledger."""

from argparse import ArgumentParser
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zoneinfo import ZoneInfo


LOCKS = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
         "orders_sent": False, "FIT": 0}
SOP_VERSION = "V1.3"
STATE_ROOT = Path.home() / "Library" / "Application Support" / "com.lexi.v5.research"
REPLAY_ROOT = STATE_ROOT / "replay_evidence"
MORNING_STAGE = "MOTHER_200_TO_FINAL_100"
FULL_A_STAGE = "FULL_A_3804_TO_MOTHER_200"
LEDGER_NAME = "V5_EVOLUTION_LEDGER.json"
LEDGER_SCHEMA = "v5.evolution.ledger.v1"
LEDGER_MAX_BYTES = 500_000
SHA256 = re.compile(r"[0-9a-f]{64}")
SYMBOL = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")
CANDIDATE_FIELDS = ("candidate_version", "baseline_version", "frozen_at", "first_valid_observation_date",
                    "replaces", "rollback_version")
PAIR_FIELDS = ("trade_date", "added_symbol", "displaced_symbol", "rule_code", "reason_ref")
CUT_OUTCOMES = {"CUT", "REJECTED", "EXCLUDED"}
KEEP_OUTCOMES = {"KEEP", "RETAINED", "SELECTED"}
UNKNOWN_OUTCOMES = {"UNKNOWN", "MISSING", "CANNOT_CONFIRM"}
OVERNIGHT_RULE_FIELDS = ("source_fields", "selection_identity", "engine", "commercial_gate",
                         "native_ordering", "technical_thresholds", "quota_targets")
FULL_A_UNKNOWN_RULES = {"MISSING", "EXCLUDE_FORMULA_MISSING", "EXCLUDE_NATIVE_RANK_MISSING"}
EVIDENCE_METADATA = {"source", "status", "symbol", "source_symbol", "rule_code", "reason_ref", "ref",
                     "sha256", "stage", "outcome"}
FULL_A_SELECTION_RULES = {"IN_CORE_8", "IN_A_COMMERCIAL_AND_PV", "IN_B_LOW_BUY_PV", "IN_C_TOP200_PULLBACK",
                          "IN_D_LAUNCH_RESONANCE", "IN_QUALIFIED_REFLOW", "IN_E_ACTIVE_NATIVE_V4_RANK"}
UNKNOWN_MARKER = re.compile(r"(?:^|[^A-Z0-9])(?:UNKNOWN|MISSING|CANNOT[_ -]CONFIRM|UNAVAILABLE|UNVERIFIED|"
                            r"UNRESOLVED|PENDING|NOT[_ -](?:AVAILABLE|RUN|OBSERVED)|NO[_ -]EVIDENCE|NULL|NONE)(?:$|[^A-Z0-9])")
MORNING_POINTER = re.compile(r"#/(exclusions|selection_decisions)/(0|[1-9][0-9]{0,7})/evidence")
LEGACY_MORNING_SHA256 = "a5847855c36cbc2562470b8110106773215d749d5e9d4ff31799e02f43d11d6a"
LEGACY_DAYTIME_DRIVE_ID = "1cm55n3k8O_68pkuccAF7dQ_TSV8jLiVp"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def concrete(value):
    return nonblank(value) and value.strip().upper() not in {"N/A", "NA"} and not UNKNOWN_MARKER.search(value.upper())


def has_concrete_evidence(value):
    if isinstance(value, dict):
        return (("status" not in value or concrete(value["status"])) and
                any(has_concrete_evidence(item) for key, item in value.items() if key not in EVIDENCE_METADATA))
    if isinstance(value, list):
        return any(has_concrete_evidence(item) for item in value)
    return type(value) in (bool, int, float) or concrete(value)


def recorded_evidence(value):
    return isinstance(value, dict) and concrete(value.get("source")) and has_concrete_evidence(value)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def content_sha(raw):
    return hashlib.sha256(raw).hexdigest()


def json_bytes(payload):
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def verify_locks(payload):
    for key, expected in LOCKS.items():
        value = payload.get(key)
        check(type(value) is type(expected) and value == expected, f"Research lock invalid: {key}")


def fsync_directory(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_exact(path, raw, *, replace=False):
    """Publish synced bytes atomically without replacing a content-addressed file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".v5-write-", delete=False) as handle:
        staging = Path(handle.name)
        try:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
            if replace:
                os.replace(staging, path)
            else:
                try:
                    os.link(staging, path)
                except FileExistsError:
                    check(not path.is_symlink() and path.read_bytes() == raw,
                          f"Immutable evidence differs: {path}")
            fsync_directory(path.parent)
        finally:
            staging.unlink(missing_ok=True)


def checked_evidence_root(root, cache_root=None):
    root = Path(root).expanduser().resolve()
    if cache_root is not None:
        cache = Path(cache_root).expanduser().resolve()
        check(root != cache and root not in cache.parents and cache not in root.parents,
              "Replay evidence and reproducible cache must be physically disjoint")
    return root


def archived_blob(root, sha):
    check(matches(SHA256, sha), "Invalid archive SHA-256")
    path = root / "sha256" / sha[:2] / (sha + ".json")
    check(path.resolve() == path, f"Replay archive path is not a regular owned path: {path}")
    return path


def archive_replay_sources(sources, origin_bindings, trade_date, root, cache_root=None):
    """Keep exact checked inputs. A source that changes after parsing aborts publication."""
    root = checked_evidence_root(root, cache_root)
    references = {}
    originals = {}
    for role, source in sorted(sources.items()):
        path = archived_blob(root, source.sha256)
        raw = Path(source.path).read_bytes()
        check(len(raw) == source.bytes and content_sha(raw) == source.sha256,
              f"{role}: source changed before archival")
        write_exact(path, raw)
        references[role] = {"path": str(path), "bytes": source.bytes, "sha256": source.sha256}
        originals[role] = {"bytes": source.bytes, "sha256": source.sha256, "original_path": source.path}
    manifest = {"schema": "v5.replay.evidence.v1", **LOCKS, "trade_date": trade_date,
                "source_files": references, "original_sources": originals,
                "origin_bindings": origin_bindings}
    raw = json_bytes(manifest)
    sha = content_sha(raw)
    manifest_path = root / "manifests" / f"{trade_date}_{sha}.json"
    check(manifest_path.resolve() == manifest_path, "Replay manifest path escapes evidence root")
    write_exact(manifest_path, raw)
    return references, {"path": str(manifest_path), "bytes": len(raw), "sha256": sha}


@contextmanager
def generated_cache(parent, evidence_root):
    """Clean only a fresh directory owned by the current process."""
    parent = Path(parent).expanduser().resolve()
    checked_evidence_root(evidence_root, parent)
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="v5-rebuild-", dir=parent) as directory:
        yield Path(directory)


def resolves_morning_evidence(decision, source, source_sha):
    reference = decision.get("reason_ref")
    if not isinstance(reference, str):
        return False
    code = decision["symbol"]
    if source_sha == LEGACY_MORNING_SHA256:
        # The original 12/02 normalized file attests the two external DAYTIME_FINAL references.
        if source.get("source_binding", {}).get("drive_id") == LEGACY_DAYTIME_DRIVE_ID:
            if reference == f"drive:{LEGACY_DAYTIME_DRIVE_ID}#omission_review/{code}":
                return any(decision == item for item in source.get("exclusions", ()))
    pointer = MORNING_POINTER.fullmatch(reference)
    if pointer is None:
        return False
    rows = source.get(pointer[1])
    index = int(pointer[2])
    if not isinstance(rows, list) or index >= len(rows) or not isinstance(rows[index], dict):
        return False
    target = rows[index]
    identity = ("symbol", "stage", "outcome", "rule_code", "reason_ref")
    return all(target.get(key) == decision.get(key) for key in identity) and recorded_evidence(target.get("evidence"))


def rejection_evidence(eligible, retained, entries, stage, source, source_sha):
    """Validate native provenance independently from the verified membership sets."""
    retained = set(retained)
    gap_ref = f"sha256:{source_sha}" if matches(SHA256, source_sha) else None
    cut = set(eligible) - retained
    check(retained <= set(eligible), f"{stage}: retained symbols outside eligible cohort")
    check(isinstance(entries, list), f"{stage}: decisions must be a list")
    confirmed = {}
    unknown = set()
    for item in entries:
        check(isinstance(item, dict), f"{stage}: decision must be an object")
        if item.get("stage") != stage:
            continue
        code = item.get("symbol")
        check(matches(SYMBOL, code) and code in eligible, f"{stage}: invalid decision symbol")
        outcome = item.get("outcome")
        outcome = outcome.upper() if isinstance(outcome, str) else None
        if outcome in CUT_OUTCOMES:
            check(code in cut, f"{stage}: rejection outside eliminated cohort: {code}")
        elif outcome in KEEP_OUTCOMES:
            check(code in retained, f"{stage}: retention outside selected cohort: {code}")
        elif outcome not in UNKNOWN_OUTCOMES:
            continue
        rule, ref = item.get("rule_code"), item.get("reason_ref")
        # An observed lack of a mapping was an explicit policy decision in the incumbent Q2 taxonomy.
        valid_rule = rule == "MISSING_US_MAPPING" or concrete(rule)
        if outcome not in UNKNOWN_OUTCOMES and valid_rule and resolves_morning_evidence(item, source, source_sha):
            confirmed.setdefault(code, set()).add((rule, ref))
        else:
            unknown.add(code)

    def rows(codes, membership, confirmed_status):
        result = []
        for code in sorted(codes):
            pairs = sorted(confirmed.get(code, ()))
            record = {"symbol": code, "membership": membership}
            if not pairs or code in unknown:
                record.update(status="UNKNOWN", rule_code="UNKNOWN", reason_ref=gap_ref,
                              native_reasons=[])
            else:
                rule, ref = pairs[0]
                record.update(status=confirmed_status, rule_code=rule, reason_ref=ref,
                              native_reasons=[{"rule_code": r, "reason_ref": f} for r, f in pairs])
            result.append(record)
        return result

    decisions = rows(cut, "CUT", "CONFIRMED_NATIVE_REJECTION")
    retained_decisions = rows(retained, "RETAINED", "CONFIRMED_NATIVE_RETENTION")
    unknown_count = sum(item["status"] == "UNKNOWN" for item in decisions)
    retained_unknown = sum(item["status"] == "UNKNOWN" for item in retained_decisions)
    return {"stage": stage, "status": "UNKNOWN" if unknown_count or retained_unknown else "COMPLETE",
            "eligible": len(eligible), "retained": len(retained), "confirmed": len(decisions) - unknown_count,
            "unknown": unknown_count, "decisions": decisions, "retained_unknown": retained_unknown,
            "retained_confirmed": len(retained_decisions) - retained_unknown, "retained_decisions": retained_decisions}


def seat_status(pool, count, target, role):
    check(count <= target, f"{role}: pool has {count} seats above its {target} cap")
    shortfall = pool.get("shortfall")
    if count == target:
        check(shortfall is None, f"{role}: full pool cannot claim a seat shortfall")
        return {"status": "FULL", "seats": count, "target": target}
    check(pool.get("status") == "PARTIAL" and isinstance(shortfall, dict) and
          type(shortfall.get("missing_seats")) is int and shortfall["missing_seats"] == target - count and
          shortfall.get("reason_type") == "HARD_VETO" and concrete(shortfall.get("rule_code")) and
          shortfall.get("reason_ref") == "#/shortfall/evidence" and recorded_evidence(shortfall.get("evidence")),
          f"{role}: short pool requires source-bound PARTIAL HARD_VETO shortfall")
    return {"status": "PARTIAL", "seats": count, "target": target, "shortfall": shortfall}


def read_pinned(path, expected):
    check(matches(SHA256, expected), f"Invalid source SHA-256: {path}")
    raw = path.read_bytes()
    check(content_sha(raw) == expected, f"Exact source SHA-256 mismatch: {path}")

    def unique_keys(pairs):
        result = dict(pairs)
        check(len(result) == len(pairs), f"Duplicate JSON keys: {path}")
        return result

    def reject_constant(value):
        raise ValueError(f"Nonfinite JSON number {value}: {path}")

    result = json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    check(isinstance(result, dict), f"Expected JSON object: {path}")
    return result, len(raw)


def canonical_rule_contract(mother, morning_rule=None):
    """Freeze declared rules, without using dates, daily outcomes or market source generations."""
    verify_locks(mother)
    selection = mother.get("selection_contract")
    rules = mother.get("rules")
    check(isinstance(selection, dict) and set(OVERNIGHT_RULE_FIELDS) <= selection.keys() and
          isinstance(rules, dict) and rules, "Native overnight rule declarations are missing")
    # These declarations mirror the native compiler's fixed eligibility, track, and reflow predicates.
    # Policy descriptions are stable except for the legacy as-of display token in MISSING.
    definitions = {code: dict(definition) for code, definition in rules.items()}
    if "MISSING" in definitions:
        description = definitions["MISSING"].get("description")
        check(nonblank(description), "Missing native missing-data policy")
        definitions["MISSING"]["description"] = re.sub(r"(?<=缺 )[0-9]{1,2}/[0-9]{1,2}(?= 接受报价)",
                                                       "<D>", description)
    predicates = {
        "eligibility_order": ["exact_target_day_no_carry", "ST_name_panel_or_taxonomy", "known_hard_risk",
                              "finite_close_volume_amount_pct", "positive_close_volume_amount", "raw_CNY_floor",
                              "positive_finite_white_and_yellow", "strong_structure_or_native_rank_present"],
        "commercial_tier_order": ["REALIZED_FULFILLMENT", "PERIOD_EARNINGS_REPORTED",
                                  "CAPACITY_COMMITTED_OR_DEAL_CLOSED", "SIGNED_OR_AWARDED"],
        "strong_structure_tracks": {
            "B_LOW_BUY_PV": {"any_flag": ["user_v1_B1", "brick_buy1_low_absorb", "brick_original_b1",
                                         "brick_oversold_shrink_turn_b"], "requires": ["low_abs_white_band", "close>=yellow"]},
            "C_TOP200_PULLBACK": {"any_flag": ["brick_pullback_shrink", "brick_pullback_white_b",
                                               "brick_pullback_super_b", "brick_pullback_yellow_b"],
                                 "requires": ["one_of_previous_three_sessions_Top200", "pullback_white_band",
                                              "pullback_return_cap_pct"]},
            "D_LAUNCH_RESONANCE": {"any_flag": ["user_v1_B2", "user_v1_B3", "user_v1_breakout",
                                                "brick_buy2_attack", "brick_resonance"],
                                  "requires": ["pct_chg>0", "launch_white_band", "white>=yellow"]},
            "A_COMMERCIAL_AND_PV": {"requires": ["verified_commercial_tier", "any_B_C_D_track"]},
            "CORE_8": {"requires": ["any_strong_structure_track"]},
        },
        "quota_deduplication_order": ["CORE_8", "A_COMMERCIAL_AND_PV", "B_LOW_BUY_PV", "C_TOP200_PULLBACK",
                                      "D_LAUNCH_RESONANCE"],
        "reflow_order": ["not_picked_strong_structure", "not_picked_active_with_native_rank"],
        "recent_rank": {"count": 200, "order": ["pct_chg_DESC", "symbol_ASC"],
                        "filter": ["finite_pct_chg", "positive_close", "positive_amount"]},
    }
    morning = {"status": "UNKNOWN_NO_AUTHENTICATED_NATIVE_MORNING_RULE_CONTRACT"}
    if morning_rule is not None:
        check(isinstance(morning_rule, tuple) and len(morning_rule) == 2, "Morning rule requires exact bytes and a pin")
        raw, sha = morning_rule
        check(isinstance(raw, bytes) and bool(raw.strip()) and matches(SHA256, sha) and content_sha(raw) == sha,
              "Native morning rule bytes absent or SHA-256 mismatch")
        morning = {"status": "BOUND_NATIVE_RULE_CONTRACT", "source_binding": {"ref": f"sha256:{sha}", "sha256": sha}}
    return {"schema": "v5.rule.contract.v1", "sop_version": SOP_VERSION, **LOCKS,
            "coverage": {"overnight": "DECLARED_NATIVE_RULES", "morning": morning["status"]},
            "overnight": {"seat_cap": 200, "declared_rules": {key: selection[key] for key in OVERNIGHT_RULE_FIELDS},
                          "native_rule_definitions": definitions, "compiler_predicates": predicates},
            "morning": {"seat_cap": 100, **morning}}


def verified_adjustment_ref(mother, receipt_path):
    """Resolve adjustment from the exact producer receipt and its identified snapshot."""
    sources = mother["sources"]
    sha = sources["producer_receipt_sha256"]
    receipt, _ = read_pinned(receipt_path, sha)
    generation = sources["generation_id"]
    check(receipt.get("generation_id") == generation and
          receipt.get("candidate_sha256", {}).get("selector") == sources["selector_sha256"] and
          str(receipt.get("target_date")).replace("-", "") == str(mother["D"]).replace("-", "") and
          mother.get("sources_health", {}).get("formula_authority_status") == "PASS_QFQ_FULL_HISTORY",
          "V4 adjustment receipt does not match the mother generation, selector and feature date")
    snapshot = receipt["adjustment_snapshot"]
    snapshot_sha = snapshot["sha256"]
    check(matches(SHA256, snapshot_sha) and nonblank(receipt.get("convention")) and
          nonblank(receipt.get("adjustment_provider_contract")), "Missing adjustment convention or snapshot pin")
    digest = hashlib.sha256()
    with Path(snapshot["path"]).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    check(digest.hexdigest() == snapshot_sha, "V4 adjustment snapshot SHA-256 mismatch")
    return {"ref": f"v4:formula-generation:{generation}#/adjustment_snapshot", "sha256": sha,
            "generation_id": generation, "pair_sha256": sources["pair_sha256"],
            "selector_sha256": sources["selector_sha256"], "adjustment_snapshot_sha256": snapshot_sha,
            "convention": receipt["convention"], "provider_contract": receipt["adjustment_provider_contract"],
            "price_basis": receipt["price_basis"], "feature_date": mother["D"],
            "pit_certified": receipt["pit_certified"]}


def full_a_decision_audit(mother):
    """Check exact native references across the registration universe and active screen."""
    verify_locks(mother)
    decisions = mother["decisions"]
    stock_rows = mother["stocks"]
    retained = {row["ts_code"]: row for row in stock_rows}
    check(len(retained) == len(stock_rows) == mother["total_count"], "Native mother seats are not unique")
    seats = seat_status(mother, len(retained), 200, "native mother")
    check(isinstance(decisions, dict) and len(decisions) == mother["sources_health"]["scope_total"] and
          retained.keys() <= decisions.keys(), "Native decisions do not cover the registration scope")
    rows = []
    active_cut_count = 0
    for code, item in sorted(decisions.items()):
        check(matches(SYMBOL, code) and isinstance(item, dict), "Invalid native decision identity")
        rule = item.get("rule_code")
        status = item.get("status")
        ref = item.get("reason_ref")
        source_bound = (nonblank(rule) and rule in mother["rules"] and
                        ref == f"#/decisions/{code}/evidence" and recorded_evidence(item.get("evidence")))
        check((status == "SELECTED") == (code in retained), f"Native decision differs from selected cohort: {code}")
        active = status == "EXCLUDED" and rule in {"EXCLUDE_CAPACITY", "EXCLUDE_NATIVE_RANK_MISSING"}
        active_cut_count += int(active)
        if status == "SELECTED":
            check(source_bound and rule in FULL_A_SELECTION_RULES and retained[code].get("rule_code") == rule and
                  retained[code].get("reason_ref") == ref, f"Selected native reason cannot be resolved: {code}")
            disposition = "SELECTED"
        elif not source_bound or status in UNKNOWN_OUTCOMES or rule in FULL_A_UNKNOWN_RULES or not concrete(rule):
            disposition = "UNKNOWN"
        elif status == "OBSOLETE":
            disposition = "VERIFIED_OBSOLETE"
        elif status == "EXCLUDED":
            disposition = "ACTIVE_CAPACITY_REJECTION" if active else "PREREQUISITE_REJECTION"
        else:
            disposition = "UNKNOWN"
        rows.append({"symbol": code, "status": disposition, "active_cut": active,
                     "rule_code": rule if source_bound else None, "reason_ref": ref if source_bound else None})
    expected_active = mother["sources_health"]["active_liquid_after_known_risk"]
    active_unaccounted = expected_active - len(retained) - active_cut_count
    check(active_unaccounted >= 0, "Native active dispositions exceed declared eligible scope")
    counts = Counter(row["status"] for row in rows)
    active_unknown = sum(row["active_cut"] and row["status"] == "UNKNOWN" for row in rows) + active_unaccounted
    return {"schema": "v5.native.full_a_decision_audit.v1", **LOCKS, "stage": FULL_A_STAGE,
            "seat_validation": seats, "registration_count": len(rows), "counts": dict(counts),
            "active_eligible": expected_active, "active_retained": len(retained),
            "active_unknown": active_unknown, "active_unaccounted": active_unaccounted,
            "active_status": "UNKNOWN" if active_unknown else "COMPLETE", "decisions": rows}


def bind_daily_header(bundle, rule_bytes, expected_rule_sha256, adjustment_ref):
    """Bind rule and adjustment lineage separately from the changing bundle payload."""
    current = bundle.get("header")
    check(isinstance(current, dict), "Bundle header must be an object")
    verify_locks(current)
    check(matches(SHA256, expected_rule_sha256) and content_sha(rule_bytes) == expected_rule_sha256,
          "Frozen rule contract SHA-256 mismatch")
    check(isinstance(adjustment_ref, dict) and nonblank(adjustment_ref.get("ref")) and
          matches(SHA256, adjustment_ref.get("sha256")), "Adjustment reference and its SHA-256 required")
    required = {"rule_sha256": expected_rule_sha256, "adjustment_ref": adjustment_ref,
                "sop_version": SOP_VERSION}
    for key, value in required.items():
        check(key not in current or current[key] == value, f"Existing daily header binding conflicts: {key}")
    return {**bundle, "header": {**current, **required}}


def seal_bundle(bundle, mother, mother_sha, mother_size, frozen_rule_bytes, rule_sha, adjustment_ref,
                morning_rule=None):
    """Seal the existing compiler's output without changing its selection or scores."""
    source = bundle["consumer_binding"]["mother_200"]
    header = bundle["header"]
    selected_rows = [dict(row, reason_ref=source["name"] + row["reason_ref"]) for row in mother["stocks"]]
    check(source["sha256"] == mother_sha and source["size_bytes"] == mother_size and
          header["D"] == mother["D"] and header["target_session"] == mother["trade_date"] and
          bundle["stocks"] == selected_rows and bundle["selection_contract"] == mother["selection_contract"],
          "Bundle does not bind the exact native mother and seat order")
    signed = [item for item in bundle["sources"] if item.get("role") == "signed_v4_formula_source"]
    mother_sources = mother["sources"]
    keys = ("pair_sha256", "selector_sha256", "producer_receipt_sha256", "generation_id")
    check(len(signed) == 1 and all(signed[0].get(key) == mother_sources.get(key) for key in keys) and
          adjustment_ref.get("sha256") == mother_sources["producer_receipt_sha256"] and
          all(adjustment_ref.get(key) == mother_sources[key] for key in keys if key != "producer_receipt_sha256"),
          "Bundle formula source, adjustment producer and mother generation differ")
    rules = json.loads(frozen_rule_bytes)
    check(frozen_rule_bytes == json_bytes(canonical_rule_contract(mother, morning_rule)),
          "Independent rule contract differs from the native rules declared by this mother")
    sealed = bind_daily_header(bundle, frozen_rule_bytes, rule_sha, adjustment_ref)
    previous_coverage = sealed["header"].get("rule_contract_coverage", rules["coverage"])
    check(previous_coverage == rules["coverage"], "Existing rule contract coverage conflicts with the frozen rules")
    sealed["header"]["rule_contract_coverage"] = rules["coverage"]
    audit = full_a_decision_audit(mother)
    audit["native_mother"] = {"sha256": mother_sha, "bytes": mother_size, "drive_id": source.get("drive_id"),
                              "name": source["name"]}
    return sealed, audit


def read_native_morning_rule(path, expected_sha):
    if path is None and expected_sha is None:
        return None
    check(path is not None and matches(SHA256, expected_sha), "Morning rule bytes require an independent SHA-256 pin")
    return path.read_bytes(), expected_sha


def canonical_date(value):
    check(nonblank(value) and date.fromisoformat(value).isoformat() == value, "Invalid observation trading date")
    return date.fromisoformat(value)


def validate_candidate(candidate):
    check(isinstance(candidate, dict) and all(nonblank(candidate.get(key)) for key in CANDIDATE_FIELDS),
          "A candidate requires all six frozen fields")
    check(set(candidate) == set(CANDIDATE_FIELDS), "Unexpected frozen candidate fields")
    timestamp = datetime.fromisoformat(candidate["frozen_at"].replace("Z", "+00:00"))
    check(timestamp.utcoffset() is not None, "Candidate freeze time must include UTC offset")
    check(candidate["candidate_version"] != candidate["baseline_version"], "Candidate version equals baseline")
    check(canonical_date(candidate["first_valid_observation_date"]) >= timestamp.astimezone(ZoneInfo("Asia/Shanghai")).date(),
          "First valid observation cannot precede the freeze date")


def validate_pair(pair, candidate):
    check(isinstance(pair, dict) and set(pair) == set(PAIR_FIELDS) and
          all(nonblank(pair.get(key)) for key in PAIR_FIELDS), "Invalid displacement pair")
    check(matches(SYMBOL, pair["added_symbol"]) and matches(SYMBOL, pair["displaced_symbol"]) and
          pair["added_symbol"] != pair["displaced_symbol"], "Displacement requires distinct canonical symbols")
    check(canonical_date(pair["trade_date"]) >= canonical_date(candidate["first_valid_observation_date"]),
          "Displacement precedes the first valid observation day")


def initial_ledger():
    return {"schema": LEDGER_SCHEMA, "sop_version": SOP_VERSION, **LOCKS, "candidates": {}}


def validate_ledger(ledger):
    verify_locks(ledger)
    check(ledger.get("schema") == LEDGER_SCHEMA and ledger.get("sop_version") == SOP_VERSION and
          isinstance(ledger.get("candidates"), dict), "Unsupported evolution ledger")
    for key, item in ledger["candidates"].items():
        check(isinstance(item, dict) and set(item) == {"frozen", "replacement_pairs"} and
              isinstance(item["replacement_pairs"], list), "Malformed ledger candidate")
        candidate = item["frozen"]
        validate_candidate(candidate)
        check(candidate["candidate_version"] == key, "Candidate version differs from ledger key")
        used = set()
        for pair in item["replacement_pairs"]:
            validate_pair(pair, candidate)
            pair_keys = {(pair["trade_date"], pair["added_symbol"]),
                         (pair["trade_date"], pair["displaced_symbol"])}
            check(not pair_keys & used, "A stock-day displacement is counted more than once")
            used.update(pair_keys)


def upsert_ledger(root=STATE_ROOT, candidate=None, pairs=()):
    """Persist a single versioned ledger; frozen fields and existing pairs cannot be rewritten."""
    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root / LEDGER_NAME
    with (root / (LEDGER_NAME + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        check(not path.is_symlink(), "Refuse a symlink ledger")
        existing = path.read_bytes() if path.exists() else None
        check(existing is None or len(existing) <= LEDGER_MAX_BYTES, "Existing ledger exceeds 500 KB")
        ledger = json.loads(existing) if existing is not None else initial_ledger()
        validate_ledger(ledger)
        check(candidate is not None or not pairs, "Displacement pairs require a frozen candidate")
        if candidate is not None:
            validate_candidate(candidate)
            version = candidate["candidate_version"]
            item = ledger["candidates"].setdefault(version, {"frozen": candidate, "replacement_pairs": []})
            check(item["frozen"] == candidate, "Frozen candidate cannot be rewritten")
            for pair in pairs:
                validate_pair(pair, candidate)
                if pair not in item["replacement_pairs"]:
                    item["replacement_pairs"].append(pair)
            item["replacement_pairs"].sort(key=lambda pair: (pair["trade_date"], pair["added_symbol"]))
        validate_ledger(ledger)
        raw = json_bytes(ledger)
        check(len(raw) <= LEDGER_MAX_BYTES, "Evolution ledger exceeds 500 KB")
        if existing != raw:
            write_exact(path, raw, replace=True)
    return {"path": str(path), "bytes": len(raw), "sha256": content_sha(raw),
            "candidates": len(ledger["candidates"])}


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    ledger = commands.add_parser("ledger", help="Initialize or append to the constant local ledger")
    ledger.add_argument("--ledger-root", type=Path, default=STATE_ROOT)
    ledger.add_argument("--candidate", type=Path, help="JSON containing the six frozen candidate fields")
    ledger.add_argument("--pairs", type=Path, help="JSON list of source-backed stock-day displacement pairs")
    emit = commands.add_parser("emit-rule-contract", help="Record the declared frozen rule contract")
    seal = commands.add_parser("seal-bundle", help="Seal the existing compiler's output and emit a decision audit")
    for command in (emit, seal):
        command.add_argument("--mother", type=Path, required=True)
        command.add_argument("--mother-sha256", required=True)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--morning-rule-ref", type=Path, help="Exact native morning rule artifact")
        command.add_argument("--morning-rule-sha256", help="Independent SHA-256 of the native morning rule artifact")
    seal.add_argument("--bundle", type=Path, required=True)
    seal.add_argument("--bundle-sha256", required=True)
    seal.add_argument("--rule-contract", type=Path, required=True)
    seal.add_argument("--rule-sha256", required=True)
    seal.add_argument("--adjustment-receipt", type=Path, required=True)
    seal.add_argument("--decision-audit", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "ledger":
        candidate = json.loads(args.candidate.read_bytes()) if args.candidate else None
        pairs = json.loads(args.pairs.read_bytes()) if args.pairs else ()
        output = upsert_ledger(args.ledger_root, candidate, pairs)
    else:
        mother, mother_size = read_pinned(args.mother, args.mother_sha256)
        morning = read_native_morning_rule(args.morning_rule_ref, args.morning_rule_sha256)
        if args.action == "emit-rule-contract":
            raw = json_bytes(canonical_rule_contract(mother, morning))
        else:
            bundle, _ = read_pinned(args.bundle, args.bundle_sha256)
            freeze_raw = args.rule_contract.read_bytes()
            adjustment = verified_adjustment_ref(mother, args.adjustment_receipt)
            sealed, audit = seal_bundle(bundle, mother, args.mother_sha256, mother_size,
                                        freeze_raw, args.rule_sha256, adjustment, morning)
            raw = json_bytes(sealed)
            check(len(raw) <= 3_000_000, "Daily bundle exceeds 3 MB")
            audit_raw = json_bytes(audit)
            outputs = (args.output, args.decision_audit)
            inputs = (args.mother, args.bundle, args.rule_contract, args.adjustment_receipt, args.morning_rule_ref)
            check(args.output.resolve() != args.decision_audit.resolve(), "Bundle and decision audit must differ")
            check({path.resolve() for path in outputs}.isdisjoint(path.resolve() for path in inputs if path is not None),
                  "Bundle or decision audit may not replace an input")
            for path, data in zip(outputs, (raw, audit_raw)):
                check(not path.is_symlink() and (not path.exists() or path.read_bytes() == data),
                      f"Refuse to replace existing bytes: {path}")
            write_exact(args.decision_audit, audit_raw)
        write_exact(args.output, raw)
        output = {"path": str(args.output.resolve()), "bytes": len(raw), "sha256": content_sha(raw)}
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
