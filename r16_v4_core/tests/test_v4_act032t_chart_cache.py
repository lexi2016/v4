from datetime import date, timedelta
from hashlib import sha256
import os
import sys
from types import SimpleNamespace

import pytest

from v4_core.contracts.workbench import SAFETY_FLAGS
from v4_core.runner import native_workbench as wb
from v4_core.runner.state import json_bytes, writer_lease
from v4_core.runner.workbench_authority import ASSETS, FORMULA_ASSET, PREFIX_SCHEMA, formula_engine
from v4_core.runner.workbench_original_chart import ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256
from v4_core.workbench_chart_parallel import (
    InterpreterPoolExecutor, checked_formula_tail, exact_formula_tail, formula_workers,
)

DAY = "2026-12-04"
SYMBOLS = ("600020.SH", "600021.SH")


def _authority(data, generation, revised=()):
    def digest(value):
        return sha256(json_bytes(value)).hexdigest()

    members, paths = {}, {}
    root = data / "native_inputs" / DAY / "authority" / generation
    root.mkdir(parents=True, exist_ok=True)
    dates = [date.fromisoformat(DAY) - timedelta(days=lag) for lag in range(119, -1, -1)]
    for symbol in SYMBOLS:
        bars = [{
            "trade_date": int(day.strftime("%Y%m%d")),
            "open": "10.20", "high": "10.30", "low": "10.10", "close": "10.20", "vol": "1400",
            "amount_cny": "999" if i == 17 and symbol in revised else "1000",
        } for i, day in enumerate(dates)]
        value = {"schema": PREFIX_SCHEMA, "market": "A", "source_date": DAY, "generation": generation,
                 "input_sha256": "9" * 64, "symbol": symbol, "bars": bars, **SAFETY_FLAGS}
        engine = [{key: bar[key] for key in ("trade_date", "open", "high", "low", "close", "vol")} for bar in bars]
        member_sha = digest(value)
        paths[symbol] = root / f"{member_sha}.json"
        paths[symbol].write_bytes(json_bytes(value))
        members[symbol] = {"sha256": member_sha, "rows": len(bars), "first_date": dates[0].isoformat(),
                           "prefix_sha256": sha256(json_bytes(engine).removesuffix(b"\n")).hexdigest()}
    return {"generation": generation, "input_sha256": "9" * 64, "members": members}, paths


def _materialize(cfg, authority, source_sha):
    root = cfg.data_dir / "workbench_history"
    quotes = {symbol: {"price": 10.2, "amount_source": 1000} for symbol in SYMBOLS}
    with writer_lease(root, cfg.logs_dir, "test-managed-charts") as lease:
        return wb._materialize_authority_symbols(cfg, DAY, source_sha, authority, SYMBOLS, quotes, root, lease)


def test_exact_reuse_invalidates_one_symbol_and_rebinds_generation(tmp_path, monkeypatch):
    cfg = SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs")
    first, _ = _authority(cfg.data_dir, "a" * 64)
    rendered, parsed = [], []
    original_compute, original_read = wb.compute_original_marks, wb.read_authority_prefix

    def compute(engine, inputs, full, receipt):
        rendered.append(full[17]["amount_cny"])
        return original_compute(engine, inputs, full, receipt)

    def read(data, day, authority, symbol):
        parsed.append(symbol)
        return original_read(data, day, authority, symbol)

    monkeypatch.setattr(wb, "compute_original_marks", compute)
    monkeypatch.setattr(wb, "read_authority_prefix", read)
    cold = _materialize(cfg, first, "b" * 64)
    assert not cold[-1] and rendered == [1000, 1000] and parsed == list(SYMBOLS)
    assert {outcome[0] for outcome in cold[1].values()} == {"CREATED"}
    rendered.clear()
    parsed.clear()
    warm = _materialize(cfg, first, "b" * 64)
    assert not rendered and not parsed and not warm[-1]
    assert {outcome[0] for outcome in warm[1].values()} == {"REUSED"}
    assert warm[0] == cold[0] and warm[2:] == cold[2:]
    assert {s: item[1] for s, item in warm[1].items()} == {s: item[1] for s, item in cold[1].items()}

    second, _ = _authority(cfg.data_dir, "c" * 64, revised=[SYMBOLS[0]])
    assert second["members"][SYMBOLS[0]]["prefix_sha256"] == first["members"][SYMBOLS[0]]["prefix_sha256"]
    revised = _materialize(cfg, second, "d" * 64)
    assert not revised[-1] and rendered == [999] and parsed == list(SYMBOLS)
    assert revised[0][SYMBOLS[1]] == cold[0][SYMBOLS[1]]
    assert revised[0][SYMBOLS[0]][17]["amount_cny"] == 999
    for symbol in SYMBOLS:
        assert revised[1][symbol][1] != cold[1][symbol][1]
        assert revised[2][symbol]["cache_identity"]["history_sha256"] == revised[1][symbol][1]


def test_cache_corruption_rebuilds_but_corrupt_source_still_fails_closed(tmp_path):
    cfg = SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs")
    authority, paths = _authority(cfg.data_dir, "a" * 64)
    source_sha = "b" * 64
    before = _materialize(cfg, authority, source_sha)
    symbol = SYMBOLS[0]
    checkpoint = cfg.data_dir / wb.chart_checkpoint_path(DAY, symbol, source_sha, display=True)
    checkpoint.write_bytes(b"{}")
    rebuilt = _materialize(cfg, authority, source_sha)
    assert rebuilt[1][symbol] == ("REBUILT", before[1][symbol][1])
    assert not rebuilt[-1]

    source_data = paths[symbol].read_bytes()
    paths[symbol].write_bytes(b"{}")
    failed = _materialize(cfg, authority, source_sha)
    assert set(failed[0]) == {SYMBOLS[1]}
    assert failed[-1][symbol] == "CAPTURE_MEMBER_DIGEST_MISMATCH"
    paths[symbol].write_bytes(source_data)
    retried = _materialize(cfg, authority, source_sha)
    assert retried[1][symbol] == ("REUSED", before[1][symbol][1])


@pytest.mark.skipif(InterpreterPoolExecutor is None, reason="isolated interpreters need CPython 3.14")
def test_formula_workers_only_run_pinned_math_without_io(tmp_path):
    rows = [{"trade_date": 20261204, "open": "10", "high": "11", "low": "9", "close": "10", "vol": "100"}]
    expected = checked_formula_tail(formula_engine(), rows, ORIGINAL_FORMULA_SHA256)
    attempted = tmp_path / "forbidden.txt"
    with formula_workers(2, (ASSETS / "formula_engine.py").read_bytes(), ORIGINAL_ENGINE_SHA256,
                         (ASSETS / FORMULA_ASSET).read_bytes(), ORIGINAL_FORMULA_SHA256) as pool:
        assert pool.submit(exact_formula_tail, rows).result() == expected
        assert pool.submit(os.getpid).result() == os.getpid()
        with pytest.raises(PermissionError, match="WORKBENCH_CHART_COMPUTE_IO_DENIED"):
            pool.submit(open, str(attempted), "w").result()
        with pytest.raises(PermissionError, match="WORKBENCH_CHART_COMPUTE_IO_DENIED"):
            pool.submit(sys.audit, "socket.connect", None, ("127.0.0.1", 1)).result()
        with pytest.raises(PermissionError, match="WORKBENCH_CHART_COMPUTE_IO_DENIED"):
            pool.submit(sys.audit, "os.fork").result()
    assert not attempted.exists()
