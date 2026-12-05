from __future__ import annotations

import datetime as dt
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import diag_hlc_c2c_v1 as frozen
import diag_hlc_c2c_step1 as runner
import diag_hlc_step1_labels as labels
import diag_hlc_step1_sources as sources

D=runner.SIGNAL_DAYS[0]
CAL=runner.SESSIONS
FIXTURES=runner.REPO.parent/"handoff/fixtures"
DEC4=dt.date(2026,12,4)
VERIFIED_CARRY_IN = {
    "pre_observation_carry_in": labels.CARRY_IN_VERIFIED,
    "pre_observation_carry_in_evidence_sha256": hashlib.sha256(b"synthetic carry-in proof").hexdigest(),
}


def hkt(date,hour,minute=0,second=0):
    return runner.cutoff(date,dt.time(hour,minute,second))


def quote(ticker,price=8.,volume=100_000,turn=20_000_000):
    return {"ticker":ticker,"quote_status":"TRADED","currency":"HKD","high":price+.5,
            "low":price-.2,"closing":price,"volume":volume,"turnover_HKD":turn,
            "turnover_reported":turn,"previous_close":price-.1}


class NaturalGuard(unittest.TestCase):
    def test_only_same_day_given_window_has_wire_permission(self):
        for when,allowed in ((hkt(D,16,29),False),(hkt(D,16,30),True),(hkt(D,23,58),True),
                             (hkt(D,23,59),False),(hkt(D-dt.timedelta(days=1),19),False)):
            self.assertEqual(runner.timely_window(when),allowed)
        self.assertEqual(runner.partition(D,hkt(D,19,30)),"BY_1930_HKT")
        self.assertEqual(runner.partition(D,hkt(D,19,30,1)),"LATE_WITHIN_2359_HKT")
        self.assertIsNone(runner.partition(D,hkt(D,23,59,1)))

    def test_streak_distinguishes_missed_and_source_failed_and_never_calls_wire(self):
        with tempfile.TemporaryDirectory() as name:
            state=Path(name)
            day=state/"days"/D.isoformat()
            failed=runner.final_document(D,"SIGNAL",runner.PARTIAL)
            runner.publish_json(day/"final.json",failed)
            acquire=mock.Mock(side_effect=AssertionError("no wire after stop"))
            result=runner.tick(state,mock.Mock(),lambda:hkt(CAL[2],0,1),acquire)
            self.assertEqual(result["status"],"STOPPED")
            self.assertEqual([x["status"] for x in result["stop"]["days"]],[runner.PARTIAL,"SCHEDULER_MISSED"])
            acquire.assert_not_called()
            repeated=runner.tick(state,mock.Mock(),lambda:hkt(CAL[2],19),acquire)
            self.assertEqual(repeated["network_calls"],0)
            acquire.assert_not_called()

    def test_failed_overwrite_and_late_pointer_are_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            path=Path(name)/"final.json"
            record=runner.final_document(D,"SIGNAL","SEALED_DIAGNOSTIC") | {"decision_at":hkt(D,23,58).isoformat()}
            late_check=iter([hkt(D,23,58),hkt(D,23,59,1)])
            self.assertFalse(runner.publish_live_final(path,record,D,lambda:next(late_check)))
            self.assertFalse(path.is_file())
            runner.publish_json(path,record)
            runner.publish_json(path,record)
            with self.assertRaisesRegex(ValueError,"overwritten"):
                runner.publish_json(path,{"wrong":True})


