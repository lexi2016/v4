from __future__ import annotations

import contextlib
import datetime as dt
import io
import gzip
import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import hk_daily_topk_mvp_v1 as ranker
import hk_paper_label_diagnostics_r1 as labels
import hk_paper_ledger_backfill_v2 as old_backfill
import hk_topk_binding_r1 as binding
from test_hk012c_offline import CODES, D, URL, ranking_fixture, timing

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
MANIFEST_PIN="8c48e33f059dc38256fd4426f0de4cd6c5df442ccd7db73138a37e6e3b68440f"
PROJECTION_PIN="b66dd24e6a73255143fc85d3ba83b7a2e5d601ef19bce8e7c1a74e65339b2d4a"


class ScopedClass(unittest.TestCase):
    def test_bare_class_proves_nothing_and_all_three_baskets_withhold(self):
        report=ranker.evaluate_rank(ranking_fixture(),D,ranker.FORMAL)
        self.assertEqual((report["coverage_funnel"]["N_hard_filter_pass"],report["Top5"]),(0,[]))
        self.assertTrue(all(row["r_ew"] is None and row["unresolved_possible_members"]>0
                            for row in report["dated_market_returns"].values()))
        self.assertEqual(ranker.topk_ledger(report),[])

    def test_archived_SSE_class_rows_dated_bound_and_generic_never_ordinary(self):
        root_input=ROOT/"inputs/r1_20261204_rank_input.json.gz"
        bundle=binding.Bundle(ROOT,ROOT/"evidence/ACTUAL_ARCHIVE_INPUT_MANIFEST_R1.json",MANIFEST_PIN,D,
                              root_input,PROJECTION_PIN)
        rows=ranker.read_input(bundle.read(bundle.input_id,"RANK_INPUT"))["universes"][str(D)]["rows"]
        classified=[row for row in rows if bundle.asset_class(D,row)=="ETF"]
        self.assertEqual(len(classified),41)
        etf=classified[0]
        self.assertIsNone(bundle.asset_class(D,dict(etf,instrument_class="ORDINARY_EQUITY")))
        self.assertIsNone(bundle.asset_class(D-dt.timedelta(days=1),etf))
        self.assertIsNone(bundle.asset_class(D,dict(etf,ticker="99999")))

    def test_positive_master_raw_row_exact_asset_identity_and_date(self):
        raw=("Stock Code,Instrument Type,As Of Date,Effective From,Effective To\n"
             "00001,Ordinary Shares,2026-12-04,2026-01-01,\n"
             "00002,Exchange Traded Fund,2026-12-04,2026-01-01,\n"
             "00003,Ordinary Shares,2026-12-03,2026-01-01,\n"
             "00004,Ordinary Shares,2026-12-04,2026-01-01,2026-12-04\n").encode()
        entry={"format":"HKEX_SECURITIES_MASTER_DATED_CSV","effective_date":str(D),
               "source_url":"https://www.hkex.com.hk/Market-Data/Securities-Prices/Equities/Securities-List"}
        indexed=binding.Bundle.class_rows(entry,raw)
        self.assertEqual(set(indexed.values()),{("00001","ORDINARY_EQUITY"),("00002","ETF")})

    def test_etf_excluded_from_D_prior_baskets_and_ledger_same_as_Top5(self):
        def certified(_date,row):
            return "ETF" if row["ticker"]==CODES[0] else "ORDINARY_EQUITY"
        report=ranker.evaluate_rank(ranking_fixture(),D,ranker.FORMAL,certified)
        for date,market in report["dated_market_returns"].items():
            self.assertEqual(market["unresolved_possible_members"],0)
            full=ranker.evaluate_rank(ranking_fixture(),D,ranker.FORMAL,
                                     lambda _date,_row:"ORDINARY_EQUITY")
            self.assertEqual(market["eligible_N"],full["dated_market_returns"][date]["eligible_N"]-1)
        ledger=ranker.topk_ledger(report)
        self.assertNotIn(CODES[0],{row["ticker"] for row in report["Top5"]})
        self.assertEqual(len(ledger),5)
        self.assertEqual([x["ticker"] for x in ledger],[x["ticker"] for x in report["Top5"]])
        report["Top5"][0]["verified_instrument_class"]="ETF"
        with self.assertRaisesRegex(ValueError,"parity"):
            ranker.topk_ledger(report)


