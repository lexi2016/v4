"""E1–E5 offline tests. Every open price and ticket is an in-memory fixture."""

from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction
from hashlib import sha256
import unittest

from pft_v4_pk_execution_evaluator import (
    BLOCK_LENGTH,
    BOOTSTRAP_REPLICATES,
    CommonDay,
    EXECUTABLE,
    ExecutionEvidence,
    ExitObservation,
    HORIZONS,
    KNOWN_MISS,
    KNOWN_NOT_FILLED,
    REGIMES,
    Ticket,
    evaluate,
    paired_block_ci,
)

CALENDAR = tuple(
    day.isoformat()
    for offset in range(75)
    if (day := date(2001, 1, 1) + timedelta(days=offset)).weekday() < 5
)
POOL = tuple(f"FIXTURE_{rank}" for rank in range(1, 6))
REGIME_FIELDS = {
    "day_count", "original_slot_count", "5_of_5_coverage", "primary_share",
    "fallback_share", "fill_rate", "net_return_mean", "P05", "CVaR5",
    "worst_day", "max_drawdown", "DATA_ANOMALY", "RULE_VIOLATION",
    "MISSING_ARCHIVE", "UNKNOWN_EXEC", "UNMATURED",
}


def _tickets(day, *, fallback_rank=None):
    return tuple(
        Ticket(
            D=day.D,
            security_id=security_id,
            rank=rank,
            ticket_sha256=sha256(f"{day.D}/{rank}".encode()).hexdigest(),
            signal_timestamp=f"{day.D}T14:55:00+08:00",
            t_cut_D=f"{day.D}T15:00:00+08:00",
            market_regime_id=day.market_regime_id,
            stock_phase_id="FIXTURE_PHASE",
            route_branch_id="FULL_ELIGIBLE_POOL" if rank == fallback_rank else "PHASE_PRIMARY",
            fallback_triggered=rank == fallback_rank,
            fallback_reason="FIXTURE_PRIMARY_SHORTAGE" if rank == fallback_rank else None,
            code_sha256="a" * 64,
            config_sha256="b" * 64,
        )
        for rank, security_id in enumerate(POOL, start=1)
    )


def _executed(signal_index, prices, *, delay=0):
    entry_index = signal_index + 1 + delay
    return ExecutionEvidence(
        EXECUTABLE, CALENDAR[entry_index], 100,
        {
            horizon: ExitObservation(CALENDAR[entry_index + horizon], EXECUTABLE, price)
            for horizon, price in zip(HORIZONS, prices, strict=True)
        },
    )


def _review(days, tickets, outcomes, *, as_of=None):
    return evaluate(CALENDAR, days, tickets, outcomes, as_of_session=as_of or CALENDAR[-1])


