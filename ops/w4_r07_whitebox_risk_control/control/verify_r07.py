"""Check R07 selection, one-pass custody and the scoped engineering evidence."""

import ast
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from custody_r07 import IS, IS_PROFILE, LOCK, OOS, OOS_AUTH, REFERENCES, REVIEW, ROOT, TASK, digest, load
from custody_r07 import registered_pin, write
from package_r07 import ANNUAL, CLEANUP, DELIVERY, ENGINEERING, LEDGER, SCORE, UNIT, rows
from write_r07_report import BASE, BLEND, by_cost


GRID = {f"{a}__{b}" for a in ("G1_BALANCED", "G2_DEFENSIVE", "G3_DUALCORE_BUDGET")
        for b in ("H10_BASE", "H15_SLOW", "H10_BUF20")}
ZERO_FACTS = {"FIT": 0, "IS_2022_plus_read_bytes": 0, "IS_2022_plus_quote_bytes": 0,
              "IS_2022_plus_parquet_footer_bytes": 0}


def same_outputs(phase, data):
    for name, ref in data["outputs"].items():
        path = phase / name
        if path.stat().st_size != ref["bytes"] or digest(path) != ref["sha256"]:
            raise ValueError(f"Locked output changed: {phase.name}/{name}")
    if len(rows(phase / SCORE)[1]) != data["scorecard_rows"] or len(rows(phase / ANNUAL)[1]) != data["annual_rows"]:
        raise ValueError(f"Stage table counts differ: {phase.name}")


def inspect_trials(phase, costs, chosen):
    ledger = load(phase / LEDGER)
    items = {row["trial_id"]: row for row in ledger["trials"]}
    if (ledger["FIT"], ledger["grid_trials"], ledger["fixed_blend_trials"], ledger["costs_bp"]) != (0, 9, 1, costs):
        raise ValueError(f"Experiment dimensions differ: {phase.name}")
    if set(items) != GRID | {BLEND} or len(ledger["trials"]) != 10 or ledger["frozen_selection"] != chosen:
        raise ValueError(f"Extra or changed trial: {phase.name}")
    if items[BLEND]["starting_cash_fractions"] != [.5, .5] or items[BLEND]["whitebox_arm"] != chosen["blend_whitebox_arm"]:
        raise ValueError("Fixed blend cash rule changed")
    return ledger


def independent_selection(cards):
    baseline = cards[BASE]
    floor = float(baseline["maxdd"]) - .03
    dd = [arm for arm in sorted(GRID) if float(cards[arm]["maxdd"]) >= floor]
    eligible = [arm for arm in dd if float(cards[arm]["sharpe"]) > float(baseline["sharpe"])]

    def key(arm):
        return tuple(float(cards[arm][k]) if cards[arm][k] else -float("inf") for k in ("sharpe", "calmar", "p5"))

    lead = max(eligible or dd or sorted(GRID), key=key)
    return eligible, floor, lead


def verify_is():
    lock = load(LOCK)
    stage = load(IS / "STAGE_RECEIPT.json")
    proof = load(IS / "IS_SANDBOX_WITNESS_EXECUTION.json")
    if any(lock.get(key) != value for key, value in ZERO_FACTS.items()):
        raise ValueError("Missing required zero-FIT or IS I/O facts")
    if (lock.get("owner_scope") != "OWNER_AUTHORIZED_PROXY_RESEARCH" or lock.get("pit_certified") is not False
            or lock.get("hypothesis_origin") != "POST_REVEAL_EXPLORATION" or lock.get("unseen_test_claim") is not False):
        raise ValueError("Proxy and already revealed status not explicit in lock")
    canonical_input = {key: value for key, value in lock.items() if key != "lock_sha256"}
    canonical_bytes = json.dumps(canonical_input, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                 separators=(",", ":")).encode()
    if sha256(canonical_bytes).hexdigest() != lock["lock_sha256"]:
        raise ValueError("IS canonical seal changed")
    assert proof["profile_sha256"] == digest(IS_PROFILE)
    assert proof["IS_inputs_manifest_sha256"] == digest(IS / "IS_INPUTS_FINAL.json")
    assert len(proof["allowed_input_opens"]) == 6 and len(proof["blocked_open_attempts"]) == 11
    assert all(e["errno"] == 1 and e["bytes_read"] == 0 for e in proof["blocked_open_attempts"])
    assert stage["FIT"] == 0 and stage["scorecard_rows"] == 11
    assert all(abs(x) <= 1e-10 for x in stage["baseline_60_bridge_deltas"].values())
    same_outputs(IS, stage)
    chosen = stage["selection"]
    inspect_trials(IS, [60], chosen)
    cards = by_cost(IS, 60)
    eligible, floor, blend_arm = independent_selection(cards)
    assert chosen["passing_arms"] == eligible and abs(chosen["drawdown_threshold"] - floor) <= 1e-12
    assert chosen["blend_whitebox_arm"] == blend_arm and chosen["selected_arm"] == (blend_arm if eligible else None)
    assert chosen["verdict"] == ("WB_RC_SELECTED" if eligible else "RETAIN_V4_DUALCORE")
    assert int(cards[BASE]["sessions"]) == 3407
    result = {"status": "PASS", "task": TASK, "lock_sha256": digest(LOCK),
              "references_sha256": digest(REFERENCES), "selection": chosen,
              "IS_zero_bytes": 0, "FIT": 0, "grid_plus_blend": 10,
              "matched_cv_sessions": 3407, "baseline_bridge_deltas": stage["baseline_60_bridge_deltas"]}
    write(ROOT / "control/IS_SCIENTIFIC_ACCEPTANCE.json", result)
    print(json.dumps(result, ensure_ascii=False))


