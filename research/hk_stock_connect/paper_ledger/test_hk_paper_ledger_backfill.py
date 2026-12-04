from __future__ import annotations

import csv
import datetime as dt
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hk_paper_ledger_backfill as scan


D=dt.date(2026,11,20)
TICKER="02643"
SHA="1"*64
FEE_SHA="2"*64
SOURCE="https://www.hkex.com.hk/Mutual-Market/Stock-Connect/"
NOW=dt.datetime(2026,12,31,23,tzinfo=scan.HK)


def weekdays(n):
    current=D
    result=[]
    while len(result)<n:
        current+=dt.timedelta(days=1)
        if current.weekday()<5:
            result.append(current)
    return result


def seed(engine="US1-Thin-C",status=scan.FORMAL_LEDGER):
    stage,horizon,_,target=scan.ENGINE[engine]
    values=(
        D.isoformat(),TICKER,engine,stage,10.,-.20,-.23,.35,2.7,25.,35.,"WILDER:LE_30|CUTLER:GT_30_LE_50",
        "NO_ACTIVE_MATCH","CLEAR",horizon,target,"PENDING_D1_OPEN","LE_30","GT_30_LE_50","TEST",.33,.37,
        "PRIOR20_CONNECT_ARITHMETIC_MEAN" if engine=="US1-Thin-C" else "PRIOR20_NATIVE_MEDIAN",
        target/100,"FIXED_TARGET_PAPER_REFERENCE_ONLY",None,"UNKNOWN",status,
    )
    return dict(zip(scan.SEED_FIELDS,values,strict=True))


def quote(day,high=10.5,low=9.5,close=10.,opening=10.,status="TRADED"):
    return {
        "date":day.isoformat(),"ticker":TICKER,"open":opening,"high":high,"low":low,"close":close,"status":status,
        "source":"V4_READER_HK:unit_fixture","source_sha256":SHA,"observed_at":day.isoformat()+"T16:30:00+08:00",
    }


def suspend(day):
    return quote(day,high=None,low=None,close=None,opening=None,status="SUSPENDED")


def evidence(days,quotes=(),asof=None,mode=scan.FORMAL_MODE,fees=None):
    asof=asof or (days[-1] if days else D)
    calendar=dict(source=SOURCE,sha256=SHA,covered_from=D.isoformat(),covered_through=asof.isoformat(),
                  complete=True,sessions=[d.isoformat() for d in [D,*days]])
    return dict(schema=scan.EVIDENCE_SCHEMA,mode=mode,asof=asof.isoformat(),observed_at=asof.isoformat()+"T18:00:00+08:00",
                ledger_sha256=SHA,ticker_lanes={TICKER:["SH","SZ"]},calendars={"SH":calendar,"SZ":calendar.copy()},
                quotes=list(quotes),fees=fees)


def apply(data,rows=None,preview=False):
    asof=dt.date.fromisoformat(data["asof"])
    return scan.apply_backfill(data,[seed()] if rows is None else rows,asof,SHA,preview,NOW)


def fee_segment(begin,end=None,buy=.003,sell=.004):
    return dict(effective_from=begin.isoformat(),effective_to=None if end is None else end.isoformat(),
                buy_rate=buy,sell_rate=sell,source=SOURCE,source_sha256=FEE_SHA)


def fee_schedule(*segments):
    return dict(currency="HKD",convention="PROPORTIONAL_SOUTHBOUND_REFERENCE",
                excluded_nonproportional=["rounding and broker variation"],segments=list(segments))


