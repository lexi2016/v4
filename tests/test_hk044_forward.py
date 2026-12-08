import json
from pathlib import Path

import pytest

from ops.hk044_forward import booking, journal, rules, scan
from ops.hk044_forward.__main__ import inspection, proof_chain
from ops.hk044_forward.evidence import EvidenceError, at, auction_state, canonical, digest
from ops.hk044_forward.official import close_check, report_rows, sfc_snapshot
from ops.hk044_forward.postclose import verify_calendar

CONFIG = json.loads((Path(__file__).resolve().parents[1] / "config/hk044_forward/w13.json").read_text())
SFC = CONFIG["sfc_source"]
SESSION = "2026-12-09"
PRIOR = "2026-12-08"
PIN = "e" * 64
A, B, C, D = ("HK." + c for c in ("00001", "00002", "00003", "00004"))


def envelope(phase, rows=None, **kwargs):
    return {"phase": phase, "session": SESSION, "raw_sha256": PIN, "market": "HK_CONNECT",
            "source_id": "TEST_QUOTE_FIXTURE", "rows": rows or [], **kwargs}


def feature(code, **kwargs):
    row = {"code": code, "eligible": True, "sfc_excluded": False, "d1_date": PRIOR,
           "d1_close": 10, "d1_amount_hkd": 50_000_000, "d1_tick_bp": 10, "max_1d_ret_5d": .10,
           "ret_20d": .20, "market_breadth_ma20_d1": .11, "ret_5d": -.10, "d1_ret1d": .05,
           "d1_clv": .80, "range_20d": .40, "vol_ratio_20d": 1.3, "board_lot": 100,
           "hist_m20_cnt": 5, "hist_t5_cnt": 7, "days_since_last_m20": 10}
    return {**row, **kwargs}


def d1(rows):
    return envelope("night", rows, prior_service_date=PRIOR, full_session=True,
                    adjustment="UNADJUSTED_HKD", source_type="V4_D1_FEATURE_PROJECTION",
                    received_at=f"{PRIOR}T20:00:00+08:00", manifest_sha256=PIN, eligibility_sha256=PIN,
                    generation_sha256=PIN, calendar_sha256=PIN,
                    sfc={"source_url": SFC, "as_of": PRIOR, "last_notice": "2026-11-30", "sha256": PIN})


def iep(code, price, **kwargs):
    return {"code": code, "source_type": "HKEX_OMD_POS_FINAL", "is_final": True, "iep_hkd": price,
            "exchange_prev_close_hkd": 9.5, "pos_reference_hkd": 9.8, "evidence_sha256": PIN,
            "event_at": f"{SESSION}T09:21:59+08:00", "received_at": f"{SESSION}T09:22:01+08:00", **kwargs}


def depth(code, shares, **kwargs):
    return {"code": code, "source_type": "HKEX_OMD_DEPTH", "evidence_sha256": PIN,
            "event_at": f"{SESSION}T09:31:00+08:00", "received_at": f"{SESSION}T09:31:01+08:00",
            "asks": [{"price_hkd": 10, "shares": shares}], **kwargs}


def current(clock):
    return at(SESSION, clock)


def state(root, book, phase, session=SESSION):
    with journal.transaction(root / f"{book}.sqlite3") as db:
        return journal.get_event(db, session, phase)[1]


def stage(root, phase, body, now, frozen=None):
    return scan.run(root, phase, body["session"], body, digest(canonical(body).encode()), now, CONFIG, PIN, frozen)


@pytest.fixture
def ledgers(tmp_path):
    journal.initialize(tmp_path, PIN, CONFIG["execution"], SESSION, CONFIG["redlines"])
    return tmp_path


def test_initial_genesis_four_empty_books(ledgers):
    books = inspection(ledgers)
    assert set(books) == set(journal.BOOKS)
    assert [books[book]["initial_hkd"] for book in journal.PAPER] == [1_000_000] * 3
    assert books[journal.RADAR]["initial_hkd"] is None
    assert all(book["events"] == 0 for book in books.values())