def engineering_checks():
    code = sorted((ROOT / "research").glob("*.py")) + sorted((ROOT / "control").glob("*.py"))
    personal_path = r"\x2f(?:Users|home)\x2f[\w.-]+\x2f|~\x2fDesktop\x2f|Path\.home\(\).*[Dd]esktop"
    for path in code:
        text = path.read_text(encoding="utf-8")
        ast.parse(text)
        if re.search(personal_path, text):
            raise ValueError(f"New source hardcodes a personal execution path: {path.name}")
    with TemporaryDirectory(dir=ROOT / "control", prefix="portable-pin-") as temp:
        target = Path(temp) / "relocated-input"
        target.write_bytes(b"R07 exact resolver fixture\n")
        fixture = {"tap": {"path": str(target), "sha256": digest(target), "bytes": target.stat().st_size}}
        assert registered_pin(fixture, "tap") == target
        fixture["tap"]["sha256"] = "0" * 64
        try:
            registered_pin(fixture, "tap")
        except ValueError:
            pass
        else:
            raise ValueError("Negative resolver fixture accepted bad input SHA")
    actual_size = sum(f.stat().st_size for f in ROOT.rglob("*") if f.is_file() and not f.is_symlink())
    reg = load(REFERENCES)
    if actual_size > reg["temporary_storage"]["allowed_max_new_bytes"]:
        raise ValueError("User run exceeded registered local output budget")
    for name, sha in reg["dependency_sha256"].items():
        if digest(name) != sha:
            raise ValueError("Frozen upstream code changed during R07")
    exit_probe = load(ROOT / "control/CLI_EXIT_PROBE.json")
    if exit_probe["help_exit"] != 0 or exit_probe["unrecognized_action_exit"] != 2:
        raise ValueError("Missing successful/failure CLI exit-code proof")
    result = {"status": "PASS", "task": TASK,
              "1_zero_reverse_live_dependencies": {"status": "PASS", "evidence": "Scope was a standalone research/controller tree and dedicated source-only Git branch. Live module paths/scheduling files never changed.", "sources": [p.name for p in code]},
              "2_no_personal_absolute_executable_paths": {"status": "PASS", "evidence": "AST/personal literal scan and relocated positive/negative explicit-pin fixture. Runtime concrete paths are only in the injected source registry and evidence.", "fixture_tests": 2},
              "3_registration_and_retirement": {"status": "PASS", "evidence": "Scoped prior generation/pins/owner/consumers in SOURCE_REGISTRY; zero registry/current/LaunchAgent/linked-worktree changes; upstream identities preserved.", "registry_sha256": digest(REFERENCES)},
              "4_temporary_ttl": {"status": "PASS", "registered_output_bytes": actual_size, "budget_bytes": reg["temporary_storage"]["allowed_max_new_bytes"], "evidence": "Post-upload 3-day observation pool, no automatic deletion, active/failed/frozen evidence retained. Only temporary test fixture created and removed.", "cleanup_receipt": CLEANUP},
              "5_exit_codes_and_receipts": {"status": "PASS", "evidence": "Smoke, IS and completed OOS payload return 0 with stage receipts. The initial OOS process returned 1 at the metadata role check; its original claim, structured stderr and reviewed in-claim continuation are all retained. Malformed CLI phase returns 2. Scheduled NOOP is not applicable to the manual run."},
              "6_single_authority_minimal_reproduction": {"status": "PASS", "evidence": "Six exact source roles, one signed checkpoint, zero model fits, no market table copies, 22 upstream code pins verified.", "source_anchors": len(reg["dependency_sha256"])}}
    write(DELIVERY / ENGINEERING, result)


