from __future__ import annotations

import copy
import datetime as dt
import hashlib
import http.client
import io
import json
import tempfile
import unittest
import urllib.error
from decimal import Decimal
from pathlib import Path
from unittest import mock

import hk_daily_pit_snapshot_collector as collector
import hk_daily_topk_mvp_v1 as ranker
import hk_paper_ledger_backfill_v2 as v2


HASH="1"*64
D=dt.date(2026,12,4)
CODES=[f"{n:05}" for n in range(1,8)]
URL="https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261204e.htm"
NOW=dt.datetime(2026,12,30,21,0,tzinfo=ranker.HK)


def sessions_through(end,n):
    out=[]
    while len(out)<n:
        if end.weekday()<5:
            out.append(end)
        end-=dt.timedelta(days=1)
    return out[::-1]


def following(start,n):
    return [d for d in sessions_through(start+dt.timedelta(days=14),15) if d>start][:n]


def timing(d,validation_hms="16:20:00"):
    text=d.isoformat()
    checks={"source_publish_time":text+"T16:15:00+08:00","first_seen_time":text+"T16:18:00+08:00",
            "validation_completed_time":text+"T"+validation_hms+"+08:00"}
    return checks|{"available_at":checks["validation_completed_time"]}


def ranking_fixture(n=25,with_future=True):
    asof_days=sessions_through(D,n)
    full=asof_days+(following(D,5) if with_future else [])
    bars=[]
    snapshots={}
    for i,d in enumerate(full):
        dtxt=d.isoformat()
        roster=[]
        for j,code in enumerate(CODES,1):
            close=5+j*.3+i*.015
            r=(j*.01+i*.001)*(-1 if (i+j)%3==0 else 1)
            bars.append({"date":dtxt,"ticker":code,"open":close-.05,"high":close+(j%3+1)*.12,"low":close-.2,
                         "close":close,"amount":12_000_000+j*50_000+i*1500,"volume":100_000+j*200,
                         "return_state":"VERIFIED_TOTAL_RETURN","adjusted_return":r,"return_source_sha256":HASH,
                         "times":timing(d),"return_times":timing(d)})
            perm="SELL_ONLY" if j==7 and i%2==0 else "BUY_SELL"
            roster.append({"ticker":code,"sh":perm,"sz":"NOT_LISTED","effective_from":full[0].isoformat(),
                           "effective_to":None,"sfc_gate":"NO_ACTIVE_MATCH","suspended":False,
                           "adjustment_status":"VERIFIED_TOTAL_RETURN","instrument_class":"ORDINARY_EQUITY","board_lot":1000})
        snapshots[dtxt]={"source":URL,"sha256":HASH,"complete":True,"rows":roster,"times":timing(d)}
    return {"schema":ranker.INPUT_SCHEMA,"signal_date":D.isoformat(),"sessions":[d.isoformat() for d in full],
            "calendar":{"source":URL,"sha256":HASH,"complete":True,"times":timing(D)},
            "universes":snapshots,"bars":bars,"diagnostics":{}}


def evaluate_test_rank(payload, signal, mode):
    def synthetic_class(_date, row):
        return row["instrument_class"] if row.get("ticker") in CODES else None
    return ranker.evaluate_rank(payload, signal, mode, synthetic_class)


