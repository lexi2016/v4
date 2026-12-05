"""Causal, zero-fit rule inputs from the frozen B1-50 market reader."""

from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from functools import lru_cache
from hashlib import file_digest, sha256
import importlib.util
import json
import multiprocessing as mp
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import b1_47_source as source
import b1_48_source as b148
import b1_49_inputs as frozen


FIRST, LAST, SESSIONS = 20230103, 20261201, 947
EDGE_WINDOW = 60
EDGE_ARTIFACT = "edge_upstream_edge_rolling.py"
EDGE_COMMIT = "729a44e27ed1ee3531166edcfb3923b6ead7443c"
EDGE_SHA256 = "6686485bb97b394a724a09e2e7d66999631a36e63dab1add71da351ba0419ca4"
ARMS = ("H1", "C1", "C2")
FIELDS = ("amount20", "ret3", "neg15", "volume_multiple", "edge")
OHLC = ("open", "high", "low", "close")
_PRIOR_LIST_DATE = 1
_NATIVE_AGE_PROOF = 2
_ALL_ADMISSIBLE_BANDS_SAFE = 4
_WORK_EDGE = None
_CAPTURE = None
_BASE_PACKET = None
_BASE_ASSEMBLE = None


@lru_cache(maxsize=1)
def _official_edge(path):
    with path.open("rb") as handle:
        if file_digest(handle, "sha256").hexdigest() != EDGE_SHA256:
            raise RuntimeError("H1_EDGE_UPSTREAM_SHA_MISMATCH")
    spec = importlib.util.spec_from_file_location("_h1_verified_upstream_edge", path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    return engine.edge_rolling


def _edge_causal(prices, scale, shift, begin, edge):
    """For each D, express the whole trailing window in its one causal price basis."""
    out = np.full(len(prices) - begin, np.nan)
    additive = source._divide(shift, scale)
    active = additive[begin:]
    same_basis = (active[1:] == active[:-1]) | (np.isnan(active[1:]) & np.isnan(active[:-1]))
    boundaries = begin + np.flatnonzero(~same_basis) + 1
    for left, right in zip(np.r_[begin, boundaries], np.r_[boundaries, len(prices)], strict=True):
        if left == right or not np.isfinite(additive[left]):
            continue
        window_start = max(0, left - EDGE_WINDOW + 1)
        # Multiplication by a common positive scale cancels in the differences of logs.
        aligned = prices[window_start:right] + additive[left]
        observed = np.isfinite(aligned).all(axis=1) & (aligned > 0).all(axis=1)
        aligned[~observed] = np.nan
        complete = source._roll(observed.astype(float), EDGE_WINDOW, "sum") == EDGE_WINDOW
        if not complete.any():
            continue
        with np.errstate(divide="ignore", invalid="ignore"):
            estimates = edge(pd.DataFrame(aligned, columns=OHLC), EDGE_WINDOW).to_numpy()
        complete_estimates = np.where(complete, estimates, np.nan)
        out[left - begin:right - begin] = complete_estimates[left - window_start:]
    return out


def _age_proof(listed, warmup, ix, native_traded):
    """Use observed listing fields or a conservative signed trade-age lower bound."""
    observed = np.isfinite(listed) & (listed > 19000000)
    latest = pd.Series(np.where(observed, listed, np.nan)).ffill().to_numpy()
    known = np.isfinite(latest)
    # Keep a signed future listing date in the as-of state, so it cannot be
    # overridden by an earlier trade under the same code.
    past = known & (latest <= warmup[ix])
    positions = np.searchsorted(warmup, latest)
    enough_with_date = past & (ix - positions + 1 >= 60)
    native_positions = np.flatnonzero(native_traded)
    native_old = ((ix - native_positions[0] + 1) >= 60) if len(native_positions) else np.zeros(len(ix), bool)
    enough_with_native = ~known & native_old
    resolution = (enough_with_date & ~observed).astype(np.uint8) * _PRIOR_LIST_DATE
    resolution |= enough_with_native.astype(np.uint8) * _NATIVE_AGE_PROOF
    return enough_with_date | enough_with_native, resolution


def _safe_unknown_main_band(normalized, scale, shift, ix, round_cents):
    """Prove D close avoids the lower lock under both admissible MAIN bands."""
    close = normalized[ix, 3] * scale[ix] + shift[ix]
    prior = source._known_prior_close(normalized)[ix] * scale[ix] + shift[ix]
    observed = np.isfinite(prior) & (prior > 0) & np.isfinite(close) & (close > 0)
    eligible = np.flatnonzero(observed)
    ticks = round_cents(close[eligible])
    lo_st, lo_regular = (round_cents(prior[eligible] * (1 - band)) for band in (.05, .10))
    safe = np.zeros(len(ix), dtype=bool)
    # Between the two lower ticks, only the wider ordinary band is possible.
    safe[eligible] = (ticks != lo_st) & (ticks > lo_regular)
    return safe


def _stock_features(code, normalized, volume, amount, scale, shift, warmup,
                    flags, ix, permissions, close_limits, edge, round_cents):
    target = ix[warmup[ix] >= FIRST]
    if len(target) != SESSIONS or warmup[target[-1]] != LAST:
        raise RuntimeError("H1_NATIVE_DATE_FENCE")
    values = np.full((SESSIONS, len(FIELDS)), np.nan)
    proxy_unknown = np.zeros(SESSIONS, dtype=bool)
    eligibility_resolution = np.zeros(SESSIONS, dtype=np.uint8)
    if code.endswith(".BJ"):
        return values, proxy_unknown, eligibility_resolution

    observed = flags.reindex(warmup[ix])
    static = source._field(observed, "is_st_snapshot")
    static = pd.Series(np.where(np.isin(static, (0, 1)), static, np.nan)).ffill().to_numpy()
    listed = source._field(observed, "list_date")
    native_traded = np.isfinite(normalized).all(axis=1) & np.isfinite(volume) & (volume > 0)
    listing_old_enough, resolution = _age_proof(listed, warmup, ix, native_traded)
    close_down, down_known, traded = close_limits.T
    can_buy, can_sell, _ = permissions
    band_safe = np.zeros(len(ix), dtype=bool)
    if source.board_of(code) == 0:
        flagged_down = ((source._field(observed, "is_limit_down_est") == 1)
                        | (source._field(observed, "limit_down_approx") == 1))
        unbound = traded & ~down_known & ~np.isfinite(static) & ~flagged_down & (warmup[ix] < 20260706)
        if unbound.any():
            band_safe = unbound & _safe_unknown_main_band(normalized, scale, shift, ix, round_cents)
    resolution |= band_safe.astype(np.uint8) * _ALL_ADMISSIBLE_BANDS_SAFE
    admissible = (listing_old_enough & (static != 1) & traded & (down_known | band_safe)
                  & ~close_down & can_buy & can_sell)
    offset = len(ix) - len(target)
    admissible = admissible[offset:]
    proxy_unknown = admissible & ~np.isfinite(static[offset:])
    eligibility_resolution[admissible] = resolution[offset:][admissible]
    if not admissible.any():
        return values, proxy_unknown, eligibility_resolution

    close = normalized[:, 3]
    raw_close = close * scale + shift
    prior = source._lag(close, 1) * scale + shift
    daily = source._divide(raw_close, prior) - 1
    ret3 = source._divide(raw_close, source._lag(close, 3) * scale + shift) - 1
    # Require the intermediate transitions as well as the endpoints on the regular exchange calendar.
    missing3 = ~np.isfinite(source._roll(daily, 3, "sum"))
    ret3[missing3] = np.nan
    signs = np.where(np.isfinite(daily), (daily < 0).astype(float) - (daily > 0), np.nan)
    neg = source._roll(signs, 15, "mean")
    amount_valid = np.where(np.isfinite(volume) & (volume > 0) & (amount > 0), amount, np.nan)
    amount20 = source._roll(amount_valid, 20, "mean")
    multiple = source._divide(source._roll(volume, 3, "max"), source._roll(volume, 60, "mean"))
    spreads = _edge_causal(normalized, scale, shift, target[0], edge)
    values[admissible] = np.column_stack(
        (amount20[target], ret3[target], neg[target], multiple[target], spreads))[admissible]
    return values, proxy_unknown, eligibility_resolution


def _capture_assemble(kb, code, normalized, volume, amount, scale, shift, warmup, flags, ix,
                      static_name, live_delimit=None, previous_static=np.nan):
    global _CAPTURE
    base = _BASE_ASSEMBLE(kb, code, normalized, volume, amount, scale, shift, warmup, flags, ix,
                          static_name, live_delimit=live_delimit, previous_static=previous_static)
    if live_delimit is not None:
        raise RuntimeError("H1_LIVE_INPUT_FORBIDDEN")
    # The frozen loader has already derived these exact cent-rounded close-lock states.
    _, _, close_limits = frozen._captured
    # b1_47_source._assemble_stock returns execution permissions immediately after the OHLC marks.
    permissions = base[5]
    _CAPTURE = _stock_features(code, normalized, volume, amount, scale, shift, warmup, flags, ix,
                               permissions, close_limits, _WORK_EDGE, kb.pinned._round_cents_half_up)
    return base


def _with_h1_features(*args, **kwargs):
    global _CAPTURE
    _CAPTURE = None
    packet = _BASE_PACKET(*args, **kwargs)
    if packet is None:
        return None
    if _CAPTURE is None:
        raise RuntimeError("H1_NATIVE_CAPTURE_MISSING")
    return packet + (_CAPTURE,)


def _worker_init(warmup, axis, live_day, edge_path):
    global _BASE_ASSEMBLE, _BASE_PACKET, _WORK_EDGE
    if live_day is not None:
        raise RuntimeError("H1_LIVE_INPUT_FORBIDDEN")
    _WORK_EDGE = _official_edge(edge_path)
    frozen._worker_init(warmup, axis, None)
    _BASE_ASSEMBLE = source._assemble_stock
    _BASE_PACKET = b148._stock_packet
    source._assemble_stock = _capture_assemble
    b148._stock_packet = _with_h1_features


def _rank(values, eligible, *, top, tenths):
    codes = np.flatnonzero(eligible & np.isfinite(values))
    ranked = codes[np.lexsort((codes, (-values if top else values)[codes]))]
    return ranked[:len(ranked) * tenths // 10]


def _day_picks(values):
    amount, ret, neg, volume, spread = values.T
    universe = np.isfinite(amount)
    liquid = universe.copy()
    liquid[_rank(amount, universe, top=False, tenths=3)] = False
    excess = _rank(ret, liquid, top=False, tenths=1)
    neg_extreme = np.zeros(len(liquid), dtype=bool)
    spread_extreme = np.zeros(len(liquid), dtype=bool)
    neg_extreme[_rank(neg, liquid, top=True, tenths=3)] = True
    spread_extreme[_rank(spread, liquid, top=True, tenths=3)] = True
    valid = np.isfinite(neg[excess]) & np.isfinite(volume[excess]) & np.isfinite(spread[excess])
    e = excess[valid]
    surge = volume[e] > 1.5
    deep = neg_extreme[e]
    expensive = spread_extreme[e]
    buckets = tuple(tuple(int(i) for i in e[mask][:3]) for mask in (
        surge & ~deep & ~expensive, ~surge & deep & ~expensive, surge & ~deep & expensive))
    return buckets, (int(universe.sum()), int(liquid.sum()), len(excess), int(valid.sum()))


def _select(data, raw):
    days = np.flatnonzero((data["calendar"] >= FIRST) & (data["calendar"] <= LAST))
    if (len(days) != SESSIONS or list(data["calendar"][days[[0, -1]]]) != [FIRST, LAST]
            or data["calendar"][-1] != LAST or np.any(np.diff(days) != 1)):
        raise RuntimeError("H1_FROZEN_CALENDAR_MISMATCH")
    codes = data["codes"]
    if list(codes) != sorted(set(codes)):
        raise RuntimeError("H1_FROZEN_CODE_AXIS_UNSORTED")
    fields = np.full((len(codes), SESSIONS, len(FIELDS)), np.nan)
    unknown_st = np.zeros((len(codes), SESSIONS), dtype=bool)
    resolution = np.zeros((len(codes), SESSIONS), dtype=np.uint8)
    known_name_veto = 0
    for i, (stock_fields, unknown, field_resolution) in raw.items():
        if source.STATIC_ST_LABEL.match(str(data["names"][i]).strip()):
            stale_from = data["calendar"][days] > source.STATIC_VINTAGE
            known_name_veto += np.count_nonzero(np.isfinite(stock_fields[stale_from, 0]))
            stock_fields[stale_from] = np.nan
        fields[i] = stock_fields
        unknown_st[i] = unknown
        resolution[i] = field_resolution
    picks = {arm: [] for arm in ARMS}
    row_counts = []
    for local, global_day in enumerate(days):
        b60 = float(data["market"][global_day, 2])
        valid_b60 = np.isfinite(b60)
        active = valid_b60 and b60 < .35
        selection, counts = _day_picks(fields[:, local]) if active else (((), (), ()), (None,) * 4)
        row = {"date": int(data["calendar"][global_day]), "b60": b60 if valid_b60 else None,
               "amount_observed_pool": counts[0], "liquid": counts[1], "oversold": counts[2],
               "oversold_all_mechanism_fields": counts[3]}
        for label, marker in (("prior_signed_list_date", _PRIOR_LIST_DATE),
                              ("native_age_lower_bound", _NATIVE_AGE_PROOF),
                              ("all_admissible_main_bands_safe", _ALL_ADMISSIBLE_BANDS_SAFE)):
            base = np.isfinite(fields[:, local, 0]) & ((resolution[:, local] & marker) != 0)
            row[f"base_uses_{label}"] = int(np.count_nonzero(base)) if active else None
        for arm, selected in zip(ARMS, selection, strict=True):
            picks[arm].append(selected)
            row[f"{arm}_picks"] = len(selected)
            row[f"{arm}_static_ST_unknown"] = sum(bool(unknown_st[i, local]) for i in selected)
        row_counts.append(row)
    return days, picks, row_counts, int(known_name_veto)


def load_inputs(edge_path=None, *, workers=18):
    """Return H1 and mechanism controls, aligned with the frozen A4 account inputs."""
    if not 1 <= workers <= 18:
        raise ValueError("H1_WORKER_BOUNDARY")
    if edge_path is None:
        edge_path = Path(__file__).resolve().parents[2] / "incoming" / EDGE_ARTIFACT
    edge_path = Path(edge_path)
    _official_edge(edge_path)
    raw = {}

    def capture_native(warmup, axis, records, *, live_day, workers, minimum_candidate):
        if live_day is not None:
            raise RuntimeError("H1_LIVE_INPUT_FORBIDDEN")
        jobs = ((shard, members, minimum_candidate) for shard, members in source._partition(records))
        with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_worker_init,
                                 initargs=(warmup, axis, live_day, edge_path)) as pool:
            for packets, receipt in pool.map(b148._native_worker, jobs, buffersize=workers):
                pruned = []
                for i, packet in packets:
                    if i in raw:
                        raise RuntimeError("H1_DUPLICATE_NATIVE_SOURCE")
                    raw[i] = packet[-1]
                    pruned.append((i, packet[:-1]))
                yield pruned, receipt

    with ExitStack() as stack:
        stack.enter_context(patch.object(frozen, "_native_pass", capture_native))
        bundle = frozen.load_inputs("history", workers=workers)
    data = bundle["data"]
    if bundle["receipt"]["latest"] != LAST or bundle["receipt"]["fit_calls"] != 0:
        raise RuntimeError("H1_INPUT_BOUNDARY")
    days, picks, counts, veto = _select(data, raw)
    if any(x["b60"] is None for x in counts):
        raise RuntimeError("H1_B60_DATE_COVERAGE_GAP")
    signatures = {
        arm: sha256(json.dumps(items, separators=(",", ":")).encode("ascii")).hexdigest()
        for arm, items in picks.items()
    }
    receipt = {"source": bundle["receipt"], "native_symbols": len(raw),
               "native_passes": 1, "sessions": len(days), "rule_picks_sha256": signatures,
               "static_name_veto": veto, "historical_ST": "STATIC_PROXY",
               "eligibility_coverage": {
                   "listing": "Latest signed listing date at or before D, including D; when never recorded, first valid signed trade in the same frozen code history proves a lower bound on listing age. A signed future listing date prevents fallback.",
                   "close_down": "Frozen cent-rounded lower lock. For unknown MAIN ST before 2026-07-06, a close above the ordinary 10% lower tick and not equal to the possible 5% ST lower tick proves a non-lock when no positive signed down flag contradicts. Opening one-price permissions are unchanged.",
                   "census": "Per-date resolution counts within amount-observed base pool; different evidence types may overlap.",
               },
               "edge": {"window_exchange_sessions": EDGE_WINDOW, "default_absolute": True,
                        "require_complete": True, "upstream_commit": EDGE_COMMIT,
                        "source_sha256": EDGE_SHA256},
               "ret3_basis": "frozen affine D coordinate D over D-3 and all transitions observed",
               "date_counts": counts}
    return {"data": data, "predictions": bundle["predictions"], "picks": picks,
            "days": days, "receipt": receipt}
