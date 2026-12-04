from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path

import diag_hlc_c2c_v1 as model

D=model.SIGNAL_DATE
CUTOFF=dt.datetime.combine(D,dt.time(16,30),model.HK)
EVALUATION=model.parse_time("2026-12-05T02:22:48.506515+08:00")
MANIFEST_SHA="ae79b2b3f67aa5fda0a83d18a39a9246f69b67667f3484eae953cca5d5e7eb40"
SOURCE_DIR=Path(__file__).resolve().parent
INPUT_MANIFEST=Path(os.environ.get("DIAG_HLC_C2C_STEP0_MANIFEST",
                      SOURCE_DIR.parents[3]/"inputs/STEP0_INPUT_MANIFEST.json"))


def quote(close=2.0,high=2.4,low=1.7,amount=20_000_000):
    return {"quote_status":"TRADED","currency":"HKD","closing":close,
            "high":high,"low":low,"turnover_HKD":amount}


def short(amount):
    return {"currency":"HKD","turnover_HKD":amount}


class Diagnostic(unittest.TestCase):
    def test_class_modes_exclude_ETF_and_separate_known_from_unverified(self):
        classes={"00001":model.AssetClass.ETF,"00002":model.AssetClass.UNVERIFIED,
                 "00003":model.AssetClass.ORDINARY_EQUITY}
        quotes=dict.fromkeys(classes,quote())
        smoke=model.rank(classes,quotes,{},model.RankScope.SMOKE)
        formal=model.rank(classes,quotes,{},model.RankScope.CERTIFIED)
        self.assertEqual(smoke["hard_pool_tickers"],["00002","00003"])
        self.assertEqual(formal["hard_pool_tickers"],["00003"])
        self.assertEqual(smoke["eligibility_by_ticker"]["00001"]["class_exclusion"],"ETF_EXCLUDED")
        self.assertEqual(formal["eligibility_by_ticker"]["00002"]["class_exclusion"],"ORDINARY_EQUITY_UNVERIFIED")

    def test_HLC_floor_boundaries_and_no_Open_dependency(self):
        flat=quote(1.0,1.0,1.0,10_000_000)
        self.assertEqual(model.quote_rejections(flat),[])
        self.assertEqual(model.quote_rejections(quote(.9999,2,.8,9_999_999)),
                         ["C_BELOW_HKD_1","AMOUNT_BELOW_HKD_10M"])
        self.assertEqual(model.quote_rejections(quote(2.1,2,1)),["HLC_INVALID_OR_MISSING"])
        self.assertEqual(model.quote_rejections(quote() | {"currency":"USD"}),["HKD_QUOTE_UNVERIFIED"])
        self.assertEqual(model.quote_rejections({"quote_status":"SUSPENDED"}),["SUSPENDED"])
        result=model.rank({"00001":model.AssetClass.UNVERIFIED},{"00001":flat},{},model.RankScope.SMOKE)
        self.assertEqual(result["Q5_rows"][0]["CLV"],0)
        self.assertEqual(result["counts"]["Coverage_K"],.2)

    def test_signed_before_imputation_observed_zero_and_absence(self):
        classes=dict.fromkeys(["00001","00002","00003","00004"],model.AssetClass.UNVERIFIED)
        quotes=dict.fromkeys(classes,quote())
        shorts={"00001":short(0),"00002":short(2_000_000),"00003":short(8_000_000)}
        report=model.rank(classes,quotes,shorts,model.RankScope.SMOKE)
        rows={row["ticker"]:row for row in report["Q5_rows"]}
        self.assertEqual(rows["00001"]["neg_short_amount_share_observed"],0)
        self.assertFalse(rows["00001"]["short_imputed"])
        self.assertIsNone(rows["00004"]["neg_short_amount_share_observed"])
        self.assertTrue(rows["00004"]["short_imputed"])
        self.assertEqual(rows["00004"]["neg_short_amount_share_used"],-.1)
        self.assertAlmostEqual(report["counts"]["short_coverage_hard_pool"],.75)
        self.assertEqual(report["short_imputed_tickers"],["00004"])

    def test_all_missing_flat_and_tie_by_ascending_code(self):
        classes=dict.fromkeys(["00022","00002","00003"],model.AssetClass.UNVERIFIED)
        report=model.rank(classes,dict.fromkeys(classes,quote()),{},model.RankScope.SMOKE)
        self.assertEqual([row["ticker"] for row in report["Q5_rows"]],["00002","00003","00022"])
        self.assertTrue(all(row["short_imputed"] and row["score"]==0 for row in report["Q5_rows"]))
        self.assertTrue(report["winsor_z"]["NEG_SHORT_AMOUNT_SHARE"]["flat"])
        self.assertEqual(report["short_imputation"]["method"],"ALL_MISSING_NEUTRAL_FLAT")

    def test_raw_MAD_clip_then_population_z(self):
        out,scale=model.robust_factor(dict(zip("abcde",[2.,4.,6.,8.,50.],strict=True)))
        self.assertEqual((scale["raw_median"],scale["raw_mad"],scale["clip_upper"]),(6.,2.,12.))
        self.assertAlmostEqual(sum(out.values())/5,0)
        self.assertAlmostEqual(sum(x*x for x in out.values())/5,1)
        self.assertAlmostEqual(out["e"],(12.-6.4)/(11.84**.5))

    def test_archive_clock_future_fact_and_unknown_formal_rejected(self):
        row={"requested_date":str(D),"source_date_verified":True,"first_seen_time":"2026-12-05T01:16:39.268683+08:00",
             "validation_completed_time":"2026-12-05T02:22:48.506515+08:00",
             "source_publish_time":None,"available_at":None,"exact_availability_verified":False,
             "eligible_at_eod_close":False}
        self.assertFalse(model.source_clock(row,EVALUATION,CUTOFF)[2])
        with self.assertRaisesRegex(ValueError,"future"):
            model.source_clock(row,EVALUATION-dt.timedelta(microseconds=1),CUTOFF)
        future_publish=row | {"source_publish_time":"2026-12-05T04:00:00+08:00"}
        with self.assertRaisesRegex(ValueError,"future"):
            model.source_clock(future_publish,EVALUATION,CUTOFF)
        with self.assertRaisesRegex(ValueError,"source date"):
            model.source_clock(row | {"requested_date":"2026-12-03"},EVALUATION,CUTOFF)

    def test_manifest_file_hash_mismatch_fails_before_inputs(self):
        with tempfile.TemporaryDirectory(dir=SOURCE_DIR) as temp:
            manifest=Path(temp)/"manifest.json"
            manifest.write_text("{}")
            with self.assertRaisesRegex(ValueError,"manifest SHA mismatch"):
                model.read_manifest(manifest,"0"*64)


