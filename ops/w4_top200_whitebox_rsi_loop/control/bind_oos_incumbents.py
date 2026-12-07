"""Prepare source-only ranks during the one authorized post-lock OOS invocation."""

import csv
from fractions import Fraction
import gzip
from pathlib import Path
import sys

from bind_is_incumbents import ARCHIVE, LIVE_RECEIPT, ROOT, W2, digest, identify, load, write


OOS = ROOT / "oos"
LOCK = ROOT / "is/full/W4_RSI_LOOP_FINAL_LOCK.json"
REVIEW = ROOT / "control/OOS_PRELOCK_REVIEW_RECEIPT.json"
PRIOR_OOS_MANIFEST = ARCHIVE / "V4_W4_PICK_TOP200_DATA_01/input_oos/inputs.json"
ANCHORS = {
    "quotes": "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868",
    "pool": "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72",
    "calendar": "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12",
}


def authorize(expected_lock_sha):
    if digest(LOCK) != expected_lock_sha:
        raise ValueError("Frozen IS lock changed")
    review = load(REVIEW)
    if review.get("approved") is not True or review.get("lock_sha256") != expected_lock_sha:
        raise ValueError("OOS independent review does not bind the current lock")
    if review.get("binding_code_sha256") != digest(Path(__file__)):
        raise ValueError("OOS binder changed after the independent review")
    inventory = {p.name: digest(p) for p in (ROOT / "research").glob("*.py")}
    if review.get("research_sources_sha256") != inventory:
        raise ValueError("Frozen OOS evaluator source changed after review")
    write(OOS / "OOS_BINDING_ATTEMPT_USED.json", {
        "status": "ATTEMPT_CLAIMED", "attempt": 1, "lock_sha256": expected_lock_sha,
        "independent_review_sha256": digest(REVIEW), "binding_code_sha256": digest(Path(__file__)),
    })


def build(expected_lock_sha):
    authorize(expected_lock_sha)
    reference = load(PRIOR_OOS_MANIFEST)
    manifest = {"files": {}, "stage1_lock": {"path": str(LOCK.resolve()), "sha256": expected_lock_sha}}
    for role, expected_hash in ANCHORS.items():
        candidate = reference["files"][role]
        path = Path(candidate["path"])
        if candidate["sha256"] != expected_hash or path.is_symlink() or path.stat().st_size != candidate["bytes"]:
            raise ValueError(f"Frozen source metadata mismatch: {role}")
        manifest[role] = str(path)
        manifest["files"][role] = candidate

    policy_path = W2 / "W2_R10_POLICY_LOCK.json"
    policy_sha = digest(policy_path)
    assert policy_sha == load(LIVE_RECEIPT)["W2_policy_sha256"]
    policy = load(policy_path)
    assert policy["alpha"] == 0.50
    assert digest(W2 / "W2_R10_CUSTODY_SOURCE_PINS.json") == policy["custody_source_pins_sha256"]
    for name in ("w2_inputs.py", "w2_book.py"):
        assert digest(W2 / name) == policy["code_sha256"][name]
    for path, pin in policy["source_code_sha256"].items():
        if Path(path).name in ("b160_engine.py", "edge_rolling.py"):
            assert digest(path) == pin

    sys.path.insert(0, str(W2))
    import numpy as np
    import w2_inputs
    from w2_book import produce_intents

    w2_inputs.SOURCE = Path(manifest["quotes"]).parent
    assert Path(manifest["pool"]).parent == Path(manifest["calendar"]).parent == w2_inputs.SOURCE
    tape = w2_inputs.load_frozen(policy)
    first = int(tape.days.searchsorted(np.datetime64("2022-01-01")))
    assert str(tape.days[first]) == "2022-01-04" and str(tape.days[-1]) == "2026-12-04"
    base_path = OOS / "INCUMBENT_PURE_RANK_TOP5_OOS.csv"
    intents_path = OOS / "INCUMBENT_W2_INTENTS_OOS.csv.gz"
    confirmed_path = OOS / "INCUMBENT_B1_CONFIRMED_REGIME_OOS.csv"
    counts = {"B1-60": 0, "OLD28_R1": 0, "OLD28_UNGATED": 0, "V4_DUALCORE": 0}
    alpha = Fraction(str(policy["alpha"]))
    with (base_path.open("x", newline="") as bf,
          gzip.open(intents_path, "xt", newline="") as it,
          confirmed_path.open("x", newline="") as cf):
        base, intents, confirmed = csv.writer(bf), csv.writer(it), csv.writer(cf)
        base.writerow(("trade_date", "arm", "ts_code", "rank"))
        intents.writerow(("trade_date", "arm", "ts_code", "rank", "leg", "holding_sessions", "weight"))
        confirmed.writerow(("trade_date", "confirmed_regime"))
        for d in range(first, len(tape.days)):
            day = str(tape.days[d])
            confirmed.writerow((day, f"R{tape.confirmed[d]}"))
            pft = tape.pft_ranked[d][:5]
            for arm, ids in (("B1-60", tape.b1_edge[d][:5]),
                             ("OLD28_R1", pft if tape.regimes[d] == 1 else pft[:0]),
                             ("OLD28_UNGATED", pft)):
                for rank, code in enumerate(tape.codes[ids], start=1):
                    base.writerow((day, arm, str(code), rank))
                    counts[arm] += 1
            layers = produce_intents(tape, "V4_DUALCORE", alpha, d, d + 1)[d]
            for leg, picks in layers.items():
                for rank, stock_id in enumerate(picks.ids, start=1):
                    intents.writerow((day, "V4_DUALCORE", str(tape.codes[stock_id]), rank,
                                      leg, 10 if leg == "B1" else 5, float(picks.weight)))
                    counts["V4_DUALCORE"] += 1
    for role, path in (("baselines", base_path), ("incumbent", intents_path), ("confirmed_regime", confirmed_path)):
        manifest[role] = str(path)
        manifest["files"][role] = identify(path)
    industry = load(ROOT / "is/STATIC_INDUSTRY_SOURCE_RECEIPT.json")["projection"]
    if identify(Path(industry["path"])) != industry:
        raise ValueError("Static industry diagnostics map changed after IS")
    manifest["industry"] = industry["path"]
    manifest["files"]["industry"] = industry
    manifest["incumbent_policy"] = {"policy_sha256": policy_sha, "alpha": float(alpha), "policy": "W2_V4_DUALCORE"}
    bound = OOS / "OOS_INPUTS_BOUND.json"
    write(bound, manifest)
    write(OOS / "INCUMBENT_OOS_SOURCE_RECEIPT.json", {
        "status": "PASS", "source_only_no_candidate_evaluation": True, "scope": "REVEALED_DEV_OOT_2022_2026",
        "records": counts, "W2_policy_sha256": policy_sha, "lock_sha256": expected_lock_sha,
        "dates": [str(tape.days[first]), str(tape.days[-1])], "FIT": 0,
        "sources": tape.trace, "outputs": [identify(q) for q in (base_path, intents_path, confirmed_path, bound)],
    })
    write(OOS / "OOS_ANALYSIS_AUTHORIZATION.json", {
        "status": "AUTHORIZED", "attempt": 1, "lock_sha256": expected_lock_sha,
        "manifest_sha256": digest(bound),
    })
    print("PASS incumbent OOS source binding", counts, flush=True)


if __name__ == "__main__":
    build(sys.argv[1])