class RankingContract(unittest.TestCase):
    def test_mad_zero_and_bounded_rank(self):
        self.assertEqual(ranker.z_mad({"a":4.,"b":4.,"c":4.,"d":None}),{"a":0.,"b":0.,"c":0.})
        self.assertTrue(all(abs(v)<=4 for v in ranker.z_mad({"a":.1,"b":.2,"c":.3,"d":100}).values()))

    def test_populated_future_mutation_exact_D_score_bits_and_rank(self):
        raw=ranking_fixture()
        first=evaluate_test_rank(raw,D,ranker.FORMAL)
        mutated=copy.deepcopy(raw)
        future_dates={row["date"] for row in mutated["bars"] if row["date"]>D.isoformat()}
        for row in mutated["bars"]:
            if row["date"]>D.isoformat():
                row.update(open=1_000_000.,high=1_900_000.,low=.0000001,close=1.,amount=9_500_000_000.,
                           adjusted_return=-.99)
        for date in future_dates:
            for row in mutated["universes"][date]["rows"]:
                row.update(sh="NOT_LISTED",sfc_gate="ACTIVE_VETO",suspended=True)
        alternate=evaluate_test_rank(mutated,D,ranker.FORMAL)
        def bits(output):
            return [(r["ticker"],r["rank"],r["score_float64_hex"]) for r in output["rows"]]
        self.assertEqual(len(future_dates),5)
        self.assertGreaterEqual(first["coverage_funnel"]["N_rankable"],5)
        self.assertEqual(bits(first),bits(alternate))
        self.assertEqual(first["Top5"],alternate["Top5"])
        self.assertEqual([r["ticker"] for r in first["Top3"]],[r["ticker"] for r in first["Top5"][:3]])
        self.assertTrue(all(r["alpha_quality_status"]=="UNVALIDATED" and r["low_conviction"] for r in first["Top5"]))
        EVIDENCE["future_causality"]={
            "mutated_future_days":sorted(future_dates),
            "mutated_future_bars":sum(row["date"]>D.isoformat() for row in mutated["bars"]),
            "mutated_future_roster_rows":sum(len(mutated["universes"][d]["rows"]) for d in future_dates),
            "D_scores_float64_before":bits(first),"D_scores_float64_after":bits(alternate),
            "top3_subset_top5":True,"exact_bitwise_equal":True,
        }

    def test_recent_market_benchmark_uses_respective_historical_membership(self):
        raw=ranking_fixture()
        out=evaluate_test_rank(raw,D,ranker.FORMAL)
        dates=[key for key in out["dated_market_returns"]]
        self.assertNotEqual(out["dated_market_returns"][dates[0]]["eligible_N"],out["dated_market_returns"][dates[1]]["eligible_N"])
        for d,result in out["dated_market_returns"].items():
            roster={x["ticker"] for x in raw["universes"][d]["rows"] if x["sh"]=="BUY_SELL"}
            values=[row["adjusted_return"] for row in raw["bars"] if row["date"]==d and row["ticker"] in roster]
            self.assertAlmostEqual(result["r_ew"],sum(values)/len(values))

    def test_short_prior20_has_no_substitution(self):
        out=evaluate_test_rank(ranking_fixture(12),D,ranker.FORMAL)
        self.assertEqual(out["coverage_funnel"]["N_rankable"],0)
        self.assertGreater(out["hard_reason_counts"]["PRIOR20_MEDIAN_TURNOVER_UNAVAILABLE"],0)

    def test_D_amount_and_prior20_median_have_independent_floors(self):
        raw=ranking_fixture()
        for row in raw["bars"]:
            if row["ticker"]==CODES[0] and row["date"]<D.isoformat():
                row["amount"]=9_000_000
            if row["ticker"]==CODES[1] and row["date"]==D.isoformat():
                row["amount"]=9_000_000
        rows={x["ticker"]:x for x in evaluate_test_rank(raw,D,ranker.FORMAL)["rows"]}
        self.assertIn("PRIOR20_MEDIAN_TURNOVER_BELOW_FLOOR",rows[CODES[0]]["hard_filter_observed_failures"])
        self.assertIn("D_AMOUNT_BELOW_FLOOR",rows[CODES[1]]["hard_filter_observed_failures"])

    def test_adjustment_unknown_excludes_and_blocks_market_mean(self):
        raw=ranking_fixture()
        raw["universes"][D.isoformat()]["rows"][0]["adjustment_status"]="UNAVAILABLE"
        out=evaluate_test_rank(raw,D,ranker.FORMAL)
        self.assertEqual(out["coverage_funnel"]["N_rankable"],0)
        self.assertGreater(out["coverage_funnel"]["N_hard_filter_pass"],0)
        self.assertIn("ADJ_UNCERTAIN",out["rows"][0]["hard_filter_unknown_fields"])
        self.assertIsNone(out["dated_market_returns"][D.isoformat()]["r_ew"])

    def test_late_qualification_and_unknown_market_universe_block_reversal(self):
        raw=ranking_fixture()
        prior=list(sorted(x for x in raw["universes"] if x<D.isoformat()))[-1]
        raw["universes"][prior]["rows"][0]["times"]=timing(dt.date.fromisoformat(prior),"16:31:00")
        out=evaluate_test_rank(raw,D,ranker.FORMAL)
        self.assertGreater(out["coverage_funnel"]["N_hard_filter_pass"],0)
        self.assertEqual(out["coverage_funnel"]["N_rankable"],0)
        self.assertIsNone(out["dated_market_returns"][prior]["r_ew"])

    def test_late_bars_are_blocked_formally_and_never_claimed_pit_in_dryrun(self):
        raw=ranking_fixture()
        for row in raw["bars"]:
            if row["date"]==D.isoformat():
                row["times"]=timing(D,"16:31:00")
        outcome=evaluate_test_rank(raw,D,ranker.FORMAL)
        self.assertEqual(outcome["coverage_funnel"]["N_hard_filter_pass"],0)
        dry=evaluate_test_rank(raw,D,ranker.DRYRUN)
        self.assertGreaterEqual(dry["coverage_funnel"]["N_rankable"],5)
        self.assertTrue(all(x["data_quality"]=="RANKABLE_ARCHIVED_ENGINEERING_ONLY" for x in dry["Top5"]))
        self.assertFalse(dry["eligible_for_effect_evaluation"])

    def test_RSI_wilder_seed_and_cutler_fixed_lookback_independent(self):
        closes=[10.]
        for step in [1,-1]*7+[5]:
            closes.append(closes[-1]+step)
        wilder,cutler=ranker.ratios_rsi(closes)
        self.assertAlmostEqual(wilder,100*11.5/18.)
        self.assertAlmostEqual(cutler,100*11/18.)
        self.assertEqual(ranker.ratios_rsi([1.]*15),(50.,50.))
        self.assertEqual(ranker.ratios_rsi([1.]*14+[None,2.]),(None,None))

    def test_sell_only_and_confirmed_suspension_remain_nonbuy(self):
        raw=ranking_fixture()
        first,second=raw["universes"][D.isoformat()]["rows"][:2]
        first.update(sh="SELL_ONLY",sz="NOT_LISTED")
        second.update(suspended=True)
        out=evaluate_test_rank(raw,D,ranker.FORMAL)
        self.assertFalse(out["rows"][0]["official_buyable"])
        self.assertIn("CONFIRMED_SUSPENSION",out["rows"][1]["hard_filter_observed_failures"])