class PaperState(unittest.TestCase):
    def test_pending_without_first_ohlc_does_not_use_calendar_day(self):
        monday=weekdays(1)[0]
        pending,_=apply(evidence([],asof=D))
        self.assertEqual(pending[0]["forward_status"],"PENDING_D1_OPEN")
        self.assertIsNone(pending[0]["d1_date"])
        result,_=apply(evidence([monday]))
        row=result[0]
        self.assertEqual(row["d1_date"],monday.isoformat())
        self.assertEqual(row["next_unresolved_date"],monday.isoformat())
        self.assertEqual(row["observation_status"],"CANNOT_CONFIRM_OHLC_GAP")
        self.assertIsNone(row["d1_open"])

    def test_D1_active_updates_exact_raw_excursion_with_no_fees(self):
        monday=weekdays(1)[0]
        data=evidence([monday],[quote(monday,high=11.1,low=9.5,close=10.2)])
        result,status=apply(data)
        row=result[0]
        self.assertEqual(row["forward_status"],"ACTIVE_D1")
        self.assertEqual(row["days_elapsed"],1)
        self.assertEqual((row["d1_open"],row["latest_close"],row["ret_close_pct"]), (10.,10.2,2.))
        self.assertEqual((row["mfe_pct"],row["mae_pct"],row["mfe10_hit"],row["mfe15_hit"]),(11.,-5.,True,False))
        self.assertIsNone(row["reference_net_ret_close_pct"])
        self.assertEqual(status,"NO_AUTHORIZED_DATED_FEE_SCHEDULE")

    def test_tp15_first_day_and_exact_target_close_terminal(self):
        day1,day2,day3=weekdays(3)
        data=evidence([day1,day2,day3],[quote(day1),quote(day2,high=11.5,low=9.,close=10.1),quote(day3,high=16.,low=8.)])
        result,_=apply(data)
        row=result[0]
        self.assertEqual(row["forward_status"],"CLOSED_TP15")
        self.assertEqual((row["tp_hit_day"],row["tp_hit_date"],row["exit_price"],row["exit_raw_ret_pct"]),
                         (2,day2.isoformat(),11.5,15.))
        self.assertEqual((row["latest_close"],row["ret_close_pct"],len(row["daily"])),(10.1,1.,2))
        self.assertEqual((row["mfe_pct"],row["mae_pct"],row["mfe15_hit"]),(15.,-10.,True))
        self.assertEqual(result,apply(data)[0])

    def test_expiry_H5_close_and_tp_wins_same_day(self):
        days=weekdays(6)
        marks=[quote(d,high=11.499,close=10.3) for d in days]
        r,_=apply(evidence(days,marks))
        self.assertEqual((r[0]["forward_status"],r[0]["exit_price"],r[0]["exit_raw_ret_pct"],r[0]["days_elapsed"]),
                         ("CLOSED_H5",10.3,3.,5))
        marks[4]=quote(days[4],high=11.5,close=9.7)
        r,_=apply(evidence(days,marks))
        self.assertEqual((r[0]["forward_status"],r[0]["exit_price"],r[0]["days_elapsed"]),("CLOSED_TP15",11.5,5))

    def test_p2_h20_and_tp30_are_separate_from_thin(self):
        days=weekdays(21)
        marks=[quote(d,high=11.5) for d in days]
        result,_=apply(evidence(days,marks),[seed("P2-B"),seed("P2-C")])
        self.assertTrue(all(r["forward_status"]=="CLOSED_H20" and r["days_elapsed"]==20 for r in result))
        marks[7]=quote(days[7],high=13.,close=10.)
        result,_=apply(evidence(days,marks),[seed("P2-B"),seed("P2-C")])
        self.assertTrue(all(r["forward_status"]=="CLOSED_TP30" and r["tp_hit_day"]==8 and r["exit_raw_ret_pct"]==30.
                            for r in result))

    def test_D1_suspension_skips_even_if_next_quotes_are_available(self):
        days=weekdays(2)
        result,_=apply(evidence(days,[suspend(days[0]),quote(days[1],high=14.)]))
        row=result[0]
        self.assertEqual((row["forward_status"],row["days_elapsed"],len(row["daily"])),("SKIPPED_D1_SUSPENDED",1,1))
        self.assertIsNone(row["d1_open"])
        self.assertIsNone(row["latest_close"])

    def test_confirmed_later_suspension_advances_clock_not_price_or_state(self):
        days=weekdays(3)
        q1=quote(days[0],close=10.2)
        result,_=apply(evidence(days[:2],[q1,suspend(days[1])]))
        row=result[0]
        self.assertEqual((row["forward_status"],row["days_elapsed"],row["latest_close_date"]),
                         ("ACTIVE_D1",2,days[0].isoformat()))
        self.assertEqual(row["latest_close"],10.2)
        self.assertIsNone(row["daily"][1]["close"])
        self.assertIsNone(row["daily"][1]["ret_close_pct"])
        self.assertEqual(row["daily"][1]["forward_status"],"ACTIVE_D1")
        result,_=apply(evidence(days,[q1,suspend(days[1]),quote(days[2],close=10.4)]))
        self.assertEqual((result[0]["forward_status"],result[0]["days_elapsed"]),("ACTIVE_D3",3))

    def test_suspended_expiry_keeps_state_no_later_exit_price(self):
        days=weekdays(6)
        obs=[quote(d) for d in days[:4]]+[suspend(days[4]),quote(days[5],high=15.)]
        row=apply(evidence(days,obs))[0][0]
        self.assertEqual((row["forward_status"],row["days_elapsed"]),("ACTIVE_D4",5))
        self.assertTrue(row["horizon_exhausted"])
        self.assertEqual(row["observation_status"],"CANNOT_CONFIRM_EXPIRY_CLOSE_SUSPENDED")
        self.assertIsNone(row["exit_price"])

    def test_missing_middle_observation_cannot_jump_to_known_later_day(self):
        days=weekdays(4)
        data=evidence(days,[quote(days[0]),quote(days[2],high=20.)])
        row=apply(data)[0][0]
        self.assertEqual((row["forward_status"],row["days_elapsed"],row["next_unresolved_date"]),
                         ("ACTIVE_D1",1,days[1].isoformat()))
        self.assertFalse(row["tp_hit"])

    def test_reference_rate_uses_dated_entry_and_sale_not_expired_schedule(self):
        days=weekdays(2)
        fee=fee_schedule(fee_segment(days[0],days[1],buy=.003),fee_segment(days[1],sell=.005))
        row=apply(evidence(days,[quote(days[0]),quote(days[1],high=11.5)],fees=fee))[0][0]
        self.assertAlmostEqual(row["reference_net_ret_close_pct"],((10.*.995)/(10.*1.003)-1)*100)
        self.assertAlmostEqual(row["exit_reference_net_ret_pct"],((11.5*.995)/(10.*1.003)-1)*100)
        self.assertEqual(row["exit_reference_net_status"],"REFERENCE_PROPORTIONAL_HKD")
        old=fee_schedule(fee_segment(dt.date(2022,1,1),dt.date(2024,1,1)))
        row=apply(evidence(days,[quote(days[0]),quote(days[1],high=11.5)],fees=old))[0][0]
        self.assertEqual(row["exit_raw_ret_pct"],15.)
        self.assertIsNone(row["exit_reference_net_ret_pct"])
        self.assertEqual(row["exit_reference_net_status"],"CANNOT_CONFIRM")


