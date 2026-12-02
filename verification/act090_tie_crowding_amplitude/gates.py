"""ACT090 policy changes, isolated from the validated ACT089 IND engine."""
from math import isfinite
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "act089_positive_ranking"))
import features as source
import ranking as prior

legacy = prior.legacy
BASE = "IND-BASE"
TIE = "V4.2-TIE-HABIT"
ANTI = "V4.2-ANTI-CROWD"
BAND = "V4.2-AMP-BAND"
ARMS = (BASE, TIE, ANTI, BAND)
TACTIC_ORDER = ("T06", "T03", "T01", "T04", "T09", "T07A")
MAX_AMPLITUDE = .065
CROWD_NUMERATOR = 2773
CROWD_DENOMINATOR = 5000


def require_tactics():
    anchored = tuple(name.split("_", 1)[0] for name in legacy.TACTICS)
    if anchored != TACTIC_ORDER or legacy.MIN_AMPLITUDE != .022 or legacy.R2_HIGH_THRESHOLD != .554590:
        raise ValueError("inherited tactic, IND floor or market gate does not match ACT090 registration")
    samples = [(0,str(i+1),1 << i,0.) for i in range(len(anchored))]
    if [legacy.rank_key(x)[0] for x in samples] != list(range(len(anchored))):
        raise ValueError("frozen tactic bit priority changed")


def tie_key(prices):
    old_habit = prior.key_for("V4.2-HABIT", prices, {}, {})
    def key(order):
        habit_unknown, neg_support, tactic, old_shape, code = old_habit(order)
        return tactic, habit_unknown, neg_support, old_shape, code
    return key


def crowded(numerator, denominator):
    return (denominator > 0) & (CROWD_DENOMINATOR*numerator >= CROWD_NUMERATOR*denominator)


def amplitude_band(v):
    return isfinite(v) and legacy.MIN_AMPLITUDE <= v <= MAX_AMPLITUDE


def prepare(candidates, prices, mapping, groups, days):
    overheated = {k: crowded(num, den) for k, (den,num) in groups.items()}
    cohorts = {BASE:candidates, TIE:candidates, ANTI:[], BAND:[]}
    evidence = []
    key = tie_key(prices)
    for d, batch in enumerate(candidates):
        anti = []
        band = []
        eligible = 0
        habit = 0
        unknown = 0
        crowd_removals = 0
        amp_removals = 0
        equal_amp = 0
        equal_crowd = 0
        for order in batch:
            code = order[1]
            q = prices[code]
            amp = q["amplitude"][d]
            base_pass = bool(amp >= legacy.MIN_AMPLITUDE)
            eligible += base_pass
            habit += base_pass and bool(q["big_yang20"][d]>0 and q["mature60"][d]>0)
            l2 = mapping.get(code)
            l2_covered = l2 in groups and bool(groups[l2][0][d] > 0)
            heat = l2_covered and bool(overheated[l2][d])
            if key(order)[0] != legacy.rank_key(order)[0]:
                raise ValueError("TIE-HABIT changed the frozen primary tactic")
            if base_pass:
                amp_removals += not amplitude_band(amp)
                unknown += not l2_covered
                crowd_removals += heat
                equal_amp += amp == MAX_AMPLITUDE
                equal_crowd += l2_covered and bool(CROWD_DENOMINATOR*groups[l2][1][d] ==
                                                  CROWD_NUMERATOR*groups[l2][0][d])
            # Leave legacy rejects in both inputs so these cases still traverse
            # the identical qualified-candidate path; only novel vetoes differ.
            if not (base_pass and heat):
                anti.append(order)
            if not base_pass or amplitude_band(amp):
                band.append(order)
        if len(anti) != len(batch)-crowd_removals or len(band) != len(batch)-amp_removals:
            raise ValueError("ablation eligibility counts do not reconcile")
        cohorts[ANTI].append(anti)
        cohorts[BAND].append(band)
        evidence.append([days[d],len(batch),eligible,habit,unknown,crowd_removals,amp_removals,
                         int(equal_crowd),int(equal_amp)])
    return cohorts, overheated, evidence