class Sources(unittest.TestCase):
    def fixture(self,name,pin):
        data=(FIXTURES/name).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(),pin)
        return data

    def test_actual_SSE_and_edge_SZSE_page_identity(self):
        sse=self.fixture("HK012B_SSE_BUYABLE","4d12e1157e7c39e1e80b37725864531670dda2acb13930ae9199e06d4b26ed96")
        self.assertEqual(len(sources.sse_buyable(sse,DEC4)),709)
        with self.assertRaisesRegex(ValueError,"same-day"):
            sources.sse_buyable(sse,D)
        for page,count,pin in (
                (1,20,"29e49c778b46d441656f1a00b74bf99d481637bfeab103b980cc37aa3387a8d8"),
                (36,9,"38638f25b08a248e2d8eb9a89d778c0997f5d657ea8162153ccc9c9c7c3b22a9")):
            content=self.fixture(f"HK012B_szse_buy_{page}",pin)
            expected,observed=sources.szse_page(content,DEC4,page)
            self.assertEqual((expected,len(observed)),((36,20,709),count))
            with self.assertRaisesRegex(ValueError,"same-day"):
                sources.szse_page(content,D,page)

    def test_actual_dated_master_generic_is_not_positive_even_for_stapled_names(self):
        body=self.fixture("hkex_lot_list","a0df2f34c6ecfd70b608ccc67e1a036631cd1b53c89ced6f4a89105ddc09635d")
        result=sources.master_rows(body,D)
        self.assertEqual(len(result),17_067)
        for code in ("00001","01270","02638","06823"):
            self.assertEqual(result[code]["class_status"],frozen.AssetClass.UNVERIFIED.value)
        self.assertEqual(result["02800"]["class_status"],frozen.AssetClass.ETF.value)
        self.assertFalse(any(x["class_status"]==frozen.AssetClass.ORDINARY_EQUITY.value for x in result.values()))
        self.assertEqual(sources.classify_master_row("Equity","Ordinary Shares"),frozen.AssetClass.ORDINARY_EQUITY.value)
        with self.assertRaisesRegex(ValueError,"explicitly dated"):
            sources.master_rows(body,DEC4)

    def test_partial_transfer_retains_bytes_and_pre_post_P3_pins(self):
        class Response:
            headers={"Content-Length":"6","Date":"example"}
            def getcode(self): return 200
            def geturl(self): return sources.authorities(D)["hkex_quote"]
            def __enter__(self): return self
            def __exit__(self,*_): return False
            read=mock.Mock(side_effect=(b"abc",TimeoutError("simulated")))
        opener=mock.Mock()
        opener.open.return_value=Response()
        guard=mock.Mock(return_value="pinned-15")
        response=sources.request_source("hkex_quote",D,1,lambda:hkt(D,19),guard,50,hkt(D,23,59),lambda:opener)
        self.assertEqual((response.body,response.receipt["response_bytes"],response.receipt["error"]),(b"abc",3,"TimeoutError"))
        self.assertEqual(guard.call_count,2)
        self.assertIsNone(response.receipt["source_publish_time"])
        refused=mock.Mock()
        with self.assertRaisesRegex(ValueError,"outside deadline"):
            sources.request_source("hkex_quote",D,1,lambda:hkt(D,23,59),guard,50,hkt(D,23,59),refused)
        refused.assert_not_called()

    def test_original_dated_other_info_exact_positive_rows_and_unknown_absence(self):
        body=self.fixture("hkex_ex_entitlement_20261204_excerpt.txt",
                          "febda8879e89f7047ee6dd076af4c1a4cea450c2e9022db6195084ccc0d1d630")
        rows=runner.explicit_ex_entitlements(body)
        self.assertEqual(sorted(rows),["00150","00345","01308","01982"])
        self.assertEqual(len(rows["01308"][0]["raw_lines"]),2)
        marks=runner.marks_for({"01308":quote("01308"),"00001":quote("00001")},rows)
        self.assertTrue(marks["01308"]["official_ex_flag"])
        self.assertEqual(marks["01308"]["action_status"],"CONFIRMED_EX_ENTITLEMENT")
        self.assertIsNone(marks["00001"]["official_ex_flag"])
        self.assertEqual(marks["00001"]["action_status"],"CANNOT_CONFIRM_ACTION_CARRY_IN")
        self.assertEqual(runner.explicit_ex_entitlements(body.replace(b'other_info',b'not_an_anchor')),{})

    def test_HKEXnews_headline_not_negative_action_and_empty_unproven(self):
        row={"DATE_TIME":"07/12/2026 19:07","TITLE":"Declaration of Dividend","STOCK_CODE":"00001",
             "FILE_LINK":"/listedco/listconews/sehk/notice.pdf"}
        doc={"result":[row],"recordCount":1}
        report=sources.news_titles(frozen.canonical(doc),D,hkt(D,19,8))
        self.assertEqual(len(report["possibly_relevant_same_day_headlines"]),1)
        self.assertEqual(report["carry_in_coverage"],"CANNOT_CONFIRM")
        self.assertEqual(report["verified_no_action_tickers"],[])
        with self.assertRaisesRegex(ValueError,"empty"):
            sources.news_titles(b'{"result":[]}',D,hkt(D,19,8))
        with self.assertRaisesRegex(ValueError,"release after"):
            sources.news_titles(frozen.canonical(doc),D,hkt(D,19,6))
        marks=runner.marks_for({"00001":quote("00001")})
        self.assertIsNone(marks["00001"]["official_ex_flag"])
        self.assertEqual(marks["00001"]["PRV_CLO_displayed"],7.9)


