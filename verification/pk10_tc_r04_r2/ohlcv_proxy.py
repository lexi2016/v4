"""ACT-125-R2 OHLCV ticket adapter for the unchanged PK10 referee."""

from datetime import date
from decimal import Decimal
from math import inf, isfinite, nextafter
from numbers import Real
from typing import NamedTuple

TICKET_BASIS = "OHLCV_DERIVED_PROXY_USER_AUTHORIZED_20261206"
CUTOFF = date(2024, 12, 31)
CHINEXT_REFORM = date(2020, 8, 24)
PROXY_CAP = Decimal("0.048")
TOLERANCE = Decimal("0.005")


class Quote(NamedTuple):
    open: float
    high: float
    low: float
    close: float
    volume: float


def board_limit(symbol, session, *, allow_paired_unmapped=False):
    """Return an explicit nominal band, or None for a certified unmapped A-share."""
    code, separator, market = symbol.partition(".")
    if separator and len(code) == 6 and code.isascii() and code.isdigit():
        if market == "BJ":
            return Decimal("0.30")
        if market == "SZ" and code.startswith(("300", "301")):
            return Decimal("0.20" if session >= CHINEXT_REFORM else "0.10")
        if market == "SZ" and code.startswith(("000", "001", "002", "003")):
            return Decimal("0.10")
        if market == "SH" and code.startswith(("600", "601", "603", "605")):
            return Decimal("0.10")
        if allow_paired_unmapped and (
            market == "SH" and code.startswith("60") or market == "SZ" and code.startswith(("00", "30"))
        ):
            return None
    raise ValueError(f"Unsupported common-pool symbol {symbol!r}")


def _finite_number(value):
    return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)


def _quote_problem(quote):
    if quote is None:
        return "MARKET_ROW_MISSING"
    if not _finite_number(quote.volume):
        return "VOLUME_INVALID"
    if quote.volume <= 0:
        return "ZERO_OR_NEGATIVE_VOLUME"
    o, h, l, c = quote[:4]
    if not all(_finite_number(value) for value in (o, h, l, c)):
        return "OHLC_INVALID"
    if not 0 < l <= min(o, c) <= max(o, c) <= h:
        return "OHLC_INVALID"
    return None


def _blocked(reason):
    return {"status": "KNOWN_UNFILLABLE", "reason": reason, "verified": True}


def _comparison(open_price, prev_close, threshold):
    # Compare prices with widened decimal thresholds to retain exact inclusivity.
    current, prior = Decimal(str(open_price)), Decimal(str(prev_close))
    return current >= prior * (1 + threshold), current <= prior * (1 - threshold)


def proxy_bar(symbol, session, quote, prev_close, *, allow_paired_unmapped=False):
    """Adapt a single bounded execution observation without changing rules or prices.

    The frozen referee's SUSPENDED enum transports proxy non-observation and
    zero-volume blocks. The proxy reason identifies that evidence separately.
    A flat bar with no comparable previous close is unresolved on both sides.
    """
    if type(session) is not date or session > CUTOFF:
        raise ValueError("Execution observations must use an in-window date")
    limit = board_limit(symbol, session, allow_paired_unmapped=allow_paired_unmapped)
    # The authorized 10/20/30% nominal bands all yield the same 4.8% threshold.
    threshold = PROXY_CAP if limit is None else min(limit - TOLERANCE, PROXY_CAP)
    metadata = {
        "ticket_basis": TICKET_BASIS,
        "nominal_limit": str(limit) if limit is not None else None,
        "nominal_limit_status": "FROZEN_BOARD_RULE" if limit is not None else "UNRESOLVED_CERTIFIED_PAIRED_A",
        "proxy_threshold": str(threshold),
    }
    problem = _quote_problem(quote)
    if problem:
        return {
            **metadata,
            "entry_ticket": _blocked("SUSPENDED"),
            "exit_ticket": _blocked("SUSPENDED"),
            "proxy_entry_reason": problem,
            "proxy_exit_reason": problem,
        }

    o, h, l, c, v = quote
    open_price = float(o)
    one_price = o == h == l == c
    if one_price and (not _finite_number(prev_close) or prev_close <= 0):
        unknown = {"status": "UNKNOWN_TICKET", "verified": False}
        return {
            **metadata,
            "O": open_price,
            "volume": float(v),
            "LimitUp": nextafter(open_price, inf),
            "entry_ticket": dict(unknown),
            "exit_ticket": dict(unknown),
            "proxy_entry_reason": "ONE_PRICE_PREV_CLOSE_UNKNOWN",
            "proxy_exit_reason": "ONE_PRICE_PREV_CLOSE_UNKNOWN",
        }

    limit_up, limit_down = _comparison(o, prev_close, threshold) if one_price else (False, False)
    executable = {"status": "FILLABLE_OPEN", "verified": True}
    return {
        **metadata,
        "O": open_price,
        "volume": float(v),
        # An explicitly synthetic compatibility value for the frozen referee's
        # strict O < LimitUp check. This is not a market limit-price estimate.
        "LimitUp": nextafter(open_price, inf),
        "one_price_limit_up": limit_up,
        "entry_ticket": _blocked("ONE_PRICE_LIMIT_UP") if limit_up else dict(executable),
        "exit_ticket": _blocked("ONE_PRICE_LIMIT_DOWN") if limit_down else dict(executable),
        "proxy_entry_reason": "ONE_PRICE_LIMIT_UP" if limit_up else "OPEN_AVAILABLE",
        "proxy_exit_reason": "ONE_PRICE_LIMIT_DOWN" if limit_down else "OPEN_AVAILABLE",
    }
