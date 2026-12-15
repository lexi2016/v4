"""Recompute quarterly observations from physically truncated histories for the four canaries."""
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from inputs import CASES, dump, frozen, require, segment
from habits import observations, NAMES


def check(config, dev, dest):
    m = frozen.bind(config)
    frozen.snapshots(m)
    meta = pd.read_csv(dev / "profiles.csv")
    checks = []
    for code in CASES:
        hist = m.hf[code]
        for r in meta[meta.code == code].itertuples():
            raw = hist.loc[hist.date <= r.latest].copy()
            sections, jumps = m.new.split_causal_segments(raw, m.op)
            truncated = pd.concat([segment(m, part) for part in sections if len(part["dates"]) > 1])
            require(jumps == 0 and truncated.index[-1] == r.latest < r.decision, "cutoff")
            counts, values = observations(truncated.tail(504))
            np.testing.assert_array_equal(counts, [getattr(r, k + "_n") for k in NAMES])
            np.testing.assert_allclose(values, [getattr(r, k) for k in NAMES],
                                       atol=1e-12, rtol=0, equal_nan=True)
            checks.append([code, r.decision, r.latest])
    require(len(checks) == 48 and not dest.exists(), "check count or destination")
    dump(dest, dict(cases=checks, measurements=len(checks)*len(NAMES),
                    comparison="counts exact; values absolute tolerance 1e-12"))


if __name__ == "__main__":
    check(*map(Path, sys.argv[1:]))