class CollectorContract(unittest.TestCase):
    def test_four_PIT_partitions_and_exact_max_boundaries(self):
        d=D.isoformat()
        a=lambda t:d+"T"+t+"+08:00"
        cases=(("16:30:00","EOD_CLOSE"),("16:30:01","EOD_LATE"),("23:59:00","EOD_LATE"),("23:59:01","AFTER_EOD_LATE"))
        for t,expected in cases:
            clocks,partition=collector.availability(a("16:11:00"),a("16:20:00"),a(t),D)
            self.assertEqual((clocks["available_at"],partition),(a(t),expected))
        unknown,partition=collector.availability(None,a("16:20:00"),a("16:24:00"),D)
        self.assertIsNone(unknown["available_at"])
        self.assertEqual(partition,"UNVERIFIED_AVAILABILITY")
        lower,partition=collector.availability(None,"2026-12-05T00:02:00+08:00","2026-12-05T00:03:00+08:00",D)
        self.assertIsNone(lower["available_at"])
        self.assertEqual(partition,"AFTER_EOD_LATE")

    def test_three_distinct_missing_zero_states_and_no_false_zero(self):
        ranks=[f"{n:05}" for n in range(1,11)]
        uncertain={"records":[{"ticker":"00021","presence":"NOT_DISCLOSED","value":None},
                               {"ticker":"00022","presence":"UNAVAILABLE","value":None},
                               {"ticker":"00023","presence":"VERIFIED_ZERO","value":0,"zero_verified":True}],
                   "disclosed_tickers":ranks,"complete_ranking":True}
        out=collector.checked_records(uncertain,"SSE_TOP10",True,True)
        self.assertEqual([x["value"] for x in out],[None,None,0])
        self.assertEqual([x["presence"] for x in out],["NOT_DISCLOSED","UNAVAILABLE","VERIFIED_ZERO"])
        with self.assertRaisesRegex(ValueError,"explicit verified"):
            collector.checked_records({"records":[uncertain["records"][-1]|{"zero_verified":False}]},"SSE_TOP10",True,True)
        with self.assertRaisesRegex(ValueError,"outside ticker"):
            collector.checked_records(uncertain|{"complete_ranking":False},"SSE_TOP10",True,True)

    def test_bound_official_allowlist_and_corresponding_date_routes(self):
        quoted=collector.check_url("HKEX_CLOSE_QUOTE",URL,D)
        good_old=URL.replace("d261204","d261203")
        with self.assertRaisesRegex(ValueError,"unapproved"):
            collector.check_url("HKEX_CLOSE_QUOTE",good_old,D)
        with self.assertRaisesRegex(ValueError,"unapproved"):
            collector.check_url("HKEX_CLOSE_QUOTE",URL.replace("www.hkex.com.hk","hkex.evil.invalid"),D)
        active="https://www.hkex.com.hk/eng/csm/DailyStat/data_tab_daily_20261204e.js"
        for service in ("SSE_TOP10","SZSE_TOP10"):
            self.assertEqual(collector.check_url(service,active,D).hostname,"www.hkex.com.hk")
        self.assertTrue(collector.verified_date_from_body("HKEX_CLOSE_QUOTE",quoted,
                        b'QUOTATIONS FOR 04/12/2026\n<a name = "quotations">',D))
        self.assertTrue(collector.verified_date_from_body("HKEX_SHORT_FULL",quoted,
                        b'04/12/2026\n<a name="quotations">\nSHORT SELLING TURNOVER - DAILY REPORT',D))

    def test_budget_counts_actual_body_bytes_even_retries(self):
        def response(content,size):
            stream=io.BytesIO(content)
            stream.headers={"Content-Length":str(size)}
            return stream
        budget=collector.Budget(limit=5)
        self.assertEqual(budget.read(response(b"abc",3),5),b"abc")
        with self.assertRaisesRegex(ValueError,"remaining budget"):
            budget.read(response(b"def",3),5)
        self.assertEqual(budget.used,3)
        self.assertEqual(budget.read(response(b"de",2),5),b"de")
        self.assertEqual(budget.used,5)

    def test_truncated_HTTP_body_charges_bytes_read_before_incomplete_read(self):
        class response:
            headers={}
            def read(self,n):
                raise http.client.IncompleteRead(b"ab",1)
        budget=collector.Budget(limit=100)
        with self.assertRaises(http.client.IncompleteRead):
            budget.read(response(),10)
        self.assertEqual(budget.used,2)

    def test_HKEX_fresh_first_contact_mock_retries_and_counts_error_bodies(self):
        class response(io.BytesIO):
            status=200
            headers={"Content-Length":"2"}
            def geturl(self):
                return URL
        errors=[urllib.error.HTTPError(URL,503,"fixture",{"Content-Length":"1"},io.BytesIO(b"x")) for _ in range(3)]
        good=response(b"ok")
        budget=collector.Budget(5)
        with mock.patch.object(collector.OPENER,"open",side_effect=[*errors,good]) as opened,              mock.patch.object(collector.time,"sleep") as sleeps:
            blob,when,attempts=collector.official_get({"source_url":URL,"max_body_bytes":4},urllib.parse.urlsplit(URL),budget)
        self.assertEqual(opened.call_count,4)
        self.assertEqual(sleeps.call_args_list,[mock.call(.25),mock.call(.5),mock.call(1.)])
        self.assertEqual([x["body_bytes_read"] for x in attempts],[1,1,1,2])
        self.assertEqual((blob,budget.used),(b"ok",5))
        self.assertIsNotNone(when)

    def test_local_PIT_generation_writes_separate_immutable_partitions(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as name:
            root=Path(name)
            raw=root/"prior.bin"
            raw.write_bytes(b'04/12/2026\n<a name = "quotations">')
            copied=hashlib.sha256(raw.read_bytes()).hexdigest()
            item={"service":"HKEX_CLOSE_QUOTE","mode":"LOCAL","source_url":URL,"path":str(raw),"sha256":copied,
                  "timing_receipt_sha256":HASH,"parser_version":"fixture.v1","source_publish_time":"2026-12-04T16:15:00+08:00",
                  "first_seen_time":"2026-12-04T16:16:00+08:00","validation_completed_time":"2026-12-04T16:20:00+08:00",
                  "records":[{"ticker":"00001","presence":"DISCLOSED","value":1.}]}
            dates=[item,item|{"validation_completed_time":"2026-12-04T22:00:00+08:00"}]
            manifest={"schema":collector.SCHEMA,"asof":D.isoformat(),"items":dates}
            out,receipt=collector.collect(root/"daily",manifest,HASH,D,False)
            self.assertEqual(receipt["partition_counts"]["EOD_CLOSE"],1)
            self.assertEqual(receipt["partition_counts"]["EOD_LATE"],1)
            self.assertEqual(receipt["external_body_bytes"],0)
            self.assertEqual(len(list((out/"raw").iterdir())),1)
            early=json.loads((out/"EOD_CLOSE/records.json").read_text())
            late=json.loads((out/"EOD_LATE/records.json").read_text())
            self.assertTrue(early[0]["eligible_at_eod_close"])
            self.assertFalse(late[0]["eligible_at_eod_close"])
            with self.assertRaisesRegex(ValueError,"already exists"):
                collector.collect(root/"daily",manifest,HASH,D,False)


LEDGER_CODE="02643"


def old_seed(sample=False):
    row=(D.isoformat(),LEDGER_CODE,"P2-B","FROZEN_BASELINE",10.,-.1,-.22,.3,2.8,30.,35.,
         "WILDER:LE_30|CUTLER:GT_30_LE_50","NO_ACTIVE_MATCH","CLEAR","H20_TP30",30,"PENDING_D1_OPEN",
         "LE_30","GT_30_LE_50","CALIBRATION",.2,.4,"PRIOR20_NATIVE_MEDIAN",.30,"FIXED_TARGET_PAPER_REFERENCE_ONLY",
         None,"NOT_APPLICABLE",v2.SAMPLE_LEDGER if sample else v2.FORMAL_LEDGER)
    return dict(zip(v2.SEED_FIELDS,row,strict=True))


def new_seed():
    return dict(scan_date=D.isoformat(),ticker=LEDGER_CODE,engine=v2.MVP_ENGINE,rank=2,top_3=True,top_5=True,
                alpha_quality_status="UNVALIDATED",instrument_class=v2.ORDINARY,ledger_status=v2.MVP_STATUS,
                forward_status=v2.PENDING,entry_basis="ENTRY_BENCHMARK")


def traded(d,op=10.,high=10.1,low=9.5,close=10.):
    return dict(date=d.isoformat(),ticker=LEDGER_CODE,status="TRADED",open=op,high=high,low=low,close=close,
                source="V4_READER_HK:fixture",source_sha256=HASH,observed_at=d.isoformat()+"T16:20:00+08:00")


def backfill_evidence(days,quotes,sample=False):
    calendar={"source":URL,"sha256":HASH,"complete":True,"covered_from":D.isoformat(),
              "covered_through":days[-1].isoformat(),"sessions":[d.isoformat() for d in [D,*days]]}
    return {"schema":v2.EVIDENCE_SCHEMA,"mode":v2.SAMPLE_MODE if sample else v2.FORMAL_MODE,
            "asof":days[-1].isoformat(),"observed_at":days[-1].isoformat()+"T18:00:00+08:00",
            "ledger_sha256":HASH,"calendars":{"SH":calendar},"ticker_lanes":{LEDGER_CODE:["SH"]},"quotes":quotes,
            "fees":{"currency":"HKD","convention":"PROPORTIONAL_SOUTHBOUND_REFERENCE","excluded_nonproportional":[],
                    "segments":[{"effective_from":D.isoformat(),"effective_to":None,"buy_rate":0,"sell_rate":0,
                                 "source":URL,"source_sha256":HASH}]}}


def run_v2(evidence,seed,mode=v2.PAPER_V2,override=None):
    return v2.backfill_v2(evidence,seed,dt.date.fromisoformat(evidence["asof"]),HASH,mode,NOW,override)


class ForwardLabels(unittest.TestCase):
    def test_phase1_and_phase2_tick_boundary_and_product_keepout(self):
        checks=[
            (".2499",v2.P2,".250"),(".25001",v2.P2,".255"),(".50001",v2.P1,".51"),
            (".50001",v2.P2,".505"),("7.925",v2.P2,"7.925"),("8.08350",v2.P2,"8.085"),
            ("10.0001",v2.P2,"10.01"),("20.0001",v2.P2,"20.02"),("50.0001",v2.P2,"50.05"),
            ("9995",v2.P2,"9995"),
        ]
        for raw,date,settled in checks:
            self.assertEqual(v2.tick_ceil(Decimal(raw),date,v2.ORDINARY),Decimal(settled))
        with self.assertRaisesRegex(ValueError,"ordinary"):
            v2.tick_ceil(Decimal("8.09"),v2.P2,"ETF")

    def test_verified_dividend_95_plus_5_equals_100_and_adjusted_no_double(self):
        self.assertEqual(v2.total_return(Decimal(100),Decimal(95),Decimal(5)),Decimal(0))
        with self.assertRaisesRegex(ValueError,"already"):
            v2.total_return(Decimal(100),Decimal(95),Decimal(5),"TOTAL_RETURN_ALREADY_ADJUSTED")

    def test_raw_touch_at_exact_barrier_is_not_actual_fill(self):
        days=following(D,2)
        data=backfill_evidence(days,[traded(days[0]),traded(days[1],high=10.2,close=10.1)])
        row=run_v2(data,[new_seed()])[0][0]
        grid={(x["h"],x["theta_pct"]):x for x in row["target_grid"]}
        hit=grid[2,2]
        self.assertTrue(hit["TOUCH_ONLY"]["touch"])
        self.assertEqual(hit["TOUCH_ONLY"]["first_touch_day"],2)
        self.assertEqual(hit["MODEL_ASSUMED"]["status"],"ASSUMED_TARGET_TOUCH_LIMIT")
        self.assertIsNone(hit["MODEL_ASSUMED"]["actual_fill"])
        self.assertEqual(hit["QUOTE_SUPPORTED"],{"status":"UNVERIFIED","actual_fill":None,"return_pct":None})
        self.assertIsNone(grid[3,2]["TOUCH_ONLY"]["touch"])
        self.assertEqual(len(grid),6)
        self.assertEqual([k for k,v in grid.items() if v["primary_observation_cell"]],[(5,5)])

    def test_corporate_action_does_not_double_and_H2_raw_differs_from_TR(self):
        days=following(D,2)
        rows=[traded(days[0],op=100,high=101,low=99,close=100),traded(days[1],op=95,high=96,low=94,close=95)]
        data=backfill_evidence(days,rows)
        data["corporate_actions"]={LEDGER_CODE:{"status":"VERIFIED_COMPLETE","price_basis":"RAW_HKD","source":URL,
            "source_sha256":HASH,"covered_from":days[0].isoformat(),"covered_through":days[1].isoformat(),
            "records":[{"event_id":"div1","type":"CASH_DIVIDEND","ex_date":days[1].isoformat(),"currency":"HKD",
                       "cash_per_share":5,"selected_equivalent":True}]}}
        row=run_v2(data,[new_seed()])[0][0]["fixed_close"]["2"]
        self.assertEqual((row["ret_raw_pct"],row["total_return_pct"],row["reference_net_ret_pct"]),(-5.,0.,0.))
        data["corporate_actions"][LEDGER_CODE]["records"]*=2
        row=run_v2(data,[new_seed()])[0][0]["fixed_close"]["2"]
        self.assertEqual(row["ret_raw_pct"],-5.)
        self.assertIsNone(row["total_return_pct"])

    def test_D1_suspension_skips_and_missing_middle_bar_wont_jump(self):
        days=following(D,3)
        first=traded(days[0])|{"status":"SUSPENDED","open":None,"high":None,"low":None,"close":None}
        data=backfill_evidence(days,[first,traded(days[1]),traded(days[2])])
        row=run_v2(data,[new_seed()])[0][0]
        self.assertEqual(row["forward_status_v2"],"SKIPPED_D1_SUSPENDED")
        self.assertIsNone(row["entry_benchmark_HKD"])
        data=backfill_evidence(days,[traded(days[0]),traded(days[2],high=15.)])
        row=run_v2(data,[new_seed()])[0][0]
        self.assertEqual(row["days_observed"],1)
        self.assertEqual(row["next_unresolved_date"],days[1].isoformat())
        self.assertTrue(all(x["maturity_status"]=="IMMATURE" for x in row["target_grid"]))

    def test_calibration_isolated_phantom_later_sessions_denied(self):
        days=following(D,2)
        data=backfill_evidence(days,[traded(days[0],high=11.),traded(days[1],high=11.)],sample=True)
        row=run_v2(data,[old_seed(True)],v2.CALIBRATION,v2.ORDINARY)[0][0]
        self.assertFalse(row["eligible_for_formal_statistics"])
        self.assertEqual(row["days_observed"],1)
        self.assertTrue(all(x["maturity_status"]=="IMMATURE" and x["TOUCH_ONLY"]["touch"] is None for x in row["target_grid"]))
        with self.assertRaisesRegex(ValueError,"cannot enter"):
            run_v2(data,[new_seed()],v2.CALIBRATION,v2.ORDINARY)
        with self.assertRaisesRegex(ValueError,"separate ledger"):
            run_v2(data,[old_seed(True),new_seed()],v2.CALIBRATION,v2.ORDINARY)

    def test_prospective_unknown_actions_withhold_net_not_raw(self):
        days=following(D,5)
        data=backfill_evidence(days,[traded(d) for d in days])
        row=run_v2(data,[new_seed()])[0][0]
        self.assertEqual(row["fixed_close"]["5"]["ret_raw_pct"],0.)
        self.assertIsNone(row["fixed_close"]["5"]["reference_net_ret_pct"])
        self.assertEqual(row["fixed_close"]["5"]["corporate_action_status"],"CORPORATE_ACTION_COVERAGE_UNAVAILABLE")


EVIDENCE={}
