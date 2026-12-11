import json
import signal
from time import sleep

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

from ops import publish_research_panel_runtime_receipt as publisher
from ops import research_panel_logical as logical


def logical_anchor(tmp_path, *, coerce_overlay_date=False):
    def block(label, symbols, dates, *, scope):
        path = tmp_path / f"{label}.parquet"
        pq.write_table(pa.table({"ts_code": symbols, "trade_date": dates}), path, row_group_size=2)
        return path, logical.descriptor(path, symbols=scope)

    first, base = block("base", ["600001.SH", "600002.SH", "600003.SH"], [20261210, 20261211, 20991231], scope=None)
    overlay_dates = [20261210, 20261211, 20991230]
    if coerce_overlay_date:
        overlay_dates = list(map(str, overlay_dates))
    _, overlay = block("overlay", ["600001.SH", "600001.SH", "600005.SH"], overlay_dates, scope=["600001.SH"])
    anchor = tmp_path / "anchor.parquet"
    anchor.write_bytes(logical.anchor_bytes(pq.read_schema(first), [base, overlay], rows=3,
                                          excluded_symbols=["600003.SH"]))
    return anchor


@pytest.mark.parametrize("coerce_overlay_date", [False, True])
def test_logical_date_projection_matches_full_reader(tmp_path, coerce_overlay_date):
    anchor = logical_anchor(tmp_path, coerce_overlay_date=coerce_overlay_date)
    reader = logical.parquet.ParquetFile(anchor)
    dates = set()
    for batch in reader.iter_batches(columns=["trade_date"], batch_size=2):
        dates.update(str(value) for value in pc.unique(batch.column(0)).to_pylist())
    assert dates == {"20261210", "20261211"}
    assert publisher._artifact_dates(anchor) == dates


def test_logical_date_projection_refuses_changed_block(tmp_path):
    anchor = logical_anchor(tmp_path)
    (tmp_path / "overlay.parquet").touch()
    with pytest.raises(publisher.EvidenceError, match="POINTER_ARTIFACT_UNREADABLE"):
        publisher._artifact_dates(anchor)


def test_cli_phase_timeout_is_typed_and_restores_timer(capsys):
    previous = signal.getsignal(signal.SIGALRM)
    with pytest.raises(publisher.EvidencePhaseTimeout, match="A_EVIDENCE"):
        publisher._run_cli_phase("A_EVIDENCE", 0.02, sleep, 1)
    assert signal.getsignal(signal.SIGALRM) == previous
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    event = json.loads(capsys.readouterr().err)
    assert (event["phase"], event["status"]) == ("A_EVIDENCE", "TIMEOUT")


def test_cli_phase_timeout_returns_structured_nonzero_before_commit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(publisher, "_allowed_data_root", lambda _path: tmp_path)
    monkeypatch.setattr(publisher, "_A_EVIDENCE_SECONDS", 0.02)

    def stalled(*_args):
        sleep(1)

    monkeypatch.setattr(publisher, "_publish_a", stalled)
    argv = ["--date", "20261211", "--data-root", str(tmp_path),
            "--producer-receipt-root", str(tmp_path),
            "--selector-pointer", str(tmp_path / "selector"), "--backtest-pointer", str(tmp_path / "backtest")]
    assert publisher.main(argv) == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["phase"] == "A_EVIDENCE" and payload["status"] == "CANNOT_CONFIRM"
    assert payload["orders_sent"] is False and payload["production_allowed"] is False
    assert not (tmp_path / "runtime_graph").exists()


def mutate_anchor(anchor, **fields):
    decoded = json.loads(anchor.read_bytes()[len(logical.MAGIC):])
    decoded.update(fields)
    anchor.write_bytes(logical.MAGIC + json.dumps(decoded).encode())


def test_logical_date_projection_rejects_malformed_projection_as_full_reader_does(tmp_path):
    anchor = logical_anchor(tmp_path)
    mutate_anchor(anchor, projection=None)
    with pytest.raises(publisher.EvidenceError, match="POINTER_ARTIFACT_UNREADABLE"):
        publisher._artifact_dates(anchor)


def test_logical_date_projection_falls_back_when_exclusion_coercion_could_differ(tmp_path):
    anchor = logical_anchor(tmp_path)
    mutate_anchor(anchor, excluded_symbols={"600003.SH": 1})
    assert publisher._artifact_dates(anchor) == {"20261210", "20261211"}
