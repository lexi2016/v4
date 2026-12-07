"""Synthetic cutoff, frozen route, funding, and exclusive-latch checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
import pandas as pd

from act134b import start_marker
from features import Market
from policy import B1, DUAL, PFT, TC, TRI, pool_index, portfolio_plan
from reporting import absolute_go, relative_winner
from settlement import Line, OPEN, settle


def synthetic_market(days=320, names=14):
    calendar = pd.bdate_range("2005-12-30", periods=days+1)
    codes = pd.Index([f"{i:06d}.SZ" for i in range(names)])
    cube = np.ones((names,days+1,11))
    pool = np.tile(np.arange(names),days).astype(np.int32)
    return Market(calendar, calendar[1:], codes, cube, pool, np.arange(days+1)*names, 1, days)


def test_index():
    market = synthetic_market()
    changes = 1 + .005 + .02*np.sin(np.arange(len(market.axis))/19)
    market.cube[0,:,0:4] = np.cumprod(changes)[:,None]
    before = pool_index(market)
    assert len(before) == len(market.sessions) and before.s_t.iloc[:270].isna().all()
    assert before.s_t.iloc[270:].notna().all() and before.s_t.dropna().between(0,1).all()
    assert np.isclose(before.pool_ew_return.iloc[0], (changes[1]-1)/len(market.codes))
    market.cube[0,305,0:4] *= 2
    after = pool_index(market)
    pd.testing.assert_frame_equal(before.iloc[:304], after.iloc[:304])
    assert before.pool_ew_return.iloc[304] != after.pool_ew_return.iloc[304]


def test_route_matrix():
    axis = np.array([1,2,3,4,5,4])
    index = pd.DataFrame({"s_t":[.5]*len(axis)})
    books = {arm:{d:(np.arange(14),np.ones(14)) for d in range(len(axis))} for arm in (B1,PFT,TC)}
    ctx = SimpleNamespace(confirmed=axis, raw=np.array([1,2,3,4,5,3]), index=index, books=books)
    for r_exempt in (False,True):
        p1 = portfolio_plan(ctx,TRI,r_exempt)
        p2 = portfolio_plan(ctx,DUAL,r_exempt)
        for day in range(6):
            allot = lambda lines: [(x.owner,x.seats,x.weight) for x in lines]
            a,b = allot(p1(day)),allot(p2(day))
            if day not in (3,5):
                assert a == b
            if day == 0:
                assert np.isclose(sum(p[-1] for p in a),1 if r_exempt else .5)
            if day == 3:
                assert [(label, n) for label,n,_ in a] == [(B1,3),(TC,7)]
                assert [(label, n) for label,n,_ in b] == [(B1,10)]
            if day == 4:
                assert not a and not b
            if day == 5:
                assert all(row[0] != TC for row in a)


def test_accounting():
    market = synthetic_market(28)
    states = np.full((len(market.sessions),len(market.codes)), OPEN, dtype=np.int8)
    execution = SimpleNamespace(entry=states, exit=states)
    raw = np.r_[np.full(11,4), np.full(17,5)]
    market.cube[:, market.row(6), [0,2]] = .995
    const_rank = np.arange(10)
    def plan(day):
        if day >= 11:
            return ()
        owner = B1 if day < 5 else TC
        return (Line(owner,10,1.,5,True,const_rank,buy_limit=10),)
    result = settle(market,execution,plan,raw,TRI,60,effective_regime=raw)
    c = result.curve
    assert c.positions.max() == 10 and not c.close_mark_over_15pct.any()
    assert c.internal_crosses.sum() == 10 and c.renewals.sum() == 10
    assert result.states["r5_residual_position_days"] > 0
    assert c.iloc[-1].positions == 0 and c.iloc[-1].cash_share == 1
    assert np.isclose(c.iloc[-1].observed_nav, .994)
    assert np.max(c.offset_ratio) <= 1
    assert c.loc[c.execution_confirmed_regime == 5,["internal_crosses","renewals"]].eq(0).all().all()
    assert c.filter(like="slot_").notna().sum(axis=1).equals(c.positions)


def test_latch_and_gates():
    with TemporaryDirectory() as temp:
        path = Path(temp)/"once.json"
        start_marker(path,{"count":1})
        try:
            start_marker(path,{"count":2})
        except FileExistsError:
            pass
        else:
            raise RuntimeError("Blind latch admitted a second launch")
        assert '"count": 1' in path.read_text()
    metrics = {
        TC:{"40":{"expectancy":.01},"60":{"expectancy":.01,"r4_excess_total_return":.1}},
        TRI:{"40":{"win_rate":.53},"60":{"annualized":.09,"sharpe":1.,"max_dd":-.15,"calmar":.6,
                                       "median_trade":.002}},
        DUAL:{"40":{"win_rate":.5},"60":{"annualized":.07,"sharpe":.7,"max_dd":-.18,"calmar":.4,
                                        "median_trade":.001}},
    }
    assert relative_winner(metrics)["verdict"] == "PASS_TRICORE_V4"
    assert absolute_go(metrics,TRI)["verdict"] == "GO" and absolute_go(metrics,DUAL)["verdict"] == "NO_GO"
    metrics[TC]["60"]["expectancy"] = 0
    assert relative_winner(metrics)["verdict"] == "PASS_DUALCORE_TC_STOP_LOSS"


def run():
    for check in (test_index,test_route_matrix,test_accounting,test_latch_and_gates):
        check()
        print(f"PASS {check.__name__}",flush=True)
