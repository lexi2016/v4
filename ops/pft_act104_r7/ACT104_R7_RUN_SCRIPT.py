#!/usr/bin/env python3
"""ACT-104 R7 admission preflight. Run as python -B under the recorded Mac profile.

Stdout is one JSON receipt. Exit 2 is a completed inspection with admission
held. Exit 3 is a preflight error. The optional --key-canary proves a logical
boundary for a fixed selector key projection only. This provenance snapshot
cannot admit real scoring or identify the number of physical post-cutoff keys
decoded inside the pinned Reader.
"""

import argparse
import fcntl
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import stat
import sys

TASK_ID = "ACT-104-R7-REAL-DEV-BASELINE-AND-MARKET-RHYTHM-01"
EVIDENCE_SCOPE = "REAL_DEV_LOGICAL_CUTOFF_PRE_V4_SHARED_CHECK"
MIN_DATE = 20200117
MAX_DATE = 20251231
POST_CUTOFF_YEAR = 20260101
ROLES = ("selector", "backtest")
KEY_COLUMNS = ("ts_code", "trade_date", "market_type")
CANARY_SYMBOLS = ("600000.SH", "000001.SZ", "430047.BJ")
CANARY_A_MARKET_TYPES = ("A", "A_SHARE")
USER = Path("/Users/lexi")
SERVICE = USER / "Library/Application Support/com.lexi.v4.local"
ARCHIVE = USER / "Desktop/待删除文件夹"
READER = SERVICE / "candidates/v4-r2-20261202-act032p-stage-api-r1/app/ops/research_panel_logical.py"
READER_SHA = "b73cb6e3164b81a77620c431229f1e77184d8be18a82a2b598961a05b0637cb6"
PAIR = SERVICE / "state/storage_governance_v2/paired"
GENERATION = "ca261673ef530969364a981d768e550c688d9694d8dd3e6baf16030248a60353"
MANIFEST_SHA = "c67348b4aa8aa35e3a81ec52d6aa6df041f5d52eb29635bc39815ae8e4f6f045"
POINTER_SHA = "f46e5d32e6b1247891c4dd15eb63dddbec74ab0c00bffd4634c0bdeb87df7582"
PUBLISHER_SHA = "35b80d76ee308413392cdab32f8e5a50047f531d260b70a7b567e81554f5ebe9"
PAIR_SCHEMA = "v4.immutable_pair.v1"
ROUTER_DIR = ARCHIVE / "PFT_V4_FINALE_R3_CAUSAL_ROUTER_FREEZE_20261205"
ROUTER_PATH = ROUTER_DIR / "output/pft_v4_causal_regime_router.py"
ROUTER_SHA = "e99a97c671b2e04703aa55eb7183d312c74985d9bae0d9fc3d5f9227042b2ff0"
ROUTE_CONFIG_PATH = ROUTER_DIR / "implementation/pft_v4_causal_regime_router_config.json"
ROUTE_CONFIG_SHA = "deb9a476e58d2f7184d51c1d9fe2ac6f21cf815ab51e4dcba6aff6a697ca3376"
EVALUATOR_PATH = ARCHIVE / "ACT104_R6_EVALUATOR_P0_PATCH_01/output/ACT104_R6_pft_v4_pk_execution_evaluator.py"
EVALUATOR_SHA = "d7b98bb668e35a4c3f1f1533a848be76b63cf48d1794084443d3e263658c11c3"
ACT098_DIR = ARCHIVE / "PFT_ACT098_ULTRASHORT_T2T3T5_STOCKPICK_20261204"
ACT098_RESULT_SHA = "02d324bfe6a60031a0932e3fc0ca799e6c92b5cbf668f4b5afcae342b8705106"
ACT098_MODEL_SHA = "86b7b6061508847ade1bcfbb41ffd4902d7eb910cdb203cfc4399d495b97f9c1"
ACT100_RESULT = ARCHIVE / "PFT_ACT100_T5_ACTIVE_PLUS3_TP_20261204/output/ACT-100_RESULT.json"
ACT100_RESULT_SHA = "ea56578e9b55365f54e0b871f98a340ac0fd8a14317dc06df091961ac4c76d15"

