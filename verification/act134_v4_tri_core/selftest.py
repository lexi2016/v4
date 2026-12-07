"""Targeted fixtures for cutoff, EDGE, slot settlement, and state transitions."""
from datetime import date
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from features import Market, edge20, one_security
from inputs import digest, file_identity, projected
from metrics import measures, nw_t
from routes import hysteresis
from settlement import AMBIGUOUS, BLOCK, OPEN, EMPTY, Line, classify, settle, settle_standalone


def scalar_edge(prices):
    """Independent direct evaluation of the authors' scalar estimator."""
    o, h, lo, c = np.log(prices.T)
    mid = (h + lo) / 2
    tau = (h[1:] != lo[1:]) | (lo[1:] != c[:-1])
    po = np.mean(tau & (o[1:] != h[1:])) + np.mean(tau & (o[1:] != lo[1:]))
    pc = np.mean(tau & (c[:-1] != h[:-1])) + np.mean(tau & (c[:-1] != lo[:-1]))
    if tau.sum() < 2 or not po or not pc:
        return np.nan
    r1, r2 = mid[1:] - o[1:], o[1:] - mid[:-1]
    r3, r4, r5 = mid[1:] - c[:-1], c[:-1] - mid[:-1], o[1:] - c[:-1]

    def center(ret):
        return ret - tau * ret.mean() / tau.mean()

    x1 = -4 * center(r1) * r2 / po - 4 * center(r3) * r4 / pc
    x2 = -4 * center(r1) * r5 / po - 4 * center(r5) * r4 / pc
    a, b = np.var(x1), np.var(x2)
    price = ((b * x1.mean() + a * x2.mean()) / (a + b)
             if a + b > 0 else (x1.mean() + x2.mean()) / 2)
    return np.sqrt(abs(price))


def inputs_case(work):
    with tempfile.TemporaryDirectory(prefix="synthetic_cutoff_", dir=work) as temp:
        path = Path(temp) / "cutoff.parquet"
        schema = pa.schema([("value", pa.int64()), ("trade_date", pa.date32()),
                            ("do_not_project", pa.string())])
        with pq.ParquetWriter(path, schema) as writer:
            writer.write_table(pa.Table.from_pylist([
                {"value": 10, "trade_date": date(2021, 12, 30), "do_not_project": "x"},
                {"value": 11, "trade_date": date(2021, 12, 31), "do_not_project": "y"},
            ], schema))
            writer.write_table(pa.Table.from_pylist([
                {"value": 1000, "trade_date": date(2022, 1, 4), "do_not_project": "z"},
            ], schema))
        pin = {"status": "ADMITTED", "path": str(path), "sha256": digest(path),
               "bytes": path.stat().st_size, "identity": file_identity(path.stat())}
        proof = {}
        got = pd.concat(projected("test", pin, ["trade_date", "value"], 1, proof))
        assert got.value.tolist() == [10, 11]
        assert proof["test"]["post_2021_rows_read"] == 0
        assert proof["test"]["future_groups_not_decoded"] == 1
        assert proof["test"]["payload_read_blocked_violations"] == 0
        path.write_bytes(path.read_bytes() + b"mutation")
        try:
            list(projected("test", pin, ["trade_date", "value"], 1, {}))
        except RuntimeError as err:
            assert "identity changed" in str(err)
        else:
            raise AssertionError("Changed source was accepted")


def rolling_case():
    rng = np.random.default_rng(4)
    o, c = 10 + rng.random((2, 140))
    x = np.column_stack((o, np.maximum(o, c) + rng.random(len(o)),
                         np.minimum(o, c) - rng.random(len(o)), c))
    x[30] = x[29, 3]  # flat/no-change reference contribution
    expected = [scalar_edge(x[i - 19:i+1]) for i in range(19, len(x))]
    np.testing.assert_allclose(edge20(x)[19:], expected, atol=2e-14, rtol=0)
    assert np.isnan(edge20(np.ones((20, 4)))[-1])
    x[40] = np.nan
    assert np.isnan(edge20(x)[40:60]).all()
    assert np.isfinite(edge20(x)[60])
    quotes = np.c_[x, np.full(len(x), 100), np.linspace(1000, 1200, len(x)), x, np.ones(len(x))]
    full = one_security(quotes)
    altered = quotes.copy()
    altered[100:] *= 3
    np.testing.assert_allclose(full[:100], one_security(altered)[:100], atol=0, rtol=0, equal_nan=True)


