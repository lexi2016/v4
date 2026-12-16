"""Run under an isolated import path with the patched HK-only source owner."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch, Mock

import requests

import hkc_resilience as net
import v5_hk_catalyst_sources as authority

DAY = date(2026, 12, 17)
PRIOR = DAY - timedelta(days=1)


def szpage(i, total=36, day=DAY):
    return dict(metadata=dict(pagecount=total, pagesize=1, pageno=i, recordcount=total,
                              subname=str(day), tabkey="tab1", catalogid="SGT_GGTBDQD"),
                data=[dict(zqdm=f"{i:05d}", zqjc="X", zqywjc="X")])


def clock():
    return datetime.now(net.HKT) + timedelta(seconds=120)


def fixture(directory):
    # Synthetic issuer codes and prices. Never create a live or production receipt.
    raw = []
    for i in range(600):
        raw.append(dict(code=f"HK.{i+1:05d}", source="FUTU_FULL_HKCONNECT_CLOSE_SNAPSHOT",
                        trade_date=PRIOR.strftime("%Y%m%d"), update_time=f"{PRIOR} 16:06:00",
                        name="FIXTURE", close=1, pre_close=1))
    stamp = PRIOR.strftime("%Y%m%d")
    plates = ["HK.GangGuTong", "HK.LIST1922"]
    capture = dict(plate_codes=plates, provider="FUTU_OPENAPI", api="get_market_snapshot",
                   queried_at=f"{PRIOR}T16:10:04+08:00", timestamp_field="update_time",
                   timezone="Asia/Shanghai", source_time_min=f"{PRIOR}T16:06:00+08:00",
                   source_time_max=f"{PRIOR}T16:06:00+08:00")
    ss = net.sha(net.encode(dict(trade_date=stamp, plate_codes=plates, rows=raw, source_capture=capture)))
    doc = dict(trade_date=stamp, rows=raw, status="READY", source_input_sha256=ss,
               source_capture=dict(**capture, source_sha256=ss), coverage_ratio=1,
               universe_count=600, same_date_row_count=600, production_allowed=False,
               buy_gate_updated=False, orders_sent=False, schema_version="v3_5.hkconnect_close_snapshot.v1",
               source_mode="FUTU_FULL_HKCONNECT_CLOSE_SNAPSHOT")
    rel = f"hkconnect_close_snapshots/{stamp}.json"
    pin = net.write_once(directory / rel, doc)
    net.write_once(directory / "receipts" / rel, dict(payload_path=rel, schema_version="v3_import_receipt.v1",
                                                    source_sha256=pin, trade_date=stamp))
    import os
    for p in (directory / rel, directory / "receipts" / rel):
        ts = datetime.fromisoformat(capture["queried_at"]).timestamp()
        os.utime(p, (ts, ts))
    return directory / rel, pin


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for k, v in [("DATA", self.root/"input"), ("EVIDENCE", self.root/"index")]:
            p = patch.object(net, k, v)
            p.start()
            self.addCleanup(p.stop)
        ctx = redirect_stderr(io.StringIO())
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def test_page35_rebuilds_complete_batch(self):
        count = []
        def page(*args, params, **kw):
            i = params["PAGENO"]
            count.append(i)
            return net.encode([szpage(i, day=PRIOR if i==35 and count.count(i)==1 else DAY)])
        with patch.object(authority, "get_bytes", page), patch.object(net.time, "sleep") as sleep:
            pages, proof = authority._szse(DAY, clock())
        self.assertEqual(len(proof), 36)
        self.assertTrue(all(p["metadata"]["subname"] == str(DAY) for p in pages))
        self.assertEqual(count.count(1), 3)
        self.assertEqual(count.count(35), 2)
        sleep.assert_called_once_with(1)

    def test_persistent_stale_then_fallback(self):
        with patch.object(authority, "get_bytes", return_value=net.encode([szpage(1, day=PRIOR)])), \
                patch.object(net.time, "sleep") as waits:
            gap, _ = authority._szse(DAY, clock())
        self.assertEqual(gap.code, "HK_SZSE_STALE")
        self.assertEqual([c.args[0] for c in waits.call_args_list], [1,2,4])
        path, digest = fixture(net.DATA)
        net.save_classes(PRIOR, b"test", {f"{i+1:05d}": ("","", "ETF" if i==0 else "股票", True)
                                          for i in range(600)})
        stocks, proof = authority.roster(net.Gap("HK_SOURCE_TRANSIENT","disconnect"), gap, DAY)
        self.assertEqual((len(stocks), proof["asof_date"], proof["roster_sha256"]),
                         (599, str(PRIOR), digest))
        self.assertFalse(proof["current_eligibility_verified"])
        self.assertNotIn("00001",stocks)
        self.assertEqual(proof["roster_mode"], "T1_FALLBACK")
        path.write_bytes(path.read_bytes().replace(b'FIXTURE', b'DAMAGED'))
        with self.assertRaises(net.Fail):
            net.snapshot(PRIOR,DAY)

    def test_no_t2_no_late_no_class_mismatch(self):
        path, _ = fixture(net.DATA)
        with self.assertRaises(net.Fail):
            net.snapshot(PRIOR-timedelta(days=1), DAY)
        with self.assertRaises(net.Fail):
            net.fallback(PRIOR, DAY, net.Gap("x","y"), {"codes_sha256":"bad"})
        with self.assertRaises(net.Fail):
            net.fallback(PRIOR, DAY, net.Gap("x","y"))
        import os
        ts=datetime.fromisoformat(f"{DAY}T08:30:01+08:00").timestamp()
        os.utime(path,(ts,ts))
        with self.assertRaises(net.Fail):
            net.snapshot(PRIOR, DAY)

    def test_incomplete_body_vs_access_denial(self):
        for result, code in [(b'[{"metadata":', "HK_SZSE_TRUNCATED"),
                             (b'', "HK_OFFICIAL_SOURCE_EMPTY")]:
            with self.subTest(code=code):
                response=requests.Response()
                response.status_code=200
                response._content_consumed=True
                response._content=result
                with patch.object(net.client(), "get", return_value=response) as calls, \
                        patch.object(net.time, "sleep") as waits:
                    gap,_ = authority._szse(DAY,clock())
                    self.assertEqual(gap.code,code)
                    self.assertEqual(calls.call_count,4)
                    self.assertEqual(waits.call_count,3)
        with patch.object(authority, "get_bytes", return_value=b"<html>Forbidden</html>"), \
                self.assertRaisesRegex(net.Fail,"HK_SZSE_RESPONSE_INVALID"):
            authority._szse(DAY,clock())

    def test_structural_errors_are_not_outages(self):
        p = szpage(1, day=PRIOR)
        p["metadata"]["catalogid"]="WRONG"
        with patch.object(authority,"get_bytes",return_value=net.encode([p])), self.assertRaises(net.Fail):
            authority._szse(DAY,clock())

    def test_deadline_and_tls_and_auth(self):
        session = Mock()
        with patch.object(net,"client",return_value=session):
            with self.assertRaises(net.Fail):
                authority.get_bytes(authority.SZSE,deadline=clock()-timedelta(seconds=140))
            session.get.assert_not_called()
            session.get.side_effect=requests.exceptions.SSLError("bad cert")
            with self.assertRaisesRegex(net.Fail,"HK_SOURCE_TLS"):
                authority._szse(DAY,clock())
            session.get.side_effect=None
            response = requests.Response()
            response.status_code=401
            response._content_consumed=True
            session.get.return_value=response
            with self.assertRaisesRegex(net.Fail,"401"):
                authority._szse(DAY,clock())

    def test_retry_and_reuse(self):
        session=net.client()
        self.assertIs(session,net.client())
        response=requests.Response()
        response.status_code=200
        response._content_consumed=True
        response._content=b"OK"
        with patch.object(session,"get",side_effect=[requests.ConnectionError(),requests.Timeout(),response]) as calls, \
                patch.object(net.time,"sleep") as waits:
            self.assertEqual(authority.get_bytes(authority.SSE,deadline=clock()),b"OK")
            self.assertEqual(calls.call_count,3)
            self.assertEqual([c.args[0] for c in waits.call_args_list],[1,2])
            self.assertEqual(calls.call_args.kwargs["timeout"],(6,16))

    def test_receipts_survive_missing_roster(self):
        w=authority.window_for(DAY)
        def language(window, lang, deadline):
            rows=[dict(NEWS_ID=str(i),DATE_TIME=f"{DAY:%d/%m/%Y} {hh}",STOCK_CODE="06938",
                       TITLE="TEST", FILE_LINK="/fixture") for i, hh in enumerate(["08:00","08:30","08:31"])]
            return net.encode(dict(result=json.dumps(rows),loadedRecord=3,recordCnt=3,
                                   hasNextRow=False,lang={"EN":"E","ZH":"C"}[lang]))
        def absent(*args):
            self.assertEqual(len(list(net.EVIDENCE.rglob("*.json"))),2)
            raise net.Fail("NO_ROSTER")
        with patch.object(authority,"_hkex",language),patch.object(authority,"_sse",absent), \
                patch.object(authority,"_szse",absent),self.assertRaisesRegex(net.Fail,"NO_ROSTER"):
            authority.sources(w,deadline=clock())
        for p in net.EVIDENCE.rglob("*.json"):
            q=json.loads(p.read_bytes())
            self.assertEqual(q["eligibility"],"UNVERIFIED")
            self.assertEqual([r["boundary"] for r in q["rows"]],[False,True])

if __name__ == "__main__":
    unittest.main(verbosity=2)
