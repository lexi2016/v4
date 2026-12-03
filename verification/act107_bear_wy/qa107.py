"""Deterministic synthetic oracle, independent of local market bytes."""
import numpy as np

from study107 import endpoint, net, overlap, paired, prototype_states, quote_status, readiness, summary


def checks():
    o = np.array([10., 10., 10., 10.])
    h = np.array([10.5, 11., 10.5, 10.5])
    low = np.array([9.7, 6., 9., 9.])
    c = np.array([10., 10., 10.3, 10.25])
    j = np.array([9., 14., np.nan, 10.])
    vr = np.array([.849, 1.4, np.nan, .85])
    states = prototype_states(o, h, low, c, j, vr, np.array([100. / 9., 13., 11., np.nan]),
                              np.array([10., 10., 10.29, np.nan]),
                              np.array([10., 10., 10.3/.85, 9.]))
    np.testing.assert_array_equal(states, [[1, 0, -1, -1], [0, 1, -1, 0], [0, 0, 1, -1]])

    one = np.ones(3, dtype=bool)
    for board, pct in (("MAIN", .095), ("GEM", .195), ("STAR", .195), ("BJ", .295)):
        price = np.array([100., 100 * (1 + pct), 100 * (1 + pct) * (1 - pct)])
        quote, down = quote_status(one, price, board)
        np.testing.assert_array_equal(quote, [3, 2, 1])
        np.testing.assert_array_equal(down, [False, False, True])
    q, _ = quote_status(np.array([False, True]), np.array([100., 100.]), "A_BOARD_UNRESOLVED")
    np.testing.assert_array_equal(q, [1, 3])

    op = np.arange(10., 16.)[:, None]
    close = op + 1.
    status = np.array([1, 1, 2, 1, 0, 1], dtype=np.uint8)[:, None]
    down = np.array([False, False, False, True, False, False])[:, None]
    np.testing.assert_array_equal(readiness(status)[:, 0], [True, False, False, False, False, False])
    out, one_down = endpoint(op, close, status, down, 3)
    np.testing.assert_allclose(out[:, 0], [14./11, np.nan, 16./13, np.nan, np.nan, np.nan], equal_nan=True)
    np.testing.assert_array_equal(one_down[:, 0], [True, False, False, False, False, False])
    np.testing.assert_allclose(net(np.array([1.]), 40), [.997/1.001 - 1.])
    assert summary(np.arange(-2., 3.)) == {"n": 5, "mean": 0., "median": 0., "win_rate": .4, "ES05": -2.}
    near = paired(np.array([.03, .07, .15]), np.array([.02, .04, np.nan]), 3)
    assert near["matched_days"] == 2
    np.testing.assert_allclose([near["mean"], near["day_cluster_t"]], [.02, 2.])
    selected = np.array([[True], [False], [True]])
    assert overlap(selected, None, None)["status"] == "CANNOT_CONFIRM"


if __name__ == "__main__":
    checks()
    print("SYNTHETIC_CHECKS_PASS")