def test_strict_champion_boundary_and_r106_or():
    assert not rules.paper_eligible(feature(A, d1_amount_hkd=49_999_999), CONFIG, True)
    assert rules.paper_eligible(feature(A), CONFIG, True)
    assert rules.paper_legs(feature(A), -.025, CONFIG, False) == ["BREADTH", "RET5"]
    assert rules.paper_legs(feature(A, market_breadth_ma20_d1=.12), -.03, CONFIG, False) == ["RET5"]
    assert rules.paper_legs(feature(A, ret_5d=None), -.015, CONFIG, False) == ["BREADTH"]
    assert rules.paper_legs(feature(A, market_breadth_ma20_d1=.12, ret_5d=-.09), -.03, CONFIG, False) == []


@pytest.mark.parametrize(("row", "now", "status"), [
    (None, "09:22:10", "MISSING_SOURCE"),
    (iep(A, None), "09:22:10", "MISSING_IEP"),
    ({**iep(A, 9.5), "is_final": False}, "09:22:10", "MISSING_IEP"),
    ({**iep(A, 9.5), "source_type": "BAR_1M"}, "09:22:10", "MISSING_SOURCE"),
    (iep(A, 9.5), "09:23:00", "LATE_IEP"),
    ({**iep(A, 9.5), "pos_reference_hkd": 0}, "09:22:10", "MISSING_REFERENCE"),
    (iep(A, 9.5), "09:22:10", "FINAL_IEP"),
])
def test_auction_provenance_and_timing(row, now, status):
    assert auction_state(row, SESSION, current(now), current("09:23:00")) == status


def test_swapped_d1_is_refused_and_identical_retry_noop(ledgers):
    packet = d1([feature(A)])
    initial_time = at(PRIOR, "20:15:00")
    assert set(stage(ledgers, "night", packet, initial_time)) == set(journal.BOOKS)
    assert set(stage(ledgers, "night", packet, initial_time).values()) == {"NOOP_ALREADY_RECORDED"}
    replacement = d1([feature(B)])
    sha = digest(canonical(replacement).encode())
    with pytest.raises(EvidenceError, match="D-1 source changed"):
        stage(ledgers, "auction", envelope("auction", [iep(A, 9.6)]), current("09:22:15"), (sha, replacement))
    assert all(book["events"] == 1 for book in inspection(ledgers).values())


def test_auction_radar_and_paper_have_separate_clock_and_rank(ledgers):
    packet = d1([feature(A), feature(B, hist_m20_cnt=0), feature(C), feature(D)])
    stage(ledgers, "night", packet, at(PRIOR, "20:30:00"))
    quotes = [iep(A, 10.5), iep(B, 10.5), iep(C, None), iep(D, 9.55)]
    frozen = digest(canonical(packet).encode()), packet
    stage(ledgers, "auction", envelope("auction", quotes), current("09:22:05"), frozen)
    radar = state(ledgers, journal.RADAR, "auction")
    assert [row["code"] for row in radar[rules.FRESH]] == [A, B]
    assert [row["code"] for row in radar[rules.ELITE]] == [A, B]
    assert [row["code"] for row in radar[rules.UNION]] == [A, B]
    assert set(radar[rules.UNION][0]["dna_tag"]) == {rules.FRESH, rules.ELITE}
    assert radar[rules.UNION][1]["dna_tag"] == {rules.ELITE: "首妖主升·稀缺高弹"}
    assert radar["audit"][2]["status"] == "MISSING_IEP"
    assert radar[rules.UNION][0]["strategy_gap"] != radar[rules.UNION][0]["pos_gap"]
    paper = state(ledgers, journal.R106, "auction")
    assert [row["code"] for row in paper["picks"]] == [D]
    assert all("hist_m20_cnt" not in row for row in paper["audit"])


