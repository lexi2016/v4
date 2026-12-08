"""Read-only scientific acceptance of the completed IS and one-pass OOS outputs."""

from collections import Counter
from hashlib import sha256
import json
import math
import re
import sys

from custody_v2 import IS, LOCK, OOS, OOS_AUTH, ROOT, TASK, digest, load, write
from package_v2 import COEFS, LEDGER, TABLES, phase_table, rows
from write_v2_report import BASE, SURGERY, WB, select


def same_outputs(phase, stage):
    for name, entry in stage["outputs"].items():
        path = phase / name
        if digest(path) != entry["sha256"]:
            raise ValueError(f"Result bytes changed: {phase.name}/{name}")
        if path.suffix == ".csv" and len(rows(path)[1]) != entry["rows"]:
            raise ValueError(f"Result row count changed: {phase.name}/{name}")


def performance(card):
    return tuple(float(card[key]) if card[key] else -math.inf for key in ("sharpe", "calmar", "p5"))


def gate(card, base):
    return float(card["sharpe"]) > float(base["sharpe"]) and float(card["maxdd"]) >= float(base["maxdd"]) - .03


def selected(scores, split, arms):
    base = select(scores, split, BASE)
    eligible = []
    for arm in arms:
        card = select(scores, split, arm)
        passing = gate(card, base)
        if (card["IS_gate_pass"].casefold() == "true") != passing:
            raise ValueError(f"Gate/metrics mismatch for {arm}")
        if passing:
            eligible.append(card)
    return max(eligible, key=performance)["arm"] if eligible else BASE