def settlement_case():
    sessions = pd.bdate_range("2021-10-01", periods=25)
    market = Market(sessions, sessions, pd.Index([f"60000{i}.SH" for i in range(10)]),
                    np.full((10, 25, 11), 10.0), np.empty(0), np.zeros(26), 0, 15)
    class Quotes:
        def __init__(self):
            self.entry = np.full((25, 10), OPEN)
            self.exit = self.entry.copy()

    ex = Quotes()
    ranks = np.arange(5, dtype=np.int32)
    reg = np.full(25, 3)
    one = lambda day: (Line("TC", 5, 1.0, 5, False, ranks),) if day == 0 else ()
    path = settle(market, ex, one, reg, "cost_fixture", 60)
    assert path.complete and len(path.trades) == 5
    np.testing.assert_allclose(path.curve.observed_nav.iloc[-1], .994, atol=1e-14, rtol=0)
    np.testing.assert_allclose(path.trades.net, -.006, atol=1e-14, rtol=0)

    # ACT132 settlement parity: 5 of a five-sleeve book pay exactly 60bp
    # on the funded NAV, i.e. a 12bp change to the full cash path.
    rotated = settle_standalone(market, ex, one, reg, "five_cash_parity", 60, number_of_sleeves=5)
    assert rotated.complete and rotated.states["funded_sleeves"] == 5
    np.testing.assert_allclose(rotated.curve.observed_nav.iloc[-1], .9988, atol=1e-14, rtol=0)
    wide = lambda day: (Line("TC", 5, 1.0, 5, False, ranks),) if day < 5 else ()
    rotated = settle_standalone(market, ex, wide, reg, "fully_funded", 0, number_of_sleeves=5)
    assert rotated.complete and rotated.states["max_simultaneous_lots"] == 25
    assert len(rotated.trades) == 25 and rotated.curve.cash_share.min() >= -1e-12
    np.testing.assert_allclose(rotated.curve.observed_nav, 1.0, rtol=0, atol=1e-14)
    ex.exit[6:8, 0] = BLOCK
    path = settle(market, ex, one, reg, "delayed_fixture", 40)
    assert path.complete and path.trades.loc[path.trades.symbol == 0, "closed"].item() == 8
    ex.exit[8, 0] = AMBIGUOUS
    path = settle(market, ex, one, reg, "ambiguous_fixture", 40)
    assert not path.complete and path.trades.complete.sum() == 4
    assert measures(path)["path_status"] == "OBSERVED_ONLY"

    ex = Quotes()
    def transfer(day):
        if day == 0:
            return (Line("A", 5, .50, 5, False, ranks),)
        if day == 5:
            return (Line("B", 5, .50, 5, False, ranks),)
        return ()
    path = settle(market, ex, transfer, reg, "cross_fixture", 60, integrated=True)
    assert path.trades.origin.eq("A").all() and path.trades.owner.eq("B").all()
    assert path.curve.internal_crosses.sum() == 5 and len(path.trades) == 5
    np.testing.assert_allclose(path.curve.observed_nav.iloc[-1], .997, atol=1e-14, rtol=0)
    ex = Quotes()
    def renew(day):
        return (Line("TC", 5, 1.0, 5, True, ranks),) if day in (0, 5) else ()
    path = settle(market, ex, renew, reg, "renew_fixture", 60)
    assert path.curve.renewals.sum() == 5 and path.trades.closed.eq(11).all()
    rotated = settle_standalone(market, ex, renew, reg, "sleeve_renew", 60, number_of_sleeves=5)
    assert rotated.curve.renewals.sum() == 5 and rotated.trades.closed.eq(11).all()
    np.testing.assert_allclose(rotated.curve.observed_nav.iloc[-1], .9988, atol=1e-14, rtol=0)
    assert (path.curve.positions <= 5).all()
    assert hysteresis(np.array([3, 3, 4, 3, 4, 4, 0, 5, 5])).tolist() == [0, 3, 3, 3, 3, 4, 0, 4, 5]
    assert nw_t(np.array([.01, .03, -.01, .015]))[0] > 0
    previous = np.array([[10, 11, 9, 10, 5, 50, 10, 11, 9, 10, 1]] * 4, dtype=float)
    q = previous.copy()
    q[0, [0, 1, 2, 3, 6, 7, 8, 9]] = 11
    q[1, [0, 1, 2, 3, 6, 7, 8, 9]] = 9
    q[2, 4] = 0
    q[3] = np.nan
    e, x = classify(q, previous, np.full(4, 10), np.full(4, 40))
    assert e[:3].tolist() == [BLOCK, OPEN, BLOCK] and x[:3].tolist() == [OPEN, BLOCK, BLOCK]


def run(work):
    inputs_case(work)
    rolling_case()
    settlement_case()
    print("PASS synthetic physical cutoff, identity mutation, scalar EDGE, causal features, settlement, NTB and hysteresis")