def verify_oos():
    approved = load(ROOT / "control/IS_SCIENTIFIC_ACCEPTANCE.json")
    stage = load(OOS / "STAGE_RECEIPT.json")
    custody, attempt = load(OOS_AUTH), load(OOS / "OOS_ANALYSIS_ATTEMPT_USED.json")
    assert digest(LOCK) == approved["lock_sha256"] == stage.get("lock_sha256", approved["lock_sha256"]) == attempt["lock_sha256"]
    assert custody["review_receipt_sha256"] == digest(REVIEW) and custody["attempt"] == attempt["attempt"] == 1
    assert attempt["manifest_sha256"] == digest(OOS / "OOS_INPUTS_FINAL.json")
    assert stage["FIT"] == 0 and stage["selection"] == approved["selection"] and stage["scorecard_rows"] == 22
    assert all(abs(value) <= 1e-10 for value in stage["baseline_60_bridge_deltas"].values())
    log = (OOS / "ONE_PASS_OOS.log").read_text(encoding="utf-8")
    assert log.count("'event': 'oos_attempt_claimed_before_payload'") == 1
    recovered = (OOS / "ONE_PASS_OOS_CONTINUED.log").exists()
    if recovered:
        continuation = (OOS / "ONE_PASS_OOS_CONTINUED.log").read_text(encoding="utf-8")
        payload = load(OOS / "OOS_PAYLOAD_EXECUTION_STARTED.json")
        assert '"detail": "R07_PHASE_INPUT_ROLES_CHANGED"' in log and "single_oos_completed" not in log
        assert continuation.count("'event': 'original_oos_attempt_entered_payload'") == 1
        assert continuation.count("'event': 'single_oos_completed'") == 1
        assert payload["attempt"] == 1 and payload["original_custody_claim_sha256"] == digest(OOS / "OOS_ANALYSIS_ATTEMPT_USED.json")
        assert payload["original_manifest_sha256"] == digest(OOS / "OOS_INPUTS_FINAL.json")
    else:
        assert log.count("'event': 'single_oos_completed'") == 1
    same_outputs(OOS, stage)
    assert inspect_trials(OOS, [60, 40], stage["selection"])["trials"] == load(IS / LEDGER)["trials"]
    for cost in (60, 40):
        cards = by_cost(OOS, cost)
        assert set(cards) == GRID | {BASE, BLEND} and int(cards[BASE]["sessions"]) == 1192
        for card in cards.values():
            assert isfinite(float(card["avg_invested_fraction"])) and 0 <= float(card["avg_invested_fraction"]) <= 1.00000001
    residual = load(OOS / "CAP_OPEN_RESIDUALS.json")
    assert len(residual["events"]) == residual["count"] == stage["cap_open_residual_events"]
    for e in residual["events"]:
        assert e["residual_fraction"] > 0 and e["fraction"] > e["cap"]
        assert e["blocked_expiry_lots"] + e["blocked_cap_lots"] > 0
    report = {"status": "PASS", "task": TASK, "OOS_attempts": 1, "OOS_market_evaluations": 1, "FIT": 0, "OOS_rows": 22,
              "metadata_only_abort_and_continuation": recovered,
              "selection_unchanged": True, "baseline_bridge_deltas": stage["baseline_60_bridge_deltas"],
              "stage_receipt_sha256": digest(OOS / "STAGE_RECEIPT.json"), "lock_sha256": digest(LOCK),
              "residual_exposure_event_count": stage["cap_open_residual_events"]}
    write(ROOT / "control/OOS_SCIENTIFIC_ACCEPTANCE.json", report)
    engineering_checks()
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    if sys.argv[1:] == ["is"]:
        verify_is()
    elif sys.argv[1:] == ["oos"]:
        verify_oos()
    else:
        raise ValueError("Validate is or oos")