def test_rank_model_no_fill_partial_stale_fees_and_independent_nav():
    picks = [{"code": code, "board_lot": 100, "legs": legs, "iep_hkd": 9.9, "rank": rank}
             for rank, (code, legs) in enumerate([(A, ["BREADTH", "RET5"]), (B, ["RET5"]),
                                                 (C, ["BREADTH"]), (D, ["RET5"])], 1)]
    quotes = {A: depth(A, 11_150), B: depth(B, 99),
              C: {**depth(C, 80_000), "event_at": f"{SESSION}T09:30:59+08:00"},
              D: {**depth(D, 1000), "source_type": "BAR_1M"}}
    model = CONFIG["execution"]
    result = booking.entry(journal.SHADOW, picks, quotes, SESSION, current("09:31:03"),
                           booking.money(150_250), booking.money(1_100_000), 0, model)
    orders = result["orders"]
    assert [row["status"] for row in orders] == ["PARTIAL_FILL", "NO_FILL", "STALE_QUOTE", "NO_FILL"]
    assert orders[0]["shares"] == 11_100
    assert booking.money(orders[0]["debit_hkd"]) > 111_000
    assert booking.money(orders[0]["entry_delay_bps"]) > 100
    assert [booking.money(row["ticket_cap_hkd"]) for row in orders] == [220_000, 132_000, 132_000, 132_000]
    assert booking.money(result["cash_after_entry_hkd"]) >= 0
    assert result["opened"][0]["due_index"] == 2
    fixed = booking.entry(journal.R106, picks[:1], quotes, SESSION, current("09:31:03"),
                          booking.money(150_250), booking.money(1_100_000), 1, model)["orders"][0]
    assert fixed["status"] == "FILLED" and fixed["shares"] == 9900
    assert booking.money(fixed["debit_hkd"]) <= 100_000
    next_day = "2026-12-10"
    independent = booking.entry(journal.R106, picks[:1], {}, next_day, at(next_day, "09:31:05"),
                                booking.money(100_000), None, 1, model)["orders"][0]
    assert fixed["ticket_id"] != independent["ticket_id"]


def test_exit_intent_before_quote_limited_shared_depth_and_cas_no_proxy():
    rows = [{"code": A, "ticket_id": n, "board_lot": 100, "shares": 300} for n in ("a", "b")]
    quote = {"code": A, "source_type": "HKEX_CAS_EXECUTABLE_CONTRA", "evidence_sha256": PIN,
             "is_final_executable_contra": True, "event_at": f"{SESSION}T16:08:00+08:00",
             "received_at": f"{SESSION}T16:08:01+08:00", "bids": [{"price_hkd": 10, "shares": 410}]}
    result = booking.exits(rows, {A: quote}, f"{SESSION}T15:58:00+08:00",
                           SESSION, current("16:08:02"), CONFIG["execution"])
    assert [r["status"] for r in result["orders"]] == ["FILLED", "PARTIAL_FILL"]
    assert [r["remaining_shares"] for r in result["orders"]] == [0, 200]
    result = booking.exits(rows, {A: {**quote, "is_final_executable_contra": False}}, f"{SESSION}T15:58:00+08:00",
                           SESSION, current("16:08:02"), CONFIG["execution"])
    assert all(r["deferred"] for r in result["orders"])
    assert result["credit_hkd"] == "0"


def test_path_only_post_signal_prices_do_not_use_iep_or_day_high(ledgers):
    packet = d1([feature(A)])
    stage(ledgers, "night", packet, at(PRIOR, "20:30:00"))
    stage(ledgers, "auction", envelope("auction", [iep(A, 10.5)]), current("09:22:05"),
          (digest(canonical(packet).encode()), packet))
    path = [{"event_at": f"{SESSION}T{time}+08:00", "received_at": f"{SESSION}T{time}+08:00",
             "evidence_sha256": PIN, "price_hkd": price, "segment": segment}
            for time, price, segment in [("09:21:00", 20, "POS"), ("09:30:00", 11, "CTS_OPEN"),
                                         ("10:03:00", 12, "CTS"), ("16:09:00", 10.8, "FINAL_CLOSE")]]
    stage(ledgers, "radar-outcome",
          envelope("radar-outcome", [{"code": A, "path": path, "path_complete": True}],
                   source_type="V4_VERIFIED_LIVE_TRADE_PATH"), current("16:13:05"))
    result = state(ledgers, journal.RADAR, "radar-outcome")["rows"][0]
    assert result["status"] == "MATURED" and len(result["path"]) == 3
    assert result["open_to_high_pct"] == pytest.approx(12 / 11 - 1)
    assert result["open_to_close_pct"] == pytest.approx(10.8 / 11 - 1)


