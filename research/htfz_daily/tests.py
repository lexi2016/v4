"""Deterministic, offline fixtures. None of these tests opens a prohibited observation."""
import os
import socket
from types import SimpleNamespace as NS

from .io import INPUT, ROOT, PIT, dates_ok, gate_required, json, np, read, verified
from .ledger import slots, opening
from .proposal import Anchor, Demand, transition, whole_exit, window_features


def run():
    checks = []

    def ok(name, good):
        if not good:
            raise AssertionError(name)
        checks.append([name, "PASS"])

    def blocked(name, function, kind):
        try:
            function()
        except kind:
            ok(name, True)
        else:
            raise AssertionError(name)

    gate_required()
    blocked("write_protected", lambda: os.close(os.open(ROOT / "inputs.json", os.O_WRONLY)), PermissionError)
    blocked("shared_root", lambda: os.stat(INPUT["shared"]), PermissionError)
    blocked("whole_price_metadata", lambda: os.stat(INPUT["price"]), PermissionError)
    blocked("out_of_window_fixture", lambda: os.stat(ROOT / "checks" / "2022.parquet"), PermissionError)
    with socket.socket() as sock:
        blocked("no_bind", lambda: sock.bind(("127.0.0.1", 0)), PermissionError)
    ok("sealed_IS", all(verified(x) for x in read(PIT / "manifest.json")["files"]))
    blocked("bad_date", lambda: dates_ok(["2022-01-01"]), ValueError)
    dates_ok(["2006-01-04", "2021-12-31"])
    ok("cut_date", True)
    ok("clock", slots("R08", 10, 3) == 0 and slots("R03", 10, 3) == 3)
    blocked("not_a_sale", lambda: slots("R03", 1, 2), ValueError)
    size = np.array([[3., 3., 2., 2., 2.]])
    v0 = np.ones(1)
    score, _, _ = window_features(np.array([[2., 0., 2., 2., 1.]]), np.full_like(size, 2.),
                                  np.zeros_like(size), size, v0, v0)
    ok("drop_earliest_tie", np.isclose(score[0], 1 / 9))
    flat = np.ones_like(size)
    score, _, _ = window_features(flat, flat, flat, size, v0, v0)
    ok("flat_zero", score[0] == 0)
    v = NS(**{k: np.full((1, 64), val) for k, val in
              (("tradable", True), ("live", True), ("ok", True), ("elig", True), ("resume", False),
               ("lu", False), ("ld", False), ("o", 9.), ("h", 13.), ("l", 9.),
               ("c", 9.), ("size", 1.))})
    v.seeds = [[] for _ in range(64)]
    x = Anchor(0, 0, .5, 8., 10., 2., -5)
    v.seeds[0].append(x)
    policy = Demand(v, bitmap=False)
    policy.offer(0, {}, set())
    policy.offer(1, {}, set())
    v.c[0, 2:4] = 11.
    v.size[0, 2:4] = 2.
    ok("first_cross_too_early", transition(v, x, 2, 1)[0] == "TOO_EARLY")
    ok("must_not_wait_again", not policy.offer(2, {}, set()) and not policy.active and not policy.offer(3, {}, set()))
    v.c[0, 2], v.size[0, 2] = 10., 1.
    ok("minimum_pullback", transition(v, x, 3, 1)[0] == "CONFIRM")
    v.l[0, 3] = 7.
    ok("D_low_guard", transition(v, x, 3, 1)[0] == "BROKEN")
    v.l[0, 3], v.tradable[0, 3] = 8., False
    ok("halt_kills", transition(v, x, 3, 1)[0] == "HALT")
    v.tradable[0, 3] = True
    v.c[0, 3:6], v.c[0, 6], v.size[0, 6] = 9., 11., 3.
    ok("last_reclaim", transition(v, x, 6, 1)[0] == "CONFIRM")
    v.lu[0, 1] = True
    ok("limit", opening(v, 0, 1, True) == "LIMIT_UP")
    v.c[0, 39] = 8.5
    ok("no_profit_taking", whole_exit(v, 0, 0, 38, 8.) is None)
    ok("day_40", whole_exit(v, 0, 0, 39, 8.) == "TRAIL_10")
    v.live[0, 59] = False
    ok("time_exit_pending", whole_exit(v, 0, 0, 59, 8.) == "TIME_60")
    print(json.dumps(dict(total=len(checks), checks=checks, status="PASS")))


if __name__ == "__main__":
    run()