class Scoring(unittest.TestCase):
    def test_q5_magnitude_actual_count_and_full_frozen_scores(self):
        classes={f"{i:05}":frozen.AssetClass.ORDINARY_EQUITY.value for i in range(1,7)}
        quotes={code:quote(code,price=8+i,turn=20_000_000+i*5_000_000) for i,code in enumerate(classes)}
        scores=runner.observed_rank(classes,quotes,{})
        expected=frozen.rank({code:frozen.AssetClass.ORDINARY_EQUITY for code in classes},quotes,{},frozen.RankScope.CERTIFIED)
        self.assertEqual(scores["Top5_rows"],expected["Q5_rows"])
        self.assertEqual((scores["N_TopK"],len(scores["cohort"])),(5,6))
        self.assertEqual(scores["Q5_score"],abs(scores["Top5_rows"][-1]["score"]))
        self.assertLess(scores["Top5_rows"][-1]["score"],0)
        self.assertEqual(scores["funnel"]["short_imputed_tickers"],sorted(classes))
        thin=runner.observed_rank(dict(list(classes.items())[:4]),quotes,{})
        self.assertEqual(thin["N_TopK"],4)
        self.assertIsNone(thin["Q5_score"])

    def test_certified_quotes_must_be_explicit_without_floor_guess(self):
        assets=dict.fromkeys(["00001","00002","00003","00004"],frozen.AssetClass.ORDINARY_EQUITY.value)
        rows={"00001":quote("00001",price=.8),
              "00002":{"quote_status":"SUSPENDED"},
              "00003":{"quote_status":"NO_TRADE_OR_INCOMPLETE","volume":0,"turnover_reported":0}}
        self.assertEqual(runner.missing_certified_quotes(assets,rows),["00004"])
        rows["00004"]={"quote_status":"NO_TRADE_OR_INCOMPLETE","volume":None}
        self.assertEqual(runner.missing_certified_quotes(assets,rows),["00004"])


class Observation(unittest.TestCase):
    def setup(self, missing_quote=False):
        guard=mock.Mock(return_value=runner.PIN)
        guard.hashes={"pinned":"15"}
        def parser(body,day,codes):
            return {"parser_version":frozen.PARSER_VERSION,"asof":str(day),"raw_sha256":frozen.digest(body),
                    "quotes":[quote(code,price=.8) for code in codes if not missing_quote],"shorts":[]}
        guard.quote_parser.return_value=parser
        def fetch(kind,day,page,clock,_guard,budget,deadline):
            body=kind.encode()
            return sources.Acquired(body,{"source_id":kind,"status":200,"page":page,
                   "url":sources.authorities(day,page)[kind],"first_seen_time":clock().isoformat(),
                   "raw_sha256":frozen.digest(body),"response_bytes":len(body),"error":None})
        return guard,mock.Mock(side_effect=fetch)

    def test_missing_positive_quote_blocks_but_known_low_floor_can_seal_Q0(self):
        for missing in (True,False):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as name:
                state=Path(name)
                guard,fetch=self.setup(missing)
                with mock.patch.object(sources,"master_rows",return_value={"00001":{
                        "class_status":frozen.AssetClass.ORDINARY_EQUITY.value}}), \
                     mock.patch.object(sources,"sse_buyable",return_value={"00001":"股票"}), \
                     mock.patch.object(sources,"szse_page",return_value=((1,1,1),["00001"])), \
                     mock.patch.object(sources,"news_titles",return_value={"headline_rows":1}):
                    result=runner.acquire_day(state,D,"SIGNAL",set(),guard,lambda:hkt(D,19),fetch)
                day_root=state/"days"/str(D)
                attempt_root,attempt=runner.response_records(day_root)[0]
                final=attempt_root/"final.json"
                self.assertIsNone(attempt["sealed_at"])
                if missing:
                    self.assertEqual(result["status"],runner.PARTIAL)
                    self.assertFalse(final.exists())
                    self.assertEqual(attempt["source_coverage"]["missing_certified_ordinary_quotes"],["00001"])
                    self.assertIsNone(attempt["rank"])
                else:
                    self.assertEqual(result["rank"]["N_TopK"],0)
                    self.assertEqual(result["status"],"SEALED_DIAGNOSTIC")
                    self.assertEqual(runner.read_final(day_root,D)["sealed_at"],hkt(D,19).isoformat())
                    self.assertIsNone(runner.unload(final)["sealed_at"])

    def test_late_retry_after_missing_rosters_reuses_prior_raw_exactly(self):
        with tempfile.TemporaryDirectory() as name:
            state=Path(name)
            guard,fetch=self.setup()
            with mock.patch.object(sources,"master_rows",return_value={"00001":{
                    "class_status":frozen.AssetClass.ORDINARY_EQUITY.value}}), \
                 mock.patch.object(sources,"sse_buyable",side_effect=(ValueError("stale day"),{"00001":"股票"})), \
                 mock.patch.object(sources,"szse_page",side_effect=(ValueError("stale day"),((1,1,1),["00001"]))), \
                 mock.patch.object(sources,"news_titles",return_value={"headline_rows":1}):
                primary=runner.acquire_day(state,D,"SIGNAL",set(),guard,lambda:hkt(D,19),fetch)
                self.assertEqual(primary["status"],runner.PARTIAL)
                late=runner.acquire_day(state,D,"SIGNAL",set(),guard,lambda:hkt(D,23,42),fetch)
            self.assertEqual(late["status"],"SEALED_DIAGNOSTIC")
            self.assertEqual(late["partition"],"LATE_WITHIN_2359_HKT")
            self.assertEqual(len(late["reused"]),1)
            self.assertEqual([call.args[0] for call in fetch.call_args_list].count("hkex_quote"),1)


