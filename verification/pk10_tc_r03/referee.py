"""Pure in-memory PK10 execution referee. Inputs must be supplied synthetic rows."""

from datetime import date
from decimal import Decimal
from math import isfinite


CONTRACT_ID = "PK10_EXECUTION_REFEREE_V1_0"
CUTOFF = date(2024, 12, 31)
HORIZONS = (3, 4, 5)
COSTS_BPS = (0, 40, 60)
FIVE_SLOT_DENOMINATOR = 5
EXECUTION_ENTRYPOINTS = {
    "member_labels": "adjudicate_members",
    "five_slot_stage": "adjudicate",
    "member_width": "arbitrary nonempty distinct symbols",
    "stage_width": FIVE_SLOT_DENOMINATOR,
}


class ContractError(ValueError):
    """Raised when the supplied synthetic contract inputs are malformed."""


def _as_date(value):
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise ContractError("session labels must be ISO dates or date objects")


def _positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and value > 0


def _known_entry_block(bar):
    status = bar.get("status")
    reason = bar.get("reason")
    return bar.get("verified") is True and status == "KNOWN_UNFILLABLE" and reason in {
        "SUSPENDED", "DELISTED", "ONE_PRICE_LIMIT_UP"
    }


def _known_exit_block(bar):
    status = bar.get("status")
    reason = bar.get("reason")
    return bar.get("verified") is True and status == "KNOWN_UNFILLABLE" and reason in {
        "SUSPENDED", "ONE_PRICE_LIMIT_DOWN"
    }


def _index_tape(exchange_sessions, tape):
    """Index only date keys through cutoff without reading any quote values."""
    sessions = []
    for raw_session in exchange_sessions:
        session = _as_date(raw_session)
        if session <= CUTOFF:
            sessions.append(session)
    if sessions != sorted(set(sessions)):
        raise ContractError("exchange sessions must be unique and increasing")

    bounded_tape = {}
    for symbol, rows_by_session in tape.items():
        if not hasattr(rows_by_session, "keys"):
            raise ContractError("tape must map session labels to bars")
        by_date = {}
        for raw_session in rows_by_session.keys():
            session = _as_date(raw_session)
            if session <= CUTOFF:
                if session in by_date:
                    raise ContractError(f"duplicate synthetic session for {symbol}")
                by_date[session] = raw_session
        bounded_tape[symbol] = (rows_by_session, by_date)
    return sessions, bounded_tape


def _bar_for(tape_index, session):
    if session is None or tape_index is None:
        return None
    rows_by_session, by_date = tape_index
    raw_session = by_date.get(session)
    return rows_by_session[raw_session] if raw_session is not None else None


def _entry_status(ticket, bar):
    if ticket is not None and ticket.get("verified") is True and ticket.get("status") == "KNOWN_UNFILLABLE" and ticket.get("reason") in {
        "ONE_PRICE_LIMIT_UP", "SUSPENDED", "DELISTED"
    }:
        return "KNOWN_UNFILLABLE", ticket.get("reason")
    if not isinstance(bar, dict):
        return "DATA_MISSING", "D1_BAR_MISSING"
    if not all(_positive(bar.get(key)) for key in ("O", "LimitUp", "volume")):
        return "DATA_MISSING", "D1_PRICE_OR_VOLUME_MISSING"
    if _known_entry_block(ticket or {}):
        return "KNOWN_UNFILLABLE", ticket.get("reason")
    if ticket is None or ticket.get("status") != "FILLABLE_OPEN" or ticket.get("verified") is not True:
        return "UNKNOWN_TICKET", "NO_VERIFIED_OPEN_TICKET"
    if bar["O"] >= bar["LimitUp"]:
        if bar.get("one_price_limit_up") is True:
            return "KNOWN_UNFILLABLE", "ONE_PRICE_LIMIT_UP"
        return "UNKNOWN_TICKET", "OPEN_AT_LIMIT_FILL_UNVERIFIED"
    return "FILLABLE_OPEN", None


def _exit_price(symbol, sessions, tape_index, entry_index, horizon):
    target_index = entry_index + horizon
    for index in range(target_index, len(sessions)):
        session = sessions[index]
        bar = _bar_for(tape_index, session)
        if bar is None:
            return {"status": "DATA_MISSING", "reason": "EXIT_BAR_MISSING", "session": session.isoformat()}
        ticket = bar.get("exit_ticket")
        if _known_exit_block(ticket or {}):
            continue
        if not _positive(bar.get("O")):
            return {"status": "DATA_MISSING", "reason": "EXIT_OPEN_MISSING", "session": session.isoformat()}
        if ticket is None or ticket.get("verified") is not True:
            return {"status": "UNKNOWN_TICKET", "reason": "NO_VERIFIED_EXIT_TICKET", "session": session.isoformat()}
        if ticket.get("status") != "FILLABLE_OPEN":
            return {"status": "UNKNOWN_TICKET", "reason": "EXIT_SELLABILITY_UNVERIFIED", "session": session.isoformat()}
        return {
            "status": "FILLABLE_OPEN",
            "reason": None,
            "session": session.isoformat(),
            "price": bar["O"],
            "H_actual": index - entry_index,
            "exit_delay_days": index - target_index,
        }
    return {"status": "NOT_MATURED", "reason": "NO_EXIT_SESSION_THROUGH_CUTOFF", "session": None}


