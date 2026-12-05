from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import importlib.util
import multiprocessing as mp
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import h1_lowfreq_inputs as h1


def _mechanism_cross_section():
    values = np.empty((100, 5))
    values[:, 0] = 1 + np.arange(100)
    values[:, 1] = np.arange(100)
    values[:, 2] = np.linspace(-.3, .3, 100)
    values[:, 3] = 1
    values[:, 4] = np.linspace(.01, .03, 100)
    values[30:37, 2:] = [
        [-.8, 2, .001],
        [.9, 1.5, .001],
        [-.8, 2, .2],
        [-.8, 2, np.nan],
        [.8, 1.7, .001],
        [-.8, 1.4, .2],
        [-.8, 2, .001],
    ]
    return values


def _dates(start, end, count):
    trading_days = pd.bdate_range(start, end).strftime("%Y%m%d").astype(np.int64).to_numpy()
    return trading_days[np.linspace(0, len(trading_days) - 1, count, dtype=np.int64)]


def _round_cents(raw):
    return np.floor(raw * 100 + .5)


def test_liquidity_denominator_mechanism_controls_and_missing_edge():
    values = _mechanism_cross_section()
    assert h1._day_picks(values) == (((30, 36), (31,), (32,)), (100, 70, 7, 6))
    values[33, 4] = .001
    assert h1._day_picks(values)[0] == ((30, 33, 36), (31,), (32,))
    assert h1._day_picks(values[30:37])[0] == ((), (), ())


def test_percentile_tail_ties_use_code_order_with_exact_floor():
    values = np.ones(11)
    eligible = np.ones(11, dtype=bool)
    assert h1._rank(values, eligible, top=True, tenths=3).tolist() == [0, 1, 2]
    assert h1._rank(values, eligible, top=False, tenths=1).tolist() == [0]


def test_date_gate_and_signed_static_name_only_after_vintage():
    calendar = _dates("2023-01-03", "2026-12-01", h1.SESSIONS)
    market = np.ones((len(calendar), 3))
    market[:, 2] = .35
    prior_index = np.flatnonzero(calendar <= h1.source.STATIC_VINTAGE)[-1]
    market[prior_index:prior_index + 2, 2] = .349
    data = {"calendar": calendar, "codes": tuple(f"{i:06d}.SZ" for i in range(100)), "market": market,
            "names": tuple("*ST Candidate" if i == 30 else "" for i in range(100))}
    raw = {i: (np.tile(row, (len(calendar), 1)), np.ones(len(calendar), dtype=bool),
               np.zeros(len(calendar), dtype=np.uint8))
           for i, row in enumerate(_mechanism_cross_section())}
    days, picks, audit, veto_count = h1._select(data, raw)
    assert len(days) == h1.SESSIONS
    assert all(picks[arm][0] == () for arm in h1.ARMS)
    assert picks["H1"][prior_index] == (30, 36)
    assert picks["H1"][prior_index + 1] == (36,)
    assert audit[prior_index]["H1_static_ST_unknown"] == 2
    assert veto_count == len(calendar) - prior_index - 1


def test_listing_session_60_star_scope_and_closed_down_exclusion():
    pre = _dates("2022-08-01", "2022-12-30", 70)
    after = _dates("2023-01-03", "2026-12-01", h1.SESSIONS)
    calendar = np.r_[pre, after]
    close = np.linspace(20, 17, len(calendar))
    prices = np.column_stack((close, close + .1, close - .1, close))
    flags = pd.DataFrame({"is_st_snapshot": 0, "list_date": calendar[12]}, index=calendar)
    close_limits = np.zeros((len(calendar), 3), dtype=bool)
    close_limits[:, 1:] = True
    close_limits[len(pre) + 2, 0] = True
    permissions = (np.ones(len(calendar), dtype=bool),) * 3
    volume = np.ones(len(calendar))
    amount = 50e6 * volume
    fields, unknown, _ = h1._stock_features(
        "688001.SH", prices, volume, amount, volume, np.zeros(len(calendar)), calendar,
        flags, np.arange(len(calendar)), permissions, close_limits,
        lambda frame, window: pd.Series(np.ones(len(frame))), _round_cents,
    )
    assert not np.isfinite(fields[0]).any()  # 59 elapsed exchange sessions, including the list day
    assert np.isfinite(fields[1]).all()  # inclusive 60th exchange session
    assert not np.isfinite(fields[2]).any()  # closes locked at the lower band
    assert not unknown.any()
    excluded, _, _ = h1._stock_features(
        "920001.BJ", prices, volume, amount, volume, np.zeros(len(calendar)), calendar,
        flags, np.arange(len(calendar)), permissions, close_limits,
        lambda frame, window: pd.Series(np.ones(len(frame))), _round_cents,
    )
    assert not np.isfinite(excluded).any()