class Returns(unittest.TestCase):
    def test_complete_raw_net_RankIC_MFE_upper_and_corporate_unknown(self):
        cohort=[{"ticker":f"{i:05}","score":i} for i in range(1,7)]
        top=[r["ticker"] for r in cohort[1:]]
        marks={}
        for n,date in enumerate(CAL[1:7]):
            marks[date]={r["ticker"]:{"close":100+r["score"]*n,"high":105+r["score"]*n,
                         "quote_status":"TRADED","currency":"HKD","action_status":"VERIFIED_NO_ACTION",
                         "action_evidence_date":str(date),**VERIFIED_CARRY_IN}
                         for r in cohort}
        marks[D]={r["ticker"]:{"action_status":"VERIFIED_NO_ACTION","action_evidence_date":str(D),
                                **VERIFIED_CARRY_IN} for r in cohort}
        for row in marks[CAL[1]].values():
            row["high"]=10000.
        frozen_cohort={"cohort":cohort,"top5":top}
        report=labels.settle(D,CAL,frozen_cohort,marks,set(marks))["H"]["2"]
        self.assertAlmostEqual(report["fixed_pool_delta_raw_pp"],1)
        self.assertAlmostEqual(report["fixed_pool_delta_net_pp"],1)
        self.assertAlmostEqual(report["selection_raw_pct"]-report["selection_net_pct"],.3654)
        self.assertAlmostEqual(report["RankIC"]["value"],1.)
        self.assertEqual(report["RankIC"]["paired_N"],6)
        self.assertAlmostEqual(report["paths"]["00001"]["MFE_upper_bound_pct"],7.)
        changed=marks[CAL[2]]["00001"]
        changed["action_status"]="CANNOT_CONFIRM_ACTION_CARRY_IN"
        changed["quote_status"]="SUSPENDED"
        censored=labels.settle(D,CAL,frozen_cohort,marks,set(marks))["H"]["2"]
        self.assertEqual(censored["exclusion_rate"]["exclusive_union_N"],1)
        self.assertEqual(censored["paths"]["00001"]["excluded_union_causes"],["ACTION_COVERAGE_UNKNOWN","SUSPENSION"])
        self.assertIsNone(censored["fixed_pool_delta_net_pp"])
        self.assertIsNone(censored["Lee"]["lower"])
        self.assertIsNone(censored["Manski"]["upper"])

    def test_hk015_four_dates_uncertified_carry_in_never_settles(self):
        cohort = [{"ticker":f"{n:05}","score":n} for n in range(1,7)]
        frozen_cohort = {"cohort":cohort,"top5":[row["ticker"] for row in cohort[:5]]}
        marks = {day:{row["ticker"]:{
            "quote_status":"TRADED","currency":"HKD","close":price+offset*(row["score"]-1),
            "high":price+offset*(row["score"]-1)+1,"action_status":"VERIFIED_NO_ACTION",
            "action_evidence_date":day.isoformat(),"pre_observation_carry_in":"CANNOT_CONFIRM",
        } for row in cohort} for offset,(day,price) in enumerate(zip(CAL[:4],(100,100,109,120),strict=True))}
        horizon = labels.settle(D,CAL,frozen_cohort,marks,set(marks))["H"]["2"]
        self.assertEqual(horizon["mature_N"],0)
        self.assertEqual(horizon["RankIC"]["paired_N"],0)
        self.assertEqual(horizon["exclusion_rate"]["exclusive_union_N"],6)
        for field in ("selection_raw_pct","selection_net_pct","equal_weight_fixed_pool_net_pct",
                      "equal_weight_fixed_pool_raw_pct","fixed_pool_delta_net_pp","fixed_pool_delta_raw_pp"):
            self.assertIsNone(horizon[field])
        row = horizon["paths"]["00001"]
        self.assertEqual((row["status"],row["excluded_union_causes"]),("EXCLUDED",["ACTION_COVERAGE_UNKNOWN"]))
        self.assertIsNone(row["raw_pct"])
        self.assertIsNone(row["net_pct"])
        self.assertIsNone(row["MFE_upper_bound_pct"])
        self.assertEqual([day["close"] for day in row["observed_price_path_only"]],[100,109,120])

    def test_any_required_date_needs_explicit_dated_action_and_carry_in_proof(self):
        marks = {day:{"00001":{"quote_status":"TRADED","currency":"HKD","close":8,"high":9,
                               "action_status":"VERIFIED_NO_ACTION","action_evidence_date":day.isoformat(),
                               **VERIFIED_CARRY_IN}} for day in CAL[:4]}
        for day in CAL[:4]:
            for amendment in ({"pre_observation_carry_in":None},
                              {"pre_observation_carry_in_evidence_sha256":"malformed"},
                              {"action_status":"ACTION_COVERAGE_UNKNOWN"}):
                with self.subTest(day=day,amendment=amendment):
                    changed = marks | {day:{"00001":marks[day]["00001"] | amendment}}
                    path = labels.label_path("00001",CAL[1:4],changed,set(marks),D)
                    self.assertEqual((path["status"],path["excluded_union_causes"]),
                                     ("EXCLUDED",["ACTION_COVERAGE_UNKNOWN"]))
                    self.assertIsNone(path["net_pct"])
        path = labels.label_path("00001",CAL[1:4],marks,set(marks),D)
        self.assertEqual(path["status"],"MATURE")

    def test_missed_final_path_is_missing_not_immature_after_cutoff(self):
        entry=CAL[1]
        exit_=CAL[6]
        days=CAL[1:7]
        marks={day:{"00001":{"close":8,"high":9,"currency":"HKD","quote_status":"TRADED",
                            "action_status":"VERIFIED_NO_ACTION","action_evidence_date":str(day),
                            **VERIFIED_CARRY_IN}} for day in days[:-1]}
        row=labels.label_path("00001",days,marks,set(days[:-1]))
        self.assertEqual((row["entry"],row["exit"],row["status"]),(str(entry),str(exit_),"IMMATURE"))
        closed=labels.label_path("00001",days,marks,set(days))
        self.assertEqual((closed["status"],closed["excluded_union_causes"]),("EXCLUDED",["MISSING_QUOTE"]))

    def test_full_five_signal_rate_not_provisional_and_15pct_boundary(self):
        make=lambda removed:{"H":{str(h):{"exclusion_rate":labels.p_loss(20,removed,0)} for h in frozen.HORIZONS}}
        subset=runner.study_exclusion_summary({D:None},[make(4)])["5"]
        self.assertEqual(subset["observed_subset_lower_bound"],.2)
        self.assertIsNone(subset["p"])
        self.assertFalse(subset["strictly_above_15pct_confirmed"])
        scope=dict.fromkeys(runner.SIGNAL_DAYS)
        whole=runner.study_exclusion_summary(scope,[make(4)]+[make(0)]*4)["5"]
        self.assertEqual(whole["p"],.04)
        self.assertFalse(whole["strictly_above_15pct_confirmed"])
        self.assertFalse(runner.study_exclusion_summary(scope,[make(3)]*5)["5"]["strictly_above_15pct_confirmed"])
        above=runner.study_exclusion_summary(scope,[make(4)]*5)["5"]
        self.assertTrue(above["strictly_above_15pct_confirmed"])