def adjudicate_members(exchange_sessions, tape, slate, signal_date):
    """Apply the shared execution labels to an actual membership set of any width."""
    signal = _as_date(signal_date)
    if signal > CUTOFF:
        raise ContractError("signal date exceeds the frozen development cutoff")
    if not slate:
        raise ContractError("execution membership cannot be empty")
    if len({row.get("symbol") for row in slate}) != len(slate):
        raise ContractError("slate symbols must be distinct")

    sessions, bounded_tape = _index_tape(exchange_sessions, tape)
    if signal not in sessions:
        raise ContractError("signal date is absent from the bounded exchange calendar")
    signal_index = sessions.index(signal)
    rows = []
    for seat in slate:
        symbol = seat["symbol"]
        entry_index = signal_index + 1
        entry_session = sessions[entry_index] if entry_index < len(sessions) else None
        tape_index = bounded_tape.get(symbol)
        entry_bar = _bar_for(tape_index, entry_session)
        ticket = entry_bar.get("entry_ticket") if isinstance(entry_bar, dict) else None
        if entry_session is None:
            entry_status, entry_reason = None, "NO_D1_SESSION_THROUGH_CUTOFF"
            label_entry_status = "NOT_MATURED"
        else:
            entry_status, entry_reason = _entry_status(ticket, entry_bar)
            label_entry_status = entry_status
        row = {
            "rank": seat["rank"],
            "symbol": symbol,
                "entry_ticket_status": entry_status,
                "status": label_entry_status,
            "entry_reason": entry_reason,
            "entry_session": entry_session.isoformat() if entry_session else None,
            "entry_price": entry_bar.get("O") if entry_status == "FILLABLE_OPEN" else None,
            "substitution_symbol": None,
            "horizons": {},
        }
        for horizon in HORIZONS:
            label = {
                "status": label_entry_status,
                "H_target": horizon,
                "H_actual": None,
                "exit_delay_days": None,
                "gross_return": None,
                "net_return": {str(cost): None for cost in COSTS_BPS},
                "hit": {str(cost): False if entry_status == "KNOWN_UNFILLABLE" else None for cost in COSTS_BPS},
                "counts_in_evaluable_denominator": entry_status == "KNOWN_UNFILLABLE",
            }
            if entry_status == "FILLABLE_OPEN":
                exit_result = _exit_price(symbol, sessions, tape_index, entry_index, horizon)
                label.update(exit_result)
                label["counts_in_evaluable_denominator"] = exit_result["status"] == "FILLABLE_OPEN"
                if exit_result["status"] == "FILLABLE_OPEN":
                    gross_decimal = Decimal(str(exit_result["price"])) / Decimal(str(entry_bar["O"])) - Decimal(1)
                    label["gross_return"] = float(gross_decimal)
                    net_decimals = {cost: gross_decimal - Decimal(cost) / Decimal(10000) for cost in COSTS_BPS}
                    label["net_return"] = {str(cost): float(net_decimals[cost]) for cost in COSTS_BPS}
                    label["hit"] = {str(cost): net_decimals[cost] > 0 for cost in COSTS_BPS}
            elif entry_status == "NOT_MATURED":
                label["counts_in_evaluable_denominator"] = False
            row["horizons"][str(horizon)] = label
        rows.append(row)
    return {
        "contract_id": CONTRACT_ID,
        "signal_date": signal.isoformat(),
        "denominator_slots": len(slate),
        "delayed_entry_allowed": False,
        "max_wait_trading_days": 0,
        "allow_substitution": False,
        "rows": rows,
    }


def adjudicate(exchange_sessions, tape, slate, signal_date):
    """Apply the shared referee to a validated five-seat PK10 stage slate."""
    if len(slate) != FIVE_SLOT_DENOMINATOR:
        raise ContractError("the frozen PK10 stage denominator requires exactly five ranked seats")
    return adjudicate_members(exchange_sessions, tape, slate, signal_date)


def aggregate_slate(outcomes, horizon=5, cost_bps=40):
    """Keep denominator at five; unresolved and immature seats invalidate the day."""
    if len(outcomes) != FIVE_SLOT_DENOMINATOR:
        raise ContractError("aggregate input must preserve all five seats")
    labels = [row["horizons"][str(horizon)] for row in outcomes]
    if not all(label["counts_in_evaluable_denominator"] for label in labels):
        return {"status": "NOT_EVALUABLE", "denominator": FIVE_SLOT_DENOMINATOR, "hits": None, "hit_rate": None}
    hits = sum(bool(label["hit"][str(cost_bps)]) for label in labels)
    return {"status": "EVALUABLE", "denominator": FIVE_SLOT_DENOMINATOR, "hits": hits, "hit_rate": hits / FIVE_SLOT_DENOMINATOR}


