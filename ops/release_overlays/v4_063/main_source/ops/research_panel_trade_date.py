"""Typed Arrow trade-date predicates for the paired daily-panel consumers."""

from datetime import date

import pyarrow as pa


def trade_date_scalar(schema, value):
    """Build one predicate scalar matching the panel's declared Arrow trade_date type."""
    compact = str(value)
    if len(compact) != 8 or not compact.isascii() or not compact.isdecimal():
        raise ValueError("TRADE_DATE_PREDICATE_REQUIRES_YYYYMMDD")
    day = date(int(compact[:4]), int(compact[4:6]), int(compact[6:]))
    kind = schema.field("trade_date").type
    if pa.types.is_integer(kind):
        return pa.scalar(int(compact), type=kind)
    if pa.types.is_string(kind) or pa.types.is_large_string(kind):
        return pa.scalar(compact, type=kind)
    if pa.types.is_date(kind):
        return pa.scalar(day, type=kind)
    raise ValueError(f"TRADE_DATE_PHYSICAL_TYPE_UNSUPPORTED:{kind}")
