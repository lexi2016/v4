from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch
import ledger_accept as gate


class Admission(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir=gate.HERE / "box", prefix="ledger-test-")
        self.addCleanup(d.cleanup)
        self.root = Path(d.name) / "main_dispatcher"

    def test_missing_approval_before_reserve(self):
        check = gate.approval
        with patch.object(gate, "ROOT", self.root), patch.object(gate, "reserve") as reserve, \
                patch.object(gate, "approval", side_effect=lambda p, h: check(self.root.parent / "absent", h)):
            with self.assertRaisesRegex(RuntimeError, "LEDGER_APPROVAL_INVALID"):
                gate.canary(self.root, True)
            reserve.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_approval_digest(self):
        path = self.root.parent / "test-only"
        for content in ["VERDICT: FAIL\nabc\n", "VERDICT: PASS\nabc0\n", "VERDICT: PASS\nxx\n"]:
            path.write_text(content)
            with self.assertRaisesRegex(RuntimeError, "LEDGER_APPROVAL_INVALID"):
                gate.approval(path, "abc")

    def test_reject_inspect(self):
        for code, data, err, expected in [(1,b"ok",b"","positive"), (0,b"",b"","positive"),
                (0,b"invalid",b"","positive"), (0,b"",b"ERR","ERR"), (1,b"",b"OTHER","ERR")]:
            with self.assertRaises(RuntimeError):
                gate.inspect_result(CompletedProcess([],code,data,err),expected)

    def test_failure_has_no_receipt(self):
        first = CompletedProcess([],1,b"",("No such file or directory: '" + str(self.root) + "'").encode())
        with patch.object(gate.subprocess, "run", side_effect=[first, CompletedProcess([],1,b"",b"error")]):
            with self.assertRaisesRegex(RuntimeError, "NATIVE_INSPECT_FAILED"):
                gate.canary(self.root, False)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_no_race_overwrite(self):
        def claim(_):
            try:
                return gate.reserve(self.root).st_ino
            except FileExistsError:
                return None
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(claim, range(2))), [self.root.stat().st_ino,None])
        with self.assertRaisesRegex(RuntimeError, "LEDGER_OCCUPIED"):
            gate.canary(self.root, False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
