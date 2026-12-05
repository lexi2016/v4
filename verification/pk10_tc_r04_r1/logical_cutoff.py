"""ACT-125-R1 isolated research read boundary for the frozen date cutoff."""

import re
from datetime import date

import pyarrow as pa
import pyarrow.compute as pc


MODE = "LOGICAL_CUTOFF_20241231_USER_AUTHORIZED"
DATE_FILTERS = {
    "selector": ("trade_date", "<", "2025"),
    "backtest": ("trade_date", "<=", 20241231),
}
DATE_TYPES = {"selector": pa.string(), "backtest": pa.int32()}
DATE_PATTERN = re.compile(r"(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})")


class CutoffViolation(ValueError):
    """The returned dates could not safely cross the study boundary."""


def post_2024_rows(table, role):
    """Validate date encoding and count rows after the authorized cutoff."""
    date_index = table.schema.get_field_index("trade_date")
    if date_index < 0:
        raise CutoffViolation(f"{role}: trade_date must be present exactly once")
    dates = table.column(date_index)
    if dates.type != DATE_TYPES[role] or dates.null_count:
        raise CutoffViolation(f"{role}: unexpected trade_date type or null value")

    # Validate each distinct calendar date once, even for wide symbol universes.
    for value in pc.unique(dates).to_pylist():
        encoded = str(value)
        if not DATE_PATTERN.fullmatch(encoded):
            raise CutoffViolation(f"{role}: malformed trade_date")
        digits = encoded.replace("-", "")
        try:
            date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
        except ValueError as error:
            raise CutoffViolation(f"{role}: invalid calendar trade_date") from error

    if role == "selector":
        after_cutoff = pc.greater_equal(dates, "2025")
    else:
        after_cutoff = pc.greater(dates, pa.scalar(20241231, type=pa.int32()))
    count = pc.sum(after_cutoff).as_py()
    return 0 if count is None else count


def read_before_cutoff(read_table, source, *, role, columns):
    """Request the owner filter and refuse unsafe output before any consumer."""
    table = read_table(source, columns=list(columns), filters=[DATE_FILTERS[role]])
    count = post_2024_rows(table, role)
    if count:
        raise CutoffViolation(f"{role}: post_2024_rows={count}")
    return table
