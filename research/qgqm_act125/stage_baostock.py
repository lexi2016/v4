"""Materialize only authorized BaoStock dates as exact nine-column daily packets."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import asdict
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
import socket

from research.qgqm_act125.activate import (
    BASIS, CLOCK_MARGIN, FACTOR_READY, LOWER, ROSTER_LF_SHA256, ROSTER_SHA256, T0, GateError, axis, clock_between,
    RoutedTrustedClock, input_object, sop, verify_rules,
)

PRICE = ("open", "high", "low", "close")
FLOW = ("volume", "amount")
HISTORY = ("date", "code", *PRICE, *FLOW, "tradestatus", "adjustflag")
PREVIOUS_CLOSE_DAY = "2026-12-03"
ATTESTED_FACTOR_FIELDS = ("code", "dividOperateDate", "backAdjustFactor")
NATIVE_FACTOR_QUANTUM = Decimal("0.000001")
RAW_VWAP_TOLERANCE = Decimal("0.011")
ENDPOINT_DOCS = {
    "raw_daily_and_factor_daily": "https://baostock.com/mainContent?file=DailyUpdates.md",
    "sparse_factor_contract": "https://baostock.com/mainContent?file=factorInfo.md",
    "cumulative_factor_effective_join": "https://www.baostock.com/mainContent?file=localdatafactorInfo.md",
}
SEED_PROBE_SESSIONS = 25
MAX_PROVIDER_PACKET_BYTES = 8 * 1024 * 1024


class EofGuard:
    """The installed SDK otherwise loops on EOF while waiting for a framing terminator."""

    def __init__(self, transport):
        self.transport = transport

    def send(self, data):
        return self.transport.send(data)

    def recv(self, size):
        packet = self.transport.recv(size)
        if not packet:
            raise ConnectionResetError("BaoStock returned EOF")
        return packet

    def close(self):
        self.transport.close()


@contextmanager
def vendor():
    import baostock as bs
    from baostock.common import context

    if version("baostock") != "0.9.4":
        raise GateError("ACT125_APPROVED_BAOSTOCK_SDK_VERSION_REQUIRED")
    previous_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20)
    try:
        response = bs.login()
        if response.error_code != "0":
            raise GateError("ACT125_BAOSTOCK_LOGIN_FAILED:" + response.error_code)
        context.default_socket = EofGuard(context.default_socket)
        try:
            yield bs
        finally:
            bs.logout()
    finally:
        socket.setdefaulttimeout(previous_timeout)


def records(query, required, *, tag):
    if query.error_code != "0":
        raise GateError(f"ACT125_BAOSTOCK_ENDPOINT_UNAVAILABLE:{tag}:{query.error_code}")
    if not set(required) <= set(query.fields):
        raise GateError(f"ACT125_BAOSTOCK_FIELD_SCHEMA_MISMATCH:{tag}")
    indices = tuple(query.fields.index(key) for key in required)
    while query.next():
        row = query.get_row_data()
        if len(row) != len(query.fields):
            raise GateError(f"ACT125_BAOSTOCK_ROW_SHAPE_MISMATCH:{tag}")
        yield dict(zip(required, (row[index] for index in indices), strict=True))
    if query.error_code != "0":
        raise GateError(f"ACT125_BAOSTOCK_ENDPOINT_INCOMPLETE:{tag}:{query.error_code}")


def vendor_code(security_id):
    code, exchange = security_id.split(".")
    return f"{exchange.lower()}.{code}"


def _positive_decimal(text, field):
    try:
        result = Decimal(text)
    except ArithmeticError:
        raise GateError("ACT125_PROVIDER_INVALID_NUMERIC:" + field) from None
    if not result.is_finite() or result <= 0:
        raise GateError("ACT125_PROVIDER_NONPOSITIVE_OR_NONFINITE:" + field)
    return result


def _raw_values(row):
    prices = tuple(_positive_decimal(row[col], col) for col in PRICE)
    raw_volume = _positive_decimal(row["volume"], "volume")
    amount = _positive_decimal(row["amount"], "amount")
    opening, high, low, close = prices
    if (raw_volume != raw_volume.to_integral_value() or high < max(opening, low, close)
            or low > min(opening, high, close)
            or not low - RAW_VWAP_TOLERANCE <= amount / raw_volume <= high + RAW_VWAP_TOLERANCE):
        raise GateError("ACT125_PROVIDER_RAW_OHLC_OR_SHARE_UNIT_CONTRADICTION")
    return (*prices, int(raw_volume), amount)


def raw_day(bs, day, code_map):
    if not LOWER <= day <= T0:
        raise GateError("ACT125_PROVIDER_DAY_OUTSIDE_AUTHORIZATION")
    source = bs.query_daily_history_k_AStock(date=day)
    declared, active, published_reference = {}, {}, {}
    fields = (*HISTORY, "preclose") if day == T0 else HISTORY
    count = 0
    for row in records(source, fields, tag="daily-raw:" + day):
        count += 1
        if row["date"] != day or row["adjustflag"] != "3":
            raise GateError("ACT125_PROVIDER_BULK_DAY_OR_RAW_FLAG_MISMATCH")
        code = row["code"]
        if code not in code_map:
            continue
        if code in declared or row["tradestatus"] not in {"0", "1"}:
            raise GateError("ACT125_PROVIDER_DUPLICATE_OR_UNKNOWN_TRADE_STATUS")
        declared[code] = row["tradestatus"]
        if row["tradestatus"] == "1":
            active[code] = _raw_values(row)
            if day == T0:
                published_reference[code] = _positive_decimal(row["preclose"], "preclose")
    if count >= 20000 or not active or {c[:2] for c in active} != {"sh", "sz"}:
        raise GateError("ACT125_BULK_CLOSE_NOT_AVAILABLE_OR_TRUNCATED:" + day)
    return active, declared, count, published_reference


def sparse_factors(bs, day, code_map):
    if not LOWER <= day <= T0:
        raise GateError("ACT125_FACTOR_DAY_OUTSIDE_AUTHORIZATION")
    result = {}
    for row in records(bs.query_daily_adjust_factor(date=day), ATTESTED_FACTOR_FIELDS,
                       tag="daily-factors:" + day):
        if row["dividOperateDate"] != day:
            raise GateError("ACT125_FACTOR_EFFECTIVE_DATE_MISMATCH")
        code = row["code"]
        if code not in code_map:
            continue
        if code in result:
            raise GateError("ACT125_DUPLICATE_CUMULATIVE_FACTOR_EVENT")
        result[code] = _positive_decimal(row["backAdjustFactor"], "backAdjustFactor")
    return result


def check_close_inventory(bs, code_map, daily_declared):
    required = ("code", "tradeStatus")
    inventory = {}
    for row in records(bs.query_all_stock(day=T0), required, tag="current-close-inventory"):
        if row["code"] not in code_map:
            continue
        code, status = row["code"], row["tradeStatus"]
        if code in inventory or status not in {"0", "1"}:
            raise GateError("ACT125_INVENTORY_DUPLICATE_OR_UNKNOWN_TRADE_STATUS")
        inventory[code] = status
    expected_active = {code for code, status in inventory.items() if status == "1"}
    observed_active = {code for code, status in daily_declared.items() if status == "1"}
    if not expected_active or expected_active != observed_active:
        raise GateError("ACT125_CLOSE_INVENTORY_RAW_STATUS_MISMATCH")
    if any(code not in inventory or inventory[code] != status for code, status in daily_declared.items()):
        raise GateError("ACT125_CLOSE_INVENTORY_UNRECONCILED_ROSTER")
    return len(inventory)


def rounding_unique_factor(pairs):
    """Infer an absolute six-decimal factor only when native quotes prove uniqueness."""
    lo, hi = Decimal("0"), Decimal("Infinity")
    count = 0
    for raw, native_string in pairs:
        native = _positive_decimal(native_string, "native_hfq_ohlc")
        step = Decimal(1).scaleb(min(-4, native.as_tuple().exponent))
        half_step = step / 2
        lo = max(lo, (native - half_step) / raw)
        hi = min(hi, (native + half_step) / raw)
        count += 1
    if not count:
        raise GateError("ACT125_NO_NATIVE_HFQ_FACTOR_BASE_PROOF")
    first = (lo / NATIVE_FACTOR_QUANTUM).to_integral_value(rounding=ROUND_CEILING)
    last = (hi / NATIVE_FACTOR_QUANTUM).to_integral_value(rounding=ROUND_FLOOR)
    if first != last or first <= 0:
        raise GateError("ACT125_CUMULATIVE_FACTOR_BASE_NOT_UNIQUE")
    factor = first * NATIVE_FACTOR_QUANTUM
    # Re-evaluate the inferred value directly against every rounding interval.
    for raw, native_string in pairs:
        native = Decimal(native_string)
        step = Decimal(1).scaleb(min(-4, native.as_tuple().exponent))
        if abs(raw * factor - native) > step / 2:
            raise GateError("ACT125_INFERRED_FACTOR_NATIVE_HFQ_PARITY_FAILED")
    return factor


def native_base(bs, code, active_prefix):
    day_list = tuple(active_prefix)
    start, end = day_list[0], day_list[min(SEED_PROBE_SESSIONS, len(day_list)) - 1]
    if not LOWER <= start <= end <= T0:
        raise GateError("ACT125_NATIVE_FACTOR_PROBE_OUTSIDE_AUTHORIZATION")
    request_fields = ",".join(HISTORY)
    query = bs.query_history_k_data_plus(code, request_fields, start, end, "d", "1")
    pairs, matched = [], set()
    for row in records(query, HISTORY, tag="native-hfq-factor-base"):
        day = row["date"]
        if row["code"] != code or not start <= day <= end or row["adjustflag"] != "1":
            raise GateError("ACT125_NATIVE_FACTOR_PARITY_SCOPE_INVALID")
        if day not in active_prefix:
            if row["tradestatus"] == "0":
                continue
            raise GateError("ACT125_NATIVE_RAW_STATUS_MISMATCH")
        if day in matched or row["tradestatus"] != "1":
            raise GateError("ACT125_NATIVE_RAW_DUPLICATE_OR_STATUS_MISMATCH")
        raw = active_prefix[day]
        if Decimal(row["volume"]) != raw[4] or Decimal(row["amount"]) != raw[5]:
            raise GateError("ACT125_NATIVE_RAW_VOLUME_AMOUNT_MISMATCH")
        pairs.extend(zip(raw[:4], (row[col] for col in PRICE), strict=True))
        matched.add(day)
    expected = {day for day in day_list if start <= day <= end}
    if matched != expected:
        raise GateError("ACT125_NATIVE_BASE_MISSING_APPROVED_TRADING_SESSIONS")
    return rounding_unique_factor(pairs)


def attach_factors(bs, code, observations, events):
    events = tuple(sorted(events.items()))
    prefix = {day: row for day, row in observations.items() if not events or day < events[0][0]}
    current = native_base(bs, code, prefix) if prefix else None
    j = 0
    for day, row in observations.items():
        while j < len(events) and events[j][0] <= day:
            current = events[j][1]
            j += 1
        if current is None or current <= 0:
            raise GateError("ACT125_CUMULATIVE_FACTOR_MISSING")
        observations[day] = (*row, current)
    return len(prefix), j


def reconcile_t0_factor_update(by_code, published_reference, today_factors):
    """Detect a stale sparse feed using an independent exchange reference field."""
    missing_actions = 0
    ratio_mismatches = 0
    compared = 0
    for code, today_preclose in published_reference.items():
        committed = by_code[code]
        previous = committed.get(PREVIOUS_CLOSE_DAY)
        if previous is None:
            continue
        current = committed[T0]
        compared += 1
        actual_previous_close = previous[3]
        previous_factor = previous[6]
        if abs(actual_previous_close - today_preclose) > Decimal("0.0001") and code not in today_factors:
            missing_actions += 1
        if code not in today_factors:
            continue
        current_factor = current[6]
        reference_from_factor = actual_previous_close * previous_factor / current_factor
        # Stock price reference ticks and six-decimal factor quantization
        # contribute independent rounding uncertainty.
        allowance = Decimal("0.01") + actual_previous_close * NATIVE_FACTOR_QUANTUM / min(
            current_factor, previous_factor)
        if abs(reference_from_factor - today_preclose) > allowance:
            ratio_mismatches += 1
    if not compared or missing_actions or ratio_mismatches:
        raise GateError(f"ACT125_T0_FACTORS_NOT_RECONCILED:{compared}:{missing_actions}:{ratio_mismatches}")
    return compared


def _packet_row(code, day, values):
    columns = (*PRICE, *FLOW, "adj_factor")
    if values is None:
        return {"security_id": code, "trade_date": day, **dict.fromkeys(columns)}
    numbers = (float(values[0]), float(values[1]), float(values[2]), float(values[3]),
               values[4], float(values[5]), float(values[6]))
    return {"security_id": code, "trade_date": day, **dict(zip(columns, numbers, strict=True))}


def _materialize(stage_root, approved_days, roster, by_code):
    stage_root.mkdir(mode=0o700)
    entries = []
    for day in approved_days:
        rows = (_packet_row(code, day, by_code.get(vendor_code(code), {}).get(day)) for code in roster)
        payload = sop.canonical(list(rows))
        if not 0 < len(payload) <= MAX_PROVIDER_PACKET_BYTES:
            raise GateError("ACT125_EXACT_NINE_COLUMN_PAYLOAD_SIZE_INVALID")
        with (stage_root / (day + ".json")).open("xb") as stream:
            stream.write(payload)
        entries.append({"day": day, "bytes": len(payload), "sha256": sha256(payload).hexdigest()})
    return entries


def prepare(config, stage_root):
    calendar, roster = tuple(config["calendar"]), tuple(config["roster"])
    approved_days = axis(calendar, roster)
    if sop.digest(calendar) != config["approved_calendar_sha256"]:
        raise GateError("ACT125_APPROVED_CALENDAR_HASH_MISMATCH")
    sop.FrozenBundle(Path(__file__).resolve().parents[1]).verify()
    verify_rules(config)
    clock = RoutedTrustedClock()
    if clock_between(clock()) < FACTOR_READY + CLOCK_MARGIN:
        raise GateError("ACT125_BAOSTOCK_T0_FACTOR_PUBLICATION_WINDOW_NOT_REACHED")
    by_code, factors = defaultdict(dict), defaultdict(dict)
    day_coverage, raw_market_counts = {}, {}
    code_map = {vendor_code(code): code for code in roster}
    metrics = Counter()
    with vendor() as bs:
        # Make the reversible, current-date provider readiness probe before spending
        # requests or time retrieving the 272-day history.
        if clock_between(clock()) < FACTOR_READY + CLOCK_MARGIN:
            raise GateError("ACT125_BAOSTOCK_T0_FACTOR_PUBLICATION_WINDOW_NOT_REACHED")
        today, today_declared, raw_market_counts[T0], today_reference = raw_day(bs, T0, code_map)
        inventory_count = check_close_inventory(bs, code_map, today_declared)
        today_factors = sparse_factors(bs, T0, code_map)
        close_probe_at = clock_between(clock()).isoformat()
        for i, day in enumerate(approved_days, 1):
            if day == T0:
                data, updated = today, today_factors
            else:
                data, _, raw_market_counts[day], _ = raw_day(bs, day, code_map)
                updated = sparse_factors(bs, day, code_map)
            day_coverage[day] = len(data)
            for code, row in data.items():
                by_code[code][day] = row
            for code, factor in updated.items():
                factors[code][day] = factor
            if i % 20 == 0:
                print("BULK_DAYS", i, flush=True)
        for i, (code, rows) in enumerate(by_code.items(), 1):
            seeded, factor_events = attach_factors(bs, code, rows, factors.get(code, {}))
            metrics["decoded_bounded_active_rows"] += len(rows)
            metrics["seed_native_verified_rows"] += seeded
            metrics["provider_cumulative_factor_events_applied"] += factor_events
            if i % 100 == 0:
                print("FACTOR_BASES", i, flush=True)
    factor_compared = reconcile_t0_factor_update(by_code, today_reference, today_factors)
    entries = _materialize(stage_root, approved_days, roster, by_code)
    available = clock_between(clock()).isoformat()
    summary = {"schema": "ACT125_BAOSTOCK_BOUNDED_STAGE_1", "status": "READY", "provider": "BaoStock",
               "sdk_version": "0.9.4", "basis": BASIS, "first": LOWER, "last": T0,
               "calendar_sha256": sop.digest(calendar), "roster_sha256": ROSTER_SHA256,
               "roster_lf_sha256": ROSTER_LF_SHA256,
               "completed_sessions": len(entries), "t0_active_roster": len(today),
               "t0_baostock_inventory_roster": inventory_count, "t0_inventory_match": True,
               "t0_factor_reconciliation_comparable": factor_compared,
               "t0_factor_reconciliation_mismatches": 0,
               "available_at": available, "close_probe_at": close_probe_at,
               "signed_stage_date_domain": [LOWER, T0], "sealed_historical_eval_bytes": 0,
               "volume_unit": "股", "amount_unit": "人民币元", "provenance_sources": ENDPOINT_DOCS,
               "factor_method": "dated BaoStock backAdjustFactor, unique six-decimal native-HFQ rounding proof before first event",
               "ntp": {"route": "existing system SOCKS5 UDP", "samples": [asdict(p) for p in clock.last_readings]},
               "day_roster_active_counts": day_coverage, "provider_bulk_return_counts": raw_market_counts,
               "metrics": dict(metrics), "sessions": entries}
    raw = sop.canonical(summary)
    with (stage_root / "manifest.json").open("xb") as stream:
        stream.write(raw)
    print("STAGE_READY", sha256(raw).hexdigest(), len(today), flush=True)


def main():
    parser = ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True)
    parser.add_argument("--stage", type=Path, required=True)
    args = parser.parse_args()
    if args.stage.exists() or args.stage.is_symlink():
        raise GateError("ACT125_STAGE_OUTPUT_ALREADY_EXISTS")
    prepare(input_object(args.config, args.config_sha256), args.stage)


if __name__ == "__main__":
    main()
