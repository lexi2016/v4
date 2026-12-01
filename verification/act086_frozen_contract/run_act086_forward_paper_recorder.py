#!/usr/bin/env python3
"""ACT-086 forward-only recording for the frozen two-arm research book.

Use the frozen contract and release manifest. Only the current, post-close,
calendar-admitted China trading day can reach the canonical feature Reader.
The economic book is the original ACT084 Book.step and labels its legacy
fractional execution assumptions. Actual microstructure evidence is separate.
"""
import argparse
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, time
from hashlib import sha256
from importlib.metadata import version
import json
from math import isfinite
from pathlib import Path
import platform
import re
import sqlite3
import sys
from zoneinfo import ZoneInfo

from build_act086_forward_snapshot import capture, review_chart
from make_act086_review_sample import execution_group, risk_group, structure_group
from prepare_act086 import FLAGS, TACTICS, read, sha

LOCAL = ZoneInfo("Asia/Shanghai")
CORE = "MODE_A_CORE"
STRICT = "MODE_A_STRICT_B2"
EXIT = "EXIT_1_T10"
ARMS = (CORE, STRICT)
UNKNOWN = "UNKNOWN"
DEFAULT_OWNER = Path("/Users/lexi/.codex/worktrees/v4-review-qfq-anchor-20261120")
DEFAULT_INTERFACE = Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据/data_layer_interface_current/DATA_LAYER_INTERFACE.py")
CODE = re.compile(r"\d{6}\.(SH|SZ)\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
FILL_FIELDS = ("active", "one", "corporate", "open", "close", "raw_open", "raw_close", "prior_close")


def encoded(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(x):
    return sha256(encoded(x).encode()).hexdigest()


def day_number(value):
    return int(value.strftime("%Y%m%d"))


def shanghai_timestamp(value):
    stamped = datetime.fromisoformat(value)
    if stamped.utcoffset() is None:
        raise ValueError("Evidence needs an offset-aware timestamp")
    return stamped.astimezone(LOCAL)


def verify_digests(directory, hashes):
    for rel, expected in hashes.items():
        if sha(directory / rel) != expected:
            raise ValueError(f"Frozen source mismatch: {rel}")


def runtime_versions():
    return {"python": platform.python_version(), "numpy": version("numpy"),
            "pandas": version("pandas"), "pyarrow": version("pyarrow")}


def open_frozen_release(args):
    if not HASH.fullmatch(args.release_sha256) or sha(args.release) != args.release_sha256:
        raise ValueError("Use the externally recorded release SHA-256")
    freeze = read(args.release)
    if freeze["task"] != "ACT086" or freeze["status"] != "SIGNED_RECORDING_RELEASE":
        raise ValueError("Release is not an ACT086 recording freeze")
    if sha(args.contract) != freeze["contract_sha256"]:
        raise ValueError("Frozen mechanical contract identity mismatch")
    contract = read(args.contract)
    if contract["guards"] != FLAGS or contract["forward_arm_exit"] != dict.fromkeys(ARMS, EXIT):
        raise ValueError("Frozen research boundaries or arms do not match")
    own = Path(__file__).resolve().parent
    verify_digests(own, freeze["recording_source_sha256"])
    verify_digests(args.repo, contract["original_QA_verified_source_sha256"])
    verify_digests(args.repo, contract["forward_additional_baseline_source_sha256"])
    verify_digests(args.owner, freeze["canonical_owner_source_sha256"])
    if sha(args.interface) != freeze["canonical_interface_sha256"]:
        raise ValueError("Canonical owner interface identity changed")
    if runtime_versions() != freeze["runtime_versions"]:
        raise ValueError("Use the frozen runtime versions")
    return freeze


def session_guard(freeze, requested, now):
    first = freeze["first_complete_trade_date"]
    sessions = freeze["sessions"]
    signed = shanghai_timestamp(freeze["frozen_at_shanghai"])
    if signed >= now or day_number(signed) >= first or not sessions or sessions[0] != first:
        raise ValueError("Inconsistent freeze clock")
    if sessions != sorted(set(sessions)) or requested not in sessions or requested < first:
        raise ValueError("Session outside the signed forward calendar")
    if requested != day_number(now) or now.time() < time(15, 30):
        raise ValueError("Require current Shanghai session from 15:30; prior sessions are never backfilled")
    return sessions.index(requested)


def runtime(repo):
    import numpy as np

    ver = repo / "verification"
    for lane in ("act081_is_outcome", "act082_multi_tactic", "act083_golden_portfolio", "act084_refined_account"):
        sys.path.insert(0, str(ver / lane))
    from account import Book, Pending, Position
    from acct_inputs import candidate_rows, rank_key
    from golden import board, names, qualify
    return np, Book, Pending, Position, candidate_rows, rank_key, board, names, qualify


def gate_rows(rows, breadth_bucket, ordinal, arm, functions):
    np, _, _, _, gate, rank_key, board, tags, qualify = functions
    all_rows, qualified, eligible_amount, high_blocked = [], [], [], 0
    for code, source in sorted(rows.items()):
        if not CODE.fullmatch(code):
            raise ValueError("Invalid canonical exchange-qualified code")
        row = {k: v for k, v in source.items() if not k.startswith("_")}
        amount = row["amount20"]
        j = row["daily_J"] if row["daily_J"] is not None else float("nan")
        star = board(code) == "STAR"
        finite_amount = amount is not None and isfinite(amount)
        amount_pass = finite_amount and 50_000_000 <= amount < 200_000_000
        state, mask, reason = qualify(row["flags"], row["daily_wy_state"], breadth_bucket, row["stock_bucket"])
        banned_by_unknown_j = not isfinite(j) and mask and (mask & ~((1<<4) | ((1<<3) if arm == STRICT else 0))) == 0
        if breadth_bucket == 2 and amount_pass and not star and row["tightness"] is not None:
            theoretical = []
            for simulated_market in (0, 1):
                fstate, fmask, _ = qualify(row["flags"], row["daily_wy_state"], simulated_market, row["stock_bucket"])
                if fstate == 1:
                    theoretical.extend(gate(code, [{"d": ordinal, "amount20": amount, "d_j": j,
                                                    "mask": fmask, "tight": row["tightness"]}]).get(arm, []))
            high_blocked += bool(theoretical)
        if star:
            disposition, exact_reason = "REJECTED", "STAR_BOARD"
        elif not finite_amount:
            disposition, exact_reason = UNKNOWN, "AMOUNT20_UNKNOWN"
        elif not amount_pass:
            disposition, exact_reason = "REJECTED", "AMOUNT20_OUTSIDE_FIXED_BAND"
        elif state != 1:
            disposition, exact_reason = (UNKNOWN if state == 2 else "REJECTED"), reason
        elif row["tightness"] is None:
            disposition, exact_reason = UNKNOWN, "TIGHTNESS_UNKNOWN"
        else:
            accepted = gate(code, [{"d": ordinal, "amount20": amount, "d_j": j,
                                    "mask": mask, "tight": row["tightness"]}]).get(arm, [])
            if accepted:
                disposition, exact_reason = "CANDIDATE", "ACT084_FROZEN_GATES_PASS"
                qualified.extend(accepted)
                row["mechanical_hit_tags"] = tags(accepted[0][2])
            else:
                disposition, exact_reason = (UNKNOWN if banned_by_unknown_j else "REJECTED",
                                             "J_UNKNOWN" if banned_by_unknown_j else "FROZEN_J_TAG_FILTER")
        if state == 1 and not star and finite_amount:
            survives = mask
            if not j <= 85:
                survives &= ~(1<<4)
            if arm == STRICT and not j < 55:
                survives &= ~(1<<3)
            if survives and row["tightness"] is not None:
                eligible_amount.append(amount)
        row.update(mechanical_status=disposition, status_reason=exact_reason, unmasked_golden_tags=tags(mask))
        all_rows.append(row)
    if len(all_rows) != len(rows):
        raise ValueError("Candidate/rejection/unknown denominator failed")
    qualified.sort(key=rank_key)
    counts = Counter(r["mechanical_status"] for r in all_rows)
    indexed = {r["code"]: r for r in all_rows}
    diagnostic_basis = np.asarray(eligible_amount)
    cards = []
    for i, (_, code, mask, tight) in enumerate(qualified, 1):
        fact = indexed[code]
        amount = fact["amount20"]
        fact["mechanical_rank"] = i
        percentile = float((np.count_nonzero(diagnostic_basis < amount) +
                            .5*np.count_nonzero(diagnostic_basis == amount))/len(diagnostic_basis))
        chart = review_chart(rows[code])
        cards.append({"code": code, "D": fact["D"], "arm": arm, "exit": EXIT,
                      "mechanical_rank": i, "shape_width_over_close": tight,
                      "structure_invalidation": structure_group(tags(mask), {"shape_width_over_close": tight, "VR5": fact.get("VR5")}),
                      "execution_capacity": execution_group(), "announcement_and_equity_risk": risk_group(),
                      "same_qualified_mother_set_amount20_midrank": percentile,
                      "60_date_kline_QFQ_ASOF": chart, "chart_status": "AVAILABLE" if len(chart) == 60 else UNKNOWN})
    in_band = sum(50_000_000 <= n < 200_000_000 for n in eligible_amount)
    return all_rows, qualified, cards, {
        "status_counts": dict(counts),
        "fixed_band_coverage_same_qualification_mother_set": {"numerator": in_band, "denominator": len(eligible_amount),
             "coverage": in_band/len(eligible_amount) if eligible_amount else None,
             "mother_set": "Known finite amounts on pass rows for the arm before applying the amount band"},
        "high_veto": {"all_universe_high_veto_observation": breadth_bucket == 2,
                      "known_potential_eligible_under_either_LOW_or_MID": high_blocked if breadth_bucket == 2 else 0},
    }


def load_execution(path, expected_hash, today, manifest, now):
    if path is None:
        if expected_hash is not None:
            raise ValueError("Execution SHA given without file")
        return None
    if not expected_hash or not HASH.fullmatch(expected_hash) or sha(path) != expected_hash:
        raise ValueError("Execution evidence file needs its predeclared exact SHA-256")
    evidence = read(path)
    observed = shanghai_timestamp(evidence["observed_at"])
    if not (evidence["session"] == today == day_number(observed) and time(15, 0) <= observed.time() and observed <= now
            and evidence["canonical_session_manifest_sha256"] == manifest
            and evidence["source_kind"] == "V4_OWNER_ATTESTED_EXECUTION_OBSERVATION"
            and HASH.fullmatch(evidence["source_manifest_sha256"]) and evidence["owner_receipt_id"]):
        raise ValueError("Execution evidence time, ownership or manifest mismatches")
    if any(not isinstance(evidence[field], dict) for field in ("quotes", "physical_review_evidence")):
        raise ValueError("Execution evidence envelope invalid")
    evidence["input_sha256"] = expected_hash
    return evidence


def quote_for_day(quote, ordinal):
    missing_keys = set(FILL_FIELDS[:-1]) - quote.keys()
    if missing_keys or any(type(quote[k]) is not bool for k in ("active", "one", "corporate")):
        raise ValueError("Complete typed fill states must come from the owner")
    values = {}
    for k in FILL_FIELDS:
        value = quote.get(k)
        if isinstance(value, bool) and k in ("active", "one", "corporate"):
            values[k] = {ordinal: value}
        else:
            if value is not None and (isinstance(value, bool) or not isinstance(value, (float, int)) or not isfinite(value) or value <= 0):
                raise ValueError("Trusted fill quote price invalid")
            values[k] = {ordinal: float("nan") if value is None else value}
    return values


def step_book(arm, sessions, ordinal, fraction, selected, previous, execution, functions):
    _, Book, Pending, Position, *_ = functions
    if previous is None:
        cash, holdings, old_orders, realized, bases = 1_000_000, {}, [], 0, {}
    elif previous["state"] is None:
        return {"status": "HOLD_NEEDS_EVIDENCE", "state": None, "reason": "PREVIOUS_SESSION_BOOK_INCOMPLETE"}
    else:
        cash, holdings, old_orders, realized, bases = (
            previous["state"][k] for k in ("cash", "holdings", "orders", "realized", "bases"))
    scope_codes = set(holdings) | {x[1] for x in old_orders}
    quote_data = {} if execution is None else execution["quotes"]
    candidates_today = sessions[ordinal]
    missing = sorted(c for c in scope_codes if quote_data.get(c, {}).get("state") != "KNOWN")
    if fraction is None or missing:
        return {"status": "HOLD_NEEDS_EVIDENCE", "state": None,
                "reason": "DAILY_BREADTH_UNKNOWN" if fraction is None else "OPEN_CLOSE_EVIDENCE_UNKNOWN",
                "unconfirmed_legacy_proxy_symbols": missing,
                "unadjudicated_previous_open_intents": old_orders}
    quotes = {}
    for symbol in scope_codes:
        quote = quote_data[symbol]
        basis = quote["stable_adjusted_basis_id"]
        if (not basis or quote["session"] != candidates_today or (symbol in holdings and bases[symbol] != basis)):
            return {"status": "HOLD_NEEDS_EVIDENCE", "state": None,
                    "reason": "PER_SYMBOL_ADJUSTED_EXECUTION_BASIS_UNCONFIRMED", "affected": symbol}
        if quote["one"] and quote.get("prior_close") is None and quote["active"]:
            return {"status": "HOLD_NEEDS_EVIDENCE", "state": None,
                    "reason": "ONE_PRICE_DIRECTION_UNKNOWN", "affected": symbol}
        quotes[symbol] = quote_for_day(quote, ordinal)
        if quote["active"] and not quote["corporate"] and any(
            quote[k] is not None and quote["raw_"+k] is None for k in ("open", "close")
        ):
            return {"status": "HOLD_NEEDS_EVIDENCE", "state": None,
                    "reason": "RAW_EXECUTION_PRICE_UNKNOWN", "affected": symbol,
                    "unadjudicated_previous_open_intents": old_orders}
    book = Book(arm, EXIT, {ordinal: selected}, sessions, {ordinal: fraction}, quotes)
    book.cash = cash
    book.realized_cumulative = realized
    book.last_orders = old_orders
    for k, value in holdings.items():
        pending = Pending(**value["pending"]) if value["pending"] else None
        book.positions[k] = Position(**{**value, "pending": pending})
    book.step(ordinal)
    state = {"cash": book.cash, "holdings": {c: asdict(p) for c, p in book.positions.items()},
             "bases": {c: quote_data[c]["stable_adjusted_basis_id"] for c in book.positions},
             "orders": book.last_orders, "realized": book.realized_cumulative}
    return {"status": "LEGACY_FRACTIONAL_PAPER_BOOK_RECORDED", "state": state,
            "next_open_order_intents": book.last_orders, "paper_execution_proxy_events": book.events,
            "closed_diagnostic_lots": book.closed, "valuation_event": book.daily[0],
            "evidence_scope": "ACT084 unchanged journal. Ex-post daily tradability and realized open economic sizing."}


def physical_evidence(records, session, prior_orders, arm, recorded_at):
    prior_symbols = {x[1] for x in prior_orders}
    results = {}
    prefix = arm + "/"
    for key, value in records.items():
        if not key.startswith(prefix):
            continue
        symbol = key[len(prefix):]
        if symbol not in prior_symbols or value.get("status") not in {"FULL", "PARTIAL", "UNFILLED"}:
            raise ValueError("Physical opening evidence must refer to frozen prior intents")
        t = shanghai_timestamp(value["submit_time"])
        p = shanghai_timestamp(value["price_known_at"])
        f = shanghai_timestamp(value["match_observed_at"])
        shares, filled = value["submitted_shares"], value["filled_shares"]
        price = value["pre_submit_raw_limit_price"]
        available = value["available_auction_quantity_shares"]
        status = value["status"]
        if not (day_number(t)==day_number(p)==day_number(f)==session and p<=t and time(9, 15)<=t.time()<time(9, 25)
                and f.time()>=time(9, 25) and f<=recorded_at and type(shares) is int and shares>0 and shares%100==0
                and type(filled) is int and type(available) is int and 0<=filled<=min(available, shares)
                and type(price) in (float, int) and isfinite(price) and price>0
                and (status != "FULL" or filled == shares) and (status != "PARTIAL" or 0 < filled < shares)
                and (status != "UNFILLED" or filled == 0) and isinstance(value["evidence_id"], str)
                and value["evidence_id"]):
            raise ValueError("Physical evidence chronology, raw price, lot or fill fields invalid")
        results[symbol] = value
    for symbol in prior_symbols - results.keys():
        results[symbol] = {"status": UNKNOWN, "reason": "PRE_AUCTION_ORDER_AND_QUEUE_EVIDENCE_NOT_AVAILABLE"}
    return results


def record(conn, release_digest, freeze, idx, now, sources, breadth, features, execution, functions):
    d = freeze["sessions"][idx]
    prior = conn.execute("SELECT session, digest FROM mechanical ORDER BY session").fetchall()
    if prior and prior[-1][0] == d:
        existing = json.loads(conn.execute("SELECT payload FROM mechanical WHERE session=?", (d,)).fetchone()[0])
        signature = None if execution is None else execution["input_sha256"]
        if existing["close_source"] != sources or existing["execution_source_sha256"] != signature:
            raise ValueError("A different source bundle tried to rewrite the original daily recording")
        return {"status": "REUSED_IDENTICAL_RECORD", "D": d, "sha256": prior[-1][1]}
    if [el[0] for el in prior] != freeze["sessions"][:idx]:
        raise ValueError("No backfill. The preceding signed session sequence has a recording gap")
    if execution and any(k.split("/", 1)[0] not in ARMS or "/" not in k for k in execution["physical_review_evidence"]):
        raise ValueError("Unknown physical review arm")
    previous = [json.loads(x[0]) for x in reversed(
        conn.execute("SELECT payload FROM mechanical ORDER BY session DESC LIMIT 2").fetchall())]
    arms = {}
    physical_cutoff = now if execution is None else min(now, shanghai_timestamp(execution["observed_at"]))
    high_run = ((previous[-1]["consecutive_HIGH_sessions"] if previous else 0) + 1
                if breadth["bucket"] == 2 else 0)
    for arm in ARMS:
        old = previous[-1]["arms"][arm]["paper"] if previous else None
        materialized, candidates, cards, diag = gate_rows(features, breadth["bucket"], idx, arm, functions)
        paper = step_book(arm, freeze["sessions"], idx, breadth["fraction"], candidates, old, execution, functions)
        statuses = {r["code"]: r["mechanical_status"] for r in materialized}
        tracker = [{"code": c["code"], "original_D": c["D"], "age": idx-p["ordinal"],
                    "original_eligibility": True, "original_rank": c["mechanical_rank"],
                    "original_tags": c["structure_invalidation"]["mechanical_hit_tags"],
                    "current_status": statuses.get(c["code"], UNKNOWN)}
                   for p in previous for c in p["arms"][arm]["cards"]]
        tracker.extend({"code": c["code"], "original_D": c["D"], "age": 0, "original_eligibility": True,
                        "original_rank": c["mechanical_rank"],
                        "original_tags": c["structure_invalidation"]["mechanical_hit_tags"],
                        "current_status": "CANDIDATE"} for c in cards)
        old_orders = old["state"]["orders"] if old is not None and old["state"] else []
        physical = physical_evidence((execution or {}).get("physical_review_evidence", {}), d, old_orders, arm, physical_cutoff)
        info = paper.get("valuation_event")
        if info is None:
            residual = None
        else:
            residual = sum(p["mark"] * p["qty"] for p in info["positions"].values()
                           if p["pending"] and p["pending"]["reason"]=="R2_HIGH_FORCE_EXIT")
        diag.update({"actual_physical_execution_exposure_cny": UNKNOWN,
                     "legacy_R2_residual_exposure_cny": residual, "consecutive_HIGH_sessions": high_run})
        arms[arm] = {"exit": EXIT, "all_status_rows": materialized, "cards": cards,
                     "read_only_tracker": tracker, "read_only_diagnostics": diag, "paper": paper,
                     "physical_opening_evidence": physical}
    all_paper_closed = all(p["paper"]["state"] is not None for p in arms.values())
    stamped = {"D": d, "ordinal": idx, "now_shanghai": now.isoformat(), "release_sha256": release_digest,
               "previous_record_sha256": prior[-1][1] if prior else None, "guards": FLAGS,
               "engineering_only": idx<20, "economic_acceptance": "NOT_EVALUATED", "close_source": sources,
               "execution_source_sha256": None if execution is None else execution["input_sha256"],
               "breadth": breadth, "consecutive_HIGH_sessions": high_run, "arms": arms,
               "status": "PASS_RECORDING_ONLY" if all_paper_closed else "HOLD_NEEDS_EVIDENCE"}
    checksum = digest(stamped)
    conn.execute("INSERT INTO mechanical(session, digest, payload) VALUES (?, ?, ?)", (d, checksum, encoded(stamped)))
    return {"D": d, "status": stamped["status"], "sha256": checksum,
            "mechanical_rows_per_arm": len(features), "cards": {k: len(v["cards"]) for k, v in arms.items()}}


def database(path, release):
    sql = sqlite3.connect(path, timeout=5, isolation_level="IMMEDIATE")
    sql.execute("PRAGMA foreign_keys=ON")
    sql.execute("CREATE TABLE IF NOT EXISTS freeze (singleton INTEGER PRIMARY KEY CHECK(singleton=1), sha TEXT NOT NULL)")
    sql.execute("CREATE TABLE IF NOT EXISTS mechanical (session INTEGER PRIMARY KEY, digest TEXT UNIQUE NOT NULL, payload TEXT NOT NULL)")
    sql.execute("CREATE TABLE IF NOT EXISTS human (id TEXT PRIMARY KEY, signal_session INTEGER NOT NULL REFERENCES mechanical(session), payload TEXT NOT NULL)")
    with sql:
        sql.execute("INSERT OR IGNORE INTO freeze VALUES (1, ?)", (release,))
        if sql.execute("SELECT sha FROM freeze WHERE singleton=1").fetchone() != (release,):
            sql.close()
            raise ValueError("Recorder database is bound to another frozen release")
    return sql


def human(conn, req, today, now):
    decision = read(req)
    signal = decision["original_D"]
    origin = conn.execute("SELECT payload FROM mechanical WHERE session=?", (signal,)).fetchone()
    if not origin or signal>today or decision["arm"] not in ARMS or decision["action"] not in {"KEEP", "REJECT", "OBSERVE"}:
        raise ValueError("Human review cannot reference an unrecorded signal")
    base = json.loads(origin[0])
    codes = {c["code"] for c in base["arms"][decision["arm"]]["cards"]}
    if decision["code"] not in codes or not decision["author"] or not decision["reason"]:
        raise ValueError("Human review requires original arm eligibility, attributed author and reason")
    output = {"decision": decision, "at": now.isoformat(), "scope": "INDEPENDENT_HUMAN_REVIEW_LEDGER",
              "mechanical_sha256": digest(base)}
    ident = digest(output)
    conn.execute("INSERT INTO human(id, signal_session, payload) VALUES (?, ?, ?)", (ident, signal, encoded(output)))
    return {"status": "HUMAN_OVERLAY_RECORDED", "id": ident}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--owner", type=Path, default=DEFAULT_OWNER)
    parser.add_argument("--interface", type=Path, default=DEFAULT_INTERFACE)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--release-sha256", required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--session", type=int, required=True, help="Current China trading date YYYYMMDD")
    parser.add_argument("--execution-json", type=Path, help="Only for same-day V4-owner-attested paper observations")
    parser.add_argument("--execution-sha256", help="Predeclared SHA-256 for the --execution-json file")
    parser.add_argument("--human-review", type=Path, help="Append attributed action in the independent human table")
    return parser.parse_args()


def main():
    args = parse_args()
    now = datetime.now(LOCAL)
    freeze = open_frozen_release(args)
    idx = session_guard(freeze, args.session, now)
    with closing(database(args.ledger, args.release_sha256)) as conn:
        if args.human_review is not None:
            with conn:
                result = human(conn, args.human_review, args.session, now)
        else:
            functions = runtime(args.repo)
            features, breadth, sources = capture(args.repo, args.owner, args.interface, args.session)
            execution = load_execution(args.execution_json, args.execution_sha256, args.session,
                                       sources["pins"]["manifest"], now)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                result = record(conn, args.release_sha256, freeze, idx, now, sources, breadth, features, execution, functions)
    print(encoded(result))


if __name__ == "__main__":
    main()