class ExecutionFreezeTests(unittest.TestCase):
    def test_E1_cost_boundaries_and_execution_clock(self):
        day = CommonDay(CALENDAR[0], "RANGE", POOL)
        tickets = _tickets(day)
        prices = (
            (100, 101, "100.4"),
            ("100.4", "100.4", "100.4"),
            ("100.6", "100.6", "100.6"),
            ("100.5", "100.5", "100.5"),
            (101, 101, 101),
        )
        evidence = {
            ticket.ticket_sha256: _executed(0, exit_prices, delay=2 if index == 1 else 0)
            for index, (ticket, exit_prices) in enumerate(zip(tickets, prices, strict=True))
        }
        result = _review([day], {day.D: tickets}, evidence)
        slot_rows = result["ledger"][0]["slots"]
        by_cost = [slot["outcomes"][3]["by_cost"] for slot in slot_rows]
        self.assertEqual(
            [(row[40]["net_return"], row[40]["hit"]) for row in by_cost],
            [(Fraction(-4, 1000), 0), (0, 0), (Fraction(2, 1000), 1),
             (Fraction(1, 1000), 1), (Fraction(6, 1000), 1)],
        )
        self.assertEqual(
            [(row[60]["net_return"], row[60]["hit"]) for row in by_cost],
            [(Fraction(-6, 1000), 0), (Fraction(-2, 1000), 0), (0, 0),
             (Fraction(-1, 1000), 0), (Fraction(4, 1000), 1)],
        )
        for horizon in HORIZONS:
            on_time = slot_rows[0]["outcomes"][horizon]
            delayed = slot_rows[1]["outcomes"][horizon]
            self.assertEqual(
                (on_time["attempt_session"], on_time["entry_session"], on_time["exit_session"]),
                (CALENDAR[1], CALENDAR[1], CALENDAR[1 + horizon]),
            )
            self.assertEqual(
                (delayed["attempt_session"], delayed["entry_session"], delayed["exit_session"]),
                (CALENDAR[1], CALENDAR[3], CALENDAR[3 + horizon]),
            )
        self.assertEqual(result["scores"][40]["point_score"], Fraction(2, 3))
        self.assertEqual(result["scores"][60]["point_score"], Fraction(4, 15))
        partial = _review([day], {day.D: tickets}, evidence, as_of=CALENDAR[6])
        delayed = partial["ledger"][0]["slots"][1]["outcomes"]
        self.assertEqual([delayed[h]["status"] for h in HORIZONS], [EXECUTABLE, "UNMATURED", "UNMATURED"])
        self.assertEqual(delayed[4]["by_cost"][40], {"net_return": None, "hit": None})

        # A wrong-session open or invalid input cannot substitute for a scheduled target.
        first = tickets[0].ticket_sha256
        incorrect_exit = dict(evidence[first].exits)
        incorrect_exit[3] = ExitObservation(CALENDAR[5], EXECUTABLE, 101)
        incorrect_exit[4] = ExitObservation(CALENDAR[5], EXECUTABLE, "NaN")
        wrong = _review(
            [day], {day.D: tickets}, {**evidence, first: replace(evidence[first], exits=incorrect_exit)},
        )
        self.assertEqual(
            [wrong["ledger"][0]["slots"][0]["outcomes"][h]["status"] for h in HORIZONS],
            ["DATA_ANOMALY", "DATA_ANOMALY", EXECUTABLE],
        )

    def test_E2_known_unfilled_separate_from_unresolved(self):
        day = CommonDay(CALENDAR[0], "BEAR", POOL)
        tickets = _tickets(day)
        evidence = {
            tickets[1].ticket_sha256: ExecutionEvidence(KNOWN_NOT_FILLED, no_fill_confirmed_session=CALENDAR[1]),
            tickets[2].ticket_sha256: ExecutionEvidence("UNKNOWN_EXEC"),
            tickets[3].ticket_sha256: ExecutionEvidence("UNMATURED"),
            tickets[4].ticket_sha256: _executed(0, (101, 101, 101)),
        }
        result = _review([day], {day.D: tickets}, evidence)
        self.assertEqual(result["common_slots_per_horizon"], 5)
        slots = result["ledger"][0]["slots"]
        self.assertEqual([(slot["rank"], slot["ticket"]) for slot in slots], list(enumerate(tickets, start=1)))
        for horizon in HORIZONS:
            rows = [slot["outcomes"][horizon] for slot in slots]
            self.assertEqual(
                [row["status"] for row in rows],
                ["MISSING_ARCHIVE", KNOWN_MISS, "UNKNOWN_EXEC", "UNMATURED", EXECUTABLE],
            )
            for cost in (40, 60):
                self.assertEqual([row["by_cost"][cost]["hit"] for row in rows], [None, 0, None, None, 1])
                self.assertEqual([row["by_cost"][cost]["net_return"] for row in rows[:4]], [None] * 4)
                score = result["scores"][cost]
                measure = score["horizons"][horizon]
                self.assertEqual((measure["denominator"], measure["resolved_count"], measure["hits_observed"]), (5, 2, 1))
                self.assertIsNone(measure["hit_rate"])
                self.assertIsNone(score["point_score"])
                self.assertEqual([measure["status_counts"][rows[index]["status"]] for index in range(5)], [1] * 5)

        # A known no-fill counts as a resolved miss only after the adjudication open.
        pending = _review([day], {day.D: tickets}, evidence, as_of=CALENDAR[0])
        self.assertEqual(pending["ledger"][0]["slots"][1]["outcomes"][3]["status"], "UNMATURED")
        miss_only = {
            ticket.ticket_sha256: ExecutionEvidence(KNOWN_NOT_FILLED, no_fill_confirmed_session=CALENDAR[1])
            for ticket in tickets
        }
        complete = _review([day], {day.D: tickets}, miss_only)
        self.assertEqual(complete["scores"][40]["point_score"], 0)
        self.assertEqual(complete["scores"][40]["by_regime"]["BEAR"][3]["5_of_5_coverage"], 1)

    def test_E3_active_violations_hold_original_denominator(self):
        day = CommonDay(CALENDAR[0], "BEAR", POOL)
        tickets = _tickets(day)
        duplicate = replace(tickets[2], security_id=tickets[1].security_id)
        cash = replace(tickets[3], security_id="CASH")
        submitted = (*tickets[:2], duplicate, cash)
        evidence = {tickets[0].ticket_sha256: _executed(0, (101, 101, 101))}
        result = _review([day], {day.D: submitted}, evidence)
        slots = result["ledger"][0]["slots"]
        self.assertEqual([slot["outcomes"][3]["status"] for slot in slots], [EXECUTABLE, *["RULE_VIOLATION"] * 4])
        self.assertEqual([slot["raw_submissions"] for slot in slots], [(row,) for row in submitted] + [()])
        self.assertFalse(result["eligible_for_crown"])
        self.assertFalse(result["runnable_real_evaluation"])
        for horizon in HORIZONS:
            row = result["scores"][40]["horizons"][horizon]
            self.assertEqual(row["denominator"], 5)
            self.assertEqual(row["status_counts"]["RULE_VIOLATION"], 4)
            self.assertIsNone(row["hit_rate"])
        self.assertIsNone(result["scores"][40]["point_score"])

        duplicate_rank = (*tickets, replace(tickets[-1], security_id="UNAUTHORIZED", ticket_sha256="d" * 64))
        result = _review([day], {day.D: duplicate_rank}, evidence)
        self.assertEqual(result["ledger"][0]["slots"][4]["raw_submissions"], duplicate_rank[-2:])
        self.assertEqual(result["ledger"][0]["slots"][4]["outcomes"][3]["status"], "RULE_VIOLATION")
        self.assertEqual(result["common_slots_per_horizon"], 5)
        late = replace(tickets[0], signal_timestamp=f"{day.D}T15:00:01+08:00")
        result = _review([day], {day.D: (late, *tickets[1:])}, evidence)
        self.assertEqual(result["ledger"][0]["slots"][0]["outcomes"][3]["status"], "RULE_VIOLATION")

        shortage = replace(day, eligible_pool=POOL[:4])
        anomaly = _review([shortage], {day.D: tickets[:4]}, evidence)
        self.assertTrue(anomaly["ledger"][0]["objective_data_anomaly"])
        self.assertEqual(anomaly["common_slots_per_horizon"], 5)
        counts = anomaly["scores"][40]["horizons"][3]["status_counts"]
        self.assertEqual((counts["DATA_ANOMALY"], counts["RULE_VIOLATION"]), (5, 0))
        unavailable = replace(day, eligible_pool=None)
        anomaly = _review([unavailable], {}, {})
        self.assertEqual(anomaly["scores"][40]["horizons"][3]["status_counts"]["DATA_ANOMALY"], 5)

    def test_E4_regime_metrics_exact_bear_tail_and_fallback(self):
        regimes = ("BEAR",) * 21 + ("BULL", "RANGE", "UNKNOWN")
        days = [CommonDay(CALENDAR[index], regime, POOL) for index, regime in enumerate(regimes)]
        tickets_by_day = {}
        evidence = {}
        for index, day in enumerate(days):
            tickets = _tickets(day, fallback_rank=5)
            tickets_by_day[day.D] = tickets
            price = ("75.4", "90.4")[index] if index < 2 else "110.4"
            for ticket in tickets:
                if index == 0 and ticket.rank == 5:
                    evidence[ticket.ticket_sha256] = ExecutionEvidence(
                        KNOWN_NOT_FILLED, no_fill_confirmed_session=CALENDAR[1],
                    )
                else:
                    evidence[ticket.ticket_sha256] = _executed(index, (price,) * len(HORIZONS))
        result = _review(days, tickets_by_day, evidence)
        for cost in (40, 60):
            by_regime = result["scores"][cost]["by_regime"]
            self.assertEqual(tuple(by_regime), REGIMES)
            for stage, measures in by_regime.items():
                self.assertEqual(tuple(measures), HORIZONS)
                for report in measures.values():
                    self.assertEqual(set(report), REGIME_FIELDS)
                    self.assertEqual(report["day_count"], 21 if stage == "BEAR" else 1)
                    self.assertEqual(report["original_slot_count"], 105 if stage == "BEAR" else 5)
                    self.assertEqual(report["fallback_share"], Fraction(1, 5))
        bear = result["scores"][40]["by_regime"]["BEAR"][3]
        self.assertEqual(bear, {
            "day_count": 21, "original_slot_count": 105, "5_of_5_coverage": 1,
            "primary_share": Fraction(4, 5), "fallback_share": Fraction(1, 5),
            "fill_rate": Fraction(104, 105), "net_return_mean": Fraction(1, 13),
            "P05": Fraction(-1, 10), "CVaR5": Fraction(-41, 210), "worst_day": Fraction(-1, 5),
            "max_drawdown": Fraction(7, 25), "DATA_ANOMALY": 0, "RULE_VIOLATION": 0,
            "MISSING_ARCHIVE": 0, "UNKNOWN_EXEC": 0, "UNMATURED": 0,
        })
        stress = result["scores"][60]["by_regime"]["BEAR"][3]
        self.assertEqual(stress["P05"], Fraction("-0.102"))
        self.assertEqual(stress["worst_day"], Fraction("-0.2016"))
        self.assertEqual(stress["max_drawdown"], Fraction("0.2830368"))

        first = tickets_by_day[days[0].D][0].ticket_sha256
        incomplete = _review(days, tickets_by_day, {key: row for key, row in evidence.items() if key != first})
        report = incomplete["scores"][40]["by_regime"]["BEAR"][3]
        self.assertEqual(report["MISSING_ARCHIVE"], 1)
        for field in ("fill_rate", "net_return_mean", "P05", "CVaR5", "worst_day", "max_drawdown"):
            self.assertIsNone(report[field])

    def test_E5_paired_blocks_reproduce_and_zero_difference_ties(self):
        days = [CommonDay(CALENDAR[index], "BULL", POOL) for index in range(10)]
        tickets = {day.D: _tickets(day) for day in days}

        def candidate(prices, *, common_days=days):
            evidence = {
                ticket.ticket_sha256: _executed(index, (price,) * len(HORIZONS))
                for index, (day, price) in enumerate(zip(common_days, prices, strict=True))
                for ticket in tickets[day.D]
            }
            dispatches = {day.D: tickets[day.D] for day in common_days}
            return _review(common_days, dispatches, evidence)

        left = candidate([101] * 5 + [100] * 5)
        right = candidate([100] * 10)
        first = paired_block_ci(left, right)
        second = paired_block_ci(left, right)
        self.assertEqual(repr(first).encode(), repr(second).encode())
        self.assertEqual((first["block_length"], first["replicates"]), (BLOCK_LENGTH, BOOTSTRAP_REPLICATES))
        self.assertEqual((first["status"], first["left_minus_right"]), ("COMPUTED", Fraction(1, 2)))
        self.assertLess(first["ci_low"], first["left_minus_right"])
        self.assertGreater(first["ci_high"], first["left_minus_right"])

        zero = paired_block_ci(left, left)
        self.assertEqual((zero["left_minus_right"], zero["ci_low"], zero["ci_high"]), (0, 0, 0))
        self.assertEqual(zero["verdict"], "TIE_OR_NO_WINNER")
        diagnosed = paired_block_ci(candidate([101] * 10), right)
        self.assertEqual((diagnosed["ci_low"], diagnosed["ci_high"], diagnosed["direction"]), (1, 1, "LEFT_HIGHER"))
        self.assertEqual(diagnosed["verdict"], "NO_WINNER")

        short = candidate([100] * BLOCK_LENGTH, common_days=days[:BLOCK_LENGTH])
        self.assertEqual(paired_block_ci(short, short)["status"], "INSUFFICIENT_COMMON_SESSIONS")
        altered_pool = [replace(days[0], eligible_pool=(*POOL, "EXTRA")), *days[1:]]
        mismatched = candidate([100] * 10, common_days=altered_pool)
        self.assertEqual(paired_block_ci(left, mismatched)["status"], "COMMON_IDENTITY_MISMATCH")
        unresolved = _review(days, tickets, {})
        comparison = paired_block_ci(left, unresolved)
        self.assertEqual(comparison["status"], "UNRESOLVED_COMMON_WINDOW")
        self.assertIsNone(comparison["ci_low"])


if __name__ == "__main__":
    unittest.main()
