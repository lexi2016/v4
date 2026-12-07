from datetime import date, datetime, timedelta
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from ops.v5_research import v5_preopen_scan as scan
from ops.v5_research import v5_xiaoniu_d1 as xn
from ops.v5_research.v5119 import filings

FLOOR = datetime.fromisoformat("2026-12-06T23:08:52+08:00")
TOP = datetime.fromisoformat("2026-12-07T16:00:00+08:00")
T = date(2026, 12, 7)
MAIWEI = "688062.SH"
CID = "1225710435"
TITLE = ("迈威生物自愿披露关于9MW2821在2026年欧洲肿瘤内科学会亚洲年会（ESMO Asia）"
         "以口头报告形式报告临床数据及关于9MW2821的两项III期临床试验期中分析达到主要终点的公告")
CATALOG_ID = "AN202612061832423468"
EXPECTED_SHA = "a" * 64


def paged_topic(num, delta):
    return {"topic_id": str(num), "create_time": (FLOOR + timedelta(seconds=delta)).isoformat()}


def seeded_pages(pairs):
    stored = [(tuple(rows), more) for rows, more in pairs]
    expected = [None] + [rows[-1]["create_time"] for rows, _ in stored[:-1] if rows]
    seen = []

    def reader(cursor):
        assert cursor == expected[len(seen)]
        rows, more = stored[len(seen)]
        seen.append(cursor)
        return {"topics_brief": list(rows), "has_more": more}

    return reader, seen


class D1WindowTests(unittest.TestCase):
    def test_busy_day_crosses_old_three_page_failure_and_keeps_exact_boundary(self):
        a, b, c, d, e = (paged_topic(111110 + i, v) for i, v in enumerate((90, 80, 70, 60, 50)))
        equal1, equal2, old = [paged_topic(k, delta) for k, delta in
                              ((111119, 0), (111120, 0), (111112, -1))]
        reader, seen = seeded_pages([
            ([a, b], True), ([b, c], True), ([c, d], True), ([d, e, equal1], True),
            ([equal1, equal2, old], True),
        ])
        result = xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP)
        self.assertEqual(len(seen), 5)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["candidate_watermark_bjt"], a["create_time"])
        self.assertEqual([row["topic_id"] for row in result["topics"]],
                         [equal1["topic_id"], equal2["topic_id"], e["topic_id"], d["topic_id"],
                          c["topic_id"], b["topic_id"], a["topic_id"]])
        self.assertEqual(result["d1_write_status"], "NOT_ATTEMPTED")

    def test_three_page_cap_and_exhausted_without_old_floor_are_noncommittable(self):
        pages = [([paged_topic(111110 + i, 5-i)], True) for i in range(3)]
        reader, _ = seeded_pages(pages)
        result = xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP, max_pages=3)
        self.assertEqual(result["status"], "PAGE_CAP_BEFORE_WATERMARK")
        self.assertIsNone(result["candidate_watermark_bjt"])
        reader, _ = seeded_pages([(pages[0][0], False)])
        result = xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP)
        self.assertEqual(result["status"], "WATERMARK_UNPROVEN")

    def test_same_timestamp_stall_fails_closed(self):
        row = paged_topic(111110, 0)
        reader, _ = seeded_pages([([row], True), ([row], True)])
        result = xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP)
        self.assertEqual(result["status"], "CURSOR_STALLED_BEFORE_WATERMARK")
        self.assertIsNone(result["candidate_watermark_bjt"])

    def test_malformed_or_unordered_page_cannot_claim_coverage(self):
        reader, _ = seeded_pages([([paged_topic(111110, -4), paged_topic(111111, 1)], False)])
        result = xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP)
        self.assertEqual(result["status"], "PAGE_INVALID_OR_UNAVAILABLE")
        self.assertIsNone(result["candidate_watermark_bjt"])

    def test_post_observation_and_sealed_window_exclusion(self):
        reader, _ = seeded_pages([([paged_topic(111110, 100000), paged_topic(111111, -3)], False)])
        result = xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP)
        self.assertEqual(result["topic_count"], 0)
        self.assertEqual(result["candidate_watermark_bjt"], FLOOR.isoformat())
        with self.assertRaisesRegex(ValueError, "sealed"):
            xn.collect_through_watermark(lambda _: self.fail("unexpected source read"),
                                         watermark=FLOOR.replace(month=11, day=26), observed_at=TOP)

    def test_maximum_twenty_pages(self):
        pages = [([paged_topic(111110 + i, 200-i)], True) for i in range(20)]
        reader, seen = seeded_pages(pages)
        result = xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP)
        self.assertEqual(len(seen), 20)
        self.assertEqual(result["status"], "PAGE_CAP_BEFORE_WATERMARK")
        self.assertIsNone(result["candidate_watermark_bjt"])
        with self.assertRaisesRegex(ValueError, "page budget"):
            xn.collect_through_watermark(reader, watermark=FLOOR, observed_at=TOP, max_pages=21)