def validate_is():
    lock, ledger, stage = (load(p) for p in (LOCK, IS / LEDGER, IS / "STAGE_RECEIPT.json"))
    disclosure = {"task": TASK, "owner_scope": "OWNER_AUTHORIZED_PROXY_RESEARCH", "pit_certified": False,
                  "hypothesis_origin": "POST_REVEAL_EXPLORATION", "selection_data": "IS_2008_2021",
                  "diagnostic_data": "REVEALED_DEV_OOT_2022_2026", "unseen_test_claim": False,
                  "IS_2022_plus_read_bytes": 0, "IS_2022_plus_quote_bytes": 0,
                  "IS_2022_plus_parquet_footer_bytes": 0, "FIT": 24}
    for key, expected in disclosure.items():
        if lock.get(key) != expected:
            raise ValueError(f"Missing lock contract field: {key}")
    payload = {key: val for key, val in lock.items() if key != "lock_sha256"}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if sha256(canonical).hexdigest() != lock["lock_sha256"]:
        raise ValueError("Lock canonical seal invalid")
    sources = {p.name: digest(p) for p in (ROOT / "research").glob("*.py")}
    if sources != lock["code_sha256"]["local"]:
        raise ValueError("Locked evaluator changed")
    if stage["outputs"] != lock["IS_outputs"] or digest(IS / "STAGE_RECEIPT.json") != lock["IS_stage_receipt_sha256"]:
        raise ValueError("IS result receipt changed")
    same_outputs(IS, stage)
    assert ledger["ledger_entry_count"] == 34 and ledger["account_assessment_count"] == 10
    assert ledger["attempted_fits"] == ledger["executed_fits"] == ledger["converged_fits"] == ledger["FIT"] == 24
    trials = {trial["trial_id"]: trial for trial in ledger["trials"]}
    assert len(trials) == 24 and stage["FIT"] == 24
    assert Counter(row["fit_role"] for row in trials.values()) == {"CV_TRAIN": 20, "ALL_IS_REFIT": 4}
    for arm in WB:
        subset = [t for t in trials.values() if t["arm"] == arm]
        assert len(subset) == 6 and all(t["training_n"] > 0 and t["converged"] for t in subset)
    events = [json.loads(line) for line in (IS / "FIT_PROGRESS.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(events) == 72 and set(trials) == {item["trial_id"] for item in events}
    for trial_id, trial in trials.items():
        assert [e["event"] for e in events if e["trial_id"] == trial_id] == [
            "FIT_ATTEMPTED", "FIT_SOLVER_ENTERED", "FIT_FINISHED"]
        assert trial["latest_label_end"] <= "2021-12-31"
        if trial["fit_role"] == "CV_TRAIN":
            if trial["last_pre_validation_label_end"] is not None:
                assert trial["last_pre_validation_label_end"] < trial["validation_first"]
            if trial["first_post_embargo_signal"] is not None:
                assert trial["first_post_embargo_signal"] > trial["validation_last"]
            assert trial["embargo_sessions"] == trial["horizon"] + 1
    manifest = load(IS / "IS_INPUTS_FINAL.json")
    _, calendar = rows(manifest["calendar"])
    dates = [x["trade_date"] for x in calendar if "2008-01-01" <= x["trade_date"] <= "2021-12-31"]
    assert len(dates) == 3407
    blocks = ledger["validation_blocks"]
    joined = []
    for block in blocks:
        joined.extend(dates[dates.index(block["first"]):dates.index(block["last"]) + 1])
    assert len(blocks) == 5 and joined == dates
    _, cards = rows(phase_table(IS, TABLES[0]))
    rules = lock["IS_rules"]
    assert selected(cards, "IS_CV_OOF", WB) == rules["whitebox_selected"]
    assert selected(cards, "IS_2008_2021", SURGERY) == rules["surgery_selected"]
    assert select(cards, "IS_2008_2021", "S2_R1_TILT")["max_S2_max_final_weight_multiple"]
    assert float(select(cards, "IS_2008_2021", "S2_R1_TILT")["max_S2_max_final_weight_multiple"]) <= 2.
    assert {row["arm"] for row in rows(IS / COEFS)[1]} == set(WB)
    summary = {"status": "PASS", "task": TASK, "lock_sha256": digest(LOCK),
               "canonical_lock_sha256": lock["lock_sha256"], "FIT": 24, "ledger_total": 34,
               "five_fold_signal_day_coverage": len(dates), "purge_and_embargo_check": "PASS",
               "whitebox_selected": rules["whitebox_selected"], "surgery_selected": rules["surgery_selected"],
               "s1_for_combination": rules["s1_winner"], "research_sources_sha256": sources,
               "IS_profile_sha256": lock["sandbox"]["profile_sha256"], "IS_output_checks": len(stage["outputs"])}
    write(ROOT / "control/IS_SCIENTIFIC_ACCEPTANCE.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "research_sources_sha256"}))
    return summary


def validate_oos():
    prior = load(ROOT / "control/IS_SCIENTIFIC_ACCEPTANCE.json")
    custody = load(OOS_AUTH)
    attempt = load(OOS / "OOS_ANALYSIS_ATTEMPT_USED.json")
    stage = load(OOS / "STAGE_RECEIPT.json")
    assert prior["lock_sha256"] == digest(LOCK) == attempt["lock_sha256"] == custody["lock_sha256"]
    assert attempt["attempt"] == custody["attempt"] == 1
    assert attempt["manifest_sha256"] == digest(OOS / "OOS_INPUTS_FINAL.json")
    assert stage["FIT"] == 0 and stage["scored_sessions"] == 1192 and stage["unseen_test_claim"] is False
    assert stage["whitebox_selected_IS"] == prior["whitebox_selected"] and stage["surgery_selected_IS"] == prior["surgery_selected"]
    assert stage["oos_baseline_bridge_deltas"] and all(abs(delta) <= 1e-10 for delta in stage["oos_baseline_bridge_deltas"].values())
    assert not (OOS / "FIT_PROGRESS.jsonl").exists()
    same_outputs(OOS, stage)
    log = (OOS / "ONE_PASS_OOS.log").read_text(encoding="utf-8")
    assert log.count("'event': 'oos_attempt_claimed_before_payload'") == log.count("'event': 'single_oos_completed'") == 1
    _, cards = rows(phase_table(OOS, TABLES[0]))
    for cost in (60, 40):
        tilt = select(cards, "REVEALED_DEV_OOT_2022_2026", "S2_R1_TILT", cost)
        assert float(tilt["max_S2_max_final_weight_multiple"]) <= 2.
    result = {"status": "PASS", "task": TASK, "OOS_attempts": 1, "OOS_FIT": 0,
              "lock_sha256": prior["lock_sha256"], "OOS_output_checks": len(stage["outputs"]),
              "OOS_quote_bridge_deltas": stage["oos_baseline_bridge_deltas"],
              "OOS_stage_receipt_sha256": digest(OOS / "STAGE_RECEIPT.json"),
              "OOS_runtime_seconds": float(re.search(r"^\s*([0-9.]+) real", log, re.MULTILINE).group(1)),
              "OOS_peak_rss_bytes": int(re.search(r"(\d+)\s+maximum resident set size", log).group(1))}
    write(ROOT / "control/OOS_SCIENTIFIC_ACCEPTANCE.json", result)
    print(json.dumps(result))


if __name__ == "__main__":
    if sys.argv[1:] == ["is"]:
        validate_is()
    elif sys.argv[1:] == ["oos"]:
        validate_oos()
    else:
        raise ValueError("Validation requires is or oos")
