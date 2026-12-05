"""E1–E5 and P1–P5. Every open price and ticket is an in-memory fixture."""

from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction
from hashlib import sha256
import unittest

from pft_v4_pk_execution_evaluator import (
    BLOCK_LENGTH,
    BOOTSTRAP_REPLICATES,
    BOOTSTRAP_SEED,
    CommonDay,
    EXECUTABLE,
    EXIT_UNFILLED_PENDING,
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
    EXIT_UNFILLED_PENDING,
}
RISK_FIELDS = ("fill_rate", "net_return_mean", "P05", "CVaR5", "worst_day", "max_drawdown")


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
        self.assertFalse(result["score_complete"])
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
            EXIT_UNFILLED_PENDING: 0,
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

    def test_P1_unfilled_exit_keeps_held_position_and_unresolved_score(self):
        day = CommonDay(CALENDAR[0], "BEAR", POOL)
        tickets = _tickets(day)
        entered = _executed(0, (100, 101, 102))
        rejected_exit = ExitObservation(CALENDAR[4], KNOWN_NOT_FILLED)
        held = replace(entered, exits={**entered.exits, 3: rejected_exit})
        evidence = {ticket.ticket_sha256: held for ticket in tickets}

        at_rejection = _review([day], {day.D: tickets}, evidence, as_of=CALENDAR[4])
        result = _review([day], {day.D: tickets}, evidence, as_of=CALENDAR[6])
        for early_slot, final_slot in zip(at_rejection["ledger"][0]["slots"], result["ledger"][0]["slots"], strict=True):
            pending = final_slot["outcomes"][3]
            self.assertEqual(early_slot["outcomes"][3], pending)
            self.assertEqual(pending["status"], EXIT_UNFILLED_PENDING)
            self.assertEqual(pending["position_state"], "OPEN")
            self.assertEqual((pending["entry_session"], pending["exit_session"]), (CALENDAR[1], CALENDAR[4]))
            self.assertIsNone(pending["gross_return"])
            for cost in (40, 60):
                self.assertEqual(pending["by_cost"][cost], {"hit": None, "net_return": None})
            for horizon in (4, 5):
                self.assertEqual(early_slot["outcomes"][horizon]["status"], "UNMATURED")
                self.assertEqual(final_slot["outcomes"][horizon]["status"], EXECUTABLE)

        for cost in (40, 60):
            score = result["scores"][cost]
            self.assertIsNone(score["point_score"])
            h3 = score["horizons"][3]
            self.assertEqual((h3["denominator"], h3["resolved_count"], h3["hits_observed"]), (5, 0, 0))
            self.assertEqual(h3["status_counts"][EXIT_UNFILLED_PENDING], 5)
            self.assertEqual(h3["status_counts"][KNOWN_MISS], 0)
            self.assertIsNone(h3["hit_rate"])
            bear = score["by_regime"]["BEAR"][3]
            self.assertEqual(bear[EXIT_UNFILLED_PENDING], 5)
            self.assertEqual(bear["5_of_5_coverage"], 1)
            self.assertTrue(all(bear[field] is None for field in RISK_FIELDS))
            self.assertEqual([score["horizons"][h]["hit_rate"] for h in (4, 5)], [1, 1])
        self.assertFalse(result["score_complete"])
        self.assertFalse(result["crown_authorized"])

        first = tickets[0].ticket_sha256
        delayed = replace(held, exits={**held.exits, 3: ExitObservation(CALENDAR[5], EXECUTABLE, 101)})
        altered = _review([day], {day.D: tickets}, {**evidence, first: delayed})
        self.assertEqual(altered["ledger"][0]["slots"][0]["outcomes"][3]["status"], "DATA_ANOMALY")

        no_entry = ExecutionEvidence(KNOWN_NOT_FILLED, no_fill_confirmed_session=CALENDAR[1])
        missed = _review([day], {day.D: tickets}, {**evidence, first: no_entry})
        for outcome in missed["ledger"][0]["slots"][0]["outcomes"].values():
            self.assertEqual(outcome["status"], KNOWN_MISS)
            self.assertIsNone(outcome["entry_session"])
            self.assertEqual([outcome["by_cost"][cost]["hit"] for cost in (40, 60)], [0, 0])

    def test_P2_signal_clock_requires_shanghai_session_and_cutoff(self):
        calendar = (
            "2026-02-02", "2026-02-03", "2026-02-04", "2026-02-05",
            "2026-02-06", "2026-02-09", "2026-02-10",
        )
        day = CommonDay(calendar[0], "RANGE", POOL)
        tickets = _tickets(day)
        evidence = {
            ticket.ticket_sha256: ExecutionEvidence(
                EXECUTABLE, calendar[1], 100,
                {horizon: ExitObservation(calendar[horizon + 1], EXECUTABLE, 101) for horizon in HORIZONS},
            )
            for ticket in tickets
        }
        cases = (
            ("previous Shanghai date", "2026-02-01T14:55:00+08:00", "RULE_VIOLATION"),
            ("after cutoff", "2026-02-02T15:00:01+08:00", "RULE_VIOLATION"),
            ("source-zone date crosses Shanghai midnight", "2026-02-02T00:30:00+09:00", "RULE_VIOLATION"),
            ("same Shanghai date before cutoff", "2026-02-02T06:55:00+00:00", EXECUTABLE),
        )
        for case, timestamp, status in cases:
            with self.subTest(case=case):
                submitted = (replace(tickets[0], signal_timestamp=timestamp), *tickets[1:])
                result = evaluate(calendar, [day], {day.D: submitted}, evidence, as_of_session=calendar[-1])
                first_slot = result["ledger"][0]["slots"][0]
                self.assertEqual(first_slot["outcomes"][3]["status"], status)
                self.assertEqual(result["common_slots_per_horizon"], 5)
                self.assertEqual(result["score_complete"], status == EXECUTABLE)

    def test_P3_off_calendar_violation_blocks_regime_and_point_scores(self):
        day = CommonDay(CALENDAR[0], "BEAR", POOL)
        tickets = _tickets(day, fallback_rank=5)
        evidence = {ticket.ticket_sha256: _executed(0, (101, 101, 101)) for ticket in tickets}
        outside = CommonDay("2000-12-31", "BEAR", POOL)
        stray = _tickets(outside)[:1]
        baseline = _review([day], {day.D: tickets}, evidence)
        blocked = _review([day], {day.D: tickets, outside.D: stray}, evidence)

        self.assertTrue(baseline["score_complete"])
        self.assertFalse(blocked["score_complete"])
        self.assertEqual(blocked["off_calendar_submissions"], {outside.D: stray})
        self.assertEqual(blocked["off_calendar_submission_status"], "RULE_VIOLATION")
        self.assertEqual(blocked["off_calendar_rule_violation_count"], 1)
        self.assertEqual(blocked["common_slots_per_horizon"], 5)
        self.assertEqual(blocked["dispatch_slot_counts"]["RULE_VIOLATION"], 0)
        for cost in (40, 60):
            score = blocked["scores"][cost]
            self.assertIsNone(score["point_score"])
            self.assertEqual(score["off_calendar_rule_violation_count"], 1)
            for horizon in HORIZONS:
                measure = score["horizons"][horizon]
                self.assertEqual((measure["denominator"], measure["resolved_count"]), (5, 5))
                self.assertIsNone(measure["hit_rate"])
                bear = score["by_regime"]["BEAR"][horizon]
                original = baseline["scores"][cost]["by_regime"]["BEAR"][horizon]
                self.assertTrue(all(original[field] is not None and bear[field] is None for field in RISK_FIELDS))
                for field in REGIME_FIELDS.difference(RISK_FIELDS):
                    self.assertEqual(bear[field], original[field])

    def test_P4_paired_ci_rejects_other_seeds_and_replays_fixed_samples(self):
        for seed in (0, BOOTSTRAP_SEED + 1, float(BOOTSTRAP_SEED), str(BOOTSTRAP_SEED), True, None):
            with self.subTest(seed=seed):
                with self.assertRaisesRegex(ValueError, str(BOOTSTRAP_SEED)):
                    paired_block_ci({}, {}, seed=seed)

        calendar = tuple((date(2001, 1, 1) + timedelta(days=index)).isoformat() for index in range(106))
        days = [CommonDay(session, "BEAR", POOL) for session in calendar[:100]]
        issued = {day.D: _tickets(day) for day in days}

        def evidence_for(*, variable):
            return {
                ticket.ticket_sha256: ExecutionEvidence(
                    EXECUTABLE, calendar[index + 1], 100,
                    {
                        horizon: ExitObservation(
                            calendar[index + 1 + horizon], EXECUTABLE,
                            101 if variable and index % 2 == 0 else 100,
                        )
                        for horizon in HORIZONS
                    },
                )
                for index, day in enumerate(days) for ticket in issued[day.D]
            }

        mixed_evidence, baseline_evidence = evidence_for(variable=True), evidence_for(variable=False)
        for count in (6, 7, 11, 12, 100):
            with self.subTest(common_days=count):
                selected = days[:count]
                dispatches = {day.D: issued[day.D] for day in selected}
                left = evaluate(calendar, selected, dispatches, mixed_evidence, as_of_session=calendar[-1])
                right = evaluate(calendar, selected, dispatches, baseline_evidence, as_of_session=calendar[-1])
                default = paired_block_ci(left, right)
                explicit = paired_block_ci(left, right, seed=BOOTSTRAP_SEED)
                self.assertEqual(repr(default).encode(), repr(explicit).encode())
                self.assertEqual(default["status"], "COMPUTED")
                self.assertEqual((default["seed"], default["block_length"], default["replicates"]), (20261205, 5, 10_000))
                self.assertEqual(default["left_minus_right"], Fraction((count + 1) // 2, count))
                self.assertLess(default["ci_low"], default["ci_high"])

    def test_P5_complete_score_never_authorizes_crown(self):
        day = CommonDay(CALENDAR[0], "BULL", POOL)
        tickets = _tickets(day)
        evidence = {ticket.ticket_sha256: _executed(0, (101, 101, 101)) for ticket in tickets}
        complete = _review([day], {day.D: tickets}, evidence)
        unresolved = _review([day], {day.D: tickets}, {})
        self.assertEqual([complete["scores"][cost]["point_score"] for cost in (40, 60)], [1, 1])
        self.assertTrue(complete["score_complete"])
        self.assertFalse(unresolved["score_complete"])
        for result in (complete, unresolved):
            self.assertFalse(result["crown_authorized"])
            self.assertFalse(result["runnable_real_evaluation"])
            self.assertNotIn("eligible_for_crown", result)


if __name__ == "__main__":
    unittest.main()
