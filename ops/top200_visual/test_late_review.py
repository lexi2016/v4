import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import visual as v

class LateReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        change = patch.object(v, "HUB", base)
        change.start()
        self.addCleanup(change.stop)
        self.day = v.now().date().isoformat()
        self.dest = base / "review-w8r04/days" / self.day
        self.src = base / "v5-209/archive" / self.day.replace("-", "") / "1730"
        self.dest.mkdir(parents=True)
        self.src.mkdir(parents=True)

    def fixture(self, wrong=False):
        common = dict(**v.FLAGS, trade_date=self.day, NO_CUTOVER_POLICY="ACTIVE", natural=False)
        rows = [dict(code=str(i), rank=i, pools=["TOP200"]) for i in range(1,201)]
        path = self.src/("MAC_POSTMARKET_MOVERS_DRIVERS_"+self.day.replace("-", "")+".json")
        v.save(path, dict(**common, rows=rows, count=200, slot="1730", status="PARTIAL"))
        outputs = {}
        for name in v.TABLES:
            target = self.dest/(name+".json")
            v.save(target, dict(**common,table=name))
            outputs[name] = v.describe(target)
        report = self.dest/"close_review.json"
        v.save(report, dict(**common, tables=outputs, rows=rows, source=v.describe(path),
                            as_of=v.now().isoformat(), execution_eligible=wrong))
        v.save(self.dest/"receipt.json", dict(**common, outputs=outputs, late_review=v.describe(report)))

    def test_absent(self):
        self.assertIsNone(v.close_review(self.day))

    def test_verified_and_corrupt(self):
        self.fixture()
        self.assertEqual(v.close_review(self.day)["status"], "LATE_RESEARCH_ONLY")
        self.assertFalse(v.evidence("1805", self.day, True)[1])
        (self.dest/(v.TABLES[0]+".json")).write_bytes(b"{}")
        rows, refs = v.evidence("1805", self.day, False)
        self.assertIn("未通过",rows[-1][1])
        self.assertFalse(refs)

    def test_no_gate_override(self):
        self.fixture(True)
        with self.assertRaises(ValueError):
            v.close_review(self.day)
