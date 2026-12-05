"""Bind the ACT-127 arm to the verified ACT-126 three-comparison procedure."""

import paired_family_r5 as r5
from bull_patch import _with_dependencies
from split_patch import STRATEGY

R6_CONTROLS = r5.R5_CONTROLS
FAMILY = tuple(f"{STRATEGY}_vs_{control}" for control in R6_CONTROLS)
holm_primary = _with_dependencies(r5.holm_primary, FAMILY=FAMILY)
compare_family = _with_dependencies(
    r5.compare_family, STRATEGY=STRATEGY, FAMILY=FAMILY, holm_primary=holm_primary,
)