class FrozenBinding(unittest.TestCase):
    def build(self, directory, placement="16:20:00", late_kind=None):
        artifacts=[]
        def store(artifact_id, role, document, **fields):
            path=directory/f"{artifact_id}.json"
            blob=document if isinstance(document,bytes) else binding.canonical(document)
            path.write_bytes(blob)
            sha=binding.digest(blob)
            artifacts.append({"id":artifact_id,"role":role,"path":path.name,"bytes":len(blob),"sha256":sha,**fields})
            return path,sha
        intervals=timing(D,placement)
        _,raw_sha=store("connect","RAW_SOURCE",b"synthetic official calendar bytes",source_url=URL)
        calendar={"source":URL,"sha256":raw_sha,"complete":True,"times":intervals,"covered_from":str(D)}
        rows=[calendar | {"sessions":[str(D)]}]
        _,rows_sha=store("calendar_rows","NORMALIZED_ROWS",{"schema":binding.ROWS_SCHEMA,
                            "kind":"CALENDAR","dataset_id":"official_calendar","rows":rows})
        store("calendar_receipt","SOURCE_RECEIPT",{"schema":binding.RECEIPT_SCHEMA,"kind":"CALENDAR",
                   "dataset_id":"official_calendar","row_count":1,"raw_sha256":raw_sha,
                   "normalized_sha256":rows_sha,"source_url":URL,"times":intervals})
        calendar["source_binding"]={"dataset_id":"official_calendar","row_sha256":binding.digest(binding.canonical(rows[0]))}
        payload={"schema":ranker.INPUT_SCHEMA,"signal_date":str(D),"sessions":[str(D)],"calendar":calendar,
                 "universes":{},"bars":[]}
        datasets=[{"id":"official_calendar","kind":"CALENDAR","raw_id":"connect",
                   "receipt_id":"calendar_receipt","normalized_id":"calendar_rows"}]
        if late_kind is not None:
            def store_row(kind, fields, existing_raw=None):
                mid=kind.lower()
                if existing_raw is None:
                    _,source_sha=store(f"{mid}_raw","RAW_SOURCE",f"synthetic {mid} evidence".encode(),source_url=URL)
                else:
                    source_sha=existing_raw
                fields["times"]=timing(D,"16:25:00" if late_kind==kind else "16:20:00")
                _,normal_sha=store(f"{mid}_normalized","NORMALIZED_ROWS",{"schema":binding.ROWS_SCHEMA,
                                     "kind":kind,"dataset_id":mid,"rows":[fields]})
                store(f"{mid}_receipt","SOURCE_RECEIPT",{"schema":binding.RECEIPT_SCHEMA,"kind":kind,
                      "dataset_id":mid,"row_count":1,"raw_sha256":source_sha,
                      "normalized_sha256":normal_sha,"source_url":URL,"times":fields["times"]})
                datasets.append({"id":mid,"kind":kind,"raw_id":f"{mid}_raw",
                                 "receipt_id":f"{mid}_receipt","normalized_id":f"{mid}_normalized"})
                return {"dataset_id":mid,"row_sha256":binding.digest(binding.canonical(fields))}
            quote={"date":str(D),"ticker":"00001","open":8.,"high":9.,"low":7.,"close":8.,
                   "amount":12_000_000.,"volume":800_000}
            bar_bind=store_row("BAR",quote)
            _,return_sha=store("return_raw","RAW_SOURCE",b"synthetic adjusted return evidence",source_url=URL)
            adj={"date":str(D),"ticker":"00001","return_state":"VERIFIED_TOTAL_RETURN",
                 "return_source_sha256":return_sha,"adjusted_return":.02}
            return_bind=store_row("RETURN",adj,return_sha)
            payload["bars"].append(quote | {"source_binding":bar_bind,"return_state":adj["return_state"],
                                  "return_source_sha256":return_sha,"adjusted_return":adj["adjusted_return"],
                                  "return_times":adj["times"],"return_binding":return_bind})
        input_path,input_sha=store("rank","RANK_INPUT",payload)
        manifest={"schema":binding.MANIFEST_SCHEMA,"signal_date":str(D),"artifacts":artifacts,
                  "rank_input_id":"rank","datasets":datasets}
        manifest_path=directory/"manifest.json"
        blob=binding.canonical(manifest)
        manifest_path.write_bytes(blob)
        bundle=binding.Bundle(directory,manifest_path,binding.digest(blob),D,input_path,input_sha)
        return payload,manifest_path,input_path,input_sha,bundle

    def sign(self,directory,bundle,witnessed="2026-12-04T16:23:00+08:00",digest=None,forgery=False,real_hashes=False):
        script,contract="a"*64,"b"*64
        if real_hashes:
            script=ranker.bytes_sha(HERE/"hk_daily_topk_mvp_v1.py")
            contract=ranker.bytes_sha(HERE/"hk_daily_topk_mvp_v1_contract.json")
        key=Ed25519PrivateKey.generate()
        key_path=directory/"public.key"
        pub=key.public_key().public_bytes_raw()
        key_path.write_bytes(pub)
        statement={"schema":binding.WITNESS_SCHEMA,"script_sha256":script,"contract_sha256":contract,
                   "input_manifest_sha256":digest or bundle.sha256,"formed_at":"2026-12-04T16:21:00+08:00",
                   "witnessed_at":witnessed,"t0":str(D)}
        signature=key.sign(binding.canonical(statement)).hex()
        if forgery:
            statement["formed_at"]="2026-12-04T16:20:01+08:00"
        proof=directory/"proof.json"
        blob=binding.canonical({"statement":statement,"signature_hex":signature})
        proof.write_bytes(blob)
        args=SimpleNamespace(mode=ranker.FORMAL,signal_date=D,freeze_proof=proof,
                             freeze_proof_sha256=binding.digest(blob),witness_key=key_path)
        return args,script,contract,{binding.WITNESS_PIN_VAR:binding.digest(pub)}

    def test_synthetic_signed_manifest_and_valid_evidence_chain(self):
        with tempfile.TemporaryDirectory(dir=HERE) as name:
            path=Path(name)
            payload,_,_,_,bundle=self.build(path)
            args,script,contract,env=self.sign(path,bundle)
            with mock.patch.dict(os.environ,env):
                self.assertEqual(ranker.check_freeze(args,payload,script,contract,bundle),str(D))
            ranker.bind_formal_projection(bundle,payload,D)
            self.assertEqual(ranker.evaluate_rank(payload,D,ranker.FORMAL)["Top5"],[])
            payload["calendar"]["covered_from"]="2026-12-03"
            with self.assertRaisesRegex(ValueError,"projected row"):
                ranker.bind_formal_projection(bundle,payload,D)

    def test_no_manifest_and_no_independent_pin_fail_closed(self):
        with tempfile.TemporaryDirectory(dir=HERE) as name:
            path=Path(name)
            payload,_,_,_,bundle=self.build(path)
            args,script,contract,_=self.sign(path,bundle)
            payload["input_manifest_sha256"]="2"*64
            with self.assertRaisesRegex(ValueError,"standalone manifest"):
                ranker.check_freeze(args,payload,script,contract)
            with mock.patch.dict(os.environ,{},clear=True),self.assertRaisesRegex(ValueError,"approved independent"):
                ranker.check_freeze(args,payload,script,contract,bundle)

    def test_forged_manifest_digest_witness_and_replayed_date_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as name:
            path=Path(name)
            payload,manifest,input_path,input_sha,bundle=self.build(path)
            for extra,pattern in (({"digest":"2"*64},"does not bind actual"),({"forgery":True},"signature invalid"),
                                  ({"witnessed":"2026-12-04T16:30:00+08:00"},"not pre-cutoff")):
                with self.subTest(extra=extra):
                    args,script,contract,env=self.sign(path,bundle,**extra)
                    with mock.patch.dict(os.environ,env),self.assertRaisesRegex(ValueError,pattern):
                        ranker.check_freeze(args,payload,script,contract,bundle)
            with self.assertRaisesRegex(ValueError,"schema/date"):
                binding.Bundle(path,manifest,bundle.sha256,D-dt.timedelta(days=1),input_path,input_sha)

    def test_manifest_and_source_artifact_tampering_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as name:
            path=Path(name)
            _,manifest,input_path,input_sha,bundle=self.build(path)
            original=manifest.read_bytes()
            changed=original+b"\n"
            manifest.write_bytes(changed)
            with self.assertRaisesRegex(ValueError,"independent pin"):
                binding.Bundle(path,manifest,bundle.sha256,D,input_path,input_sha)
            with self.assertRaisesRegex(ValueError,"canonical"):
                binding.Bundle(path,manifest,binding.digest(changed),D,input_path,input_sha)
            manifest.write_bytes(original)
            for artifact in ("rank","connect","calendar_rows","calendar_receipt"):
                with self.subTest(artifact=artifact):
                    file=path/f"{artifact}.json"
                    original=file.read_bytes()
                    file.write_bytes(original[:-1]+b"X")
                    with self.assertRaisesRegex(ValueError,"artifact bytes"):
                        binding.Bundle(path,manifest,bundle.sha256,D,input_path,input_sha)
                    file.write_bytes(original)

    def test_receipt_cannot_complete_after_signed_witness_even_if_before_cutoff(self):
        with tempfile.TemporaryDirectory(dir=HERE) as name:
            path=Path(name)
            payload,_,_,_,bundle=self.build(path,"16:25:00")
            args,script,contract,env=self.sign(path,bundle)
            with mock.patch.dict(os.environ,env),self.assertRaisesRegex(ValueError,"at independent witness"):
                ranker.check_freeze(args,payload,script,contract,bundle)


    def test_formal_cli_rejects_signed_BAR_or_RETURN_validated_after_witness(self):
        for kind in ("BAR","RETURN"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(dir=HERE) as name:
                path=Path(name)
                _,manifest,input_path,input_sha,bundle=self.build(path,late_kind=kind)
                args,_,_,env=self.sign(path,bundle,real_hashes=True)
                output=path/"report"
                cli=["--input",str(input_path),"--input-sha256",input_sha,"--signal-date",str(D),
                     "--mode",ranker.FORMAL,"--output-dir",str(output),"--input-manifest",str(manifest),
                     "--input-manifest-sha256",bundle.sha256,"--bundle-root",str(path),
                     "--freeze-proof",str(args.freeze_proof),"--freeze-proof-sha256",args.freeze_proof_sha256,
                     "--witness-key",str(args.witness_key)]
                with mock.patch.dict(os.environ,env),contextlib.redirect_stdout(io.StringIO()) as response:
                    self.assertEqual(ranker.main(cli),3)
                    self.assertIn(f"{kind} evidence unavailable at independent witness instant",response.getvalue())
                self.assertFalse(output.exists())


class ActualQuoteAndLabels(unittest.TestCase):
    def test_original_exact_raw_recovers_all_26_and_short_01836(self):
        raw_path=ROOT/"inputs/prior/sources/raw/hkex_day_quote"
        self.assertEqual(ranker.bytes_sha(raw_path),"579887a900632191b8a50ea1cf397338160ef930056aaf20136f20cf87b7eeed")
        with gzip.open(HERE/"r1_quotes_normalized.json.gz",mode="rt") as stream:
            capture=json.load(stream)
        oracle=json.loads((ROOT/"inputs/redteam/snapshot_review/quote_parser_counterexample.json").read_bytes())
        quotes={row["ticker"]:row for row in capture["quotes"]}
        shorts={row["ticker"]:row for row in capture["shorts"]}
        self.assertEqual(len(quotes),len(capture["quotes"]))
        self.assertEqual(len(shorts),len(capture["shorts"]))
        self.assertEqual((len(quotes),len(shorts)),(709,606))
        for expected in oracle["examples"]:
            with self.subTest(ticker=expected["ticker"]):
                row=quotes[expected["ticker"]]
                fields={"close":"closing","high":"high","low":"low","amount":"turnover_reported","volume":"volume"}
                for key,out in fields.items():
                    self.assertEqual(Decimal(str(row[out])),Decimal(expected["recovered"][key].replace(",","")))
                self.assertEqual(row["source_lines"][1],row["source_lines"][0]+1)
                self.assertIsNone(row["open"])
        actual=shorts["01836"]
        self.assertEqual([actual[key] for key in ("source_line","volume","turnover_HKD","total_volume","total_turnover_HKD")],
                         [373261,176500,2123405,1008000,12117615])

    def test_H1_same_denominator_and_overnight_intraday_compounding(self):
        row=labels.h1_decomposition(7.925,8.75,7.52,7.90500020980835)
        self.assertAlmostEqual(row["Giveback_H1_pp"],15.5205047318612)
        self.assertAlmostEqual(row["rID_pct"],-5.1104100946372)
        self.assertEqual(row["previous_D_raw_close_HKD"],7.90500020980835)
        self.assertAlmostEqual(row["raw_D_close_to_H1_close_pct"],
                               ((1+row["rON_pct"]/100)*(1+row["rID_pct"]/100)-1)*100)
        self.assertIsNone(row["corporate_action_adjusted_rON_pct"])
        self.assertIsNone(labels.h1_decomposition(7.925,8.75,7.52,None)["rON_pct"])

    def test_nonzero_dividend_total_return_and_pre_adjusted_guard(self):
        self.assertEqual(old_backfill.total_return(Decimal(100),Decimal(96),Decimal(5)),Decimal(".01"))
        with self.assertRaisesRegex(ValueError,"already"):
            old_backfill.total_return(Decimal(100),Decimal(96),Decimal(5),"TOTAL_RETURN_ALREADY_ADJUSTED")

    def test_increment_requires_all_five_and_entire_frozen_market(self):
        mature={f"x{n}":n for n in range(1,7)}
        full=list(mature)
        incomplete=dict(mature,x6=None)
        self.assertIsNone(labels.complete_cohort_increment(full,full[:5],incomplete)["increment_reference_net_H5_pp"])
        self.assertIsNone(labels.complete_cohort_increment(full,full[:4],mature)["increment_reference_net_H5_pp"])
        computed=labels.complete_cohort_increment(full,full[:5],mature)
        self.assertEqual((computed["market_reference_net_H5_pct"],computed["Top5_reference_net_H5_pct"],
                          computed["increment_reference_net_H5_pp"]),(3.5,3.,-.5))
