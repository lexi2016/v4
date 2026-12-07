"""Adapt the sealed December 7 logical selector to the frozen V1.9.2 oracle."""

from contextlib import contextmanager, nullcontext
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import FunctionType

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq


SIGNAL = "20261207"
TARGET = "20261208"
SELECTOR_SHA = "b8f78a4d0d57803801d6098e3c4bd5255a4e07b74dd85d3e549970f706e38900"


def _digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _between(days, start, end):
    return pc.and_kleene(pc.greater_equal(days, start), pc.less_equal(days, end))


@contextmanager
def _bounded_projection(anchor, directory, columns):
    from ops.research_panel_logical import LogicalFile

    reader = LogicalFile(anchor)
    schema = pa.schema([reader.schema_arrow.field(name) for name in columns],
                       metadata=reader.schema_arrow.metadata)
    if not pa.types.is_string(schema.field("trade_date").type):
        raise ValueError("V192_DATED_SELECTOR_TRADE_DATE_TYPE_UNBOUND")
    with TemporaryDirectory(dir=directory, prefix="v192_exact_20261207_") as work:
        output = Path(work) / "bounded_selector.parquet"
        signal_rows = 0
        with pq.ParquetWriter(output, schema) as writer:
            for batch in reader.iter_batches(columns=columns):
                dates = batch.column("trade_date")
                keep = pc.or_kleene(_between(dates, "20260101", SIGNAL),
                                    _between(dates, "2026-01-01", "2026-12-07"))
                projected = batch.filter(keep)
                if projected.num_rows:
                    writer.write_batch(projected)
                    arrived = pc.is_in(projected.column("trade_date"),
                                       value_set=pa.array([SIGNAL, "2026-12-07"]))
                    signal_rows += pc.sum(pc.cast(arrived, pa.int64())).as_py()
        if signal_rows != 5574 or _digest(anchor) != SELECTOR_SHA:
            raise ValueError(f"V192_DATED_SELECTOR_SOURCE_OR_DAY_COUNT_UNBOUND:{signal_rows}")
        yield output


def materialize_exact_dated_v192(store_root, *, panel_path, signal_date, target_date, scratch_root):
    from shared_data import v192_selector

    anchor = Path(panel_path)
    if ((signal_date, target_date) != (SIGNAL, TARGET) or anchor.resolve(strict=True) != anchor
            or _digest(anchor) != SELECTOR_SHA):
        raise ValueError("V192_DATED_SELECTOR_OR_SIGNAL_UNBOUND")
    columns = list(dict.fromkeys([*v192_selector.v192_oracle_bundle.REQUIRED_BASE_COLUMNS,
                                  *v192_selector._PREMARKET_SOURCE_FIELDS]))

    def run_exact(source, day):
        if Path(source) != anchor or day != SIGNAL:
            raise ValueError("V192_DATED_ORACLE_INPUT_UNBOUND")
        with _bounded_projection(anchor, scratch_root, columns) as projected:
            def bounded_panel(path, requested_day):
                if Path(path) != projected or requested_day != SIGNAL:
                    raise ValueError("V192_DATED_ORACLE_PROJECTION_UNBOUND")
                return nullcontext(projected)

            original = v192_selector.run_frozen_v192_oracle
            # The completed projection is already bounded. Replace only the
            # temporary file context for this call, in a private namespace.
            scope = {**original.__globals__, "_date_bounded_panel_for_oracle": bounded_panel}
            oracle = FunctionType(original.__code__, scope, original.__name__)
            return oracle(projected, day)

    return v192_selector.materialize_frozen_v192_selector(
        store_root, panel_path=anchor, signal_date=signal_date, target_date=target_date, runner=run_exact,
    )
