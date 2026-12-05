"""Eight HK-017 research-only snapshot estimators. No readers, broker or scheduler."""
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from itertools import pairwise
import re
from zoneinfo import ZoneInfo

import numpy as np

HKT = ZoneInfo("Asia/Hong_Kong")
FACTOR_NAMES = (
    "f1_edge_spread_compression", "f2_fip_stealth_drift", "f3_vpe_clv_asymmetry",
    "f4_stepwise_vol_vs_pulse", "f5_intraday_giveback_decay", "f6_short_pressure_divergence",
    "f7_ccass_exsb_conc_deposit", "f8_southbound_stealth_flow",
)
SOUTHBOUND = frozenset(("A00003", "A00004"))
EPS = 1e-12


@dataclass(frozen=True)
class Calendar:
    market: tuple[date, ...]
    connect: tuple[date, ...]
    settlement: tuple[date, ...]
    source_sha256: str

    def __post_init__(self):
        if not valid_hash(self.source_sha256):
            raise ValueError("A point-in-time calendar receipt is required")
        for sequence in (self.market, self.connect, self.settlement):
            if not sequence or any(a >= b for a, b in pairwise(sequence)):
                raise ValueError("Session sequences must be unique and increasing")
        if not set(self.connect) <= set(self.market):
            raise ValueError("Connect trading days must be HK market days")
        if not set(self.settlement) <= set(self.market):
            raise ValueError("This oracle requires certified settlement days within its market calendar")

    def settled_trade_day(self, day):
        if day not in self.settlement:
            return None
        pos = self.settlement.index(day)
        return self.settlement[pos - 2] if pos >= 2 else None


@dataclass(frozen=True)
class DailyBar:
    day: date
    available_at: datetime
    source_sha256: str
    adjustment_sha256: str
    raw_close: float
    amount: float
    volume: float
    adjusted_ohlc: tuple[float, float, float, float]
    suspended: bool | None = None
    ordinary_equity: bool | None = None
    southbound_status: str | None = None
    sfc_clear_365: bool | None = None
    sfc_complete_365: bool | None = None
    turnover_rate: float = np.nan
    raw_high: float = np.nan
    raw_low: float = np.nan
    raw_quote_verified: bool = False
    range_comparability_start: date | None = None
    range_comparability_sha256: str | None = None
    range_comparability_verified: bool = False


@dataclass(frozen=True)
class ShortPrint:
    day: date
    available_at: datetime
    source_sha256: str
    is_designated_short: bool | None
    short_amount: float


@dataclass(frozen=True)
class CustodyPrint:
    settlement_date: date
    aligns_execution_date: date
    available_at: datetime
    source_sha256: str
    complete_participant_book: bool
    issued_shares: float
    participants: tuple[tuple[str, float], ...]
    action_window_certified: bool = False


@dataclass(frozen=True)
class FactorSnapshot:
    day: date
    raw_close: float
    turnover_rate: float
    amount_proxy: float
    range_20d: float
    hard_pool: bool
    values: tuple[float, ...]
    short_designated: bool | None = None
    southbound_status: str | None = None
    ccass_deposit_shock: bool | None = None
    legacy_z_score: float = np.nan
    edge_20: float = np.nan
    price_cutoff: datetime | None = None
    financial_cutoff: datetime | None = None


def valid_hash(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value) is not None


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _visible(row_at, source_sha, row_day, cutoff):
    return (
        valid_hash(source_sha) and _aware(row_at) and row_at <= cutoff
        and row_at.astimezone(HKT).date() >= row_day
    )


def _at(day, clock):
    return datetime.combine(day, clock, HKT)


def _by_day(rows, attr, cutoff):
    seen = {}
    for row in rows:
        key = getattr(row, attr)
        if key > cutoff.date() or not _visible(row.available_at, row.source_sha256, key, cutoff):
            continue
        if key in seen:
            raise ValueError("Multiple visible observations for one symbol/session")
        seen[key] = row
    return seen


def _positive(value):
    return np.isfinite(value) and value > 0


def _ohlc_ok(row):
    if row is None or not valid_hash(row.adjustment_sha256):
        return False
    op, hi, lo, cl = row.adjusted_ohlc
    return all(_positive(x) for x in (op, hi, lo, cl)) and lo <= min(op, cl) <= max(op, cl) <= hi


