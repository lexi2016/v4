"""Decode exact, headerless TongdaXin daily records without losing unsigned volume."""

from struct import Struct


_DAILY_RECORD = Struct("<iiiiifII")


def decode_tdx_daily_records(raw: bytes):
    """Return date, integer OHLC, amount, volume in shares and reserved per row."""
    if not raw or len(raw) % _DAILY_RECORD.size:
        raise ValueError("TDX_RAW_RECORD_LAYOUT")
    return _DAILY_RECORD.iter_unpack(raw)
