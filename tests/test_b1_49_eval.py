"""Directed execution, policy and ice funnel canaries without new scoring or fitting."""

import numpy as np
import pytest

import b1_48_eval as frozen
import b1_49_eval as upgrade


def _market(breadth, returns=None):
    count = len(breadth)
    market = np.zeros((count, 3))
    market[:, 2] = breadth
    return {"market": market, "market_ew_ret1": np.zeros(count) if returns is None else returns}


def test_hysteresis_keeps_both_equal_boundaries():
    breadth = [.2, .4, .4, .4, .41, .3, .3, .3, .29]
    rule = upgrade.market_policy(_market(breadth), {"limit_down_share": np.zeros(len(breadth))})
    assert rule.state.tolist() == [0, 0, 0, 0, 1, 1, 1, 1, 0]


def test_step_threshold_recovery_and_reset():
    raw = np.array([100, 30, 100, 60, 100, 100, 100, 30, 100, 100, 100])
    assert upgrade._step_caps(raw, np.ones(len(raw), dtype=bool)).tolist() == [
        100, 30, 30, 30, 60, 60, 100, 30, 30, 30, 100]
    bad = np.ones(len(raw), dtype=bool)
    bad[-2] = False
    assert upgrade._step_caps(raw, bad)[-1] == 30


def test_downside_excludes_today_but_crash_uses_today():
    n, t = 310, 300
    breadth, returns, limits = np.full(n, .45), np.full(n, -.002), np.zeros(n)
    returns[t] = -.03
    limits[t + 1] = .03
    rule = upgrade.market_policy(_market(breadth, returns), {"limit_down_share": limits})
    assert rule.sigma[t] == pytest.approx(.002)
    assert rule.p85[t] == pytest.approx(.002)
    assert rule.sigma[t + 1] > rule.sigma[t]
    assert rule.crash[t:t + 2].tolist() == [True, True]
    assert rule.raw_cap[t:t + 2].tolist() == [30, 30]


def test_sa_missing_survivors_are_identical_to_no_sa():
    rows = np.arange(10)
    extra = {"neg_cont_15": np.arange(10.), "max_ret_3": np.zeros(10),
             "volume_ratio_3_7": np.full(10, .60), "prior_panic_7": np.ones(10),
             "low_supported": np.ones(10), "log_range": np.ones(10),
             "vcr": np.linspace(.5, .7, 10), "sa": np.r_[np.nan, np.arange(9)]}
    extra["max_ret_3"][1] = .071
    extra["log_range"][2] = 0.
    excluded = upgrade._negcont_high(rows, extra, rows)
    no, _, no_stages = upgrade._ice_order(rows, rows, extra, rows, excluded, False)
    yes, values, yes_stages = upgrade._ice_order(rows, rows, extra, rows, excluded, True)
    assert excluded.tolist() == [9, 8, 7]
    assert no_stages == yes_stages == [10, 6, 6, 5]
    assert set(no) == set(yes) == {0, 3, 4, 5, 6}
    assert np.isfinite(values).all()


def _common(n=12, securities=12):
    data = _market(np.full(n, .19))
    shape = securities, n
    data.update(code=np.arange(securities), market_open=np.full(shape, 100.),
                market_close=np.full(shape, 100.), action_scale=np.ones(shape), action_shift=np.zeros(shape),
                buy_open=np.ones(shape, bool), sell_open=np.ones(shape, bool),
                early_trigger=np.zeros(securities, bool))
    policy = upgrade.MarketPolicy(np.full(n, .19), np.zeros(n, np.int8), np.zeros(n), np.zeros(n),
                                  np.zeros(n, bool), np.full(n, 30), np.full(n, 30))
    return data, policy


def _ranks(mapping, count):
    def day(by_rank):
        picks = np.array(by_rank, dtype=int)
        return frozen.DayRank(np.zeros(len(picks)), np.array([], dtype=int), np.array([]), picks, "test")
    return [(day(mapping.get(i, [])), day([])) for i in range(count)]


def test_a7_empty_slots_keep_cash_and_cap_after_fees():
    data, policy = _common()
    days = np.arange(1, 11)
    one = upgrade.replay_open(data, _ranks({0: [0]}, len(days)), policy, days, "A7_NO_SA", 3, 40)
    five = upgrade.replay_open(data, _ranks({0: list(range(5))}, len(days)), policy, days, "A6", 3, 40)
    assert one["buy"][1] == pytest.approx(five["buy"][1] / 5)
    assert one["filled"][0] == 1
    assert five["filled"][0] == 5
    regular = upgrade.replay_open(data, _ranks({i: list(range(5)) for i in range(9)}, len(days)),
                                  policy, days, "A6", 3, 40)
    assert np.max(regular["close_exposure"]) <= .30 + 1e-12


def test_delayed_early_proceeds_cannot_fund_same_turn_purchase():
    data, policy = _common()
    days = np.arange(1, 11)
    original = list(range(5))
    replacements = list(range(5, 10))
    data["early_trigger"][:5] = True
    data["sell_open"][:5, 3:5] = False
    ranks = _ranks({0: original, 3: replacements, 6: replacements}, len(days))
    book = upgrade.replay_open(data, ranks, policy, days, "A5", 3, 40)
    assert book["filled"][[0, 3, 6]].tolist() == [5, 0, 5]
    early = [row for row in book["recorded"] if row[8] == "BREAK_SIGNAL_LOW"]
    assert len(early) == 5
    assert all(row[2] == 2 and row[3] == 5 for row in early)


def test_trim_removes_only_available_positive_days():
    sample = np.array([.125, .0625, -.01, 0.])
    assert upgrade._trimmed_cagr(sample, 1)["removed"] == 1
    trim = upgrade._trimmed_cagr(sample, 3)
    assert trim["removed"] == 2
    assert trim["cagr"] == pytest.approx(.99 ** 126 - 1.)
