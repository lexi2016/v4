import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from global_resonance import stamp
from w35_review import evening, review

CUT = stamp("2026-12-18T08:25:00+08:00")


def sample(code="300767.SZ"):
    return dict(ts_code=code, trade_date=CUT.date().isoformat(), cutoff_bjt=CUT.isoformat(),
                entity_name="sample", pools="A", tier_code="WHITE_QUANT_ONLY", ann_light="GREEN",
                sector_basis="TDX_PEER", tdx_industry="软件")


class TestReview(unittest.TestCase):
    def test_evening_integrity_and_cutoff(self):
        meta = dict(slot="1900", trade_date="2026-12-18", signal_date="2026-12-17", red_list_count=1,
                    observed_at="2026-12-17T19:00:00+08:00")
        red = dict(code="300767", title="终止筹划重大资产重组", announcement_light="RED",
                   publish_time="2026-12-17T17:54:05+08:00")
        raw = json.dumps(dict(**meta, schema="v5.evening_1900_risk_sweep.v1",
                              window_start="2026-12-17T15:00:00+08:00", window_end=meta["observed_at"],
                              red_list=[red], yellow_anomaly_count=0, yellow_anomaly_list=[])).encode()
        r = dict(**meta, schema="v5.evening_1900_risk_sweep.receipt.v1", status="PASS",
                 completed_at="2026-12-17T19:01:00+08:00", pool_union_count=0,
                 files=[dict(file_name="x", bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())])
        def read(blob):
            with patch.object(Path, "read_bytes", side_effect=[blob, json.dumps(r).encode()]):
                return evening(Path("x"), Path("r"), CUT)
        self.assertEqual(review([sample()], read(raw), {}, CUT, {})[0]["reviewed_tier"], "红")
        with self.assertRaises(ValueError):
            read(raw + b" ")
        r["completed_at"] = "2026-12-18T08:25:01+08:00"
        with self.assertRaises(ValueError):
            read(raw)
        r.update(completed_at=meta["observed_at"], trade_date="2026-12-19")
        with self.assertRaises(ValueError):
            read(raw)

    def test_termination_and_exemptions(self):
        r = sample()
        for title, expected in [("关于终止筹划重大资产重组的公告", "红"),
                                ("关于提前终止减持计划的公告", "白"),
                                ("关于不终止筹划重大资产重组的公告", "白"),
                                ("关于继续筹划重大资产重组的公告", "白")]:
            ann = dict(title=title, announcementId="1", ann_iso_cst=CUT.isoformat())
            row = review([r], {}, {r["ts_code"]:[ann]}, CUT, {})[0]
            self.assertEqual(row["reviewed_tier"], expected)
        self.assertEqual(r["ann_light"], "GREEN")

    def test_yellow_never_releases_red_and_bj_preserved(self):
        rows = [dict(sample(c), ann_light="RED", tier_code="RED_ALERT", tier_reason="红")
                for c in ("920087.BJ", "830001.BJ", "430001.BJ")]
        yellow = {"920087":[dict(title="风险提示", announcement_light="YELLOW")]}
        out = review(rows, yellow, {}, CUT, {})
        self.assertEqual([x["reviewed_tier"] for x in out], ["红"]*3)
        self.assertEqual([x["ts_code"] for x in out], [x["ts_code"] for x in rows])
        with self.assertRaises(ValueError):
            review([sample("000001.HK")], {}, {}, CUT, {})

    def test_prior_progress_is_not_new(self):
        r = dict(sample("301345.SZ"), tier_code="GREEN_RESONANCE", n19_published_at="2026-12-17")
        a = review([r], {}, {}, CUT, {r["ts_code"]:"旧进度"})[0]
        self.assertEqual((a["reviewed_tier"], a["industry_proxy"]), ("白", "无直接映射"))
        self.assertEqual(r["tier_code"], "GREEN_RESONANCE")