def test_listing_evidence_forward_only_and_known_future_listing_blocks_fallback():
    calendar = _dates("2023-01-03", "2024-03-01", 160)
    listed = np.full(len(calendar), np.nan)
    trades = np.ones(len(calendar), dtype=bool)
    listed[62] = calendar[65]  # Old same-code trades do not override a scheduled re-listing.
    enough, proof = h1._age_proof(listed, calendar, np.arange(len(calendar)), trades)
    assert not enough[58] and enough[59] and enough[61]
    assert proof[59] == h1._NATIVE_AGE_PROOF
    assert not enough[62:124].any()
    assert enough[124] and proof[124] == h1._PRIOR_LIST_DATE


def test_unknown_main_band_rejects_rounded_lower_ticks_but_allows_between_bands():
    close = np.asarray([10., 9.5, 10., 9., 10., 9.51, 10., 9.3, 10., 8.99])
    prices = np.tile(close[:, None], (1, 4))
    ix = np.asarray([1, 3, 5, 7, 9])
    result = h1._safe_unknown_main_band(prices, np.ones(10), np.zeros(10), ix, _round_cents)
    assert result.tolist() == [False, False, True, True, False]


def test_positive_signed_down_flag_prevents_unknown_band_fallback():
    pre = _dates("2022-08-01", "2022-12-30", 70)
    after = _dates("2023-01-03", "2026-12-01", h1.SESSIONS)
    calendar = np.r_[pre, after]
    close = np.linspace(20, 17, len(calendar))
    prices = np.column_stack((close, close + .1, close - .1, close))
    flags = pd.DataFrame({"is_st_snapshot": np.nan, "list_date": calendar[0],
                          "limit_down_approx": np.nan}, index=calendar)
    flags.loc[after[0], "limit_down_approx"] = 1
    close_limits = np.zeros((len(calendar), 3), dtype=bool)
    close_limits[:, 2] = True
    volume = np.ones(len(calendar))
    fields, unknown, resolution = h1._stock_features(
        "000001.SZ", prices, volume, 50e6 * volume, volume, np.zeros(len(calendar)), calendar,
        flags, np.arange(len(calendar)), (np.ones(len(calendar), dtype=bool),) * 3, close_limits,
        lambda frame, window: pd.Series(np.ones(len(frame))), _round_cents,
    )
    assert not np.isfinite(fields[0]).any()
    assert np.isfinite(fields[1]).all() and unknown[1]
    assert resolution[1] == h1._ALL_ADMISSIBLE_BANDS_SAFE


def test_native_capture_uses_permissions_tuple_instead_of_daily_aggregates(monkeypatch):
    permissions = (True, False, True)
    daily = {str(i): None for i in range(18)}
    original = (None, None, None, None, None, permissions, daily, None, None, None, None)
    close_limits = np.ones((3, 3), bool)

    def assemble(*args, **kwargs):
        monkeypatch.setattr(h1.frozen, "_captured", ((), (), close_limits))
        return original

    def derive(*args):
        assert args[-4] is permissions
        assert args[-3] is close_limits
        return "H1 feature payload"

    monkeypatch.setattr(h1, "_BASE_ASSEMBLE", assemble)
    monkeypatch.setattr(h1, "_stock_features", derive)
    monkeypatch.setattr(h1, "_CAPTURE", None)
    kb = SimpleNamespace(pinned=SimpleNamespace(_round_cents_half_up=_round_cents))
    assert h1._capture_assemble(kb, *([None] * 10)) is original
    assert h1._CAPTURE == "H1 feature payload"


def _upstream():
    pinned = Path(__file__).resolve().parents[2] / "incoming"
    path = pinned / "edge_upstream_edge.py"
    if not path.is_file() or not (pinned / h1.EDGE_ARTIFACT).is_file():
        pytest.skip("run the upstream parity test with the two pinned EDGE source artifacts")
    assert sha256(path.read_bytes()).hexdigest() == "08305189738c2fe4b9156f23c6d8ef2c8aacd597efa415e894670aa7dc4f5f7d"
    spec = importlib.util.spec_from_file_location("_h1_edge_oracle", path)
    oracle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oracle)
    with pytest.raises(RuntimeError, match="SHA"):
        h1._official_edge(path)
    return oracle.edge, h1._official_edge(pinned / h1.EDGE_ARTIFACT)


