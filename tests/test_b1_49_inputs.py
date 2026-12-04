"""Causal B1-49 signal projection and signed close-limit classification."""

from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import b1_49_inputs as source


def _prices(close):
    return np.column_stack((close, close * 1.02, close * .97, close))


def test_aux_on_literal_windows_and_future_perturbation():
    close = np.linspace(100, 99, 94)
    volume = np.full(94, 100.)
    volume[81] = 250
    volume[85:88] = 55
    price = _prices(close)
    probe = np.array([87, 90])
    scale = np.ones(len(close))
    shift = np.zeros(len(close))
    base = source._stock_aux(price, volume, scale, shift, probe)
    result = dict(zip(source.STOCK_AUX, base[0], strict=True))
    assert result["neg_cont_15"] == 1
    assert result["max_ret_3"] < 0
    assert result["volume_ratio_3_7"] == pytest.approx(55 / np.mean(volume[78:85]))
    assert result["prior_panic_7"] == 1
    assert result["low_supported"] == 0
    assert result["log_range"] == pytest.approx(np.log(1.02 / .97))
    assert result["vcr"] == pytest.approx(1.)
    assert result["sa"] == pytest.approx(.4)
    price[88:] *= 12
    volume[88:] = 1
    perturbed = source._stock_aux(price, volume, scale, shift, probe)
    np.testing.assert_array_equal(base[0], perturbed[0])
    assert not np.array_equal(base[1], perturbed[1])


def test_unknown_window_is_not_false_and_lock_day_has_no_sa():
    length = 88
    price = _prices(np.ones(length))
    price[-1] = 1
    volume = np.full(length, 100.)
    volume[-7] = np.nan
    actual, = source._stock_aux(price, volume, np.ones(length), np.zeros(length), [length - 1])
    known = dict(zip(source.STOCK_AUX, actual, strict=True))
    assert np.isnan(known["volume_ratio_3_7"]) and np.isnan(known["prior_panic_7"])
    assert known["log_range"] == 0 and np.isnan(known["sa"])
    assert known["low_supported"] == 1


def _test_counts(board, dates, price, st, approx=None):
    dates = np.asarray(dates)
    flags = pd.DataFrame({"is_st_snapshot": st})
    if approx is not None:
        flags["limit_down_approx"] = approx
    indices = np.arange(len(dates))
    return source._close_limit_counts(lambda px: np.floor(px * 100 + .5), board, dates, dates,
                                      np.asarray(price, dtype=float), np.ones(len(dates)),
                                      np.ones(len(dates)), np.zeros(len(dates)), flags, indices, np.nan)


def test_close_limits_exclude_intraday_touch_and_use_dated_bands():
    close = [[10, 10, 10, 10], [9.5, 9.8, 9.5, 9.6], [9.12, 9.12, 9.12, 9.12]]
    counts = _test_counts(0, [20260101, 20260102, 20260105], close, [1, np.nan, np.nan])
    np.testing.assert_array_equal(counts, [[False, False, True], [False, True, True], [True, True, True]])
    bj = _test_counts(3, [20211112, 20211115], [[10, 10, 10, 10], [7, 7, 7, 7]], [0, 0])
    np.testing.assert_array_equal(bj, [[False, False, False], [True, True, True]])


def test_unknown_limit_status_differs_from_signed_one_price_fallback():
    prices = [[10, 10, 10, 10], [9, 9.2, 9, 9.1], [8.2, 8.2, 8.2, 8.2]]
    counts = _test_counts(0, [20260101, 20260102, 20260105], prices, [np.nan] * 3, [0, 1, 1])
    np.testing.assert_array_equal(counts, [[False, False, True], [False, False, True], [True, True, True]])


def test_historical_dispatch_cannot_read_the_live_checkpoint():
    accessed = []

    def baseline(name):
        accessed.append(name)
        raise RuntimeError("cut after observing first read")

    with patch.object(source, "_baseline", baseline), pytest.raises(RuntimeError):
        source.load_inputs("history")
    assert accessed == ["B1_48_HISTORY"]
    with pytest.raises(RuntimeError, match="B149_FIT_FORBIDDEN"):
        source._fit_forbidden()