class C2C(unittest.TestCase):
    def setUp(self):
        # Synthetic Connect session sequence deliberately skips a weekend.
        self.days=[dt.date(2026,12,date) for date in (4,7,8,9,10,11,14)]
        self.codes=[f"{i:05d}" for i in range(1,7)]
        self.marks={(ticker,date):model.Mark(100.+rank*i,"TRADED","VERIFIED_NO_ACTION")
                    for rank,ticker in enumerate(self.codes,1) for i,date in enumerate(self.days[1:])}

    def test_all_three_exits_count_after_entry_close_and_fixed_fee(self):
        for horizon,date in ((2,"2026-12-09"),(3,"2026-12-10"),(5,"2026-12-14")):
            row=model.c2c_label(D,self.codes[0],self.days,self.marks,horizon,self.days[-1])
            self.assertEqual((row["entry_session"],row["exit_session"]),("2026-12-07",date))
            self.assertAlmostEqual(row["raw_return_pct"],horizon)
            self.assertAlmostEqual(row["fixed_fee_net_pct"],horizon-.3654)

    def test_unverified_action_suspension_missing_and_future_are_isolated(self):
        target=self.codes[0]
        day=self.days[2]
        self.assertEqual(model.c2c_label(D,target,self.days,self.marks,2,day)["status"],"IMMATURE")
        for quote_status,action_status,expected in (
            ("TRADED","UNVERIFIED","CORPORATE_ACTION_OR_UNVERIFIED_INTERVAL"),
            ("TRADED","EFFECTIVE_CASH_DIVIDEND","CORPORATE_ACTION_OR_UNVERIFIED_INTERVAL"),
            ("SUSPENDED","VERIFIED_NO_ACTION","CONFIRMED_SUSPENSION"),
            ("UNKNOWN","VERIFIED_NO_ACTION","MISSING_OR_INVALID_CLOSE_PATH")):
            with self.subTest(expected=expected):
                changed=self.marks | {(target,day):model.Mark(100.,quote_status,action_status)}
                row=model.c2c_label(D,target,self.days,changed,2,self.days[-1])
                self.assertEqual(row["status"],expected)
                self.assertIsNone(row["fixed_fee_net_pct"])

    def test_benchmark_includes_entire_fixed_pool_without_reweighting(self):
        selected=self.codes[:5]
        row=model.synthetic_cohort(D,self.days,self.codes,selected,self.marks,self.days[-1])["2"]
        self.assertAlmostEqual(row["Top5_equal_weight_fixed_fee_net_pct"],6-.3654)
        self.assertAlmostEqual(row["market_equal_weight_fixed_fee_net_pct"],7-.3654)
        self.assertAlmostEqual(row["increment_fixed_fee_net_pp"],-1)
        thinned=self.marks.copy()
        del thinned[(self.codes[-1],self.days[2])]
        missing=model.synthetic_cohort(D,self.days,self.codes,selected,thinned,self.days[-1])["2"]
        self.assertEqual(missing["benchmark_valid_N"],5)
        self.assertIsNotNone(missing["Top5_equal_weight_fixed_fee_net_pct"])
        self.assertIsNone(missing["market_equal_weight_fixed_fee_net_pct"])
        self.assertIsNone(missing["increment_fixed_fee_net_pp"])
        self.assertEqual((missing["Lee_bounds"],missing["Manski_bounds"]),("CANNOT_CONFIRM","CANNOT_CONFIRM"))


