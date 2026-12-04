"""Regression checks for B1-50 legacy-source date and ranking boundaries."""

from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import b1_50_sources as sources


def test_kb_uses_observable_breadth_gates_volume_and_limit_veto():
    n = 25
    market_up = [60] * 20 + [40, 50, 60, 40, np.nan]
    frame = pd.DataFrame({
        "stock_code": ["000001"] * n,
        "pc_calc": [1] * 19 + [-1] + [1] * 5,
        "volume": [100] * n,
        "market_up_count": market_up,
        "market_down_count": [100 - value for value in market_up],
        "primary_buy_signal": [True] * n,
        "secondary_buy_signal": [True] * n,
        "zge_white_line": [2] * 23 + [1, 2],
        "zge_yellow_line": [1] * n,
        "is_limit_up_est": [False] * 22 + [True, False, False],
    })
    eligible, observed_breadth = sources._kb_mask(frame)
    assert not eligible.iloc[:19].any()
    assert eligible.iloc[19:].tolist() == [True, True, False, False, False, False]
    assert observed_breadth.iloc[-1] == np.bool_(False)


def test_geometric_kb_never_uses_future_volume():
    n = 20
    frame = pd.DataFrame({
        "stock_code": ["000001"] * n + ["000002"] * n,
        "pc_calc": ([-1] * 19 + [1]) * 2,
        "volume": [100] * n + [100] * 19 + [2000],
        "market_up_count": 60,
        "market_down_count": 40,
        "primary_buy_signal": True,
        "secondary_buy_signal": True,
        "zge_white_line": 2,
        "zge_yellow_line": 1,
        "is_limit_up_est": False,
    })
    qualifies, _ = sources._kb_mask(frame)
    assert np.flatnonzero(qualifies).tolist() == [39]


def test_rank_ties_follow_original_deterministic_symbol_order():
    assert sources._rank([("600001.SH", 12.0), ("000002.SZ", 12.0), ("000001.SZ", 11)], 2) == [
        "000002", "600001",
    ]


def test_signed_projection_retains_exact_symbols_dates_and_dated_membership():
    table = pa.Table.from_pylist([
        {"ts_code": "000001.SZ", "trade_date": "2026-12-01"},
        {"ts_code": "000001.SZ", "trade_date": "20261203"},
        {"ts_code": "000002.SZ", "trade_date": "20261203"},
        {"ts_code": "000002.SZ", "trade_date": "20261204"},
        {"ts_code": "00700.HK", "trade_date": "20261201"},
    ])
    logical = SimpleNamespace(schema_arrow=table.schema, iter_batches=lambda **_: table.to_batches())
    partitions, _, rows = sources._stream_shards(
        [logical], ["ts_code", "trade_date"], ["000001.SZ", "000002.SZ"], 20261201, 20261203,
        2, {20261203: {"000002.SZ"}},
    )
    assert rows == 2
    assert [pa.concat_tables(parts).to_pylist() for parts in partitions] == [
        [{"ts_code": "000001.SZ", "trade_date": 20261201}],
        [{"ts_code": "000002.SZ", "trade_date": 20261203}],
    ]


def test_frozen_inputs_reject_hash_mismatch():
    with pytest.raises(RuntimeError, match="B150_CHANGED_SOURCE_BYTES"):
        sources._verified(Path(__file__), "0" * 64)


def test_dated_reader_only_projects_one_exact_session():
    table = pa.Table.from_pylist([
        {"ts_code": "000001.SZ", "trade_date": "20261203"},
    ])
    logical = SimpleNamespace(schema_arrow=table.schema, read=Mock(return_value=table))
    _, _, rows = sources._stream_shards(
        [(logical, 20261203)], ["ts_code", "trade_date"], ["000001.SZ"],
        20261201, 20261203, 1, {20261203: {"000001.SZ"}},
    )
    assert rows == 1
    logical.read.assert_called_once_with(
        columns=["ts_code", "trade_date"], filters=[("trade_date", "=", "20261203")],
    )
