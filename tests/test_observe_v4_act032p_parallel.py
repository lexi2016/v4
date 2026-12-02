from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from ops import observe_v4_act032p_parallel as observer


class ParallelObserverTest(TestCase):
    def test_beijing_date_and_window_are_bounded(self):
        self.assertEqual(observer.admitted_window(datetime(2026, 12, 2, 22, 30, tzinfo=timezone.utc)), "06:30")
        self.assertEqual(observer.admitted_window(datetime.fromisoformat("2026-12-03T21:16:29+08:00")), "21:15")
        self.assertIsNone(observer.admitted_window(datetime.fromisoformat("2026-12-03T21:16:30+08:00")))
        self.assertIsNone(observer.admitted_window(datetime.fromisoformat("2027-12-03T21:15:00+08:00")))
        self.assertIsNone(observer.admitted_window(datetime.fromisoformat("2026-12-03T21:15:00")))

    def test_d1_target_changes_by_window(self):
        self.assertIn("date=20261203", observer.request_plan("06:30")["d1"][0])
        self.assertIn("date=20261204", observer.request_plan("21:15")["d1"][0])
        self.assertIn("date=20261203", observer.request_plan("baseline", baseline=True)["d1"][0])

    def test_real_transport_records_status_timing_and_only_fixed_get(self):
        response = Mock(status=200)
        response.read.return_value = b'{"status":"ok"}'
        conn = Mock()
        conn.getresponse.return_value = response
        with patch.object(observer, "HTTPConnection", return_value=conn) as connect:
            details, body = observer.read_json(8873, observer.IDENTITY_ROUTE)
        connect.assert_called_once_with("127.0.0.1", 8873, timeout=8)
        self.assertEqual(conn.request.call_args.args, ("GET", observer.IDENTITY_ROUTE))
        self.assertEqual(details["http_status"], 200)
        self.assertIn("elapsed_ms", details)
        self.assertEqual(body, {"status": "ok"})
        conn.close.assert_called_once()

    def test_http_and_transport_errors_keep_unknown_counts(self):
        response = Mock(status=409)
        conn = Mock()
        conn.getresponse.return_value = response
        with patch.object(observer, "HTTPConnection", return_value=conn):
            details, body = observer.read_json(18874, observer.IDENTITY_ROUTE)
            conn.getresponse.side_effect = HTTPException("private")
            failure, _ = observer.read_json(18874, observer.IDENTITY_ROUTE)
        self.assertEqual(details["transport"], "HTTP_NON_200")
        self.assertIsNone(body)
        self.assertEqual(failure["error_type"], "HTTPException")
        self.assertNotIn("private", str(failure))

    def test_stage_counts_keep_market_split(self):
        body = {
            "trade_date": "20261203", "status": "PARTIAL_WITH_ROWS", "selected_a_rows": None,
            "selected_hk_rows": 10, "selected_total_rows": None,
            "market_summaries": {"A": {"status": "CANNOT_CONFIRM"}, "HK": {"status": "PARTIAL_WITH_ROWS"}},
        }
        row = observer.facts("stage", body, "20261203", "13:15")
        self.assertEqual(row["date_status"], "MATCH")
        self.assertEqual(row["rows"]["selected_hk_rows"], 10)
        self.assertIn("selected_a_rows", row["unknown_count_fields"])
        self.assertEqual(row["market_status"]["HK"], "PARTIAL_WITH_ROWS")
        self.assertEqual(observer.facts("stage", {**body, "date": "20261202"}, "20261203", "13:15")["date_status"], "MISMATCH")

    def test_comparison_and_old_serving_candidate(self):
        def source(port, route):
            if route == observer.IDENTITY_ROUTE:
                return {"transport": "OK"}, {"api_release_id": str(port), "candidate_commit_sha": "8aa9aa9966a1"}
            if "tasks/status" in route:
                return {"transport": "OK"}, {"business_date": "20261203", "timeline_nodes": []}
            return {"transport": "OK"}, {
                "trade_date": "20261203", "selected_a_rows": None,
                "selected_hk_rows": 10 if port == 18874 else 0,
            }
        report = observer.collect("13:15", datetime.fromisoformat("2026-12-03T13:15:00+08:00"), reader=source)
        self.assertFalse(report["native_execution_certified"])
        self.assertEqual(report["ports"]["18874"]["runtime_before"]["candidate_role"], "DIFFERENT_SERVING_CANDIDATE")
        metrics = report["comparison"]["stage"]["metric_count_consistency"]
        self.assertEqual(metrics["selected_hk_rows"], "MISMATCH")
        self.assertEqual(metrics["selected_a_rows"], "UNKNOWN")

    def test_legacy_d1_may_take_a_write_lock_so_only_18874_is_requested(self):
        def payload(port, route):
            if route == observer.IDENTITY_ROUTE:
                return {"transport": "OK"}, {"api_release_id": str(port)}
            if "preselection-pools" in route:
                return {"transport": "OK"}, {"date": "20261204", "unified_row_count": 4}
            return {"transport": "OK"}, {"business_date": "20261203"}

        reader = Mock(side_effect=payload)
        scheduled = datetime.fromisoformat("2026-12-03T21:15:00+08:00")
        report = observer.collect("21:15", scheduled, reader=reader)
        d1_calls = [call.args[0] for call in reader.call_args_list if "preselection-pools" in call.args[1]]
        self.assertEqual(d1_calls, [18874])
        legacy = report["ports"]["8873"]
        self.assertEqual(legacy["intentional_skipped_routes"], ["d1"])
        self.assertEqual(legacy["http_or_transport_errors"], 0)
        self.assertEqual(legacy["samples"]["d1"]["reason"], "LEGACY_D1_GET_MAY_WRITE_IMPORT_LOCK")
        self.assertEqual(report["ports"]["18874"]["samples"]["d1"]["rows"]["unified_row_count"], 4)
        self.assertEqual(report["comparison"]["d1"]["date_consistency"], "UNKNOWN")

    def test_slot_parser_and_failed_atomic_overwrite(self):
        result = observer.task_status({"timeline_nodes": [
            {"schedule_time": "15:40/16:10", "node_id": "one", "status": "SCHEDULED"},
            {"planned_time": "1610", "node_id": "two"},
            {"schedule_time": 1610, "node_id": "ignored"},
        ]}, "16:10")
        self.assertEqual([row["node_id"] for row in result], ["one", "two"])
        tasks = observer.facts("tasks", {"timeline_nodes": [
            {"schedule_time": "21:15", "node_id": "d1", "status": "SUCCEEDED"},
        ]}, "20261203", "21:22")
        self.assertEqual(tasks["slot_nodes"][0]["node_id"], "d1")
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "receipt.json"
            observer.atomic_new_json(path, {"version": 1})
            with self.assertRaises(FileExistsError):
                observer.atomic_new_json(path, {"version": 2})
            self.assertEqual(path.read_text().strip(), '{\n  "version": 1\n}')
            self.assertEqual(list(Path(temporary).iterdir()), [path])
