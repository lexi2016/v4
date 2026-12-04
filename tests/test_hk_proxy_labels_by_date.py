import numpy as np
import pandas as pd
import pytest

from upstreams.v3_shared_data.shared_data import hk_0_2


def test_hk_proxy_labels_preserve_daily_ranks_and_skip_thin_sessions():
    records = []
    for symbol in range(1, 81):
        for date in ("20261203", "20261204"):
            # Interleave dates, duplicate index labels, and rank the same
            # symbols in opposite orders on the two full sessions.
            amount = symbol if date == "20261204" else 81 - symbol
            records.append((symbol, date, 6.0, 4.0, 10.0, amount))
    for symbol in range(1, 80):
        records.append((symbol, "20261207", 6.0, 4.0, 10.0, symbol))
    records.append((1, None, 6.0, 4.0, 10.0, 81))
    frame = pd.DataFrame(
        records, columns=["code_norm", "trade_date_compact", "intraday_high_pct", "pct_chg", "pre_close", "amount"]
    )
    frame["code_norm"] = frame["code_norm"].map(lambda code: f"HK.{code:05d}")
    frame.index = frame.index // 2

    output, proxies = hk_0_2._add_proxy_labels(frame)
    expected = {
        "20261203": [f"HK.{code:05d}" for code in range(1, 21)],
        "20261204": [f"HK.{code:05d}" for code in range(80, 60, -1)],
    }
    assert proxies == expected
    assert output.index.equals(frame.index)
    assert output[list(frame.columns)].equals(frame)
    flags = ["is_intraday_top20", "is_close_top20", "is_daily_tradable_proxy"]
    for date, codes in expected.items():
        group = output[output["trade_date_compact"].eq(date)]
        for flag in flags:
            assert set(group.loc[group[flag].eq(1), "code_norm"]) == set(codes)
    skipped = output[output["trade_date_compact"].isna() | output["trade_date_compact"].eq("20261207")]
    assert skipped[flags].to_numpy().sum() == 0


def test_hk_inference_uses_fixed_reduction_order_inside_threaded_caller(monkeypatch):
    joblib = pytest.importorskip("joblib")
    heuristics = ["memory_score", "active_score", "crash_reflow_score", "oversold_score", "hybrid_score"]
    frame = pd.DataFrame({"feature": [1.0, 2.0], **dict.fromkeys(heuristics, [0.0, 0.0])})
    monkeypatch.setattr(hk_0_2, "_heuristic_scores", lambda frame: frame)

    class FrozenPredictor:
        def predict_proba(self, values):
            backend, _ = joblib.parallel.get_active_backend()
            assert backend.effective_n_jobs(4) == 1
            return np.array([[0.25, 0.75], [0.5, 0.5]])

    models = dict.fromkeys(("hgb_depth6", "extra_trees", "random_forest", "logit"), FrozenPredictor())
    with joblib.parallel_config(backend="threading", n_jobs=4):
        scored = hk_0_2._score_with_strategies(frame, models, ["feature"])
        backend, _ = joblib.parallel.get_active_backend()
        assert backend.effective_n_jobs(4) == 4
    assert scored["score_prob_active"].tolist() == [0.75, 0.5]
