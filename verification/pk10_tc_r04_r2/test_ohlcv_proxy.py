"""Synthetic acceptance cases for the R2 ticket proxy and frozen consumers."""

from datetime import date
from decimal import Decimal
import json
from math import inf, nextafter
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "inputs/modules")]

from gate_b import make_execution_cache
from ohlcv_proxy import Quote, TICKET_BASIS, board_limit, proxy_bar
from referee import adjudicate, adjudicate_members, aggregate_slate
from stats_aggregation import HorizonOutcome, Seat, STAGE, aggregate_day

D = date(2024, 12, 24)
SYMBOL = "600001.SH"


def flat(o):
    return Quote(o, o, o, o, 100)


def ticket_statuses(bar):
    return bar["entry_ticket"]["status"], bar["exit_ticket"]["status"]


def check_boundaries():
    buy, blocked, unknown = "FILLABLE_OPEN", "KNOWN_UNFILLABLE", "UNKNOWN_TICKET"
    for price, expected in [
        (104.8, (blocked, buy)),
        (nextafter(104.8, 0), (buy, buy)),
        (95.2, (buy, blocked)),
        (nextafter(95.2, inf), (buy, buy)),
    ]:
        assert ticket_statuses(proxy_bar(SYMBOL, D, flat(price), 100)) == expected
    for broken_quote in [None, Quote(101, 102, 99, 100, 0), Quote(101, 99, 98, 100, 100)]:
        assert ticket_statuses(proxy_bar(SYMBOL, D, broken_quote, 100)) == (blocked, blocked)
    assert ticket_statuses(proxy_bar(SYMBOL, D, flat(100), None)) == (unknown, unknown)
    unlocked = proxy_bar(SYMBOL, D, Quote(110, 112, 110, 111, 100), None)
    assert ticket_statuses(unlocked) == (buy, buy)
    assert unlocked["LimitUp"] > unlocked["O"]
    assert board_limit("300002.SZ", date(2020, 8, 23)) == Decimal("0.10")
    assert board_limit("301002.SZ", date(2020, 8, 24)) == Decimal("0.20")
    assert proxy_bar("830779.BJ", D, flat(104.8), 100)["proxy_threshold"] == "0.048"
    assert board_limit("830779.BJ", D) == Decimal("0.30")

    class NoPayload:
        @property
        def volume(self):
            raise AssertionError("out-of-window payload access")

    try:
        proxy_bar(SYMBOL, date(2025, 1, 2), NoPayload(), 100)
    except ValueError:
        pass
    else:
        raise AssertionError("proxy accepted a future observation")
    print(json.dumps({"test": "R2_PROXY_BOUNDARIES", "status": "PASS", "ticket_basis": TICKET_BASIS}))


def check_certified_unmapped():
    symbol = "302132.SZ"
    positive = make_execution_cache((D,), lambda *_: (flat(104.8), 100), certified_pair_symbols=(symbol,))
    negative = make_execution_cache((D,), lambda *_: (flat(95.2), 100), certified_pair_symbols=(symbol,))
    upper, lower = positive(symbol, 0), negative(symbol, 0)
    for bar in (upper, lower):
        assert bar["nominal_limit"] is None and bar["proxy_threshold"] == "0.048"
        assert bar["nominal_limit_status"] == "UNRESOLVED_CERTIFIED_PAIRED_A"
    assert ticket_statuses(upper) == ("KNOWN_UNFILLABLE", "FILLABLE_OPEN")
    assert ticket_statuses(lower) == ("FILLABLE_OPEN", "KNOWN_UNFILLABLE")
    for bad_symbol, admitted in ((symbol, False), ("688001.SH", True), ("900901.SH", True)):
        try:
            proxy_bar(bad_symbol, D, flat(104.8), 100, allow_paired_unmapped=admitted)
        except ValueError:
            pass
        else:
            raise AssertionError("Out-of-scope stock received the unmapped fallback")
    print(json.dumps({"test": "R2_PROXY_CERTIFIED_UNMAPPED", "status": "PASS"}))



def check_referee():
    sessions = [date(2024, 12, day) for day in (23, 24, 25, 26, 27, 30, 31)]
    symbols = [f"60000{i}.SH" for i in range(1, 6)]
    quotes = [
        Quote(100, 102, 99, 101, 100),
        Quote(101, 102, 100, 102, 100),
        None,
        None,
        flat(95.2),
        None,
        Quote(103, 105, 102, 104, 100),
    ]
    tape = {
        symbols[0]: {day: proxy_bar(symbols[0], day, quote, 100)
                     for day, quote in zip(sessions, quotes, strict=True)},
        symbols[1]: {D: proxy_bar(symbols[1], D, flat(104.8), 100)},
        symbols[2]: {D: proxy_bar(symbols[2], D, None, None)},
        symbols[3]: {D: proxy_bar(symbols[3], D, Quote(101, 102, 100, 101, 0), 100)},
        symbols[4]: {D: proxy_bar(symbols[4], D, flat(104.8), 100)},
    }
    slate = [{"symbol": symbol, "rank": rank} for rank, symbol in enumerate(symbols, 1)]
    evidence = adjudicate(sessions, tape, slate, sessions[0])
    assert evidence["denominator_slots"] == 5
    assert not evidence["delayed_entry_allowed"] and not evidence["allow_substitution"]
    fill, *unfill = evidence["rows"]
    assert fill["entry_ticket_status"] == "FILLABLE_OPEN"
    assert all(row["entry_ticket_status"] == "KNOWN_UNFILLABLE" for row in unfill)
    assert all(row["substitution_symbol"] is None for row in evidence["rows"])
    assert all(row["horizons"]["5"]["net_return"]["40"] is None for row in unfill)
    assert aggregate_slate(evidence["rows"])["hit_rate"] == 0.2
    for horizon, delay in (("3", 2), ("4", 1), ("5", 0)):
        result = fill["horizons"][horizon]
        assert result["H_actual"] == 5 and result["exit_delay_days"] == delay
        assert result["session"] == sessions[-1].isoformat()
    terminal = adjudicate_members(sessions, tape, slate[:1], sessions[-1])["rows"][0]
    assert terminal["entry_ticket_status"] is None and terminal["status"] == "NOT_MATURED"
    pending_exit = adjudicate_members(sessions, tape, slate[:1], sessions[4])["rows"][0]
    assert pending_exit["entry_ticket_status"] == "KNOWN_UNFILLABLE"
    no_exit = adjudicate_members(sessions, tape, slate[:1], sessions[5])["rows"][0]
    assert no_exit["entry_ticket_status"] == "FILLABLE_OPEN"
    assert all(label["status"] == "NOT_MATURED" for label in no_exit["horizons"].values())

    seats = [Seat(
        "FILLABLE_OPEN",
        {h: HorizonOutcome("MATURE_EXECUTABLE", fill["horizons"][h[1:]]["net_return"]["40"] * 10000)
         for h in ("H3", "H4", "H5")},
    )] + [Seat("KNOWN_UNFILLABLE", {}) for _ in unfill]
    stats = aggregate_day(STAGE, seats)
    assert stats["HR_H5_40BP"] == stats["fillable_rate"] == stats["horizons"]["H5"]["matured_rate"] == .2
    print(json.dumps({"test": "R2_FROZEN_REFEREE_AND_STATS", "status": "PASS",
                      "denominator": 5, "known_unfillable": 4, "h3_actual": 5, "h3_delay": 2}))


if __name__ == "__main__":
    check_boundaries()
    check_certified_unmapped()
    check_referee()