class ActualArchive(unittest.TestCase):
    @unittest.skipUnless(INPUT_MANIFEST.is_file(),"exact R1 archive manifest not provided")
    def test_exact_D_archive_determinism_and_frozen_boundary(self):
        manifest,files=model.read_manifest(INPUT_MANIFEST,MANIFEST_SHA)
        parser=model.load_pinned_parser(model.PARSER_PATH,json.loads(files[model.R1_WRITER_RECEIPT]))
        actual=model.archive_report(manifest,files,MANIFEST_SHA,parser,EVALUATION)
        repeated=model.archive_report(manifest,files,MANIFEST_SHA,parser,EVALUATION)
        self.assertEqual(model.canonical(actual),model.canonical(repeated))
        counts=actual["archive_smoke"]["counts"]
        self.assertEqual([counts[name] for name in ("official_union","ETF_excluded","unverified_class","hard_pool","Q5",
                                                    "Coverage_K","short_disclosed_hard_pool","short_missing_hard_pool")],
                         [709,41,668,537,5,1,484,53])
        self.assertEqual((actual["certified_positive_theoretical"]["counts"]["Q5"],actual["formal_rows"],actual["T0"]),
                         (0,0,None))
        missing=actual["archive_smoke"]["short_imputed_tickers"]
        self.assertEqual(len(missing),53)
        self.assertEqual(missing,sorted(set(missing)))
        self.assertTrue(set(missing)<=set(actual["archive_smoke"]["hard_pool_tickers"]))
        self.assertFalse(actual["formal_eligibility"])
        self.assertEqual(actual["provenance"]["formal_eligible_joined_rows"],0)
        self.assertEqual(actual["reconciliation"]["traded_status_within_smoke_class"],665)
        self.assertEqual(actual["archive_smoke"]["class_scope_exclusive_quote_reasons"],
                         {"AMOUNT_BELOW_HKD_10M":93,"C_BELOW_HKD_1":20,
                          "C_BELOW_HKD_1|AMOUNT_BELOW_HKD_10M":15,"PASS":537,"SUSPENDED":3})


if __name__=="__main__":
    unittest.main(verbosity=2)
