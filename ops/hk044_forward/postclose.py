"""Run the dated HKEX close comparison and form a verified V4 nightly packet."""
from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path

from v3_shared_data.shared_data.hk_security_master import load_verified_hk_security_master
import sys

from . import journal, rules, scan
from .__main__ import DEFAULT_CONFIG, GUARD, fingerprint
from .evidence import HKT, SFC_SOURCE, at, canonical, file_sha, require, session_date, stamp
from .live_features import archive_profile, derive, read_asset
from .official import WATCH, close_check, report_rows, roster_codes, sfc_snapshot


def object_at(path):
    return json.loads(path.read_text())


def read_report(path, receipt_path, session, wanted, now):
    receipt = object_at(receipt_path)
    filename = datetime.fromisoformat(session_date(session)).strftime("d%y%m%de.htm")
    expected = f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/{filename}"
    require(receipt["url"].split("?")[0] == expected
            and receipt.get("final_url", receipt["url"]).split("?")[0] == expected,
            "incorrect HKEX quote report URL")
    require(at(session, "16:10:00") <= stamp(receipt["received_utc"]) <= now,
            "report reception was before CAS cutoff or after decision time")
    require(receipt["status"] in (200, 206) and file_sha(path) == receipt["sha256"],
            "HKEX report evidence bytes mismatch")
    if receipt["status"] == 206:
        require(receipt["content_range"].startswith(f"bytes 0-{path.stat().st_size - 1}/"),
                "HKEX quote range is not a complete leading slice")
    return report_rows(path.read_bytes(), session, wanted)


def verify_calendar(calendar, session, prior):
    require(calendar["source_complete"] is True, "service calendar coverage missing")
    days = [row for row in calendar["days"] if row["southbound_service_day"] is True]
    labels = [row["date"] for row in days]
    require(labels == sorted(set(labels)), "duplicate or out-of-order service calendar")
    require(session in labels and labels.index(session) > 0, "target lacks prior service calendar binding")
    index = labels.index(session)
    require(labels[index - 1] == prior, "D-1 date is not the prior Connect service day")
    for row in days[index - 1:index + 1]:
        require(stamp(row["first_allowed_order_at"]) == at(row["date"], "09:00:00")
                and stamp(row["final_close_at"]) == at(row["date"], "16:10:00"),
                "this freeze requires full Southbound service sessions")


def read_lots(shared, prior, now):
    rows, manifest = load_verified_hk_security_master(shared, prior.replace("-", ""))
    captured = stamp(manifest["captured_at"])
    require(at(prior, "16:10:00") <= captured <= now, "lot snapshot outside D-1 validation window")
    lots = {}
    for code, row in rows.items():
        try:
            lot = Decimal(row["lot_size"])
            if lot.is_finite() and lot > 0 and lot == int(lot):
                lots[code] = int(lot)
        except ArithmeticError:
            continue
    return lots, {"artifact_sha256": manifest["artifact_sha256"], "capture_at": manifest["captured_at"]}


