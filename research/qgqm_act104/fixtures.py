"""ACT-104 T1–T3 tests exercising the event and risk-measure paths."""

from dataclasses import asdict, replace
import math

from h1a import (
    AUTHORIZED_SOURCE_END, DATA_UNKNOWN, SUSPENDED, TRADED,
    Session, accept_sessions, label_at, scores_at,
)

FIXTURE_CONTRACT = {
    "T1_POST_D_PERTURB": {
        "D": 67,
        "records": 81,
        "baseline": "Record 22 is a legal suspension; positive and negative fixed returns and one genuine zero.",
        "intervention": "Change close/open/low after D to finite different values, and alter later candidate sessions.",
        "checks": ["scores are valid", "downside is strictly below total volatility", "post-D close differs",
                   "candidate prefix contains an accepted D", "S60 unchanged", "RV60 unchanged",
                   "D admission prefix and previous anchor unchanged", "valid outcome changes"],
    },
    "T2_COOLDOWN_NON_EXTEND": {
        "candidate_sessions": [4, 14, 15, 18, 25, 26],
        "accepted_sessions": [4, 15, 26],
        "checks": ["all expected accepts", "a distance of 10 is rejected", "rejected date leaves the original anchor",
                   "distance 11 following an intervening rejection is admitted"],
    },
    "T3_L10_MISSING_UNKNOWN": {
        "D": 3,
        "records": 14,
        "baseline": "D+1 opens at 100 and D+10 is the minimum at 80.",
        "interventions": ["D+1 legal suspension", "internal missing session", "zero required low",
                          "legal later suspension", "window surpasses authorized data end", "flat valid lows"],
        "checks": ["baseline computes 20 percent", "confirmed D+1 suspension unknown", "internal missing unknown",
                   "invalid price unknown", "internal suspension ignored", "true source-end reported separately",
                   "true zero stays valid"],
    },
}


def evidence(name, checks, values):
    accepted = all(checks.values())
    return {"test": name, "status": "PASS" if accepted else "FAIL",
            "assertions": {key: bool(result) for key, result in checks.items()}, "evidence": values}


def t1():
    d = FIXTURE_CONTRACT["T1_POST_D_PERTURB"]["D"]
    rows = [Session(TRADED, 100 + (i // 2) + 1.5 * (i % 3), 100 + i * 0.4, 99 + i * 0.35)
            for i in range(FIXTURE_CONTRACT["T1_POST_D_PERTURB"]["records"])]
    rows[22] = Session(SUSPENDED)
    rows[50] = replace(rows[50], close=rows[49].close)
    changed = rows[:d + 1] + [Session(TRADED, 40 + i, 185 + i, 50 + i)
                               for i in range(len(rows) - d - 1)]
    cand_before = [54, 56, 67, 78]
    cand_after = [54, 56, 67, 69, 80]
    admitted_before = [row for row in accept_sessions(cand_before) if row[0] <= d]
    admitted_after = [row for row in accept_sessions(cand_after) if row[0] <= d]
    old, new = scores_at(rows, d), scores_at(changed, d)
    risk_before, risk_after = label_at(rows, d), label_at(changed, d)
    checks = {
        "defined": old.status == "VALID",
        "nontrivial": old.s60 is not None and 0.0 < old.s60 < old.rv60,
        "post_D_price_changed": rows[d + 1].close != changed[d + 1].close,
        "D_baseline_accepts": admitted_before[-1] == (d, True, 54),
        "S60_invariant": old.s60 == new.s60,
        "RV60_invariant": old.rv60 == new.rv60,
        "acceptance_invariant": admitted_before == admitted_after,
        "observably_changed_valid_L10": risk_before.status == risk_after.status == "VALID"
                                         and risk_before.l10 != risk_after.l10,
    }
    example = {"D": d, "before_scores": old._asdict(), "after_scores": new._asdict(),
               "before_acceptance": admitted_before, "after_acceptance": admitted_after,
               "before_label": risk_before._asdict(), "after_label": risk_after._asdict(),
               "D_plus_one_baseline": asdict(rows[d + 1]), "D_plus_one_intervention": asdict(changed[d + 1])}
    return evidence("T1_POST_D_PERTURB", checks, example)


def t2():
    spec = FIXTURE_CONTRACT["T2_COOLDOWN_NON_EXTEND"]
    entries = list(accept_sessions(spec["candidate_sessions"]))
    checks = {
        "acceptance_matches": [d for d, accepted, _ in entries if accepted] == spec["accepted_sessions"],
        "at_10_rejected": entries[1] == (14, False, 4),
        "reject_does_not_extend": entries[4] == (25, False, 15),
        "at_11_post_rejection_admitted": entries[-1] == (26, True, 15),
    }
    return evidence("T2_COOLDOWN_NON_EXTEND", checks, {"ledger": entries})


def t3():
    spec = FIXTURE_CONTRACT["T3_L10_MISSING_UNKNOWN"]
    d = spec["D"]
    rows = [Session(TRADED, 100, 100, 95) for _ in range(spec["records"])]
    rows[-1] = replace(rows[-1], low=80)
    baseline = label_at(rows, d)

    def intervene(i, changed):
        copy = rows[:]
        copy[i] = changed
        return label_at(copy, d)

    result = {
        "baseline": baseline,
        "D_plus_one_suspended": intervene(d + 1, Session(SUSPENDED)),
        "interior_unknown": intervene(d + 4, Session(DATA_UNKNOWN)),
        "invalid_low": intervene(d + 4, replace(rows[d + 4], low=0)),
        "later_legal_suspension": intervene(d + 4, Session(SUSPENDED)),
        "source_end": label_at(rows, d + 1),
        "valid_zero": label_at([replace(row, low=100) for row in rows], d),
    }
    checks = {
        "baseline": baseline.l10 is not None and math.isclose(baseline.l10, 0.2, abs_tol=1e-15),
        "suspended_next_day": result["D_plus_one_suspended"] == (DATA_UNKNOWN, None),
        "missing_required_bar": result["interior_unknown"] == (DATA_UNKNOWN, None),
        "invalid_required_low": result["invalid_low"] == (DATA_UNKNOWN, None),
        "legal_suspension_within_window": result["later_legal_suspension"] == baseline,
        "source_end_exclusive": result["source_end"] == (AUTHORIZED_SOURCE_END, None),
        "valid_zero_kept": result["valid_zero"] == ("VALID", 0.0),
    }
    return evidence("T3_L10_MISSING_UNKNOWN", checks, {key: value._asdict() for key, value in result.items()})


TESTS = (t1, t2, t3)