FLAGS = {
    "FIT": 0,
    "fixed_research_fits": 0,
    "tuning_fits": 0,
    "STRICT_PIT": True,
    "RESEARCH_ONLY": True,
    "NO_GO": True,
    "P5.15": "0/0/0/0",
    "V2.1": 0,
    "SEALED_OOT_V2_TOUCH": 0,
    "orders": 0,
    "orders_sent": False,
    "production_allowed": False,
    "buy_gate_updated": False,
}
NOT_RUN = {
    "real_anchors_requested": 10,
    "real_anchors_run": 0,
    "real_prefix_invariance": "NOT_RUN",
    "R3_real_router": "NOT_RUN",
    "R6_real_evaluator": "NOT_RUN",
    "old31_real_scoring": "NOT_RUN",
    "same_D_same_pool_comparison": "NOT_RUN",
    "regime_metrics": "NOT_RUN",
    "paired_block_ci": "NOT_RUN",
    "market_rhythm_diagnostic": "NOT_RUN",
    "real_blind_cases_60": "NOT_RUN",
    "JOINT54_cross_ledger_dedup": "NOT_RUN",
    "economic_evaluation": "NOT_RUN",
    "round_10": "SEALED_UNTOUCHED",
}
PIT_FIELDS = (
    "available_at", "observed_at", "first_available_at", "observation_date",
    "exchange_session_id", "session_calendar_sha256", "eligible_pool_sha256",
    "eligibility_predicate_sha256", "is_st_at_D", "is_suspended_at_D",
    "adjustment_available_at", "adjustment_vintage_at_D", "t_cut_D",
)
RELATED_FIELDS = ("tradeable_basic", "is_st_snapshot", "up_limit", "down_limit", "raw_source_ref_sha256")


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _regular_stamp(path):
    _require(path.is_absolute() and path.resolve() == path, "NONCANONICAL_PATH")
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "NOT_UNALIASED_REGULAR_FILE")
    return {
        "device": info.st_dev, "inode": info.st_ino, "size": info.st_size,
        "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
    }


def _digest(path):
    with path.open("rb") as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _read_checked_json(path, expected_hash, code):
    stamp_before = _regular_stamp(path)
    contents = path.read_bytes()
    _require(sha256(contents).hexdigest() == expected_hash, code)
    _require(_regular_stamp(path) == stamp_before, code + "_DRIFT")
    return json.loads(contents)


def _load_pinned_reader():
    _require(_digest(READER) == READER_SHA, "READER_SHA_DRIFT")
    spec = importlib.util.spec_from_file_location("act104_r7_pinned_reader", READER)
    _require(spec is not None and spec.loader is not None, "READER_IMPORT_UNAVAILABLE")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    _require(_digest(READER) == READER_SHA, "READER_SOURCE_CHANGED")
    return reader


def _verify_pointer(manifest_path):
    current = _read_checked_json(PAIR / "current.json", POINTER_SHA, "PAIR_POINTER_SHA_DRIFT")
    expected = {"id": GENERATION, "path": str(manifest_path), "sha256": MANIFEST_SHA}
    _require(current["schema"] == PAIR_SCHEMA and current["current"] == expected, "PAIR_POINTER_DRIFT")
    _require(not (PAIR / "retired" / GENERATION).exists(), "PAIR_GENERATION_RETIRED")


