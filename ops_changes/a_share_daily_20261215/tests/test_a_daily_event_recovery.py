"""A-share event repair boundary tests. No file publishing or provider access."""
import unittest
from decimal import Decimal as D
from ops import research_panel_factor_cache as fc
from ops import research_panel_local_events as local


class DailyEvidenceTests(unittest.TestCase):
    def test_activation(self):
        self.assertIsNone(fc.local_event_policy(20261214))
        self.assertEqual(fc.local_event_policy(20261215)["effective_from"], 20261215)

    def test_half_cent(self):
        event = local.adjustment(("000750.SZ", 20261208, 1, D(".15"), 0, 0, 0),
                                 D("5.43"), D("5.42"), {})
        self.assertEqual((event["volume_a"], event["b"]), (1, -.015))

    def test_no_tolerance_for_one_cent_mismatch(self):
        with self.assertRaisesRegex(local.Gap, "REFERENCE_PRICE_CONFLICT"):
            local.adjustment(("000750.SZ", 20261208, 1, D(".15"), 0, 0, 0),
                             D("5.43"), D("5.41"), {})

    def test_unverified_actions(self):
        for category, rights, bonus in ((15,0,10), (1,1,0), (1,0,1), (4,0,0)):
            with self.subTest(category=category,rights=rights,bonus=bonus), self.assertRaises(local.Gap):
                local.adjustment(("000001.SZ", 20261215, category, D(1), 0, bonus, rights),
                                 D("6.00"), D("5.90"), {})

    def test_invalid_reference(self):
        with self.assertRaises(local.Gap):
            local.adjustment(("000750.SZ", 20261208, 1, D(".15"), 0, 0, 0),
                             D("5.43"), D(0), {})

    def test_do_not_rewrite_the_past(self):
        with self.assertRaisesRegex(local.Gap, "HISTORICAL_EVENT_CHANGED"):
            local._replay("000750.SZ", 20261211, 20261215, [], [("000750.SZ", 20261208)],
                          {}, None, {})

    def test_market_and_identity_exclusions(self):
        policy=fc.local_event_policy(20261215)
        for code in ("000750.SZ", "000750.HK"):
            for reason in ("IDENTITY_CHANGED_OR_MISSING","OBSERVED_PROVIDER_ONLY_REVISION","PRIOR_CARRY_PROOF_INVALID"):
                plan = {code: dict(route="REFRESH_REQUIRED", reasons=[reason])}
                local.recover(plan, dict(local_event_recovery=policy, target_date=20261215), {}, {}, {}, set())
                self.assertEqual(plan[code]["route"], "REFRESH_REQUIRED")

    def test_duplicate_ex_date(self):
        rows = [("000750.SZ", 20261215)] * 2
        with self.assertRaisesRegex(local.Gap, "DUPLICATE_EVENT"):
            local._replay("000750.SZ", 20261211, 20261215, [], rows, {}, None, {})

    def test_reorganization(self):
        terms = fc.local_event_policy(20261215)["issuer_terms"]
        row = ("000972.SZ", 20261214, 15, D(0), D(0), D(10), D(0))
        event = local.adjustment(row, D("3.58"), D("3.41"), terms)
        self.assertEqual(event["volume_a"], 2)
        self.assertEqual(event["a"], .5)
        with self.assertRaises(local.Gap):
            local.adjustment(row, D("3.58"), D("3.41"), {})


if __name__ == "__main__":
    unittest.main()