def _raw_quote_ok(row):
    return bool(
        row is not None and row.raw_quote_verified is True and row.suspended is False
        and _positive(row.volume) and _positive(row.amount)
        and _positive(row.raw_high) and _positive(row.raw_low) and _positive(row.raw_close)
        and row.raw_low <= row.raw_close <= row.raw_high
    )


def _raw_range(sessions, marks):
    window = marks[-20:]
    if len(window) < 20 or not all(_raw_quote_ok(row) for row in window):
        return np.nan
    head = window[-1]
    if not (head.range_comparability_verified is True
            and head.range_comparability_start == sessions[-20]
            and valid_hash(head.range_comparability_sha256)):
        return np.nan
    return float(Decimal(str(max(x.raw_high for x in window)))
                 / Decimal(str(min(x.raw_low for x in window))) - 1)


def _hard_pool(row, day, calendar):
    return bool(
        _raw_quote_ok(row) and day in calendar.connect and row.southbound_status == "BUYABLE"
        and row.ordinary_equity is True and row.suspended is False
        and row.sfc_clear_365 is True and row.sfc_complete_365 is True
        and np.isfinite(row.raw_close) and row.raw_close >= 1.0
        and np.isfinite(row.amount) and row.amount >= 10_000_000.0
    )


def _rank(data):
    """Midranks, ties are exact. Input must be finite."""
    values = np.asarray(data, dtype=float)
    order = np.argsort(values, kind="stable")
    sorted_values = values[order]
    _, starts, counts = np.unique(sorted_values, return_index=True, return_counts=True)
    ranks = np.empty(len(values))
    ranks[order] = np.repeat(starts + (counts + 1) * 0.5, counts)
    return ranks


def _lag(data, periods=1):
    out = np.full(len(data), np.nan)
    if len(data) > periods:
        out[periods:] = data[:-periods]
    return out


def _window(data, n):
    return data[-n:] if len(data) >= n else np.full(n, np.nan)


def _finite(data, minimum):
    vals = data[np.isfinite(data)]
    return vals if len(vals) >= minimum else np.empty(0)


def _clipped_log(a, b, offset, limit):
    return float(np.clip(np.log((a + offset) / (b + offset)), -limit, limit))


def edge_tau(opening, high, low, close):
    op, hi, lo, cl = (np.asarray(a, dtype=float) for a in (opening, high, low, close))
    if any(a.ndim != 1 or a.shape != op.shape for a in (op, hi, lo, cl)):
        raise ValueError("EDGE requires aligned one-dimensional OHLC")
    pair = _edge_pairs(op, hi, lo, cl)
    return pair & ((hi != lo) | (lo != _lag(cl)))


def _edge_pairs(op, hi, lo, cl):
    valid = (lo > 0) & np.isfinite(op + hi + lo + cl)
    valid &= (lo <= np.minimum(op, cl)) & (np.maximum(op, cl) <= hi)
    return valid & np.r_[False, valid[:-1]][:len(op)]


