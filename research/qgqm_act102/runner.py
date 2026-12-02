"""Execute the original ACT-102 claim once, with no market decode before C1–C8."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import re
import resource
import sys
import time
import traceback

import numpy as np
import pyarrow

from delivery import fingerprint, securities_overview, write_four, write_json, write_ledger
from fixtures import SPEC, TESTS
from market import FIRST, LAST, build_security, canonical_ids, levels, read_observations, require, sample, signed_sources
from study import INFERENCE, PROTOCOL, diagnose, freeze, legacy_diagnostic

HERE = Path(__file__).resolve().parent
BATCH = HERE.parents[2]
C = BATCH / "controller"
D = BATCH / "contracts"
RUN = BATCH / "run"
OUT = BATCH / "deliverables"
UP = BATCH.parent / "ACT098_R2_20261201.iiEcBoAL" / "work"
CARRIER_PATH = BATCH.parent / "ACT100_QGQM_V21_20261201" / "archive" / "indicators.py"
START = time.perf_counter()
CODE = ("runner.py", "market.py", "study.py", "fixtures.py", "delivery.py")
INPUTS = {
    "SOP.txt": ("1H-k9Go3CkIIOwAlNWFrrnGBh2G5Rr7JBKKTANl4OICs", 11195, "8f7c1f24d5993191d43fce10f7a4d00aaea18683ddc2729dfbec7b427ed53c2c"),
    "CONTRACT.txt": ("1MP9AZTVTrzWsO2HYvlmJahh3Ww2qcWMCMQipvR0FWDM", 49560, "afba10baa784801831e7b5ead31bbb09c9905bb89145195f02fc0282e91a40ee"),
    "pool.json": ("1xXU3O3IDm1nSyc1sOAY1w6RIThCHDdm-", 69977, "13788df06c8b7064b828bf18c7a863b13252f70a477f75caf164967f8c8c51fb"),
    "master.json": ("1Ll781pfi0XvXXZRcYVpLmIuJKOSutrG-", 1346936, "f29685e1538bd91c935ac05846a30de692b6d344465f1d4dde1e2ae0d39381ff"),
}
LEGACY_SHA = "fabfb0a771199a3cd4804049ccbe375079a6791ee9ef76751c2e9a3c4aa3789f"
CARRIER_FINGERPRINT = (12502, "df7efbd0907f1527cac0511586daf199dba548dfa552f790bac1713188de6c66")
ALLOWED_SHA = "d1e348c916c6efc9789278b091d3c0f6105f9e6a49abdab6d8c8d2fd009e1e8c"
CONTRACT_MODIFIED = "2026-12-02T05:56:27.840Z"
ZERO_GOVERNANCE = {
    "FIT": 0, "cumulative_FIT_frozen": 291, "model_fit_calls": 0,
    "parameter_search_runs": 0, "threshold_updates": 0, "pool_redraws": 0, "seed_trials": 0,
    "RESEARCH_ONLY": True, "action_permission": "NONE", "production_allowed": False,
    "buy_gate_updated": False, "orders_sent": False, "OOS_UNLOCK_ALLOWED": False,
    "later_market_rows_decoded": 0, "PFT_V4_ZERO_CONTACT": True, "PFT_V4_contacts": 0,
    "minute_payloads_read": 0, "holdout_or_sealed_payloads_read": 0, "TACTIC_ACT080_payloads_read": 0,
    "unselected_market_rows_materialized": 0, "formal_significance_claims_allowed": False,
    "new_exam_or_OOS_application_eligibility_from_this_protocol": False,
}


def jread(p):
    return json.loads(p.read_bytes())


def local(name, value):
    write_json(RUN / name, value)


def code_module(name, path, expected_sha):
    require(fingerprint(path)["sha256"] == expected_sha, f"changed frozen module {path.name}")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def frozen_inputs(scope):
    require(scope["contract_modifiedTime"] == CONTRACT_MODIFIED, "wrong frozen modifiedTime")
    identities = {}
    for name, (file_id, size, digest) in INPUTS.items():
        f = fingerprint(D / name)
        require((size, digest) == (f["size"], f["sha256"]), f"{name} differs from frozen input fingerprint")
        identities[name] = {**f, "file_id": file_id}
    identities["SOP.txt"]["revision"] = scope["sop_revision"]
    identities["CONTRACT.txt"].update(revision=scope["contract_revision"], modifiedTime=CONTRACT_MODIFIED)
    return identities


def pool_check():
    p = jread(D / "pool.json")
    ids = p["allowed_security_ids"]
    require(ids == sorted(set(ids)), "allowed pool canonical order or uniqueness")
    require(p["allowed_pool_count"] == len(ids) == 3975, "allowed pool has wrong count")
    require(all(type(x) is str and re.fullmatch(r"[0-9]{6}\.(SH|SZ)", x) for x in ids), "allowed pool canonical IDs")
    require(p["all_intersections_zero"] is True, "signed all-intersections claim")
    require(p["contract_modified_time"] == CONTRACT_MODIFIED, "attestation has wrong contract revision")
    require(p["allowed_pool_sha256"] == ALLOWED_SHA, "wrong allowed digest claim")
    require(fingerprint(D / "pool.json")["sha256"] == INPUTS["pool.json"][2], "pool changed")
    from market import sha
    require(sha(canonical_ids(ids)) == ALLOWED_SHA, "wrong allowed content digest")
    exclusion_line = next(l for l in (D / "CONTRACT.txt").read_text().splitlines()
                          if l.startswith("旧 25 只 V2.1 控制股"))
    old = set(re.findall(r"\b[0-9]{6}\.(?:SH|SZ)\b", exclusion_line))
    require(len(old) == 25, "failed to bind exposed V2.1 control identities from contract")
    require(set(ids).isdisjoint(old | {"002865.SZ"}), "allowed pool includes an exposed symbol")
    return frozenset(ids), {
        key: p[key] for key in ("attestation_id", "allowed_pool_sha256", "allowed_pool_count",
                                "audit_level", "excluded_sets_attested", "all_intersections_zero")
    }


def carrier_module():
    receipt = jread(C / "carrier_archive.json")
    if not CARRIER_PATH.is_file() or CARRIER_PATH.is_symlink():
        return None, {"status": "UNAVAILABLE", "reason": "FROZEN_FORMULA_CARRIER_UNAVAILABLE"}
    observed = fingerprint(CARRIER_PATH)
    if (observed["size"], observed["sha256"]) != CARRIER_FINGERPRINT or CARRIER_PATH.stat().st_mode & 0o777 != 0o444:
        return None, {"status": "UNAVAILABLE", "reason": "FROZEN_FORMULA_CARRIER_UNAVAILABLE", "observed": observed}
    require(receipt["sha256"] == observed["sha256"], "controller carrier fingerprint conflict")
    return code_module("act102_white_yellow_original", CARRIER_PATH, observed["sha256"]), receipt


def source_identity():
    source = jread(C / "source_gate.json")
    require(source["status"] == "PASS", "active byte source gate unresolved")
    require(source["master_sha256"] == INPUTS["master.json"][2], "source gate wrong signed master")
    require(source["pool_sha256"] == INPUTS["pool.json"][2], "source gate wrong signed pool")
    require(tuple(source["verified"][k]["verified_inner_members"] for k in ("daily", "adj_factor", "suspend_d", "trade_cal"))
            == (1358, 1358, 1358, 6), "source gate wrong member counts")
    unit = source["amount_unit"]
    require(unit["field"] == "amount" and unit["endpoint"] == "daily", "signed amount field unbound")
    require(unit["multiplier_to_cny"] == 1_000 and unit["raw_unit"] == "thousand CNY", "signed amount unit mismatch")
    require(unit["batch"] == source["verified"]["daily"]["batch"], "signed amount unit from another daily batch")
    return source


def preseal(state, upstream):
    frozen = {
        "code": {n: fingerprint(HERE / n) for n in CODE},
        "unchanged_legacy_pipeline": fingerprint(HERE.parent / "qgqm_act100/pipeline.py"),
        "upstream": upstream,
        "fixture_contract": [{"id": cid, "name": name, "generator_and_intervention": spec} for cid, name, spec in SPEC],
        "fixture_parameters": "Exact values, target identities, intervention generators and named atom statements are bound by fixtures.py SHA-256.",
        "numpy": np.__version__, "pyarrow": pyarrow.__version__,
        "python": sys.executable, "frozen_inputs": state["frozen_inputs"],
        "opaque_source_gate_receipt": fingerprint(C / "source_gate.json"),
        "signed_amount_unit": state["source_authentication"]["amount_unit"], "carrier": state["carrier"],
        "seal_time": datetime.now().astimezone().isoformat(),
    }
    local("fixture_input_and_implementation_seal.json", frozen)
    return fingerprint(RUN / "fixture_input_and_implementation_seal.json")


def run_gates(parser, carrier, state):
    results = state["causal_fixtures"]
    for (cid, name, desc), fixture in zip(SPEC, TESTS, strict=True):
        result = {"id": cid, "fixture": name, "generator_and_intervention": desc, "atomic_assertions": []}
        results[cid] = result
        start = time.perf_counter()

        def check(atom, cond):
            result["atomic_assertions"].append({"atom": atom, "pass": bool(cond)})
            if not cond:
                raise AssertionError(atom)

        try:
            result["evidence"] = fixture(parser, carrier, check)
            require(result["atomic_assertions"], "fixture did not record any atomic checks")
            result["status"] = "PASS"
        except Exception as err:
            result.update(status="FAIL", failure=f"{type(err).__name__}: {err}", traceback=traceback.format_exc())
        result["seconds"] = time.perf_counter() - start
        local(f"{cid}_result.json", result)
        if result["status"] != "PASS":
            raise RuntimeError(f"{cid}_{name}: {result['failure']}")


def main():
    scope = jread(C / "scope.json")
    import os
    local("once_claim.json", {"PID": os.getpid(), "recorded_at": datetime.now().astimezone().isoformat(),
                              "market_state": "NOT_OPEN", "authorized_batch": "ACT-102"})
    state = {
        "task": "ACT-102", "protocol_mode": PROTOCOL, "inference_status": INFERENCE,
        "status": "FAIL_CLOSED", "execution_status": "FAIL_CLOSED", "failure": None,
        "governance": dict(ZERO_GOVERNANCE), "stage_log": [], "causal_fixtures": {},
        "market_first_run_completed": False, "pool": None, "fixture_pass_count": 0,
        "resources": scope.get("resources"), "source_decoding_scope": (
            "Only 2018-06-01 market identities for eligibility, then only selected identifiers are materialized as "
            "Python price/factor/amount/halt rows. Parquet may decompress shared encoded pages under exact approved "
            "member filters. The signed ACT-083 common calendar is used directly with all trade_cal members byte-verified."
        ), "carrier": {"status": "UNAVAILABLE", "verification": "NOT_RUN"},
    }
    pure = 0.0
    portraits = ([], {}, [], {})
    projection_counts = Counter()
    stage = "FROZEN_INPUT_AND_SOURCE_AUTHENTICATION"
    try:
        state["frozen_inputs"] = frozen_inputs(scope)
        carrier, state["carrier"] = carrier_module()
        state["source_authentication"] = source = source_identity()
        upstream = jread(C / "upstream_identity.json")["real_file_hash_matches"]
        parser = code_module("act102_frozen_geometry", UP / "parser.py", upstream["parser.py"])
        ingress = code_module("act102_frozen_ingress", UP / "ingress.py", upstream["ingress.py"])
        legacy = code_module("act102_old_graph_only", HERE.parent / "qgqm_act100/pipeline.py", LEGACY_SHA)
        allowed, state["attestation"] = pool_check()
        state["stage_log"].append(stage)
        stage = "C1_C8_ATOMIC_HARD_GATE"
        state["preseal"] = preseal(state, upstream)
        pure_started = time.perf_counter()
        try:
            run_gates(parser, carrier, state)
        finally:
            pure += time.perf_counter() - pure_started
        state["stage_log"].append(stage)
        stage = "OPEN_SIGNED_MEMBERS_AFTER_GATE"
        calendar, payloads, audit = signed_sources(ingress, jread(D / "master.json"), source, state["causal_fixtures"])
        state["market_source_recheck"] = audit
        state["stage_log"].append(stage)
        stage = "SINGLE_ELIGIBLE_POOL_LOCK_AND_DETERMINISTIC_DRAW"
        state["pool"] = sample(payloads, allowed, ALLOWED_SHA, local)
        require(state["pool"]["status"] == "POOL_FROZEN", "POOL_INSUFFICIENT")
        selected = state["pool"]["selected_ids"]
        local("market_execution_claim.json", {
            "preseal_sha256": state["preseal"]["sha256"], "approved_dates": [FIRST, LAST],
            "selected_pool_sha256": state["pool"]["selected_pool_sha256"], "universe": selected,
        })
        state["stage_log"].append(stage)
        stage = "SELECTED_DAILY_INPUT_PROJECTION"
        bars, amounts = read_observations(parser, calendar, payloads, selected, projection_counts)
        del payloads
        state["stage_log"].append(stage)
        stage = "ONCE_V22_RESEARCH"
        pure_started = time.perf_counter()
        try:
            all_episodes, all_events = [], []
            observed, pivots, level_rows = {}, {}, {}
            for security in selected:
                series = bars.pop(security)
                aux = levels(parser, carrier, security, series, amounts.pop(security))
                level_rows[security] = aux
                observed[security] = dict(Counter(b.status for b in series))
                ep, tape, pivots[security] = build_security(parser, calendar, series, aux, security)
                all_episodes.extend(ep)
                all_events.extend(tape)
            d_ledger = freeze(all_episodes, selected, level_rows)
            state["diagnostics"], scores = diagnose(all_episodes, d_ledger, selected)
            state["legacy_transitive_component_diagnostics"] = legacy_diagnostic(all_episodes, legacy.Graph)
            cards = securities_overview(selected, all_episodes, d_ledger, scores, all_events, observed, pivots)
        finally:
            pure += time.perf_counter() - pure_started
        state["stage_log"].append(stage)
        stage = "SEAL_RESEARCH_LEDGER"
        write_ledger(RUN, all_episodes, d_ledger, scores, all_events)
        state["ledger_archive"] = fingerprint(RUN / "frozen_causal_ledger_and_scores.jsonl.gz")
        state["market_first_run_completed"] = True
        state["status"] = state["execution_status"] = PROTOCOL
        state["stage_log"].append(stage)
        portraits = all_episodes, d_ledger, all_events, cards
    except Exception as err:
        state["failure"] = {"stage": stage, "error": str(err), "type": type(err).__name__}
        local("failure.json", {**state["failure"], "traceback": traceback.format_exc()})
    state["fixture_pass_count"] = sum(v["status"] == "PASS" for v in state["causal_fixtures"].values())
    for cid, name, desc in SPEC:
        state["causal_fixtures"].setdefault(cid, {"id": cid, "fixture": name, "generator_and_intervention": desc,
                                                "status": "NOT_RUN", "atomic_assertions": []})
    gate_rss = state.get("source_authentication", {}).get("peak_rss_bytes", 0)
    runner_peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    state["timing"] = {
        "wall_seconds_to_local_receipt": time.time() - scope["local_start_epoch"],
        "wall_seconds_scope": "Local dispatch start to final CSV verification and immediately before sealing JSON/MD.",
        "runner_wall_seconds": time.perf_counter() - START,
        "pure_compute_seconds": pure,
        "pure_compute_scope": "C1–C8 synthetic calculations and one episode/reference/evaluation run, excluding source projection and delivery.",
        "numpy": np.__version__, "pyarrow": pyarrow.__version__, "timezone": "Asia/Shanghai",
        "peak_RSS_MB": max(gate_rss, runner_peak) / 1e6, "source_auth_peak_RSS_MB": gate_rss / 1e6,
        "runner_peak_RSS_MB": runner_peak / 1e6,
        "opaque_source_gate_wall_seconds": state.get("source_authentication", {}).get("opaque_validation_wall_seconds"),
    }
    state["source_projection_application_rows"] = dict(projection_counts)
    state["source_anchor_rows_decoded"] = 0
    state["source_old_25_rows_decoded"] = 0
    state["cleanup"] = {"temporary_cache_files": 0, "temporary_cache_bytes": 0, "cache_root": None,
                        "opaque_and_market_buffers": "In-memory only. Released at exit. Sealed evidence and artifacts retained."}
    state["timing_local_dispatch_epoch"] = scope["local_start_epoch"]
    manifest = write_four(OUT, RUN, state, portraits)
    print(json.dumps({"status": state["status"], "passed": state["fixture_pass_count"], "failure": state["failure"],
                      "selected": state["pool"]["selected_count"] if state["pool"] else 0,
                      "E_V22": state.get("diagnostics", {}).get("E_V22"),
                      "deliverables": {key: value["size"] for key, value in manifest.items()}}, ensure_ascii=False))
    return 0 if state["status"] == PROTOCOL else 1


if __name__ == "__main__":
    raise SystemExit(main())
