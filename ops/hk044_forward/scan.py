"""Orchestrate one HK-044 decision stage from explicit owner-projected inputs."""
from __future__ import annotations

import json

from . import booking, journal, rules
from .evidence import (
    CLOSE_SOURCE_TYPES, at, auction_state, canonical, digest, envelope, evidence_clock,
    keyed, nightly, positive, require, stamp, valid_sha,
)

MODEL_PHASES = {
    "night": journal.BOOKS,
    "auction": journal.BOOKS,
    "entry": journal.PAPER,
    "exit-intent": journal.PAPER,
    "exit-cts": journal.PAPER,
    "exit-match": journal.PAPER,
    "close": journal.PAPER,
    "radar-outcome": (journal.RADAR,),
}
AUCTION_FIELDS = ("iep_hkd", "exchange_prev_close_hkd", "pos_reference_hkd",
                  "event_at", "received_at", "source_id", "source_type", "evidence_sha256")
PROFILE_FIELDS = ("hist_m20_cnt", "hist_t5_cnt", "days_since_last_m20", "profile_sha256",
                  "profile_first_date", "profile_last_date")


def initial(model):
    cash = str(model["initial_hkd"])
    return {"cash_hkd": cash, "nav_hkd": cash, "service_index": -1, "positions": []}


def profile_fields(row):
    return {key: row.get(key) for key in PROFILE_FIELDS}


def scan_night(db, book, session, raw, now, config):
    rows = list(nightly(raw, session, now, config).values())
    feature_quality = raw.get("quality", {})
    lineage = {key: raw[key] for key in ("source_id", "raw_sha256", "received_at",
                "prior_service_date", "manifest_sha256", "generation_sha256", "calendar_sha256",
                "eligibility_sha256", "sfc", "adjustment")}
    if book == journal.RADAR:
        universe = rules.radar_universe(rows, config)
        by_code = {row["code"]: row for row in universe}
        picks = [{**pick, **profile_fields(by_code[pick["code"]]), "dna_tag": {},
                  "d1_date": by_code[pick["code"]]["d1_date"], "d1_close_hkd": by_code[pick["code"]]["d1_close"],
                  "signal_formed_at": now.isoformat(), "outcome_status": "UNKNOWN"}
                 for pick in rules.radar_rank(universe, config, rules.NIGHT)]
        return {**lineage, "candidate_count": len(universe), "mode": "WATCH_ONLY",
                "status": "S1_FROZEN", "picks": picks,
                "unknown_eligibility_count": sum(
                    row["eligible"] is None or row["sfc_excluded"] is None for row in rows
                )}
    lineage["feature_quality"] = feature_quality
    last_close, prior = journal.last_event(db, "close")
    if prior is None:
        require(session == config["first_session"], "first paper session must match the freeze")
        prior = initial(config["execution"])
    else:
        require(last_close == raw["prior_service_date"], "missing immediately previous service close")
    last_night, _ = journal.last_event(db, "night")
    require(last_night == last_close, "cannot skip an unfinished paper session")
    candidate = [row["code"] for row in rows if rules.paper_eligible(row, config, book == journal.CHAMPION)]
    return {**lineage, "prior_close": prior, "service_index": prior["service_index"] + 1,
            "mode": "PAPER/MODELED", "status": "D1_FROZEN", "candidates": sorted(candidate),
            "row_count": len(rows)}


def auction_rows(rows, quotes, session, now, config):
    deadline = at(session, config["execution"]["auction_end_exclusive"])
    result = {}
    for row in rows:
        code = row["code"]
        quote = quotes.get(code)
        state = auction_state(quote, session, now, deadline)
        fields = {key: (quote or {}).get(key) for key in AUCTION_FIELDS}
        item = {"code": code, **fields, "status": state, "d1_date": row["d1_date"],
                "d1_close_hkd": row.get("d1_close"), "board_lot": row.get("board_lot"),
                "strategy_gap": None, "pos_gap": None}
        if state == "FINAL_IEP":
            item["strategy_gap"] = fields["iep_hkd"] / row["d1_close"] - 1
            item["pos_gap"] = fields["iep_hkd"] / fields["pos_reference_hkd"] - 1
        result[code] = item
    return result