class Step1R1Publication(unittest.TestCase):
    def candidate(self, root, decision, name="2026-12-07T19-29-50.000000"):
        attempt=root/"attempts"/name/"manifest.json"
        rank={"funnel":{"counts":{"positive_class_certified":1}}}
        manifest={"date":str(D),"role":"SIGNAL","status":"OBSERVATION_CANDIDATE","errors":{},"rank":rank,"marks":None,
                  "rank_sha256":frozen.digest(frozen.canonical(rank))}
        pin=runner.publish_json(attempt,manifest)
        runner.publish_json(attempt.parent/"attempt_commit.json",
                            {"manifest_sha256":pin,"committed_at":hkt(D,19,29,55).isoformat(),
                             "partition":"BY_1930_HKT"})
        return attempt.parent/"final.json",runner.final_document(D,"SIGNAL","SEALED_DIAGNOSTIC",attempt) | {
            "decision_at":decision.isoformat()}

    def test_actual_final_publication_crosses_preferred_cutoff_not_decision_or_aux_pointer(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            decision=hkt(D,19,29,58)
            path,record=self.candidate(root,decision)
            times=iter((decision,hkt(D,19,29,59),hkt(D,19,30,1)))
            final=runner.publish_live_final(path,record,D,lambda:next(times))
            self.assertEqual(final["sealed_at"],hkt(D,19,30,1).isoformat())
            self.assertEqual(final["partition"],"LATE_WITHIN_2359_HKT")
            self.assertEqual(final["decision_at"],decision.isoformat())
            self.assertEqual(runner.unload(path)["status"],"PUBLICATION_PENDING")
            self.assertEqual(runner.read_final(root,D),final)

    def test_post_final_hard_cutoff_and_unconfirmed_pending_fail_closed(self):
        with tempfile.TemporaryDirectory() as name:
            state=Path(name)
            root=state/"days"/str(D)
            decision=hkt(D,23,58,58)
            path,record=self.candidate(root,decision)
            times=iter((decision,hkt(D,23,58,59),hkt(D,23,59,1)))
            result=runner.publish_live_final(path,record,D,lambda:next(times))
            self.assertIsNone(result)
            self.assertIsNone(runner.read_final(root,D))
            self.assertFalse((path.parent/"live_final_ack.json").exists())
            runner.adjudicate(state,hkt(D,23,59,2))
            final=runner.read_final(root,D)
            self.assertEqual(final["status"],runner.PARTIAL)
            self.assertIsNone(final["sealed_at"])
            self.assertIsNone(final["attempt_id"])

    def test_exact_hard_boundary_and_tampered_payload_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            decision=hkt(D,23,58,58)
            path,record=self.candidate(root,decision)
            times=iter((decision,hkt(D,23,58,59),hkt(D,23,59)))
            result=runner.publish_live_final(path,record,D,lambda:next(times))
            self.assertEqual(result["sealed_at"],hkt(D,23,59).isoformat())
            mutated=runner.unload(path) | {"decision_at":hkt(D,23,58,57).isoformat()}
            path.write_bytes(runner.json_bytes(mutated))
            with self.assertRaisesRegex(ValueError,"readback witness"):
                runner.read_final(root,D)

    def test_orphaned_primary_candidate_does_not_obstruct_genuine_same_day_retry(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            first_path,first_record=self.candidate(root,hkt(D,19,29,58))
            pointer_sha=runner.publish_json(first_path.with_name("live_final_pointer.json"),
                                            runner.pointer_document(first_record))
            pending=first_record | {"status":"PUBLICATION_PENDING","live_pointer_sha256":pointer_sha}
            runner.publish_json(first_path,pending)
            self.assertIsNone(runner.read_final(root,D))
            second_path,second_record=self.candidate(root,hkt(D,23,42),"2026-12-07T23-42-00.000000")
            result=runner.publish_live_final(second_path,second_record,D,lambda:hkt(D,23,42,1))
            self.assertEqual(result["attempt_id"],second_path.parent.name)
            self.assertEqual(result["sealed_at"],hkt(D,23,42,1).isoformat())
            self.assertEqual(runner.unload(first_path),pending)

    def test_tampered_bytes_at_atomic_publish_break_readback(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            decision=hkt(D,19,29,58)
            path,record=self.candidate(root,decision)
            real=runner.os.link
            def corrupt(source,dest):
                real(source,dest)
                if dest==path:
                    Path(dest).write_bytes(b'{}')
            with mock.patch.object(runner.os,"link",side_effect=corrupt), \
                    self.assertRaisesRegex(ValueError,"publication readback"):
                runner.publish_live_final(path,record,D,lambda:decision)
            self.assertFalse((path.parent/"live_final_ack.json").exists())


class Step1R1Consecutive(unittest.TestCase):
    def state(self, signal_status):
        return {day:(runner.final_document(day,"SIGNAL",status),
                     {"rank":{"cohort":[{"ticker":"00001","score":0.0}]}} if status=="SEALED_DIAGNOSTIC" else None)
                for day,status in zip(runner.SIGNAL_DAYS,signal_status,strict=True)}

    def test_signal_path_crossing_and_two_path_failures(self):
        ok="SEALED_DIAGNOSTIC"
        for tail,want in ((runner.PARTIAL,("SIGNAL","PATH")),(ok,("PATH","PATH"))):
            with self.subTest(tail=tail):
                states=self.state([ok]*4+[tail])
                d1,d2=CAL[5:7]
                states[d1]=(runner.final_document(d1,"PATH",runner.PARTIAL),None)
                if tail==ok:
                    self.assertIsNone(runner.stop_for_sources(states))
                states[d2]=(runner.final_document(d2,"PATH","SCHEDULER_MISSED"),None)
                stop=runner.stop_for_sources(states)
                self.assertEqual(tuple(row["role"] for row in stop["days"]),want)

    def test_nonrequired_path_does_not_create_a_second_failure(self):
        ok="SEALED_DIAGNOSTIC"
        states=self.state([ok]*4+[runner.PARTIAL])
        for _,attempt in states.values():
            if attempt:
                attempt["rank"]["cohort"]=[]
        d1=CAL[5]
        states[d1]=(runner.final_document(d1,"PATH",runner.PARTIAL),None)
        self.assertIsNone(runner.stop_for_sources(states))


class Step1R1Actions(unittest.TestCase):
    def quote_evidence(self, full=True):
        raw=(FIXTURES/"hkex_ex_entitlement_20261204_excerpt.txt").read_bytes()
        self.assertEqual(frozen.digest(raw),"febda8879e89f7047ee6dd076af4c1a4cea450c2e9022db6195084ccc0d1d630")
        if full:
            raw+=b"2. OTHER DAILY INFORMATION\n"
        records,complete=runner.ex_entitlement_table(raw)
        return records,{"date":str(D),"complete":complete,"raw_sha256":frozen.digest(raw)}

    def report(self, extra=None, receipt_fields=None, row_fields=None):
        row={"DATE_TIME":"07/12/2026 19:07","TITLE":"Board meeting","STOCK_CODE":"00001, 00002",
             "FILE_LINK":"/listedco/listconews/sehk/notice.pdf"} | (row_fields or {})
        doc={"pageNo":1,"pageCount":1,"recordCount":1,"result":[row]} | (extra or {})
        body=frozen.canonical(doc)
        first=hkt(D,19,8)
        receipt={"status":200,"error":None,"source_id":"hkexnews_actions","page":1,"first_seen_time":first.isoformat(),
                 "url":sources.authorities(D)["hkexnews_actions"],"raw_sha256":frozen.digest(body),
                 "response_bytes":len(body)} | (receipt_fields or {})
        return sources.news_titles(body,D,first,receipt)

    def test_joint_date_proof_zero_all_headline_hits_and_positive_ex_override(self):
        observed,proof=self.quote_evidence()
        self.assertTrue(proof["complete"])
        news=self.report()
        self.assertTrue(news["complete_exact_query_verified"])
        self.assertEqual(news["possibly_relevant_same_day_headlines"],[])
        codes=("00001","00002","00003","01308")
        result=runner.marks_for({code:quote(code) for code in codes},observed,proof,news)
        self.assertEqual(result["00001"]["action_status"],"CANNOT_CONFIRM_SAME_DAY_NEWS_HIT")
        self.assertEqual(result["00002"]["action_status"],"CANNOT_CONFIRM_SAME_DAY_NEWS_HIT")
        self.assertEqual(result["00003"]["action_status"],"VERIFIED_NO_ACTION")
        self.assertEqual(result["00003"]["pre_observation_carry_in"],"CANNOT_CONFIRM")
        self.assertEqual(result["01308"]["action_status"],"CONFIRMED_EX_ENTITLEMENT")

    def test_unsupported_truncated_tampered_or_undated_sources_cannot_certify_no_action(self):
        observed,proof=self.quote_evidence()
        missing=runner.marks_for({"00003":quote("00003")},observed,self.quote_evidence(False)[1],self.report())
        self.assertNotEqual(missing["00003"]["action_status"],"VERIFIED_NO_ACTION")
        news_cases=(
            self.report(extra={"pageCount":2}), self.report(extra={"totalCount":2}),
            self.report(extra={"pageNo":None}), self.report(extra={"hasMore":"true"}),
            self.report(receipt_fields={"status":206}), self.report(receipt_fields={"raw_sha256":"0"*64}),
            self.report(receipt_fields={"url":"https://www1.hkexnews.hk/search/titleSearchServlet.do"}),
            self.report(row_fields={"STOCK_CODE":"00001 and unknown"}),
            self.report() | {"date":str(DEC4)},
        )
        for case in news_cases:
            with self.subTest(case=case):
                row=runner.marks_for({"00003":quote("00003")},observed,proof,case)["00003"]
                self.assertNotEqual(row["action_status"],"VERIFIED_NO_ACTION")
                self.assertIsNone(row["official_ex_flag"])

    def test_actions_are_required_on_signal_and_entry_without_moving_price_denominators(self):
        marks={d:{"00001":{"close":8,"high":9,"currency":"HKD","quote_status":"TRADED",
                           "action_status":"VERIFIED_NO_ACTION","action_evidence_date":str(d),
                           **VERIFIED_CARRY_IN}} for d in CAL[:4]}
        names={"cohort":[{"ticker":"00001","score":0.2}],"top5":["00001"]}
        result=labels.settle(D,CAL,names,marks,set(marks))["H"]["2"]["paths"]["00001"]
        self.assertEqual((result["entry"],result["exit"],result["raw_pct"]),(str(CAL[1]),str(CAL[3]),0))
        for day in (D,CAL[1]):
            changed={d:dict(value) for d,value in marks.items()}
            changed[day]["00001"]=changed[day]["00001"] | {"action_status":"CONFIRMED_EX_ENTITLEMENT"}
            denied=labels.settle(D,CAL,names,changed,set(changed))["H"]["2"]["paths"]["00001"]
            self.assertEqual(denied["excluded_union_causes"],["CORPORATE_ACTION"])
            self.assertIsNone(denied["raw_pct"])

    def test_legacy_unbound_no_action_is_not_date_verified(self):
        day=CAL[1]
        marks={d:{"00001":{"close":8,"high":9,"currency":"HKD","quote_status":"TRADED",
                           "action_status":"VERIFIED_NO_ACTION","action_evidence_date":str(d),
                           **VERIFIED_CARRY_IN}} for d in CAL[:4]}
        del marks[day]["00001"]["action_evidence_date"]
        names={"cohort":[{"ticker":"00001","score":0.2}],"top5":["00001"]}
        row=labels.settle(D,CAL,names,marks,set(marks))["H"]["2"]["paths"]["00001"]
        self.assertEqual(row["excluded_union_causes"],["ACTION_COVERAGE_UNKNOWN"])
        self.assertIsNone(row["net_pct"])

    def test_generic_dated_master_blocks_integrated_ranking_and_seal(self):
        generic=sources.master_rows((FIXTURES/"hkex_lot_list").read_bytes(),D)
        with tempfile.TemporaryDirectory() as name:
            state=Path(name)
            guard,fetch=Observation().setup()
            with mock.patch.object(sources,"master_rows",return_value=generic), \
                    mock.patch.object(sources,"sse_buyable",return_value={"00001":"股票"}), \
                    mock.patch.object(sources,"szse_page",return_value=((1,1,1),["00001"])), \
                    mock.patch.object(sources,"news_titles",return_value={"headline_rows":1}):
                part=runner.acquire_day(state,D,"SIGNAL",set(),guard,lambda:hkt(D,19),fetch)
            self.assertIn("positive_ordinary_equity",part["errors"])
            self.assertIsNone(part["rank"])
            self.assertIsNone(part["sealed_at"])
            self.assertIsNone(runner.read_final(state/"days"/str(D),D))


if __name__=="__main__":
    unittest.main(verbosity=2)
