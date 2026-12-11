from datetime import date

import pyarrow as pa
import pyarrow.parquet as physical
import pytest

from ops.research_panel_logical import parquet
from ops.research_panel_trade_date import trade_date_scalar


@pytest.mark.parametrize(
    ("kind", "values"),
    [(pa.string(), ["20261210", "20261211"]),
     (pa.large_string(), ["20261210", "20261211"]),
     (pa.int32(), [20261210, 20261211]),
     (pa.int64(), [20261210, 20261211]),
     (pa.date32(), [date(2026, 12, 10), date(2026, 12, 11)]),
     (pa.date64(), [date(2026, 12, 10), date(2026, 12, 11)])],
)
def test_physical_predicate_keeps_the_exact_row_and_stored_type(tmp_path, kind, values):
    source = tmp_path / "existing-panel.parquet"
    table = pa.table({"trade_date": pa.array(values, type=kind), "ts_code": ["prior", "target"]})
    physical.write_table(table, source)
    original = source.read_bytes()
    schema = parquet.read_schema(source)
    for query in ("20261211", 20261211):
        scalar = trade_date_scalar(schema, query)
        assert scalar.type == schema.field("trade_date").type
        output = parquet.read_table(source, filters=[("trade_date", "=", scalar)])
        assert output["ts_code"].to_pylist() == ["target"]
        assert output["trade_date"].to_pylist() == [values[-1]]
        assert output["trade_date"].type == scalar.type
    assert source.read_bytes() == original


def test_non_calendar_date_and_unsupported_physical_type_fail_closed():
    with pytest.raises(ValueError):
        trade_date_scalar(pa.schema([("trade_date", pa.int32())]), 20260230)
    with pytest.raises(ValueError, match="TRADE_DATE_PHYSICAL_TYPE_UNSUPPORTED"):
        trade_date_scalar(pa.schema([("trade_date", pa.float64())]), 20261211)