def attach_pool_quality(common_pool, slate, missing_by_symbol, affected_tier="COMMON_POOL"):
    """Attach quality evidence without changing or re-running the selected slate."""
    if not common_pool:
        raise ContractError("common pool cannot be empty")
    ledger = []
    for symbol in common_pool:
        missing = list(missing_by_symbol.get(symbol, ()))
        ledger.append({
            "symbol": symbol,
            "data_quality_status": "MISSING_REQUIRED_FIELDS" if missing else "CLEAN",
            "missing_fields": missing,
            "affected_tier": affected_tier if missing else None,
            "exclusion_reason": "MISSING_REQUIRED_FIELDS:" + ",".join(missing) if missing else None,
        })
    missing_count = sum(bool(row["missing_fields"]) for row in ledger)
    if len(slate) != FIVE_SLOT_DENOMINATOR:
        status = "SHORT_SLATE"
    else:
        status = "FULL_5_WITH_POOL_MISSING" if missing_count else "FULL_5_CLEAN"
    return {
        "pool_completeness_status": status,
        "pool_missing_count": missing_count,
        "common_pool_size": len(common_pool),
        "pool_missing_rate": missing_count / len(common_pool),
        "slate_size": len(slate),
        "slate_shortfall": max(0, FIVE_SLOT_DENOMINATOR - len(slate)),
        "slate_shortfall_rate": max(0, FIVE_SLOT_DENOMINATOR - len(slate)) / FIVE_SLOT_DENOMINATOR,
        "data_quality_ledger": ledger,
    }


def base_act117_ref(m1_tow, m2_short_fip):
    """Build the daily equal-weight union after de-duplicating symbols."""
    members = sorted(set(m1_tow) | set(m2_short_fip))
    if not members:
        return {"symbols": [], "weights": {}}
    weight = 1 / len(members)
    return {"symbols": members, "weights": {symbol: weight for symbol in members}}


def strict_common_dates(evaluable_dates):
    """Return the three-way strict evaluable-date intersection."""
    required = ("PK_TC_V1_STAGE", "BASE_UNIVERSE_EW", "BASE_ACT117_REF")
    return sorted(set.intersection(*(set(evaluable_dates.get(key, ())) for key in required)))


def equal_weight_return(symbols, returns_by_symbol):
    """Calculate an equal-weight return from the already adjudicated symbol rows."""
    unique = sorted(set(symbols))
    if not unique or any(symbol not in returns_by_symbol for symbol in unique):
        raise ContractError("equal-weight aggregation requires nonempty symbols with adjudicated returns")
    return sum(returns_by_symbol[symbol] for symbol in unique) / len(unique)


def summarize_group(symbols, adjudicated_by_symbol, horizon=5, cost_bps=40):
    """Aggregate the common-referee positive-net hit metric with a fixed member set."""
    unique = sorted(set(symbols))
    if not unique:
        raise ContractError("group cannot be empty")
    labels = [adjudicated_by_symbol.get(symbol, {}).get("horizons", {}).get(str(horizon)) for symbol in unique]
    if any(label is None or not label["counts_in_evaluable_denominator"] for label in labels):
        return {"status": "NOT_EVALUABLE", "denominator": len(unique), "hits": None, "hit_rate": None}
    hits = sum(bool(label["hit"][str(cost_bps)]) for label in labels)
    return {"status": "EVALUABLE", "denominator": len(unique), "hits": hits, "hit_rate": hits / len(unique)}


def comparison_contract(group_summaries):
    evaluable_dates = {
        group: [day for day, summary in summary_by_date.items() if summary["status"] == "EVALUABLE"]
        for group, summary_by_date in group_summaries.items()
    }
    return {
        "formal_family": [
            "PK_TC_V1_STAGE_vs_BASE_UNIVERSE_EW",
            "PK_TC_V1_STAGE_vs_BASE_ACT117_REF",
        ],
        "paired_dates": strict_common_dates(evaluable_dates),
        "bootstrap": {"B": 9999, "CI": 0.95, "block_sessions": 20, "status": "NOT_RUN_SYNTHETIC_CONTRACT_ONLY"},
    }


REFERENCE_AGGREGATION = {
    "name": "BASE_ACT117_REF",
    "members": ["M1_TOW", "M2_SHORT_FIP"],
    "daily_aggregation": "equal-weight union after symbol deduplication",
    "same_execution_referee": True,
    "independent_branch_metrics": True,
}

COMPARISON_FAMILY = {
    "formal_family": [
        "PK_TC_V1_STAGE_vs_BASE_UNIVERSE_EW",
        "PK_TC_V1_STAGE_vs_BASE_ACT117_REF",
    ],
    "paired_dates": "strict intersection of all three groups' valid evaluable days",
    "bootstrap": {"B": 9999, "CI": 0.95, "block_sessions": 20, "calendar_basis": "original exchange sessions"},
}
