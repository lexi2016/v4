"""Bind the two pinned ACT-117 formula branches to bounded V4 inputs."""

import ast
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from gate_a import validate_calendar

SIGNALS_SHA256 = "ed0900dbf28c9e80f4c624bedeb9e6e30065af186c7579e3b7ba6ed3d7e2ae3c"
M1, M2 = "M1_TOW", "M2_SHORT_FIP"
LANE = "AMOUNT_150M"
FEATURE_TARGETS = {
    "daily", "ret", "on", "intra", "v20", "vr5", "tow", "m1", "newlow",
    "m1_veto", "m1_known", "r20", "positive", "negative", "identity", "cv", "m2",
}
FEATURE_OUTPUTS = ("m1", "m1_allowed", "r20", "id", "cv", "m2")
HELPERS = {"base_groups", "lag", "roll_sum", "mean", "extreme", "snap_ratio", "quantile", "rank"}


def _target(assignment):
    target = assignment.targets[0]
    return target.value.id if isinstance(target, ast.Subscript) else target.id


def _program(path):
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != SIGNALS_SHA256:
        raise RuntimeError("Pinned ACT-117 source digest mismatch")
    original = ast.parse(raw, filename=str(path))
    helpers = [node for node in original.body if isinstance(node, ast.FunctionDef) and node.name in HELPERS]
    if {helper.name for helper in helpers} != HELPERS:
        raise RuntimeError("Frozen reference helper inventory changed")
    arms = next(node for node in original.body if isinstance(node, ast.Assign) and _target(node) == "ARMS")
    features = next(node for node in original.body if isinstance(node, ast.FunctionDef) and node.name == "features")
    with_block = features.body[2]
    with_block.body = [node for node in with_block.body
                       if isinstance(node, ast.Assign) and _target(node) in FEATURE_TARGETS]
    feature_output = features.body[-1].value
    feature_output.keywords = [keyword for keyword in feature_output.keywords if keyword.arg in FEATURE_OUTPUTS]
    features.body = [*features.body[:3], features.body[-1]]

    select = next(node for node in original.body if isinstance(node, ast.FunctionDef) and node.name == "select")
    day_loop = select.body[1].body[1]
    # Preserve the frozen membership, quantile, inclusivity and ranking statements.
    day_loop.body = [*day_loop.body[:2], *day_loop.body[4:12]]
    environment = {"np": np}
    compiled = ast.Module(body=[arms, *helpers, features, select], type_ignores=[])
    exec(compile(compiled, str(path), "exec"), environment)
    receipt = {
        "source_sha256": SIGNALS_SHA256,
        "ast_feature_lines": [node.lineno for node in with_block.body],
        "ast_select_lines": [node.lineno for node in day_loop.body],
        "lane": LANE,
        "native_exact_limits": "NOT_AVAILABLE_IN_QFQ_CONSERVATIVE_UNKNOWN_ONE_PRICE_EXCLUSION",
        "reference_board_scope": "MAIN_GEM_BJ_IN_PAIRED_COMMON_POOL",
    }
    return environment, receipt


def _board(symbol):
    code, market = symbol.split(".")
    if market == "BJ":
        return 3
    if market == "SZ" and code.startswith(("300", "301")):
        return 1
    if market == "SH" and code.startswith(("688", "689")):
        return 2
    if (
        market == "SZ" and code.startswith(("000", "001", "002", "003"))
        or market == "SH" and code.startswith(("600", "601", "603", "605"))
    ):
        return 0
    return 4


def reference_memberships(
    exchange_dates, symbols, source, *, open_prices, highs, lows, closes, volumes, amounts,
    common, valid, first_observed, start,
):
    """Return M1/M2 memberships from the byte-pinned methods and a complete bounded calendar."""
    calendar, _ = validate_calendar(exchange_dates)
    symbols = tuple(symbols)
    if symbols != tuple(sorted(set(symbols))):
        raise ValueError("Symbol rows must use the frozen lexicographic order")
    shape = (len(symbols), len(calendar))
    for field in (open_prices, highs, lows, closes, volumes, amounts, common, valid):
        if field.shape != shape:
            raise ValueError("Reference source arrays must share symbol and session axes")
    if np.asarray(valid).dtype != np.bool_ or np.asarray(common).dtype != np.bool_:
        raise ValueError("Valid and common-pool masks must be explicit boolean arrays")
    if len(first_observed) != len(symbols) or not 0 <= start < len(calendar):
        raise ValueError("Supply listing first observed dates and a bounded launch date")

    first_ordinals = np.searchsorted(calendar, first_observed).astype(np.int32)
    age = np.maximum(0, np.arange(len(calendar), dtype=np.int32)[None, :] - first_ordinals[:, None] + 1)
    for day in first_observed:
        if day > calendar[-1]:
            raise ValueError("First observed date is outside the bounded calendar")
    ambiguous_flat = valid & (open_prices == highs) & (highs == lows) & (lows == closes)
    op, hi, low, cl, volume, amount = (
        np.where(valid, values, np.nan) for values in (open_prices, highs, lows, closes, volumes, amounts)
    )
    t = SimpleNamespace(
        op=op, hi=hi, low=low, cl=cl, volume=volume, amount=amount, valid=valid,
        age=age, board=np.asarray([_board(symbol) for symbol in symbols], dtype=np.int8),
        # A native limit lock requires a flat bar. Every valid flat bar whose
        # exact native limit cannot be verified is excluded by unknown_one_limit.
        locked_down=np.zeros(shape, dtype=np.bool_), unknown_one_limit=ambiguous_flat, n=len(calendar),
    )
    frozen, receipt = _program(source)
    full, domain = frozen["base_groups"](t)[LANE]
    candidate = domain & common
    plans = frozen["select"](t, frozen["features"](t), {}, {LANE: (full & common, candidate)}, start)[LANE]
    members = {
        arm: {int(d): tuple(symbols[i] for i in ids) for d, ids in plans[arm].items()}
        for arm in (M1, M2)
    }
    receipt.update({
        "first_observed_min": min(first_observed).isoformat(),
        "first_observed_max": max(first_observed).isoformat(),
        "signal_first": calendar[start].isoformat(),
        "signal_last": calendar[-1].isoformat(),
        "common_eligible_days": int(candidate[:, start:].sum()),
        "valid_common_one_price_days_excluded": int((common & ambiguous_flat)[:, start:].sum()),
        "daily_effective_counts": {
            calendar[d].isoformat(): int(candidate[:, d].sum()) for d in range(start, len(calendar))
        },
    })
    return members, receipt