def test_proof_chain_requires_raw_and_every_record(tmp_path):
    proof = tmp_path / "proof"
    proof.write_bytes(b"actual bytes")
    sha = digest(proof.read_bytes())
    body = envelope("entry", [{**depth(A, 100), "evidence_sha256": sha}])
    body["raw_sha256"] = sha
    proof_chain(body, [proof])
    with pytest.raises(EvidenceError, match="matching proof file"):
        proof_chain(body, [])


def test_official_report_two_line_html_and_no_trades():
    body = b"""08/12/2026 <a name = "quotations">QUOTATIONS</a>
  1880 ONE HKD 10.00 10.25 12.00 1,000
</font></pre><pre><font size='1'> 10.50 10.25 9.50 10,000
* 2589 TWO HKD 10.00 - - -
  10.00 - - -
  6200 EXTRA HKD 10.00 10.25 12.00 1,000
"""
    rows = report_rows(body, PRIOR, {"01880", "02589"})
    result = close_check(rows, {"01880", "02589"})
    assert result["status"] == "COMPLETE"
    assert result["top5"][0]["code"] == "01880"
    assert result["intraday_m20"][0]["code"] == "01880"
    assert result["coverage_exclusions"]["02589"] == "NO_REPORTED_TRADES"
    assert close_check(rows, {"01880", "02589", "02476"})["status"] == "CANNOT_CONFIRM_FULL_RANK"


def test_sfc_asof_and_calendar_success_or_failure():
    tags = lambda d, c: f"<tr><td>{d}</td><td>historical</td><td>{c}</td><td>x</td></tr>"
    html = tags("30 Nov 2026", "01880") + tags("07 Dec 2025", "02589")
    assert sfc_snapshot(html, PRIOR, at(PRIOR, "20:00:00"))["excluded_codes"] == ["HK.01880"]
    with pytest.raises(EvidenceError, match="after the cutoff"):
        sfc_snapshot(html + tags("09 Dec 2026", "01881"), PRIOR, at(PRIOR, "20:00:00"))
    days = [{"date": date, "southbound_service_day": True,
             "first_allowed_order_at": at(date, "09:00:00").isoformat(),
             "final_close_at": at(date, "16:10:00").isoformat()} for date in [PRIOR, SESSION]]
    verify_calendar({"source_complete": True, "days": days}, SESSION, PRIOR)
    with pytest.raises(EvidenceError, match="prior Connect"):
        verify_calendar({"source_complete": True, "days": days}, SESSION, "2026-12-07")


def test_full_packet_signature_and_empty_capture():
    import base64
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from ops.hk044_forward.evidence import verify_market_packet

    private = Ed25519PrivateKey.generate()
    packet = envelope("auction", [iep(A, 9.5)])
    key = private.public_key().public_bytes_raw().hex()
    config = {**CONFIG, "market_packet_authorities": {
        packet["source_id"]: {"phases": ["auction"], "ed25519_public_key_hex": key}
    }}
    signature = private.sign(canonical(packet).encode())
    packet["signature_b64"] = base64.b64encode(signature).decode()
    verify_market_packet(packet, config)
    with pytest.raises(EvidenceError, match="authority"):
        verify_market_packet(packet, CONFIG)
    packet["rows"][0]["iep_hkd"] = 24
    with pytest.raises(EvidenceError, match="signature failed"):
        verify_market_packet(packet, config)
    verify_market_packet(envelope("auction", source_type="LOCAL_NO_SOURCE"), CONFIG)