class InputIsolation(unittest.TestCase):
    def test_sample_requires_flag_stays_D1_only_and_cannot_mix_ledger(self):
        days=weekdays(2)
        h=evidence(days,[quote(days[0]),quote(days[1],high=15.)],mode=scan.SAMPLE_MODE)
        rows=[seed("P2-B",scan.SAMPLE_LEDGER),seed("P2-C",scan.SAMPLE_LEDGER)]
        with self.assertRaisesRegex(ValueError,"allow-sample-preview"):
            apply(h,rows)
        observed,_=apply(h,rows,preview=True)
        self.assertTrue(all(x["observation_scope"]=="SAMPLE_D1_OBSERVATION" and
                            x["eligible_for_formal_statistics"] is False and x["days_elapsed"]==1 for x in observed))
        with self.assertRaisesRegex(ValueError,"provenance"):
            apply(h,[rows[0],seed("P2-C")],preview=True)
        with self.assertRaisesRegex(ValueError,"provenance"):
            apply(evidence(days,[quote(days[0])]),rows)

    def test_earliest_official_connect_session_excludes_missing_weekday(self):
        monday,tuesday=weekdays(2)
        out,_=apply(evidence([tuesday],[quote(tuesday)]))
        self.assertEqual(out[0]["d1_date"],tuesday.isoformat())
        self.assertNotEqual(out[0]["d1_date"],monday.isoformat())

    def test_intraday_envelope_and_quote_are_blocked(self):
        d=weekdays(1)[0]
        base=evidence([d],[quote(d)])
        bad={**base,"observed_at":d.isoformat()+"T16:09:59+08:00"}
        with self.assertRaisesRegex(ValueError,"not yet closed"):
            apply(bad)
        bad={**base,"quotes":[quote(d)|{"observed_at":d.isoformat()+"T16:09:59+08:00"}]}
        with self.assertRaisesRegex(ValueError,"closed-session"):
            apply(bad)

    def test_future_lookahead_and_non_session_are_blocked(self):
        day1,day2=weekdays(2)
        with self.assertRaisesRegex(ValueError,"escaped"):
            apply(evidence([day1],[quote(day2)]))
        saturday=D+dt.timedelta(days=1)
        with self.assertRaisesRegex(ValueError,"escaped"):
            apply(evidence([day1],[quote(saturday)]))

    def test_rejects_unordered_duplicate_and_unauthorized_price_source(self):
        day1,day2=weekdays(2)
        for marks in ([quote(day2),quote(day1)],[quote(day1),quote(day1)]):
            with self.assertRaisesRegex(ValueError,"duplicate or out-of-order"):
                apply(evidence([day1,day2],marks))
        with self.assertRaisesRegex(ValueError,"not authoritative"):
            apply(evidence([day1],[quote(day1)|{"source":"https://unsupported.invalid/"}]))

    def test_rejects_bad_sha_and_calendar_coverage(self):
        d=weekdays(1)[0]
        can=evidence([d],[quote(d)])
        wrong=can|{"ledger_sha256":"2"*64}
        with self.assertRaisesRegex(ValueError,"does not bind"):
            apply(wrong)
        can["calendars"]["SZ"]["covered_through"]=D.isoformat()
        with self.assertRaisesRegex(ValueError,"does not span"):
            apply(can)

    def test_malformed_price_and_suspension_quote_are_refused(self):
        d=weekdays(1)[0]
        with self.assertRaisesRegex(ValueError,"ordering invalid"):
            apply(evidence([d],[quote(d,high=9.)]))
        with self.assertRaisesRegex(ValueError,"fabricated quote"):
            apply(evidence([d],[quote(d,status="SUSPENDED")]))


