"""ACT-128 qliq25 gate over the pinned V1.3 routes, ranks, and execution."""

from fractions import Fraction
from inspect import getsource, getsourcefile
from types import SimpleNamespace

import bull_patch as v12
import rules_rev1 as v11
import split_patch as v13

STRATEGY = "PK_TC_V1_4_QLIQ25"
DIAGNOSTIC = "BASE_QLIQ25_EW"
ANCHOR = v13.ANCHOR
AMOUNT_FLOOR = 30_000_000
POOL_RANK_FLOOR = Fraction(1, 4)


def qliq25(features):
    """Rank the full valid finite amount section first, then apply both gates."""
    amounts = {
        symbol: row["amt20"]
        for symbol, row in features.items()
        if row["market_fact_valid"] and v11.finite(row.get("amt20"))
    }
    ranks = v11.finite_rank(amounts)
    return {
        symbol: features[symbol]
        for symbol, amount in amounts.items()
        if ranks[symbol] >= POOL_RANK_FLOOR and amount >= AMOUNT_FLOOR
    }


def _with_expression(frozen, old, new, **dependencies):
    """Change a single known expression in a verified, frozen local function."""
    source = getsource(frozen)
    if source.count(old) != 1:
        raise RuntimeError(f"Unexpected frozen source for {frozen.__name__}")
    namespace = {**frozen.__globals__, **dependencies}
    patched = compile(source.replace(old, new, 1), getsourcefile(frozen), "exec")
    exec(patched, namespace)
    return namespace[frozen.__name__]


# T1/T2 assembly repeats the old numeric floor on already prefiltered rows.
_assemble = _with_expression(
    v11.assemble, 'x["amt20"]>=150_000_000', 'x["amt20"]>=AMOUNT_FLOOR',
    AMOUNT_FLOOR=AMOUNT_FLOOR,
)

_FROZEN_LIQUID_ASSIGNMENT = (
    'liquid={symbol:row for symbol,row in features.items() if row["market_fact_valid"] and\n'
    '            finite(row.get("amt20")) and row["amt20"]>=AMOUNT_MIN}'
)
_select_base = _with_expression(
    v11.select_at_close,
    _FROZEN_LIQUID_ASSIGNMENT,
    "liquid=qliq25(features)",
    qliq25=qliq25,
    assemble=_assemble,
)
_select_r4 = v12._with_dependencies(
    _select_base, cross_section=v13._r4_cross_section, t12_scores=v13._r4_t12_scores,
)
_select_r5 = v12._with_dependencies(
    _select_base, cross_section=v12.cross_section, t12_scores=v12.t12_scores,
)
select_at_close = v12._with_dependencies(
    v13.select_at_close,
    v11=SimpleNamespace(
        bounded_rows=v11.bounded_rows, market_route=v11.market_route, select_at_close=_select_base,
    ),
    v12=SimpleNamespace(select_at_close=_select_r5),
    _select_r4=_select_r4,
)
prove_anchor = v12._with_dependencies(
    v13.prove_anchor,
    _prove_anchor=v12._with_dependencies(v13._prove_anchor, select_at_close=select_at_close),
)
_evaluate_day = _with_expression(
    v13.evaluate_day,
    '_amount_only_members(selector["features"])',
    'selector["U_liq"]',
    select_at_close=select_at_close,
    STRATEGY=STRATEGY,
    DIAGNOSTIC=DIAGNOSTIC,
)


def evaluate_day(sessions, ordinal, common_pool, feature_rows, market_row, execution_bar):
    """Use identical selected and diagnostic liquidity eligibility and one shared referee tape."""
    result = _evaluate_day(sessions, ordinal, common_pool, feature_rows, market_row, execution_bar)
    result["pool_capacity"] = result["arms"][DIAGNOSTIC]["member_count"]
    return result
