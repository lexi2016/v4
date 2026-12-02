"""Apply positive sort keys inside the immutable ACT088 IND shortlist."""
from math import ceil, fsum
from types import FunctionType

import numpy as np

import simulation as legacy


ARMS = ("IND-BASE", "V4.2-L2MAIN", "V4.2-HABIT", "V4.2-NEXT")


def shadow(function, **bindings):
    """Clone only the call's global scope; never mutate the inherited module."""
    scope = dict(function.__globals__, **bindings)
    return FunctionType(function.__code__, scope, function.__name__, function.__defaults__, function.__closure__)


def key_for(arm, prices, mapping, hot_l2):
    def key(order):
        d, code = order[:2]
        prefix = ()
        if arm in ("V4.2-L2MAIN", "V4.2-NEXT"):
            flags = hot_l2.get(mapping.get(code))
            mainline = flags is not None and bool(flags[d])
            prefix += (not mainline,)
        if arm in ("V4.2-HABIT", "V4.2-NEXT"):
            q = prices[code]
            touches = int(q["mature60"][d])
            supported = int(q["stabilized60"][d])
            has_yang = q["big_yang20"][d] > 0
            equipped = touches > 0 and has_yang
            prefix += (not equipped, -supported/touches if equipped else 0.0)
        return prefix + legacy.rank_key(order)
    return key


def run_arm(arm, fee, days, breadth, candidates, prices, mapping, hot_l2):
    run = legacy.run_book
    if arm != "IND-BASE":
        private_shortlist = shadow(legacy.shortlist, rank_key=key_for(arm, prices, mapping, hot_l2))
        run = shadow(legacy.run_book, shortlist=private_shortlist)
    # The original IND configuration keeps all gates, industry cap, scheduler,
    # execution proxies and fees. Only its call-local sort order can change.
    return run("V4.2-IND", fee, days, breadth, candidates, prices, mapping)


def trim_excess(result, days, bench, first):
    paired = [(d, fsum(v for _,v in rows)/len(rows) - float(bench[i]))
              for i,(d,rows) in enumerate(zip(days,result["nominal"],strict=True))
              if d >= first and rows]
    if any(not np.isfinite(v) for _,v in paired):
        raise ValueError("paired day has no exact benchmark")
    n = len(paired)
    cut = ceil(.01*n)
    removed = sorted(paired, key=lambda x:(-x[1], x[0]))[:cut]
    dropped = {d for d,_ in removed}
    retained = [v for d,v in paired if d not in dropped]
    tail = fsum(retained)/len(retained) if retained else None
    return dict(trimmed_excess_T10=tail, paired_days=n, count_removed=cut, count_retained=len(retained),
                removed=[dict(D=d, daily_excess=v) for d,v in removed])