def scan_auction(db, book, session, raw, now, config, frozen_input):
    night_sha, night, _ = journal.get_event(db, session, "night")
    require(frozen_input is not None and frozen_input[0] == night_sha, "D-1 source changed after freeze")
    require(now >= at(session, "09:22:00"), "auction scan begins at 09:22 HKT")
    envelope(raw, "auction", session)
    quotes, rows = keyed(raw["rows"]), list(keyed(frozen_input[1]["rows"]).values())
    if book == journal.RADAR:
        universe = rules.radar_universe(rows, config)
    else:
        eligible = set(night["candidates"])
        universe = [row for row in rows if row["code"] in eligible]
    audits = auction_rows(universe, quotes, session, now, config)
    gaps = {code: value["strategy_gap"] for code, value in audits.items() if value["status"] == "FINAL_IEP"}
    result = {"audit": list(audits.values()), "source_id": raw["source_id"],
              "after_window": now >= at(session, config["execution"]["auction_end_exclusive"])}
    if book == journal.RADAR:
        fresh, elite = (rules.radar_rank(universe, config, slot, gaps) for slot in (rules.FRESH, rules.ELITE))
        profiles = {row["code"]: row for row in universe}
        union = []
        for member in rules.radar_union(fresh, elite):
            code, slots = member["code"], member["slots"]
            row = profiles[code]
            profile = profile_fields(row)
            union.append({**audits[code], **member, **profile, "dna_tag": rules.dna_tags(profile, slots),
                          "signal_formed_at": now.isoformat(), "outcome_status": "UNKNOWN",
                          "mode": "WATCH_ONLY"})
        return {**result, rules.FRESH: fresh, rules.ELITE: elite, rules.UNION: union,
                "status": "WATCH_SIGNAL" if union else ("MISSING_POS_EVIDENCE"
                if len(gaps) < len(universe) else "EMPTY_RANK")}
    eligible, unresolved = [], []
    for row in universe:
        code = row["code"]
        if code not in gaps:
            continue
        legs = rules.paper_legs(row, gaps[code], config, book == journal.CHAMPION)
        unresolved_fields = rules.paper_leg_unknown(row, gaps[code], config, book, legs)
        if unresolved_fields:
            unresolved.append({**audits[code], "status": "UNCERTAIN_LEG", "missing_fields": unresolved_fields})
        elif legs:
            eligible.append({**audits[code], "legs": legs})
    eligible.sort(key=lambda row: (rules.f32(row["strategy_gap"]), row["code"]))
    picks = [{**row, "rank": rank} for rank, row in enumerate(eligible, start=1)]
    if unresolved:
        return {**result, "picks": [], "status": "CANNOT_CONFIRM_PAPER_RANK",
                "rank_excluded": [dict(row, status="BLOCKED_UNCERTAIN_RANK") for row in picks],
                "unresolved": unresolved}
    empty = "MISSING_POS_EVIDENCE" if len(gaps) < len(universe) else "EMPTY_RANK"
    return {**result, "picks": picks[:config["execution"]["top_n"]],
            "rank_excluded": [dict(row, status="RANK_EXCLUDED") for row in picks[config["execution"]["top_n"]:]],
            "status": "INTENT" if picks else empty}


def due_positions(db, session):
    _, night, _ = journal.get_event(db, session, "night")
    _, entered, _ = journal.get_event(db, session, "entry")
    positions = night["prior_close"]["positions"] + entered["opened"]
    due = [p for p in positions if p["due_index"] <= night["service_index"]]
    return night, entered, positions, due


def outcome_status(orders, if_empty):
    if any(row["shares"] for row in orders):
        return "MATCHED"
    return "NO_FILL" if orders else if_empty