def edge(opening, high, low, close, *, min_valid=2, signed=False):
    """Ardia–Guidotti–Kroencke centered two-moment OHLC EDGE."""
    arrays = tuple(np.asarray(a, dtype=float) for a in (opening, high, low, close))
    active = edge_tau(*arrays)
    if min_valid < 2:
        raise ValueError("EDGE requires at least two pairs")
    if np.count_nonzero(active) < min_valid:
        return float("nan")
    pairs = _edge_pairs(*arrays)
    tau = active[pairs].astype(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        op, hi, lo, cl = (np.log(a) for a in arrays)
    m = (hi + lo) / 2
    prev_h, prev_l, prev_c, prev_m = (_lag(a)[pairs] for a in (hi, lo, cl, m))
    op, hi, lo, m = (a[pairs] for a in (op, hi, lo, m))
    pt = tau.mean()
    po = np.mean(tau * ((op != hi).astype(float) + (op != lo)))
    pc = np.mean(tau * ((prev_c != prev_h).astype(float) + (prev_c != prev_l)))
    if po == 0 or pc == 0:
        return float("nan")
    r1, r2, r3, r4, r5 = m - op, op - prev_m, m - prev_c, prev_c - prev_m, op - prev_c
    for centered in (r1, r3, r5):
        centered -= centered.mean() / pt * tau
    x1 = -4 * (r1 * r2 / po + r3 * r4 / pc)
    x2 = -4 * (r1 * r5 / po + r4 * r5 / pc)
    v1, v2 = np.var(x1), np.var(x2)
    m1, m2 = np.mean(x1), np.mean(x2)
    sq = (v2 * m1 + v1 * m2) / (v1 + v2) if v1 + v2 > 0 else (m1 + m2) / 2
    return float(np.copysign(np.sqrt(abs(sq)), sq) if signed else np.sqrt(abs(sq)))


def _edge_feature(prices, range20):
    estimates = [edge(*(a[-n - 1:] for a in prices), min_valid=k) if len(prices[0]) >= n + 1 else np.nan
                 for n, k in ((10, 6), (20, 10), (30, 15))]
    e10, e20, e30 = estimates
    return -float(np.log((e10 + 1e-4) / (e30 + 1e-4))) - 0.5 * e20 / (range20 + 1e-4), e20


def _fip(returns):
    sample = _finite(_window(returns, 20), 12)
    if not sample.size:
        return np.nan
    pret = float(np.prod(1 + sample) - 1)
    sign = np.sign(pret)
    if sign == 0:
        return 0.0
    a, b = np.mean(sample > 1e-6), np.mean(sample < -1e-6)
    id_z = sign * (b - a) / (a + b + EPS)
    d_max = np.maximum(sign * sample, 0).max() / (np.abs(sample).sum() + EPS)
    t_stat = np.clip(pret / (sample.std(ddof=1) * np.sqrt(sample.size) + 1e-4), -2.0, 2.0)
    return float(t_stat * (-id_z) * (1 - d_max))


def _vpe(clv, body, amount, returns):
    v, b, a, r = (_window(x, 20) for x in (clv, body, amount, returns))
    mask = np.isfinite(v) & np.isfinite(b) & np.isfinite(a) & (a > 0)
    if mask.sum() < 10:
        return np.nan
    valid_r = np.isfinite(r) & np.isfinite(a) & (a > 0)
    ill = np.divide(abs(r), a / 1e6 + 1e-6, out=np.full(len(a), np.nan), where=valid_r)
    pos, neg = ill[valid_r & (r > 0)], ill[valid_r & (r < 0)]
    if len(pos) < 3 or len(neg) < 3:
        return np.nan
    asym = _clipped_log(np.median(pos), np.median(neg), 1e-6, 2.0)
    return float(np.average(v[mask], weights=a[mask]) - v[mask].mean()
                 + 0.5 * np.average(b[mask], weights=a[mask]) + 0.25 * asym)


def _corr(a, b):
    if len(a) != len(b) or len(a) < 2:
        return np.nan
    aa, bb = a - a.mean(), b - b.mean()
    d = np.linalg.norm(aa) * np.linalg.norm(bb)
    return float(np.dot(aa, bb) / d) if d > EPS else 0.0


def _volume_pattern(amount):
    a = _window(amount, 20)
    short, prev, ent = _finite(a[-5:], 3), _finite(a[:-5], 8), _finite(a[-10:], 7)
    if not (short.size and prev.size and ent.size):
        return np.nan
    lift = _clipped_log(np.median(short), np.median(prev), 1.0, 1.5)
    p = ent / ent.sum()
    entropy = -float(np.dot(p, np.log(p))) / np.log(ent.size)
    monotone = _corr(np.arange(ent.size, dtype=float), _rank(ent))
    return float(lift * entropy + 0.5 * monotone - 2.0 * (p.max() - 1.0 / ent.size))


def _giveback(giveback, amount):
    recent = _window(giveback, 10)
    finite = np.isfinite(recent)
    a5 = _window(amount, 5)
    tail = np.isfinite(recent[-5:]) & np.isfinite(a5) & (a5 > 0)
    if finite.sum() < 6 or tail.sum() < 3:
        return np.nan
    time_axis = np.arange(10, dtype=float)[finite]
    centered = time_axis - time_axis.mean()
    slope = np.dot(centered, recent[finite]) / np.dot(centered, centered)
    return float(-10 * slope - np.average(recent[-5:][tail], weights=a5[tail]))


def _short(sessions, prints, amount, clv):
    latest = prints.get(sessions[-1])
    if latest is None or latest.is_designated_short is not True:
        return np.nan
    ratios = np.full(len(sessions), np.nan)
    for i, day in enumerate(sessions):
        record = prints.get(day)
        if (record is not None and record.is_designated_short is True and _positive(amount[i])
                and np.isfinite(record.short_amount) and 0 <= record.short_amount <= amount[i]):
            ratios[i] = record.short_amount / amount[i]
    if not np.isfinite(ratios[-1]):
        return np.nan
    a5, a20, c5 = (_finite(_window(a, n), k) for a, n, k in
                   ((ratios, 5, 3), (ratios, 20, 10), (clv, 5, 3)))
    if not (a5.size and a20.size and c5.size):
        return np.nan
    z = np.clip((a5.mean() - a20.mean()) / (a20.std(ddof=1) + 0.02), -3, 3)
    return -float(z * (1 - np.clip(c5.mean(), -1, 1)))


def _custody_rows(records, calendar, latest_at):
    by_day = _by_day(records, "settlement_date", latest_at)
    result = {}
    for day, record in by_day.items():
        if record.aligns_execution_date is None or calendar.settled_trade_day(day) != record.aligns_execution_date:
            continue
        if not record.complete_participant_book or not record.action_window_certified:
            continue
        if record.available_at < _at(day, time(23, 30)) or not _positive(record.issued_shares):
            continue
        ids = [i for i, _ in record.participants]
        sizes = np.array([v for _, v in record.participants], dtype=float)
        if len(set(ids)) != len(ids) or not SOUTHBOUND <= set(ids) or not np.all(np.isfinite(sizes) & (sizes >= 0)):
            continue
        total = float(sizes.sum())
        if total > record.issued_shares or total <= 0:
            continue
        sb = np.array([i in SOUTHBOUND for i in ids])
        other = sizes[~sb]
        if not other.size or other.sum() <= 0:
            continue
        w = other / other.sum()
        result[day] = (float(np.sort(w)[-10:].sum()), float(np.dot(w, w)),
                       total / record.issued_shares, total, float(sizes[sb].sum() / record.issued_shares),
                       record.aligns_execution_date)
    return result


def _concentration(day, calendar, aggregate, volume_by_day):
    dates = [v for v in calendar.settlement if v <= day]
    if len(dates) < 11 or dates[-1] != day or not all(x in aggregate for x in dates[-11:]):
        return np.nan, None
    now, five, ten = (aggregate[dates[-i]] for i in (1, 6, 11))
    lag_volume = np.array([volume_by_day.get(aggregate[d][-1], np.nan) for d in dates[-5:]])
    if not np.all(np.isfinite(lag_volume) & (lag_volume >= 0)):
        return np.nan, None
    delta_ratio = now[2] - five[2]
    delta_shares = now[3] - five[3]
    shock = bool(delta_ratio > 0.015 and delta_shares > 0.5 * lag_volume.sum())
    return now[0] - ten[0] + 2 * (now[1] - ten[1]) - 5 * (delta_ratio - 0.015 if shock else 0.0), shock


def _southbound(day, calendar, aggregate, price_by_day, returns_by_day):
    if day not in calendar.connect or price_by_day[day].southbound_status != "BUYABLE":
        return np.nan
    sessions = [s for s in calendar.settlement if s <= day]
    if len(sessions) < 21 or day not in aggregate:
        return np.nan
    dates = sessions[-21:]
    holdings = np.full(len(dates), np.nan)
    aligned = np.full(len(dates), np.nan)
    for i, mark in enumerate(dates):
        row = price_by_day.get(mark)
        record = aggregate.get(mark)
        if row is None or row.southbound_status != "BUYABLE" or record is None:
            continue
        trade_day = record[-1]
        if trade_day in calendar.connect:
            holdings[i] = record[4]
            aligned[i] = returns_by_day.get(trade_day, np.nan)
    d = np.diff(holdings)
    valid = np.isfinite(d[-10:]) & np.isfinite(aligned[-10:])
    t10, t20 = _finite(d[-10:], 7), _finite(d, 12)
    if not np.isfinite(d[-1]) or valid.sum() < 6 or not (t10.size and t20.size):
        return np.nan
    strength = np.clip(t10.sum() / (t20.std(ddof=1) * np.sqrt(10) + 1e-4), -3, 3)
    pers = 2 * np.mean(t10 > 1e-7) - 1
    chase = _corr(d[-10:][valid], aligned[-10:][valid])
    return float(0.6 * strength + 0.4 * pers - 0.5 * chase)


def _legacy_z(prices, volume, traded):
    if len(volume) < 6 or not traded[-6:].all():
        return np.nan
    _, high, low, cl = (a[-6:] for a in prices)
    if not np.all(np.isfinite(cl + high + low)) or min(low) <= 0:
        return np.nan
    # Price threshold edges are decimal; ratio subtraction can move an exact 5% move by an ULP.
    start, previous, latest, top, bottom = (
        Decimal(str(x)) for x in (cl[0], cl[-2], cl[-1], max(high[-5:]), min(low[-5:]))
    )
    ratio = volume[-1] / volume[:-1][-5:].mean()
    down = np.count_nonzero(np.diff(cl) < 0)
    tests = (
        (Decimal("0.50") * start < latest < Decimal("0.90") * start, 15),
        (Decimal("0.95") * previous <= latest <= Decimal("1.05") * previous, 10),
        (top >= Decimal("1.15") * bottom, 5),
        (ratio <= 0.8, 5), (down >= 3, 5), (latest > previous, 5),
        (ratio < 0.5, 5), (top >= Decimal("1.30") * bottom, 5),
    )
    return float(sum(points for condition, points in tests if condition))


def snapshot(day, calendar, bars, shorts=(), custody=(), *, cutoff=None, financial_cutoff=None):
    """Price cutoff fixed at T 19:30 HKT. A separate late snapshot is simulation-only."""
    freeze = cutoff or _at(day, time(19, 30))
    early = _at(day, time(19, 30))
    latest = financial_cutoff or freeze
    if day not in calendar.market or not _aware(freeze) or not _aware(latest):
        raise ValueError("Snapshot requires an absolute time on a certified market day")
    freeze, latest = freeze.astimezone(HKT), latest.astimezone(HKT)
    if freeze.date() != day or freeze > early or not (freeze <= latest <= _at(day, time(23, 59))):
        raise ValueError("No after-cutoff K line or next-day flow may be injected")
    sessions = [d for d in calendar.market if d <= day]
    prices_by_day = _by_day(bars, "day", freeze)
    short_by_day = _by_day(shorts, "day", latest)
    marks = [prices_by_day.get(d) for d in sessions]
    n = len(marks)
    prices = np.full((4, n), np.nan)
    amount, volume = np.full(n, np.nan), np.full(n, np.nan)
    traded = np.zeros(n, dtype=bool)
    for i, mark in enumerate(marks):
        if mark is not None:
            volume[i] = mark.volume if np.isfinite(mark.volume) and mark.volume >= 0 else np.nan
            if _ohlc_ok(mark):
                prices[:, i] = mark.adjusted_ohlc
                traded[i] = mark.suspended is False and _positive(volume[i]) and _positive(mark.amount)
                if traded[i]:
                    amount[i] = mark.amount
    op, hi, lo, cl = prices
    range20 = _raw_range(sessions, marks)
    adjusted_range20 = (float(hi[-20:].max() / lo[-20:].min() - 1)
                        if n >= 20 and traded[-20:].all() else np.nan)
    returns = cl / _lag(cl) - 1
    observed_returns = np.where(traded, returns, np.nan)
    width = hi - lo
    in_range = (width > 0) & traded
    clv = np.divide(2 * cl - hi - lo, width, out=np.full(n, np.nan), where=in_range)
    body = np.divide(cl - op, width, out=np.full(n, np.nan), where=in_range)
    gb = np.divide(hi - cl, width, out=np.full(n, np.nan), where=in_range)
    aggregate = _custody_rows(custody, calendar, latest) if latest > early else {}
    volume_by_day = dict(zip(sessions, volume, strict=True))
    f7, shock = _concentration(day, calendar, aggregate, volume_by_day)
    f8 = (_southbound(day, calendar, aggregate, prices_by_day, dict(zip(sessions, observed_returns, strict=True)))
          if prices_by_day.get(day) is not None and aggregate else np.nan)
    f1, e20 = _edge_feature(prices, adjusted_range20)
    values = (f1, _fip(observed_returns), _vpe(clv, body, amount, observed_returns),
              _volume_pattern(amount), _giveback(gb, amount), _short(sessions, short_by_day, amount, clv), f7, f8)
    head = prices_by_day.get(day)
    short = short_by_day.get(day)
    return FactorSnapshot(
        day=day, raw_close=head.raw_close if head else np.nan,
        turnover_rate=head.turnover_rate if head else np.nan,
        amount_proxy=head.raw_close * volume[-1] if head else np.nan,
        range_20d=range20, hard_pool=_hard_pool(head, day, calendar), values=values,
        short_designated=short.is_designated_short if short else None,
        southbound_status=head.southbound_status if head else None, ccass_deposit_shock=shock,
        legacy_z_score=_legacy_z(prices, volume, traded), edge_20=e20,
        price_cutoff=freeze, financial_cutoff=latest,
    )