def build(args, now):
    prior, session = session_date(args.prior), session_date(args.session)
    require(now >= at(prior, "16:10:00"), "post-close stage is too early")
    calendar = object_at(args.calendar)
    verify_calendar(calendar, prior, args.previous_session)
    verify_calendar(calendar, session, prior)
    membership = object_at(args.roster)
    codes = roster_codes(membership, prior)
    report = read_report(args.report, args.report_receipt, prior, codes | WATCH.keys(), now)
    previous = read_report(args.previous_report, args.previous_receipt, args.previous_session, codes | WATCH.keys(), now)
    closes = {code: row["close_hkd"] for code, row in previous.items() if row.get("close_hkd") is not None}
    close_result = close_check(report, codes, closes)
    close_result.update({"session": prior, "prior_session": args.previous_session,
                         "report_sha256": file_sha(args.report), "roster_sha256": file_sha(args.roster)})
    write_once(args.out / "close_check.json", close_result)
    if args.close_only:
        return {"status": close_result["status"], "phase": "close-check", "rankable": close_result["rankable_count"]}

    target_membership = object_at(args.target_roster)
    target_codes = roster_codes(target_membership, session)
    equity = set(target_membership["verified_equity_codes"])
    require(equity.issubset(target_codes), "equity classification exceeds Southbound membership")
    require(set(target_membership["verified_non_equity_codes"]).isdisjoint(equity), "conflicting target classifications")
    wanted = {"HK." + code for code in equity}
    # Reparse the same report for additions that were not eligible on the evaluation date.
    report = read_report(args.report, args.report_receipt, prior, target_codes, now)
    previous = read_report(args.previous_report, args.previous_receipt, args.previous_session, target_codes, now)

    sfc_receipt = object_at(args.sfc_receipt)
    require(sfc_receipt["status"] == 200 and sfc_receipt["url"] == SFC_SOURCE and file_sha(args.sfc) == sfc_receipt["sha256"],
            "SFC source evidence mismatch")
    sfc_time = stamp(sfc_receipt["received_utc"])
    require(at(prior, "16:10:00") <= sfc_time <= now, "SFC as-of observation outside D-1 freeze")
    sfc = sfc_snapshot(args.sfc.read_text(), prior, sfc_time)
    sfc.update(source_url=sfc_receipt["url"], sha256=sfc_receipt["sha256"])

    panel, owner, manifest = read_asset(args.shared, wanted, prior)
    lots, lot_identity = read_lots(args.shared, prior, now) if args.with_board_lots else ({}, None)
    profile = archive_profile(args.dna, args.dna_manifest, wanted) if args.dna else {}
    rows, quality = derive(panel, report, previous, wanted, prior, lots, set(sfc["excluded_codes"]), profile)
    passed = quality["predecessor_amount_close_parity"]
    require(passed >= 3, "V4 and HKEX D-1 predecessor parity normalizer unverified")
    source_times = [sfc_time, stamp(object_at(args.report_receipt)["received_utc"]),
                    stamp(target_membership["observed_at"]), stamp(owner["manifest_prepared_at"])]
    if lot_identity:
        source_times.append(stamp(lot_identity["capture_at"]))
    last_source = max(source_times)
    require(last_source <= now, "a D-1 source reports a future receipt")
    packet = {
        "phase": "night", "session": session, "prior_service_date": prior, "market": "HK_CONNECT",
        "source_type": "V4_D1_FEATURE_PROJECTION", "source_id": "V4_HK_0_2_WITH_OFFICIAL_HKEX_CAS_CLOSE",
        "raw_sha256": file_sha(args.report), "received_at": last_source.isoformat(), "full_session": True,
        "adjustment": "UNADJUSTED_HKD", **owner, "sfc": sfc,
        "calendar_sha256": file_sha(args.calendar), "eligibility_sha256": file_sha(args.target_roster),
        "lots_source": lot_identity, "quality": quality,
        "unknown_security_type_codes": sorted(target_codes - equity - set(target_membership["verified_non_equity_codes"])),
        "previous_report_sha256": file_sha(args.previous_report),
        "rows": rows,
    }
    packet_path = args.out / "night_packet.json"
    write_once(packet_path, packet)
    config_sha = file_sha(args.config)
    config = object_at(args.config)
    require(config["redlines"] == GUARD and config["market"] == "HK_CONNECT", "unsafe freeze")
    freeze = fingerprint(args.config, config_sha)
    outcomes = None
    if args.ledgers is not None:
        outcomes = {}
        for lane in ("paper", "radar"):
            outcomes.update(scan.run(args.ledgers, "night", session, packet, file_sha(packet_path),
                                     lambda: datetime.now(HKT), config, freeze["freeze_sha256"], lane=lane))
    radar = rules.radar_universe(rows, config)
    picks = rules.radar_rank(radar, config, rules.NIGHT)
    row_by_code = {row["code"]: row for row in radar}
    write_once(args.out / "S1_PREP.json", {
        "status": "S1_FROZEN" if outcomes is not None else "S1_PREVIEW",
        "session": session, "prior_service_date": prior, "mode": "WATCH_ONLY",
        "rule_freeze_sha256": freeze["freeze_sha256"], "d1_packet_sha256": file_sha(packet_path),
        "paper_breadth_status": quality["market_breadth_ma20_d1"],
        "covered_radar_hard_universe": len(radar), "picks": [
            {**pick, **scan.profile_fields(row_by_code[pick["code"]]),
             "d1_close_hkd": row_by_code[pick["code"]]["d1_close"]} for pick in picks
        ],
        "sfc_latest_notice": sfc["last_notice"], "sfc_as_of": sfc["as_of"],
    })
    return {"status": "D1_PACKET_READY", "book_outcomes": outcomes, "s1_count": len(picks), "close_status": close_result["status"], "profile_rows": len(profile),
            "manifest_path": str(manifest), "codes": len(rows), "parity": passed}


def json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def write_once(path, value):
    content = json.dumps(value, indent=2, ensure_ascii=False, default=json_value, allow_nan=False) + "\n"
    if path.exists():
        require(path.read_text() == content, f"existing immutable result differs: {path.name}")
    else:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(content)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prior", "session", "previous-session"):
        parser.add_argument(f"--{name}", required=True)
    for name in ("out", "report", "report-receipt", "previous-report", "previous-receipt", "roster", "calendar"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("target-roster", "sfc", "sfc-receipt", "shared", "dna", "dna-manifest"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--with-board-lots", action="store_true")
    parser.add_argument("--close-only", action="store_true")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--ledgers", type=Path)
    args = parser.parse_args(argv)
    try:
        require(args.close_only or all((args.target_roster, args.sfc, args.sfc_receipt, args.shared, args.calendar)),
                "night packet requires target eligibility, SFC, V4 and calendar evidence")
        require((args.dna is None) == (args.dna_manifest is None), "DNA manifest and event file must be paired")
        args.out.mkdir(exist_ok=True)
        result = build(args, datetime.now(HKT))
    except (ValueError, KeyError, OSError, RuntimeError, StopIteration, ArithmeticError) as error:
        print(canonical({"status": "FAIL", "phase": "postclose", "error": str(error)}), file=sys.stderr)
        return 2
    print(canonical(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