class AtomicOutput(unittest.TestCase):
    def test_old_csv_roundtrip_same_json_seed_and_code_leading_zero(self):
        x=seed("P2-B",scan.SAMPLE_LEDGER)
        inline=io.StringIO(newline="")
        writer=csv.DictWriter(inline,fieldnames=scan.SEED_FIELDS)
        writer.writeheader()
        writer.writerow(x)
        from_csv=scan.decode_ledger(inline.getvalue().encode(),".csv")
        from_json=scan.decode_ledger(scan.encode_json([x]),".json")
        self.assertEqual(from_csv,from_json)
        self.assertEqual(from_csv[0]["ticker"],"02643")

    def test_atomically_publishes_pair_only_after_all_writes_succeed(self):
        d=weekdays(1)[0]
        rows=apply(evidence([d],[quote(d)]))[0]
        scope={"observation_scope":scan.FORMAL_MARK}
        real_open=Path.open
        def fail_on_csv(path,*args,**kwargs):
            if path.name.endswith(".csv"):
                raise OSError("fixture write interruption")
            return real_open(path,*args,**kwargs)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as run:
            folder=Path(run)
            output=folder/"out"
            output.mkdir()
            with mock.patch.object(Path,"open",fail_on_csv):
                with self.assertRaisesRegex(OSError,"fixture write"):
                    scan.write_bundle(output,rows,scope)
            self.assertEqual(list(output.iterdir()),[])
            self.assertEqual(list(folder.iterdir()),[output])
            scan.write_bundle(output,rows,scope)
            self.assertEqual({x.name for x in output.iterdir()},
                             {"paper_backfill.json","paper_backfill.csv","backfill_report.json"})
            data=json.loads((output/"paper_backfill.json").read_text())
            with (output/"paper_backfill.csv").open() as f:
                table=list(csv.DictReader(f))
            self.assertEqual(tuple(data[0]),tuple(table[0]))
            self.assertEqual(json.loads(table[0]["daily"]),data[0]["daily"])
            with self.assertRaisesRegex(ValueError,"must be empty"):
                scan.write_bundle(output,rows,scope)
