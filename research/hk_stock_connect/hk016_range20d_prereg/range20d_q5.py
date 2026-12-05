"""Pure contract oracle for the HK-016 synthetic rank fixtures. No acquisition or I/O."""
from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import re
from zoneinfo import ZoneInfo

HK = ZoneInfo("Asia/Hong_Kong")
EARLIEST_SIGNAL = date(2026, 12, 7)
CUTOFF = time(19, 30)
CONNECT_STATES = {"BUY_SELL", "SELL_ONLY", "NOT_LISTED"}


def ticker_code(value):
    match = re.fullmatch(r"(?:HK\.)?([0-9]{1,5})", value) if isinstance(value, str) else None
    if match is None or int(match[1]) == 0:
        raise ValueError("invalid HK ticker")
    return match[1].zfill(5)


def numeric(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def has_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def was_available(row, session, cutoff):
    try:
        stamp = datetime.fromisoformat(row.get("available_at", ""))
    except (TypeError, ValueError):
        return False
    return stamp.tzinfo is not None and session <= stamp.astimezone(HK).date() and stamp <= cutoff


def valid_qualification(row, signal, cutoff):
    states = (row.get("sse_status"), row.get("szse_status"))
    return (
        was_available(row, signal, cutoff)
        and all(state in CONNECT_STATES for state in states)
        and "BUY_SELL" in states
        and row.get("rosters_complete") is True
        and row.get("asset_class") == "ORDINARY_EQUITY"
        and row.get("class_authority") == "POSITIVE_OFFICIAL"
        and row.get("sfc_status") == "CLEAR"
        and row.get("sfc_complete_lookback_days") == 365
        and all(has_digest(row.get(key)) for key in
                ("roster_sha256", "class_sha256", "sfc_sha256"))
    )


def prices(row, session, cutoff):
    if row is None or not (
        was_available(row, session, cutoff)
        and row.get("quote_status") == "TRADED"
        and row.get("currency") == "HKD"
        and row.get("quote_basis") == "VERIFIED_RAW_UNADJUSTED"
        and has_digest(row.get("quote_sha256"))
    ):
        return None
    high, low, close = (numeric(row.get(key)) for key in ("high", "low", "close"))
    if high is None or low is None or close is None or not 0 < low <= close <= high:
        return None
    return high, low, close


def rows_by_key(rows, allowed_dates):
    index = {}
    for row in rows:
        session = date.fromisoformat(row["session"])
        if session not in allowed_dates:
            continue
        key = (session, ticker_code(row["ticker"]))
        if key in index:
            raise ValueError(f"duplicate eligible input key: {key}")
        index[key] = row
    return index


def rank_day(signal, market_sessions, connect_sessions, bars, qualifications):
    """Return the prospective rank definition without opening any market source."""
    if signal < EARLIEST_SIGNAL:
        raise ValueError("signal predates the prospective protocol")
    if signal not in connect_sessions:
        raise ValueError("D is not a verified Connect service date")
    known = [session for session in market_sessions if session <= signal]
    if known != sorted(set(known)) or not known or known[-1] != signal or len(known) < 20:
        raise ValueError("need a strict market calendar through D and 20 preceding/closing marks")
    window = known[-20:]
    cutoff = datetime.combine(signal, CUTOFF, HK)
    marks = rows_by_key(bars, set(window))
    scope = rows_by_key(qualifications, {signal})
    scores = {}
    hard_pool = []
    rejected = {}
    for (session, ticker), qualification in sorted(scope.items()):
        if not valid_qualification(qualification, session, cutoff):
            rejected[ticker] = "QUALIFICATION_GATE"
            continue
        final = marks.get((session, ticker))
        final_prices = prices(final, session, cutoff)
        turnover = numeric(final.get("amount")) if final else None
        if final_prices is None or turnover is None or final_prices[2] < 1 or turnover < 10_000_000:
            rejected[ticker] = "SIGNAL_QUOTE_PRICE_OR_LIQUIDITY_GATE"
            continue
        hard_pool.append(ticker)
        path = [prices(marks.get((day, ticker)), day, cutoff) for day in window]
        if (any(point is None for point in path)
                or qualification.get("range_comparability") != "VERIFIED"
                or qualification.get("range_comparability_start") != window[0].isoformat()
                or not has_digest(qualification.get("range_comparability_sha256"))):
            rejected[ticker] = "RANGE_WINDOW_UNKNOWN"
            continue
        high = max(point[0] for point in path)
        low = min(point[1] for point in path)
        scores[ticker] = Fraction(high) / Fraction(low) - 1

    ordered = sorted(scores, key=lambda code: (scores[code], code))
    buckets = {}
    left = 0
    while left < len(ordered):
        right = left + 1
        while right < len(ordered) and scores[ordered[left]] == scores[ordered[right]]:
            right += 1
        # Midrank > 0.8*N, tested with integers so the 80% tie is exact.
        if 5 * (left + 1 + right) > 8 * len(ordered):
            for code in ordered[left:right]:
                buckets[code] = scores[code]
        left = right
    q5 = sorted(buckets, key=lambda code: (-scores[code],code))
    return {"D": signal.isoformat(), "hard_pool": hard_pool, "scores": scores,
            "Q5": q5, "Top5": q5[:5], "rejected": rejected}