def run_arm(arm, fee, days, breadth, batch, prices, mapping):
    run = legacy.run_book
    if arm == TIE:
        private_shortlist = prior.shadow(legacy.shortlist, rank_key=tie_key(prices))
        run = prior.shadow(legacy.run_book, shortlist=private_shortlist)
    return run("V4.2-IND", fee, days, breadth, batch, prices, mapping)


def fixture_tests():
    require_tactics()

    def facts(amp, has_yang, stable, mature):
        return {
            "amplitude":np.array([amp]), "big_yang20":np.array([has_yang]),
            "stabilized60":np.array([stable]), "mature60":np.array([mature]),
        }

    px = {
        "600001.SH":facts(.022,0,0,0),
        "600002.SH":facts(.065,1,1,1),
        "600003.SH":facts(.065000001,1,1,2),
        "600004.SH":facts(.06,1,3,4),
        "600005.SH":facts(.022,0,0,0),
        "600006.SH":facts(.02,1,1,1),
        "600007.SH":facts(.033,1,1,1),
    }
    a,b,c,d,e,f,g = px
    batch = [(0,a,1,.5),(0,b,2,.3),(0,c,2,.1),(0,d,2,.8),
             (0,e,8,.2),(0,f,2,.12),(0,g,2|32,.4)]
    ties = sorted(batch,key=tie_key(px))
    if [v[1] for v in ties] != [a,f,b,g,d,c,e]:
        raise ValueError("inverted numeric score crossed tactic, or within-tactic ties changed")
    if legacy.rank_key((0,g,2|32,0))[0] != 1:
        raise ValueError("multi-tactic mask lost earliest primary priority")
    for arm in ARMS:
        key = tie_key(px) if arm == TIE else legacy.rank_key
        if [v[0] for v in map(key, sorted(batch,key=key))] != sorted(legacy.rank_key(k)[0] for k in batch):
            raise ValueError("arm rank key moved a lower tactic ahead of a higher tactic")

    breadth = {
        "HOT":(np.array([5000]),np.array([2773])),
        "COOL":(np.array([5000]),np.array([2772])),
        "UNSEEN":(np.array([0]),np.array([0])),
    }
    labels = {a:"HOT",b:"COOL",c:"UNSEEN",e:"HOT",g:"COOL"}
    cohorts, heat, evidence = prepare([batch],px,labels,breadth,[20231229])
    if not (bool(heat["HOT"][0]) and not heat["COOL"][0] and not heat["UNSEEN"][0]
            and [v[1] for v in cohorts[ANTI][0]] == [b,c,d,f,g]
            and [v[1] for v in cohorts[BAND][0]] == [a,b,d,e,f,g]
            and cohorts[BASE][0] is batch and cohorts[TIE][0] is batch):
        raise ValueError("inclusive heat/upper band, neutral missing or shared gate fixture failed")
    if not (amplitude_band(.022) and amplitude_band(.065) and not amplitude_band(float("nan"))
            and not amplitude_band(float("inf")) and not amplitude_band(.021999)
            and not amplitude_band(.065001)):
        raise ValueError("finite inclusive amplitude endpoints changed")
    if evidence[0][4:9] != [2,2,1,2,1]:
        raise ValueError("novel ablation diagnostics do not reconcile")
    return ["exact tactic tape bit order", "cross-tactic numeric inversion cannot promote",
            "equal HABIT score keeps frozen shape and code",
            "multi-tactic strongest bit preserved", "inclusive crowd exactly 2773/5000",
            "unknown and zero-denominator crowd neutral", "inclusive finite amplitude bounds",
            "unchanged BASE/TIE cohort and gate count proof"]