def mock_catalog(display_time, *, notice_date="2026-12-07", valid_pdf=True):
    calls = []
    milliseconds = datetime.fromisoformat("2026-12-07T00:00:00+08:00").timestamp() * 1000

    def download(url, limit, data=None, **_):
        if url == filings.QUERY:
            form = parse_qs(data.decode())
            calls.append((url, form["seDate"][0]))
            return json.dumps({
                "announcements": [{"announcementId": CID, "announcementTitle": TITLE,
                                   "announcementTime": milliseconds, "secName": "迈威生物", "secCode": "688062",
                                   "adjunctUrl": f"finalpage/{notice_date}/{CID}.PDF" if valid_pdf else ""}],
                "hasMore": False, "totalRecordNum": 1,
            }).encode()
        if url.startswith(filings.EM_CATALOG + "?"):
            query = parse_qs(urlsplit(url).query)
            calls.append((filings.EM_CATALOG, query["end_time"][0]))
            return json.dumps({"success": 1, "data": {"total_hits": 1, "list": [{
                "art_code": CATALOG_ID, "codes": [{"stock_code": "688062"}],
                "display_time": display_time, "notice_date": "2026-12-07", "title": TITLE,
            }]}}).encode()
        raise AssertionError("unexpected source read")

    return download, calls