def test_stale_uses_match_clock_and_exit_segments():
    from ops.hk044_forward.evidence import quote_state

    assert quote_state(depth(A, 1000), SESSION, current("09:31:59"),
                       "09:31:00", "09:32:00", 5)[0] == "STALE_QUOTE"
    model = CONFIG["execution"]
    cas = {**depth(A, 100), "source_type": "HKEX_CAS_EXECUTABLE_CONTRA", "is_final_executable_contra": True,
           "event_at": f"{SESSION}T15:59:03+08:00", "received_at": f"{SESSION}T15:59:04+08:00"}
    assert quote_state(cas, SESSION, current("15:59:04"), "15:59:00", "16:11:00", 5, model)[1] == "CAS_EVENT_OUTSIDE_FINAL_MATCH"
    continuous = {**depth(A, 100), "event_at": f"{SESSION}T16:08:00+08:00", "received_at": f"{SESSION}T16:08:01+08:00"}
    assert quote_state(continuous, SESSION, current("16:08:01"), "15:59:00", "16:11:00", 5, model)[1] == "CONTINUOUS_BOOK_AFTER_CLOSE"


def test_shared_stage_rolls_back_all_ledgers_on_error(ledgers, monkeypatch):
    packet = d1([feature(A)])
    stage(ledgers, "night", packet, at(PRIOR, "20:30:00"))
    frozen = digest(canonical(packet).encode()), packet
    original = journal.add
    n = 0

    def bad_insert(*args, **kwargs):
        nonlocal n
        n += 1
        if n == 2:
            raise RuntimeError("injected failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(journal, "add", bad_insert)
    with pytest.raises(RuntimeError, match="injected failure"):
        stage(ledgers, "auction", envelope("auction", [iep(A, 9.6)]), current("09:22:02"), frozen)
    assert [row["events"] for row in inspection(ledgers).values()] == [1, 1, 1, 1]
    monkeypatch.setattr(journal, "add", original)
    stage(ledgers, "auction", envelope("auction", [iep(A, 9.6)]), current("09:22:02"), frozen)
    assert [row["events"] for row in inspection(ledgers).values()] == [2, 2, 2, 2]


def test_missing_source_paper_closes_and_matures_without_filling(ledgers):
    packet = d1([feature(A)])
    stage(ledgers, "night", packet, at(PRIOR, "20:30:00"))
    frozen = digest(canonical(packet).encode()), packet
    for phase, clock in (("auction", "09:22:01"), ("entry", "09:31:00"), ("exit-intent", "15:58:00"),
                         ("exit-cts", "15:59:00"), ("exit-match", "16:08:00"), ("close", "16:10:00"),
                         ("radar-outcome", "16:10:00")):
        body = envelope(phase, source_type="LOCAL_NO_SOURCE")
        stage(ledgers, phase, body, current(clock), frozen if phase == "auction" else None)
    assert state(ledgers, journal.SHADOW, "auction")["status"] == "MISSING_POS_EVIDENCE"
    assert state(ledgers, journal.SHADOW, "close")["nav_hkd"] == "1000000"
    assert state(ledgers, journal.RADAR, "radar-outcome")["rows"][0]["status"] == "UNKNOWN"


def test_dna_fields_do_not_change_s1_order():
    rows = [feature(A, hist_m20_cnt=0), feature(B, hist_m20_cnt=99), feature(C, hist_m20_cnt=None)]
    ranks = rules.radar_rank(rows, CONFIG, rules.NIGHT)
    for row in rows:
        row.update(hist_m20_cnt=1000, hist_t5_cnt=1000, days_since_last_m20=0)
    assert rules.radar_rank(rows, CONFIG, rules.NIGHT) == ranks
    assert [row["code"] for row in ranks] == [A, B, C]


def test_unverified_breadth_never_fakes_resonance(ledgers):
    rows = [feature(A, market_breadth_ma20_d1=None)]
    packet = d1(rows)
    stage(ledgers, "night", packet, at(PRIOR, "20:30:00"))
    stage(ledgers, "auction", envelope("auction", [iep(A, 9.6)]), current("09:22:05"),
          (digest(canonical(packet).encode()), packet))
    assert state(ledgers, journal.CHAMPION, "auction")["status"] == "CANNOT_CONFIRM_PAPER_RANK"
    assert state(ledgers, journal.SHADOW, "auction")["status"] == "CANNOT_CONFIRM_PAPER_RANK"
    assert state(ledgers, journal.R106, "auction")["picks"][0]["legs"] == ["RET5"]