def scan_model(db, book, phase, session, raw, now, config):
    model = config["execution"]
    envelope(raw, phase, session)
    if phase == "entry":
        require(now >= at(session, model["entry_start"]), "entry stage precedes 09:31 HKT")
        _, auction, _ = journal.get_event(db, session, "auction")
        _, night, _ = journal.get_event(db, session, "night")
        prior = night["prior_close"]
        nav = booking.money(prior["nav_hkd"]) if prior["nav_hkd"] is not None else None
        result = booking.entry(book, auction["picks"], keyed(raw["rows"]), session, now,
                               booking.money(prior["cash_hkd"]), nav, night["service_index"], model)
        state = outcome_status(result["orders"], auction["status"])
        return {**result, "status": state}

    night, entered, positions, due = due_positions(db, session)
    if phase == "exit-intent":
        require(not raw.get("rows"), "exit intent input cannot contain future quote rows")
        cutoff = at(session, model["exit_intent_end_exclusive"])
        require(now.date().isoformat() == session, "exit intent must use the current service day")
        return {"status": "INTENT_FROZEN" if now < cutoff else "MISSED_EXIT_INTENT",
                "tickets": due if now < cutoff else [], "deferred_without_intent": due if now >= cutoff else []}

    _, intent, intent_at = journal.get_event(db, session, "exit-intent")
    if phase in ("exit-cts", "exit-match"):
        cts = phase == "exit-cts"
        start = model["exit_observation_start"] if cts else model["exit_cas_final_start"]
        end = model["exit_continuous_end_exclusive"] if cts else model["exit_observation_end_exclusive"]
        require(now >= at(session, start), "exit quote stage precedes its capture window")
        prior_match = None if cts else journal.event(db, session, "exit-cts")
        left = {item["ticket_id"]: item["remaining_shares"]
                for item in prior_match[1]["orders"]} if prior_match else {}
        residual = [{**p, "shares": left.get(p["ticket_id"], p["shares"])} for p in intent["tickets"]
                    if left.get(p["ticket_id"], p["shares"]) > 0]
        stage_model = {**model, "exit_observation_start": start, "exit_observation_end_exclusive": end}
        result = booking.exits(residual, keyed(raw["rows"]), intent_at, session, now, stage_model)
        return {**result, "status": outcome_status(result["orders"], intent["status"])}

    require(now >= at(session, "16:10:00"), "close stage precedes 16:10 HKT")
    admit_missing = raw.get("source_type") == "LOCAL_NO_SOURCE" and not raw["rows"]
    require(admit_missing or raw.get("source_type") in CLOSE_SOURCE_TYPES, "unadmitted closing mark source")
    _, matched, _ = journal.get_event(db, session, "exit-match")
    cts = journal.event(db, session, "exit-cts")
    prior_match = cts[1] if cts else {"orders": [], "credit_hkd": "0"}
    remaining = {item["ticket_id"]: item["remaining_shares"]
                 for item in prior_match["orders"] + matched["orders"]}
    assets, open_positions = booking.ZERO, []
    cash = (booking.money(entered["cash_after_entry_hkd"]) + booking.money(prior_match["credit_hkd"])
            + booking.money(matched["credit_hkd"]))
    marks = keyed(raw["rows"])
    for position in positions:
        shares = remaining.get(position["ticket_id"], position["shares"])
        if not shares:
            continue
        quote = marks.get(position["code"])
        close = None
        if quote and quote.get("is_final") is True and positive(quote.get("close_hkd")):
            event, _ = evidence_clock(quote, now)
            if at(session, "16:00:00") <= event <= at(session, "16:10:00"):
                close = booking.money(quote["close_hkd"])
                assets += close * shares
        open_positions.append({**position, "shares": shares, "mark": quote if close is not None else None})
    known = all(p["mark"] is not None for p in open_positions)
    return {"status": "CLOSE_NAV_FROZEN" if known else "CANNOT_CONFIRM_CLOSE_NAV",
            "nav_hkd": str(cash + assets) if known else None, "cash_hkd": str(cash),
            "positions": open_positions, "service_index": night["service_index"], "source_id": raw["source_id"]}


