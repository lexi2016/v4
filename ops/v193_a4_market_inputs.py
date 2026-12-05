"""Narrow read-only projections from the previously signed B1-50 market owner."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import IntEnum
import json
import time

import numpy as np
import pandas as pd

import b1_47_source as source


HISTORY_START = 20230103
CUTOFF = 20261201
GENERATION = "86c350d80df6d46ced4e3c043701a5d45aa695d852af2e4c3e990e71b11387c3"
BACKTEST_FIELDS = ("tradeable_basic", "limit_up_approx", "limit_down_approx")
SELECTOR_FIELDS = ("is_one_word_limit_up_est", "is_st_snapshot", "list_date", "is_limit_down_est")
MARKET_PINS = {
    "backtest": "213b82ae1933df459ec685f0d0dd5a0495d4a5068f6d606d9752916d0c18e425",
    "selector": "7c99132c3c843602b4d21c880ea3ba10320a123d59aa1e362bc7d912e979ad46",
}


class Open(IntEnum):
    UNKNOWN = 0
    CONFIRMED_NONTRADABLE = 1
    OPEN = 2
    ONE_PRICE_UP = 3
    ONE_PRICE_DOWN = 4
    CONFLICT = 5
    AMBIGUOUS_ONE_PRICE = 6


@dataclass(frozen=True)
class SymbolTape:
    normalized_open: np.ndarray
    normalized_close: np.ndarray
    scale: np.ndarray
    shift: np.ndarray
    opening: np.ndarray
    tradeable_basic: np.ndarray


class SignedMarket:
    def __init__(self):
        self.binding = source.signed.dependencies()
        self.panel = self.binding.owner.base.B130.panel
        self.files, self.records, self.calendar, self.warmup, self.proof = self.panel.manifest()
        if (self.proof["generation"] != GENERATION
                or any(self.proof["panels"][key]["sha256"] != pin for key, pin in MARKET_PINS.items())
                or int(self.calendar[-1]) != CUTOFF
                or len(self.calendar[self.calendar >= HISTORY_START]) != 947):
            raise RuntimeError("V193_WRONG_SIGNED_MARKET_OWNER")

    def project(self, codes, *, workers=8):
        codes = sorted(set(codes))
        if not codes or any(source.board_of(code) > 3 for code in codes):
            raise ValueError("V193_EMPTY_OR_INVALID_REQUESTED_STOCK_DOMAIN")
        start = time.monotonic()
        # The existing V4 reader authenticates and prunes its physical blocks
        # from this key predicate. No panel or candidate selection is regenerated.
        back = _project_role(self.files["backtest"], codes, BACKTEST_FIELDS)
        selector = _project_role(self.files["selector"], codes, SELECTOR_FIELDS)
        both = back.join(selector, how="outer", validate="one_to_one")
        groups = {code: values.droplevel("ts_code") for code, values in both.groupby(level="ts_code")}
        print(json.dumps({"phase": "V193_NARROW_FLAGS", "symbols": len(codes), "rows": len(both),
                          "seconds": round(time.monotonic() - start, 3)}), flush=True)
        years = self.calendar[self.calendar >= HISTORY_START]
        subset = np.searchsorted(self.warmup, years)
        if np.any(subset >= len(self.warmup)) or not np.array_equal(self.warmup[subset], years):
            raise RuntimeError("V193_SIGNED_MARKET_WARMUP_CALENDAR_MISMATCH")
        self.panel.owner()._codec()  # Load the pinned passive native decoder once, before threads.
        payloads = ((code, groups.get(code)) for code in codes)
        output, errors, source_hashes = {}, {}, {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for code, tape, hashes, reason in pool.map(self._load_one, payloads, chunksize=1):
                if tape is None:
                    errors[code] = reason
                else:
                    output[code] = _take(tape, subset)
                    source_hashes[code] = hashes
        proof = {"generation": GENERATION, "role_sha256": MARKET_PINS, "asof": CUTOFF,
                 "reader_sha256": self.proof["V4_Reader"]["sha256"],
                 "adjustment_sha256": self.proof["adjustment_snapshot"]["sha256"],
                 "calendar_sha256": self.proof["full_calendar"]["sha256"],
                 "projected_role_rows": {"backtest": len(back), "selector": len(selector)},
                 "requested_symbols": len(codes), "recorded_symbols": len(output),
                 "missing_symbols": errors, "native_members": source_hashes,
                 "historical_ST": "STATIC_PROXY", "corporate_action": "AFFINE_RETURN_PROXY_ONLY",
                 "orders": "RESEARCH_DAILY_BAR_PROXY_ONLY", "no_auction_or_queue_certification": True}
        return years, output, proof

    def _load_one(self, payload):
        code, flags = payload
        record = self.panel.native_pin(self.records.get(code))
        if record is None or flags is None:
            return code, None, (), "NO_SIGNED_NATIVE_RECORD_OR_PANEL_KEYS"
        if record.get("event_coverage_complete") is not True:
            return code, None, (), "NO_SIGNED_CORPORATE_ACTION_EVENT_COVERAGE"
        try:
            native, actions, hashes, _ = self.panel.load_native(code, record)
        except (RuntimeError, OSError, ValueError) as exc:
            # Later symbols can still be audited; every slot for this symbol is UNKNOWN.
            return code, None, (), f"NATIVE_SOURCE_UNATTESTED_{type(exc).__name__}"
        if native is None or native.empty or actions is None:
            return code, None, (), "SIGNATURE_OR_EVENT_STREAM_UNAVAILABLE"
        if any(int(event[0]) > CUTOFF for event in actions):
            return code, None, (), "POST_CUTOFF_EVENT_WITNESS"
        scale, shift = self.binding.owner.base.OLD._basis(self.warmup, actions)
        numeric = flags.copy()
        numeric["list_date"] = pd.to_numeric(numeric["list_date"].astype("string").str.replace("-", ""), errors="coerce")
        tape = build_tape(code, self.warmup, native, numeric, scale, shift,
                          self.binding.pinned._round_cents_half_up)
        return code, tape, sorted(set(hashes)), None


def _project_role(reader, codes, fields):
    date_type = str(reader.schema_arrow.field("trade_date").type)
    # Include the signed predecessor years for the incumbent limit-band method.
    # Only execution results on the released 2023--26 calendar leave this reader.
    left, right = ("20191231", str(CUTOFF)) if date_type in ("string", "large_string") else (20191231, CUTOFF)
    table = reader.read(columns=["ts_code", "trade_date", *fields],
                        filters=[("ts_code", "in", codes), ("trade_date", ">=", left), ("trade_date", "<=", right)])
    frame = table.to_pandas()
    frame["trade_date"] = frame["trade_date"].astype(str).str.replace("-", "").astype(np.int64)
    if not set(frame["ts_code"]).issubset(codes) or (frame["trade_date"] > CUTOFF).any():
        raise RuntimeError("V193_SIGNED_MARKET_KEY_FENCE")
    return frame.set_index(["ts_code", "trade_date"], verify_integrity=True)


def _take(tape, indices):
    return SymbolTape(tape.normalized_open[indices], tape.normalized_close[indices], tape.scale[indices],
                      tape.shift[indices], tape.opening[indices], tape.tradeable_basic[indices])


def build_tape(code, calendar, native, flags, scale, shift, cents):
    """Distinguish signed no-trade, missing witness and one-price auction proxies."""
    flags = flags.reindex(calendar)
    tradeable = source._field(flags, "tradeable_basic")
    raw = np.full((len(calendar), 4), np.nan)
    volume = np.full(len(calendar), np.nan)
    native_keys = native.index.to_numpy(dtype=np.int64)
    positions = np.searchsorted(calendar, native_keys)
    in_calendar = (positions < len(calendar)) & (calendar[np.minimum(positions, len(calendar) - 1)] == native_keys)
    if len(np.unique(positions[in_calendar])) != np.count_nonzero(in_calendar):
        raise RuntimeError("V193_DUPLICATE_NATIVE_MARKET_KEY")
    raw[positions[in_calendar]] = native[["open", "high", "low", "close"]].to_numpy(dtype=float)[in_calendar]
    volume[positions[in_calendar]] = native["vol"].to_numpy(dtype=float)[in_calendar]
    o, h, low, c = raw.T
    valid_bar = (
        np.isfinite(raw).all(axis=1) & (raw > 0).all(axis=1)
        & (low <= np.minimum(o, c)) & (h >= np.maximum(o, c))
        & np.isfinite(volume) & (volume > 0)
    )
    trusted = (tradeable == 1) & valid_bar
    normalized = np.where(trusted[:, None], (raw - shift[:, None]) / scale[:, None], np.nan)
    opening = np.full(len(calendar), Open.UNKNOWN, dtype=np.int8)
    opening[(tradeable == 0) & ~valid_bar] = Open.CONFIRMED_NONTRADABLE
    opening[(tradeable == 0) & valid_bar] = Open.CONFLICT
    opening[trusted] = Open.OPEN
    same = trusted & (o == h) & (h == low) & (low == c)
    if same.any():
        _classify_one_price(opening, same, code, calendar, flags, normalized, o, scale, shift, cents)
    return SymbolTape(normalized[:, 0], normalized[:, 3], scale, shift, opening, tradeable)


def _classify_one_price(opening, same, code, calendar, flags, normalized, raw_open, scale, shift, cents):
    """Existing B1-47/B1-50 daily rule, with unresolved evidence retained separately."""
    board = source.board_of(code)
    static_st = pd.Series(source._field(flags, "is_st_snapshot")).ffill().to_numpy()
    if board == 0:
        nominal = np.where((calendar < 20260706) & (static_st == 1), 0.05, 0.10)
        band_known = (calendar >= 20260706) | np.isfinite(static_st)
    elif board == 1:
        nominal = np.where(calendar < 20200824, 0.10, 0.20)
        band_known = np.ones(len(calendar), dtype=bool)
    else:
        nominal = 0.20 if board == 2 else 0.30
        band_known = np.ones(len(calendar), dtype=bool)
    listed = source._field(flags, "list_date")
    listing_known = np.isfinite(listed) & (listed >= calendar[0]) & (listed <= calendar)
    first_position = np.searchsorted(calendar, np.where(listing_known, listed, 0))
    extended_ipo = ((board == 2) | ((board == 1) & (listed >= 20200824))
                    | ((board == 0) & (listed >= 20230410)))
    band_exempt = listing_known & (np.arange(len(calendar)) - first_position < np.where(extended_ipo, 5, 1))
    prior = source._known_prior_close(normalized) * scale + shift
    usable = band_known & np.isfinite(prior) & (prior > 0) & ~band_exempt
    up_flag = source._field(flags, "limit_up_approx")
    down_flag = source._field(flags, "limit_down_approx")
    upper = (source._field(flags, "is_one_word_limit_up_est") == 1) | (up_flag == 1)
    lower = (source._field(flags, "is_limit_down_est") == 1) | (down_flag == 1)
    locks_up = same & ~band_exempt & np.where(usable, cents(raw_open) == cents(prior * (1 + nominal)), upper)
    locks_down = same & ~band_exempt & np.where(usable, cents(raw_open) == cents(prior * (1 - nominal)), lower)
    explicit = np.isin(up_flag, (0, 1)) & np.isin(down_flag, (0, 1))
    ambiguous = same & ~usable & ~explicit & ~upper & ~lower & ~band_exempt
    conflicts = same & ~band_exempt & ((upper & lower) | (locks_up & locks_down)
                                      | (usable & lower & locks_up) | (usable & upper & locks_down))
    opening[locks_up] = Open.ONE_PRICE_UP
    opening[locks_down] = Open.ONE_PRICE_DOWN
    opening[ambiguous] = Open.AMBIGUOUS_ONE_PRICE
    opening[conflicts] = Open.CONFLICT