def test_causal_affine_edge_matches_pinned_upstream_after_future_missing():
    single, rolling = _upstream()
    rng = np.random.default_rng(20261204)
    close = 20 + rng.normal(0, .3, 150)
    opening = close + rng.normal(0, .1, len(close))
    high = np.maximum(close, opening) + rng.uniform(.05, .3, len(close))
    low = np.minimum(close, opening) - rng.uniform(.05, .3, len(close))
    prices = np.column_stack((opening, high, low, close))
    scale = np.r_[np.ones(80), np.repeat(.5, len(close) - 80)]
    shift = np.r_[np.zeros(80), np.repeat(2.5, len(close) - 80)]
    shift[128] = np.nan
    prices[129] = np.nan  # explicitly remains missing in following complete-window requirement
    start = 70
    got = h1._edge_causal(prices, scale, shift, start, rolling)
    for i in (70, 79, 80, 100, 127):
        want = single(*(prices[i - 59:i + 1] * scale[i] + shift[i]).T)
        np.testing.assert_allclose(got[i - start], want, rtol=1e-9, atol=1e-12)
    assert np.isnan(got[128 - start:]).all()
    earlier = h1._edge_causal(prices[:110], scale[:110], shift[:110], start, rolling)
    np.testing.assert_allclose(earlier, got[:len(earlier)], rtol=1e-12)


@pytest.mark.skipif(os.environ.get("H1_AUTHORIZED_NATIVE_CANARY") != "1",
                    reason="run the read-only native canary in the signed replay sandbox")
@pytest.mark.filterwarnings("ignore:The 'verify_integrity' keyword in DataFrame.set_index:pandas.errors.Pandas4Warning")
def test_signed_single_stock_native_worker_capture():
    symbol = "000001.SZ"
    panel = h1.b148._dependencies()[1].panel
    files, native, dates, warmup, _ = panel.manifest()
    owner = panel.owner()
    axis = np.r_[20191231, dates]
    assert len(dates) == 1675 and dates[-1] == h1.LAST

    def projected(role, names):
        table = files[role].read(columns=[*owner.KEYS, *names], filters=[("ts_code", "=", symbol)])
        date_key = owner._as_date_key(table["trade_date"])
        row = table.set_column(table.schema.get_field_index("trade_date"), "trade_date", date_key).to_pandas()
        return row[row["trade_date"].between(axis[0], axis[-1])]

    backtest = projected("backtest", owner.BACKTEST_FIELDS)
    selector = projected("selector", ("market_type", *owner.SELECTOR_FIELDS))
    merged, proof = owner._reconcile_keys(backtest, selector, axis)
    assert proof["matched_rows"] > 1000
    listed = pd.to_numeric(merged["list_date"].astype("string").str.replace("-", "", regex=False),
                           errors="coerce")
    merged["list_date"] = listed.where(listed.between(19901201, h1.LAST))
    flags = h1.source._flags(merged)
    request = (0, [(0, symbol, flags, panel.native_pin(native[symbol]), None, np.nan)], h1.FIRST)
    edge_path = Path(__file__).resolve().parents[2] / "incoming" / h1.EDGE_ARTIFACT
    with ProcessPoolExecutor(1, mp_context=mp.get_context("spawn"), initializer=h1._worker_init,
                             initargs=(warmup, axis, None, edge_path)) as pool:
        packets, telemetry = pool.submit(h1.b148._native_worker, request).result(timeout=120)
    assert len(packets) == 1 and telemetry["bytes"] > 0 and not telemetry["missing"]
    i, packet = packets[0]
    assert i == 0 and len(packet) == 14
    assert len(packet[5]) == 3 and len(packet[6]) == 18  # untouched B1 execution permissions and market increments
    b149_offsets, _, close_limits = packet[-2]
    assert np.array_equal(b149_offsets, packet[0]) and close_limits.shape == (len(axis), 3)
    derived, static_unknown, coverage = packet[-1]
    assert derived.shape == (h1.SESSIONS, len(h1.FIELDS)) and static_unknown.shape == (h1.SESSIONS,)
    features_observed = np.isfinite(derived).all(axis=1).sum()
    assert features_observed > 50
    first, final = np.searchsorted(dates[dates >= h1.FIRST], [20230421, h1.LAST])
    assert np.isfinite(derived[[first, final]]).all()
    assert coverage[first] == h1._NATIVE_AGE_PROOF | h1._ALL_ADMISSIBLE_BANDS_SAFE
    assert coverage[final] == h1._PRIOR_LIST_DATE
    print(f"native signed worker {symbol}, projection {len(backtest)}/{len(selector)}, complete H1 rows "
          f"{features_observed}; 20230421 flags {coverage[first]}; 20261201 flags {coverage[final]}")
