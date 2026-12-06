from datetime import date

import numpy as np
import pandas as pd
import pytest

from ops.research_prop_qfq_20y import DAY_DTYPE, independent_forward_hfq, proportional_factors
from ops.research_prop_qfq_tc import execute_seats


def test_two_actions_during_suspension_apply_on_both_sides_of_gap():
    dates = np.array([20060104, 20060110], dtype=np.uint32)
    closes = np.array([100.0, 49.0])
    actions = [{"ex_date": 20060105, "a": 0.5, "b": 0.0}, {"ex_date": 20060106, "a": 1.0, "b": -1.0}]
    forward, _, count = proportional_factors(dates, closes, actions)
    assert count == 2
    np.testing.assert_allclose(closes * forward, [49.0, 49.0], atol=1e-11, rtol=0)
    raw = np.zeros(len(dates), dtype=DAY_DTYPE)
    raw["date"] = dates
    raw["close"] = closes * 100
    independent_hfq, _ = independent_forward_hfq(raw, actions)
    np.testing.assert_allclose(independent_hfq, [100.0, 100.0], atol=1e-11, rtol=0)


def test_cash_multiplier_and_asof_anchor_after_last_quote():
    dates = np.array([20261201, 20261202], dtype=np.uint32)
    closes = np.array([40.0, 40.0])
    forward, _, count = proportional_factors(dates, closes, [{"ex_date": 20261203, "a": 1.0, "b": -2.0}])
    assert count == 1
    np.testing.assert_allclose(forward, [0.95, 0.95], atol=1e-13, rtol=0)


def test_proportional_factors_reject_unbound_action():
    dates = np.array([20261201, 20261202], dtype=np.uint32)
    closes = np.array([40.0, 40.0])
    with pytest.raises(ValueError, match="ACTION_NONPOSITIVE"):
        proportional_factors(dates, closes, [{"ex_date": 20261202, "a": 1.0, "b": -41.0}])
    with pytest.raises(ValueError, match="EVENT_DATE_OUTSIDE"):
        proportional_factors(dates, closes, [{"ex_date": 20261205, "a": 1.0, "b": -1.0}])


def test_quote_proxy_requires_raw_fill_evidence_and_limited_settlement_window():
    days = np.array([date(2026, 12, d) for d in range(1, 8)], dtype=object)
    codes = {"600519.SH": 0, "000651.SZ": 1}
    cube = np.repeat(np.array([10., 12., 9., 10., 100., 1000.])[None, None, :], 2, axis=0)
    cube = np.repeat(cube, len(days), axis=1)
    cube[0, 4, 0] = 11
    one_price = np.zeros(cube.shape[:2], dtype=bool)
    one_price[1, 1] = True
    selected = pd.DataFrame({"trade_date": [days[0], days[0], days[-1]],
                             "ts_code": ["600519.SH", "000651.SZ", "600519.SH"], "selected_rank": [1, 2, 1]})
    result = execute_seats(selected, days, (cube, one_price, codes), {d: i for i, d in enumerate(days)}, cutoff=days[-1])
    assert result.iloc[0]["h3_quote_proxy_net_40bp"] == pytest.approx(.096)
    assert result.iloc[1]["h3_proxy_status"] == "ONE_PRICE_ENTRY_BAR_EXCLUDED_FROM_PROXY"
    assert result.iloc[2]["h3_proxy_status"] == "NOT_MATURED"
    assert result.iloc[1:]["h3_quote_proxy_net_40bp"].isna().all()
