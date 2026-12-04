from base64 import b64decode
import csv
import gzip
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import b1_49_r1_mac_replay as run


def test_strict_trials_fail_closed_with_no_signal_witness(monkeypatch):
    days = np.arange(2)
    data = {"calendar": np.array([20230103, 20230104]), "market": np.array([[0., 0., .2], [0., 0., .4]])}
    policy = SimpleNamespace(state=np.zeros(2, dtype=int))
    rank = SimpleNamespace(picks=[])
    ranking = [(rank, rank)] * 2
    grid = {key: ranking for key in ("base", "no_sa", "with_sa")}
    monkeypatch.setattr(run.legacy, "stress_mask", lambda *_args: np.zeros(2, dtype=bool))
    rows = run._strict_attempts(data, {}, {}, days, grid, policy, [rank, rank])
    assert len(rows) == 24
    assert {r["reason"] for r in rows} == {"SIGNAL_CLOSE_OR_AVAILABLE_AT_AFTER_FREEZE"}
    assert all(r["status"] == "UNKNOWN" and r["returned_nav"] is None and r["filled_quantity"] is None for r in rows)


def test_archive_attribution_uses_carry_mark_and_distinguishes_settled_and_open():
    days = np.arange(4)
    missing = float("nan")
    data = {"calendar": np.array([20230103, 20230104, 20230105, 20230106]),
            "codes": ["000001.SZ", "600000.SH"], "market": np.array([[0., 0., .4], [0., 0., .2],
                                                                  [0., 0., .1], [0., 0., .4]]),
            "market_close": np.array([[missing, 110., missing, 150.],
                                      [missing, missing, 85., 95.]]),
            "action_scale": np.ones((2, 4)), "action_shift": np.zeros((2, 4))}
    first = run.legacy.Lot(0, 0, 0, 1, 100., 102., 100., 3)
    second = run.legacy.Lot(1, 1, 1, 2, 100., 204., 200., 4)
    exits = {(0, 0): (3, 125., 122., 125., 3., (0, 0, 1, 3, 102., 20. / 102, None))}
    raw = run.legacy.INITIAL
    book = {"nav": raw + np.array([0., 8., -26., 6.]), "paid": np.array([0., 2., 4., 3.]),
            "buy": np.array([0., 100., 200., 0.]), "sell": np.array([0., 0., 0., 125.])}
    lots, marks = io.StringIO(), io.StringIO()
    result = run._attribute(data, days, book, [first, second], exits, 3, 40,
                            csv.writer(lots), csv.writer(marks))
    assert result["economic_lots"] == 2 and result["marked_open_lots"] == 1
    assert result["per_lot_day_rows"] == 5 and result["sum_net_pnl"] == pytest.approx(6.)
    assert all(error <= run.NAV_TOLERANCE for error in result["nav_pnl_residual_max_cny"].values())
    assert "CARRY_LAST_MARK" in marks.getvalue()
    assert "SETTLED_LEGACY" in lots.getvalue() and "MARKED_OPEN_LEGACY" in lots.getvalue()


def test_signed_pit_identity_preserves_unknown_and_candidate_identity():
    days = np.arange(2)
    data = {"calendar": np.array([20230103, 20230104]), "codes": ["301030.SZ", "688001.SH"]}
    axis = {(1, 0): [("A6", 0, 1)], (1, 1): [("S0_STATIC_50_50", 1, 2)]}
    proof = run._identity(data, days, axis)
    assert proof["candidate_queries"] == 2 and proof["arm_memberships"] == 2
    assert all(mode["unknown_rows"] == 2 and mode["evidence_bound_rows"] == 0 for mode in proof["modes"].values())
    rows = json.loads(gzip.decompress(b64decode(proof["detail"]["encoded"])))
    assert [r[3] for r in rows] == ["CHINEXT", "STAR"]
    assert all(r[-1][:2] == ["UNKNOWN", None] for r in rows)
