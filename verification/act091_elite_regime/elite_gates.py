"""Use exact ACT090 gates and vary the ranking only inside the primary tactic."""
from math import isfinite
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"act090_tie_crowding_amplitude"))
import gates as act090

legacy = act090.legacy
TIE_BASE = "TIE-BASE"
AMP_BASE = "AMP-BASE"
ELITE = "V4.2-ELITE"
REGIME = "V4.2-ELITE-REGIME"
ARMS = (TIE_BASE, AMP_BASE, ELITE, REGIME)
COLD = .20


def classify(fraction):
    if not isfinite(fraction):
        return "UNKNOWN_FALLBACK"
    return "COLD" if fraction < COLD else "NORMAL"


def regime_key(prices, breadth):
    same_tactic_habit = act090.tie_key(prices)
    def key(order):
        d, code = order[:2]
        if classify(breadth[d]) != "COLD":
            return same_tactic_habit(order)
        tactic, old_shape, old_code = legacy.rank_key(order)
        q = prices[code]
        mature = int(q["mature60"][d])
        ratio = -int(q["stabilized60"][d])/mature if mature else 0.0
        return tactic, mature==0, ratio, old_shape, old_code
    return key


def run_arm(arm, bp, days, breadth, frozen, band, prices, mapping):
    if arm == TIE_BASE:
        return act090.run_arm(act090.TIE,bp,days,breadth,frozen,prices,mapping)
    if arm == AMP_BASE:
        return act090.run_arm(act090.BAND,bp,days,breadth,band,prices,mapping)
    if arm == ELITE:
        return act090.run_arm(act090.TIE,bp,days,breadth,band,prices,mapping)
    if arm != REGIME:
        raise ValueError(f"unregistered ACT091 arm {arm}")
    private = act090.prior.shadow(legacy.shortlist,rank_key=regime_key(prices,breadth))
    run = act090.prior.shadow(legacy.run_book,shortlist=private)
    return run("V4.2-IND",bp,days,breadth,band,prices,mapping)


def fixture_tests():
    act090.require_tactics()
    breadth = np.array([.199999,.20,float("nan"),.199999])
    if [classify(x) for x in breadth] != ["COLD","NORMAL","UNKNOWN_FALLBACK","COLD"]:
        raise ValueError("market regime lower side or inclusive normal definition changed")
    def stock(big, mature, stabilized):
        return dict(big_yang20=np.full(4,big),mature60=np.full(4,mature),stabilized60=np.full(4,stabilized))
    px = {
        "600001.SH":stock(1,0,0),
        "600002.SH":stock(0,10,9),
        "600003.SH":stock(1,10,6),
        "600004.SH":stock(1,0,0),
        "600005.SH":stock(0,10,9),
        "600006.SH":stock(0,1,0),
    }
    a,b,c,d,e,f = px
    spec = [(a,1,.9),(b,2,.4),(c,2,.8),(d,2,.1),(e,2,.4),(f,2,.2)]
    order_key = regime_key(px,breadth)
    tie_habit = act090.tie_key(px)
    for day in range(4):
        batch = [(day, code, mask, shape) for code,mask,shape in spec]
        keys = [order_key(o) for o in batch]
        if [key[0] for key in keys] != [legacy.rank_key(o)[0] for o in batch]:
            raise ValueError("regime key modified inherited primary tactic")
        if classify(breadth[day]) == "COLD":
            if [o[1] for o in sorted(batch,key=order_key)] != [a,b,e,c,f,d]:
                raise ValueError("cold support/no-big/equal score or known-zero handling changed")
        elif keys != [tie_habit(o) for o in batch]:
            raise ValueError("non-cold key must equal existing TIE-HABIT including unknown fallback")
    if not (act090.amplitude_band(.022) and act090.amplitude_band(.065)
            and not act090.amplitude_band(.021999) and not act090.amplitude_band(.065001)):
        raise ValueError("ELITE amplitude endpoints moved from ACT090")
    return [
        "original primary tactic wins adverse support comparison",
        "exact .20 uses unchanged tie-HABIT",
        "below .20 prefers defined support without big-yang",
        "known zero support stays ahead of unobservable",
        "equal mature support uses inherited shape then ticker",
        "unknown breadth uses exact ordinary TIE-HABIT key",
        "exact inclusive ACT090 amplitude band",
    ]