class PreopenEntryTests(unittest.TestCase):
    @staticmethod
    def directory():
        return {MAIWEI: {("nssc1000843", "迈威生物")}}, EXPECTED_SHA

    def test_exact_t_query_and_maiwei_positive(self):
        download, calls = mock_catalog("2026-12-06 15:33:27:399")
        with patch.object(filings, "get_bytes", side_effect=download):
            output = scan.run_scan(T, [MAIWEI], universe_sha256=EXPECTED_SHA, body_budget=0,
                                   read_directory=self.directory)
        self.assertEqual(calls, [(filings.QUERY, "2026-12-02~2026-12-07"), (filings.EM_CATALOG, "2026-12-07")])
        event, = output["rows"][0]["evidence_events"]
        self.assertEqual(event["public_at_bjt"], "2026-12-06T15:33:27.399000+08:00")
        self.assertIn("CLINICAL_MILESTONE", event["hard_catalyst"])
        self.assertTrue(output["RESEARCH_ONLY"])
        self.assertFalse(output["orders_sent"])
        self.assertEqual(output["FIT"], 0)

    def test_cutoff_boundary_and_missing_original_excluded(self):
        for clock, notice_date, valid_pdf in [
            ("2026-12-07 09:15:00", "2026-12-07", True),
            ("2026-12-06 15:33:27.399", "2026-12-07", False),
            ("2026-12-06 15:33:27.399", "2026-11-26", True),
        ]:
            with self.subTest(clock=clock, notice_date=notice_date):
                download, _ = mock_catalog(clock, notice_date=notice_date, valid_pdf=valid_pdf)
                with patch.object(filings, "get_bytes", side_effect=download):
                    output = scan.run_scan(T, [MAIWEI], universe_sha256=EXPECTED_SHA, body_budget=0,
                                           read_directory=self.directory)
                self.assertEqual(output["rows"][0]["evidence_events"], [])

    def test_special_clinical_and_license_states(self):
        self.assertNotIn("CLINICAL_MILESTONE", filings.classify(
            "III期临床完成揭盲", "主要终点未达到统计学显著性").hard_catalyst)
        granted = filings.classify("公司签署关于对外授权的许可协议", "公司作为许可方，向合作方授予独家权益。")
        self.assertIn("LICENSE_OUT", granted.hard_catalyst)
        inbound = filings.classify("公司签署许可协议", "对方将独家许可给本公司。")
        self.assertNotIn("LICENSE_OUT", inbound.hard_catalyst)

    def test_issuer_event_count_progress_does_not_negate_other_positive_trial(self):
        download, _ = mock_catalog("2026-12-06 15:33:27.399")
        cohort_progress = "完成受试者入组，方案预设期中分析事件数尚未达到，目前进展顺利。"
        checked_body = "两项III期临床试验期中分析达到主要终点。" + cohort_progress * 2

        with patch.object(filings, "get_bytes", side_effect=download):
            output = scan.run_scan(
                T, [MAIWEI], universe_sha256=EXPECTED_SHA, body_budget=1,
                read_directory=self.directory,
                body_extract=lambda _: (checked_body, {"status": "BODY_CHECKED"}),
            )
        event, = output["rows"][0]["evidence_events"]
        self.assertIn("CLINICAL_MILESTONE", event["hard_catalyst"])
        self.assertEqual(event["body_status"], "BODY_CHECKED")
        for negative in ("主要终点未达到。", "未达到预设主要终点。", "未观察到统计学显著差异。"):
            with self.subTest(negative=negative):
                result = filings.classify(TITLE, cohort_progress + negative)
                self.assertNotIn("CLINICAL_MILESTONE", result.hard_catalyst)

    def test_unverified_clock_timestamp_has_no_signals(self):
        download, _ = mock_catalog("2026-12-07")
        with patch.object(filings, "get_bytes", side_effect=download):
            output = scan.run_scan(T, [MAIWEI], universe_sha256=EXPECTED_SHA, body_budget=0,
                                   read_directory=self.directory)
        self.assertEqual(output["rows"][0]["notice_state_counts"], {"CUTOFF_TIME_UNRESOLVED": 1})
        self.assertEqual(output["rows"][0]["evidence_events"], [])

    def test_hkex_explicit_alias_minute_and_id_binding(self):
        clock = {
            "ts_code": MAIWEI, "hk_issuer_code": "02493", "cninfo_id": CID,
            "title": TITLE, "queue_date": "2026-12-07", "public_at": "2026-12-07T09:14:00+08:00",
            "time_precision": "HKEX_RELEASE_MINUTE",
            "clock_url": "https://www.hkexnews.hk/listedco/listconews/sehk/2026/1207/fixture.pdf",
            "a_share_original_url": f"https://static.cninfo.com.cn/finalpage/2026-12-07/{CID}.PDF",
            "public_clock_raw_sha256": EXPECTED_SHA,
        }
        download, _ = mock_catalog("2026-12-07")
        with patch.object(filings, "get_bytes", side_effect=download):
            output = scan.run_scan(T, [MAIWEI], universe_sha256=EXPECTED_SHA, body_budget=0,
                                   clock_witnesses={"clocks": [clock]}, clocks_sha256=EXPECTED_SHA,
                                   read_directory=self.directory)
        self.assertEqual(output["rows"][0]["evidence_events"][0]["clock_precision"], clock["time_precision"])
        with self.assertRaisesRegex(ValueError, "unbound"):
            scan.run_scan(T, [MAIWEI], universe_sha256=EXPECTED_SHA, body_budget=0,
                          clock_witnesses={"clocks": [clock | {"hk_issuer_code": "00001"}]},
                          clocks_sha256=EXPECTED_SHA, read_directory=self.directory)

    def test_rejects_sealed_date_and_noncanonical_pool_before_source(self):
        for trade_date, universe in [(date(2026, 11, 27), [MAIWEI]), (T, ["688062"])]:
            with self.subTest(trade_date=trade_date, universe=universe), self.assertRaises(ValueError):
                scan.run_scan(trade_date, universe, universe_sha256=EXPECTED_SHA,
                              read_directory=lambda: self.fail("unexpected source read"))


if __name__ == "__main__":
    unittest.main()