def _verify_manifest(path):
    manifest = _read_checked_json(path, MANIFEST_SHA, "PAIR_MANIFEST_SHA_DRIFT")
    body = {key: value for key, value in manifest.items() if key != "id"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    _require(manifest["schema"] == PAIR_SCHEMA and manifest["id"] == GENERATION, "PAIR_MANIFEST_DRIFT")
    _require(sha256(canonical).hexdigest() == GENERATION, "PAIR_CANONICAL_DIGEST_DRIFT")
    _require(set(manifest["roles"]) == set(ROLES), "PAIR_UNEXPECTED_ROLES")
    return manifest


def _verify_publisher(manifest):
    roles = manifest["roles"]
    receipt_ref = roles["selector"]["producer_receipt"]
    _require(receipt_ref == roles["backtest"]["producer_receipt"], "PAIR_DIFFERENT_PUBLISHER")
    _require(receipt_ref["sha256"] == PUBLISHER_SHA, "PUBLISHER_RECEIPT_NOT_PINNED")
    receipt = _read_checked_json(Path(receipt_ref["path"]), PUBLISHER_SHA, "PUBLISHER_RECEIPT_SHA_DRIFT")
    identity = manifest["identity"]
    for field in ("generation_id", "input_sha256", "asof_date", "adjustment_snapshot", "market_basis"):
        _require(receipt[field] == identity[field], "PUBLISHER_IDENTITY_DRIFT:" + field)
    _require(receipt["logical_reader_sha256"] == READER_SHA, "PUBLISHER_READER_SHA_DRIFT")
    _require(
        all(receipt["candidates"][role] == roles[role]["path"]
            and receipt["candidate_sha256"][role] == roles[role]["sha256"] for role in ROLES),
        "PUBLISHER_ROLE_DESCRIPTOR_DRIFT",
    )
    return receipt


def _verify_role(reader, desc, manifest_identity):
    path = Path(desc["path"])
    _require(_regular_stamp(path) == desc["stat"], "ROLE_STAT_DRIFT")
    # Only a logical anchor descriptor is eligible for full-file hashing.
    _require(reader.is_logical(path), "ROLE_NOT_LOGICAL")
    _require(_digest(path) == desc["sha256"], "ROLE_DESCRIPTOR_SHA_DRIFT")
    schema = reader.parquet.read_schema(path)
    _require(sha256(schema.serialize().to_pybytes()).hexdigest() == desc["schema_sha256"], "ROLE_SCHEMA_SHA_DRIFT")
    schema_contract = json.loads((schema.metadata or {})[reader.META])
    _require(all(schema_contract.get(key) == value for key, value in manifest_identity.items()), "ROLE_VINTAGE_DRIFT")
    _require(schema_contract["generation_manifest_path"] == desc["producer_receipt"]["path"], "ROLE_PUBLISHER_PATH_DRIFT")
    blocks = reader.parquet.ParquetFile(path).blocks
    _require(bool(blocks), "ROLE_CLOSURE_EMPTY")
    _recheck_role(reader, desc, blocks)
    result = {
        "descriptor_sha256": desc["sha256"], "descriptor_stat_verified": True,
        "arrow_schema_sha256": desc["schema_sha256"], "column_count": len(schema),
        "closure_block_metadata_stamps_verified": len(blocks),
        "closure_payload_sha256_recomputed": False,
        "role_path": str(path),
        "key_fields": {name: str(schema.field(name).type) for name in KEY_COLUMNS if name in schema.names},
        "PIT_evidence_fields_present_from_contract_probe": [field for field in PIT_FIELDS if field in schema.names],
        "PIT_evidence_fields_absent_from_contract_probe": [field for field in PIT_FIELDS if field not in schema.names],
        "related_fields_present": [field for field in RELATED_FIELDS if field in schema.names],
    }
    return result, blocks, schema


def _recheck_role(reader, desc, blocks):
    _require(_regular_stamp(Path(desc["path"])) == desc["stat"], "ROLE_CHANGED_DURING_PREFLIGHT")
    for block in blocks:
        _require(reader.stamp(block["path"]) == block["stat"], "ROLE_CLOSURE_STAT_DRIFT")


def _verify_frozen_code():
    identities = {
        "R3_router_sha256": (ROUTER_PATH, ROUTER_SHA),
        "R3_config_sha256": (ROUTE_CONFIG_PATH, ROUTE_CONFIG_SHA),
        "R6_evaluator_sha256": (EVALUATOR_PATH, EVALUATOR_SHA),
    }
    for name, (path, digest) in identities.items():
        _require(_digest(path) == digest, "FROZEN_CODE_DRIFT:" + name)
    return {name: digest for name, (_, digest) in identities.items()}


def _old31_custody():
    result = _read_checked_json(ACT098_DIR / "output/ACT-098_RESULT.json", ACT098_RESULT_SHA, "ACT098_RESULT_SHA_DRIFT")
    model_dir = ACT098_DIR / "tmp/model"
    model = _read_checked_json(model_dir / "MODEL_RECEIPT.json", ACT098_MODEL_SHA, "OLD31_MODEL_RECEIPT_SHA_DRIFT")
    _require(result["sources"]["model_receipt_sha256"] == ACT098_MODEL_SHA, "OLD31_CUSTODY_MISMATCH")
    _require(model["task"] == "ACT-098" and len(model["features"]) == 31, "OLD31_FAMILY_MISMATCH")
    expected = {(year, pool) for year in range(2022, 2026) for pool in (0, 1)}
    relevant = [
        fold for fold in model["folds"]
        if fold["horizon"] == 5 and 2020 <= fold["year"] <= 2025
    ]
    observed = [(fold["year"], fold["pool"]) for fold in relevant]
    _require(len(observed) == len(expected) and set(observed) == expected, "OLD31_T5_FOLD_METADATA_DRIFT")
    present = 0
    for fold in relevant:
        expected_name = f'T5/dual_pool{fold["pool"]}_{fold["year"]}.npz'
        _require(fold["path"] == expected_name, "OLD31_T5_FOLD_PATH_DRIFT")
        if (model_dir / expected_name).is_file():
            present += 1
    design = _read_checked_json(ACT100_RESULT, ACT100_RESULT_SHA, "ACT100_RESULT_SHA_DRIFT")
    prior = design["design_lock"]["common_days"]
    historical = {pool: {key: prior[pool][key] for key in ("n", "first", "last", "sha256")} for pool in ("A", "B")}
    return {
        "ACT098_model_receipt_sha256": ACT098_MODEL_SHA,
        "ACT098_result_sha256": ACT098_RESULT_SHA,
        "ACT100_result_sha256": ACT100_RESULT_SHA,
        "feature_count": len(model["features"]),
        "T5_historical_fold_years": sorted({year for year, _ in observed}),
        "T5_historical_fold_paths_present": present,
        "T5_historical_fold_paths_expected": len(expected),
        "2020_2021_T5_fold_coverage": "NO_IN_CUSTODY_RECEIPT",
        "score_payloads_opened": 0,
        "prior_design_calendar_by_size_pool": historical,
        "R7_full_requested_window_score_binding": "HOLD_BLOCKER",
    }


def _key_canary(reader, selector_path, schema):
    import pyarrow as pa
    import pyarrow.compute as pc

    _require(all(name in schema.names for name in KEY_COLUMNS), "CANARY_KEY_SCHEMA_ABSENT")
    date_type = schema.field("trade_date").type
    _require(pa.types.is_string(date_type), "CANARY_SELECTOR_DATE_NOT_PINNED_STRING")
    minimum = pa.scalar(str(MIN_DATE), type=date_type)
    maximum = pa.scalar(str(MAX_DATE), type=date_type)
    returned = reader.parquet.read_table(
        selector_path,
        columns=list(KEY_COLUMNS),
        filters=[
            ("ts_code", "in", list(CANARY_SYMBOLS)),
            ("trade_date", ">=", str(MIN_DATE)),
            ("trade_date", "<=", str(MAX_DATE)),
        ],
    )
    downstream = returned.filter(pc.and_kleene(
        pc.greater_equal(returned["trade_date"], minimum),
        pc.less_equal(returned["trade_date"], maximum),
    ))
    markets = downstream["market_type"]
    a_market_types = pa.array(CANARY_A_MARKET_TYPES, type=markets.type)
    _require(markets.null_count == 0 and pc.all(pc.is_in(markets, value_set=a_market_types)).as_py() is True,
             "CANARY_UNRECOGNIZED_OR_NON_A_MARKET_LABEL")
    date_strings = downstream["trade_date"]
    canonical_dates = pc.match_substring_regex(date_strings, r"^[0-9]{8}$")
    _require(date_strings.null_count == 0 and pc.all(canonical_dates).as_py() is True,
             "CANARY_NONCANONICAL_DOWNSTREAM_DATE")
    dates = pc.cast(date_strings, pa.int32())
    counts = pc.min_max(dates).as_py()
    date_minimum, date_maximum = counts["min"], counts["max"]
    post_cutoff_year = pc.greater_equal(dates, pa.scalar(POST_CUTOFF_YEAR, type=pa.int32()))
    plus_rows = pc.sum(pc.cast(post_cutoff_year, pa.int64())).as_py() or 0
    _require(date_minimum is not None and date_minimum >= MIN_DATE, "CANARY_DOWNSTREAM_BELOW_LOWER_BOUND")
    _require(date_maximum is not None and date_maximum <= MAX_DATE, "CANARY_DOWNSTREAM_ABOVE_UPPER_BOUND")
    _require(plus_rows == 0, "CANARY_DOWNSTREAM_DATE_LEAK")
    _require(tuple(downstream.column_names) == KEY_COLUMNS, "CANARY_UNEXPECTED_PROJECTION")
    symbols = downstream["ts_code"]
    _require(
        pc.all(pc.is_in(symbols, value_set=pa.array(CANARY_SYMBOLS, type=symbols.type))).as_py() is True
        and symbols.null_count == 0,
        "CANARY_UNEXPECTED_SYMBOL",
    )
    key_counts = {
        symbol: pc.sum(pc.cast(pc.equal(symbols, symbol), pa.int64())).as_py()
        for symbol in CANARY_SYMBOLS
    }
    market_counts = {
        row["values"]: row["counts"] for row in pc.value_counts(markets).to_pylist()
    }
    return {
        "status": "PASS_LOGICAL_CUTOFF_KEYS_ONLY",
        "columns": list(KEY_COLUMNS),
        "source_reader_return_rows": returned.num_rows,
        "downstream_rows": downstream.num_rows,
        "downstream_min_date": date_minimum,
        "downstream_max_date": date_maximum,
        "downstream_2026_plus_rows": plus_rows,
        "coverage_by_requested_symbol": key_counts,
        "market_type_counts": market_counts,
        "CN_A_key_market_scope_verified": True,
        "physical_2026_plus_rows_decoded": None,
        "physical_date_pruning_proven": False,
        "numeric_market_payload_columns_requested": 0,
        "numeric_market_payload_rows_read": 0,
    }


def _base_receipt():
    return {
        "task_id": TASK_ID,
        "evidence_scope": EVIDENCE_SCOPE,
        "development_window_yyyymmdd": [MIN_DATE, MAX_DATE],
        "flags": FLAGS,
        "runnable_real_evaluation": False,
        "crown_authorized": False,
        "authority": {
            "status": "CANNOT_CONFIRM",
            "development_PIT_snapshot_vintage": None,
            "common_exchange_calendar_sha256": None,
            "CN_A_eligibility_predicate_sha256": None,
            "same_D_common_pool_sha256": None,
            "t_cut_D_rule_sha256": None,
            "execution_policy_sha256": None,
            "N_common_days": None,
        },
        "actual": {
            **NOT_RUN,
            "R3_input_rows": 0,
            "R6_input_rows": 0,
            "market_rhythm_input_rows": 0,
            "2026_plus_rows_scored_or_diagnosed": 0,
        },
    }


def _inspect(receipt, canary_requested):
    manifest_path = PAIR / "generations" / (GENERATION + ".json")
    lease = PAIR / "leases" / (GENERATION + ".lock")
    _regular_stamp(lease)
    with lease.open("rb") as handle:
        # The existing generation lease protects the read without write access.
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        _verify_pointer(manifest_path)
        manifest = _verify_manifest(manifest_path)
        publisher = _verify_publisher(manifest)
        reader = _load_pinned_reader()
        identity = manifest["identity"]
        roles = {
            role: _verify_role(reader, manifest["roles"][role], identity)
            for role in ROLES
        }
        fields = publisher["field_basis"]
        role_receipts = {role: roles[role][0] for role in ROLES}
        receipt["source_binding"] = {
            "reader_path": str(READER),
            "reader_sha256": READER_SHA,
            "paired_generation_id": GENERATION,
            "paired_generation_manifest_sha256": MANIFEST_SHA,
            "paired_pointer_sha256": POINTER_SHA,
            "publisher_generation_id": publisher["generation_id"],
            "publisher_run_id": publisher.get("run_id"),
            "publisher_run_directory": publisher.get("run_dir"),
            "publisher_receipt_sha256": PUBLISHER_SHA,
            "publisher_input_sha256": publisher["input_sha256"],
            "producer_pit_certified": publisher["pit_certified"],
            "data_vintage_yyyymmdd": identity["asof_date"],
            "A_market_basis": identity["market_basis"]["A"],
            "selected_field_basis": {
                name: fields[name] for name in sorted(fields)
                if name == "is_st_snapshot" or "limit" in name or "one_word" in name
            },
            "roles": role_receipts,
        }
        receipt["frozen_code"] = _verify_frozen_code()
        receipt["old31_custody"] = _old31_custody()
        receipt["blockers"] = {
            "DEVELOPMENT_PIT_IDENTITY": (
                "The verified publisher does not certify PIT. The active A-share anchor is QFQ as of "
                "2026-12-04; no per-D adjustment, availability, calendar or common eligibility "
                "authority is bound. The owner's ST field is legacy static context."
            ),
            "FROZEN_OLD31_FULL_WINDOW": (
                "The archived T5 custody covers folds in 2022–2025. It does not bind OOF scores "
                "for 2020–2021 or prove same-D same-pool equivalence."
            ),
            "EXECUTION_TICKETS_AND_REAL_ANCHORS": (
                "Current common cutoff, real execution timing, and ten real transition anchors are unbound."
            ),
        }
        _require(publisher["pit_certified"] is False, "PINNED_PUBLISHER_PIT_DECLARATION_DRIFT")
        receipt["key_canary"] = {"status": "NOT_RUN"}
        if canary_requested:
            receipt["key_canary"] = _key_canary(
                reader, manifest["roles"]["selector"]["path"], roles["selector"][2],
            )
        for role in ROLES:
            _recheck_role(reader, manifest["roles"][role], roles[role][1])
        _verify_pointer(manifest_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-canary", action="store_true", help="Run only the fixed, read-only key boundary canary.")
    args = parser.parse_args()
    receipt = _base_receipt()
    receipt["decision"] = "HOLD_BLOCKER"
    try:
        _inspect(receipt, args.key_canary)
    except Exception as error:
        receipt["preflight_status"] = "ERROR"
        receipt["error"] = {"type": type(error).__name__, "message": str(error)[:400]}
        exit_code = 3
    else:
        receipt["preflight_status"] = "COMPLETE_ADMISSION_BLOCKED"
        exit_code = 2
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