def scan_outcomes(db, session, raw, now):
    types = {"V4_VERIFIED_LIVE_TRADE_PATH"} if raw["rows"] else {"V4_VERIFIED_LIVE_TRADE_PATH", "LOCAL_NO_SOURCE"}
    envelope(raw, "radar-outcome", session, types)
    require(now >= at(session, "16:10:00"), "radar outcomes mature after session close")
    _, auction, _ = journal.get_event(db, session, "auction")
    _, night, _ = journal.get_event(db, session, "night")
    paths = keyed(raw["rows"])
    audits = {row["code"]: row for row in auction["audit"]}
    matured = {row["code"] for past in journal.radar_outcomes(db, session)
               for row in past["rows"] if row["status"] == "MATURED"}
    signals = {row["code"]: {**row, "night_member": True, "slots": {}} for row in night["picks"]}
    for row in auction[rules.UNION]:
        code = row["code"]
        earlier = signals.get(code)
        signals[code] = {**row, "night_member": earlier is not None,
                         "signal_formed_at": earlier["signal_formed_at"] if earlier else row["signal_formed_at"]}
    outcomes = []
    for signal in signals.values():
        if signal["code"] in matured:
            continue
        row = paths.get(signal["code"])
        outcome = {"code": signal["code"], "status": "UNKNOWN", "path": [],
                   "open_to_high_pct": None, "open_to_close_pct": None,
                   "night_member": signal["night_member"], "slots": signal["slots"],
                   "auction_context": audits.get(signal["code"]),
                   "path_source_id": raw["source_id"], "path_source_sha256": raw["raw_sha256"]}
        if row is None:
            outcomes.append(outcome)
            continue
        signal_at = stamp(signal["signal_formed_at"])
        verified = []
        for tick in row["path"]:
            event, _ = evidence_clock(tick, now)
            require(positive(tick.get("price_hkd")), "invalid trade path price")
            if signal_at < event and at(session, "09:30:00") <= event <= at(session, "16:10:00"):
                verified.append(tick)
        if verified:
            times = [stamp(tick["event_at"]) for tick in verified]
            require(times == sorted(times), "trade path must be ordered by exchange event time")
        if (row.get("path_complete") is True and verified and verified[0].get("segment") == "CTS_OPEN"
                and verified[-1].get("segment") == "FINAL_CLOSE"):
            prices = [tick["price_hkd"] for tick in verified]
            outcome.update(status="MATURED", open_to_high_pct=max(prices) / prices[0] - 1,
                           open_to_close_pct=prices[-1] / prices[0] - 1)
        outcome["path"] = verified
        outcomes.append(outcome)
    return {"status": "OUTCOMES_APPENDED", "mode": "WATCH_ONLY", "rows": outcomes}


def run(root, phase, session, raw, sha, now, config, freeze, frozen_input=None, lane="both"):
    require(session >= config["first_session"], "session before the W13 start")
    require(valid_sha(sha), "stage evidence is required")
    receipt = {}
    if frozen_input is not None:
        sha = digest(canonical([sha, frozen_input[0]]).encode())
    books = tuple(book for book in MODEL_PHASES[phase]
                  if lane == "both" or (book == journal.RADAR) == (lane == "radar"))
    require(books, "phase is incompatible with selected lane")
    with_transactions(root, books, phase, session, raw, sha, now, config, freeze, frozen_input, receipt)
    return receipt


def with_transactions(root, books, phase, session, raw, sha, now, config, freeze, frozen_input, receipt):
    with journal.stage_transaction(root, books) as connections:
        observed = now() if callable(now) else now
        require(observed.utcoffset() is not None, "stage wall clock requires an explicit zone")
        for book, db in connections.items():
            metadata = db.metadata()
            require(metadata is not None and digest_marker(metadata[0], freeze, book),
                    "book freeze or identity mismatch")
            event_key = phase
            existing = journal.event(db, session, event_key)
            if phase == "radar-outcome" and existing and existing[0] != sha:
                event_key = f"{phase}:{sha}"
                existing = journal.event(db, session, event_key)
            if existing:
                require(existing[0] == sha, "conflicting stage input for immutable event")
                receipt[book] = "NOOP_ALREADY_RECORDED"
                continue
            if phase == "night":
                output = scan_night(db, book, session, raw, observed, config)
            elif phase == "auction":
                output = scan_auction(db, book, session, raw, observed, config, frozen_input)
            elif phase == "radar-outcome":
                output = scan_outcomes(db, session, raw, observed)
            else:
                output = scan_model(db, book, phase, session, raw, observed, config)
            journal.add(db, session, event_key, observed, sha, output)
            receipt[book] = output["status"]


def digest_marker(value, freeze, book):
    metadata = json.loads(value)
    return metadata["freeze_sha256"] == freeze and metadata["ledger_id"] == book
