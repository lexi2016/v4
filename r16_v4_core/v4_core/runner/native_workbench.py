"""Materialize a research-only daily workbench from pinned same-session inputs."""

from contextlib import ExitStack
from dataclasses import asdict
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from v4_core.config import assert_disk_space
from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.contracts.workbench import (
    APPROVED_FORMULA_SHA256, FORMULA_LABELS, HK_DAILY_ROLE, HK_DAILY_SLOT,
    HK_HISTORY_BASIS, HK_TENCENT_HISTORY_BASIS, HK_TENCENT_NO_ADJUSTMENT_BASIS, KIND, ROLE, SAFETY_FLAGS, SLOT,
)
from v4_core.contracts.workflows import SHA256, ZONE, aware_timestamp, safe_record, timestamp
from v4_core.publications import NativePublications, read_json_file
from v4_core.qfq.engine import ex_rights_reference_close
from v4_core.read_models.perfect_pattern import ROOT_SUFFIX as PERFECT_PATTERN_ROOT
from v4_core.runner.a_daily_verified_backfill import BACKFILL_ROLE, require_trusted_backfill_pin
from v4_core.runner.native_capture import _read_local, bounded_error_reason
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.state import ConcurrentHistoryChange, file_identity, json_bytes, publish_json, writer_lease
from v4_core.runner.workbench_authority import (
    ASSETS, FORMULA_ASSET, HistoricalNonpositivePrices, MANAGED_SCHEMA, OFFICIAL_CLOSE_RANK_BASIS,
    _path as authority_prefix_path,
    compute_original_marks, formula_engine, project_original_marks, read_authority_manifest,
    read_authority_prefix, stock_detail_members, validate_authority_rosters,
)
from v4_core.runner.workbench_chart_cache import chart_recipe_sha, read_chart_cache, save_chart_cache, value_sha
from v4_core.workbench_chart_parallel import (
    FORMULA_WORKER_FAILURES, exact_formula_tail, formula_worker_capacity, formula_workers,
)
from v4_core.runner.workbench_original_chart import (
    ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256,
    admit_original_d35c, chart_checkpoint_path, chart_coverage, chart_universe, drawable_chart_lines, read_chart_checkpoint,
    valid_original_item,
)
from v4_core.strategies.workbench_score import score_symbol_from_bars

INPUT_SCHEMA = "v4.native_workbench_session_input.v1"
HK_INPUT_SCHEMA = "v4.native_workbench_hk_history_input.v1"
HK_INPUT_SCHEMA_V2 = "v4.native_workbench_hk_history_input.v2"
_SYMBOL = re.compile(r"\d{6}\.(SH|SZ|BJ)")
_HK_SYMBOL = re.compile(r"\d{5}\.HK")
_CJK = re.compile(r"[\u3400-\u9fff]")
_GROUP_STATES = frozenset({"TRUE", "FALSE", "UNKNOWN"})
_REQUIRED_SOURCES = frozenset({"selector_close", "security_master"})


def _number(value, *, positive=False):
    if type(value) not in (int, float) or not math.isfinite(value) or (value <= 0 if positive else value < 0):
        raise ValueError("WORKBENCH_NUMERIC_EVIDENCE_INVALID")
    return value


def _code(value):
    if not isinstance(value, str) or not _SYMBOL.fullmatch(value):
        raise ValueError("WORKBENCH_SYMBOL_INVALID")
    return value


def _validated_source_refs(source_refs):
    if not isinstance(source_refs, dict) or not _REQUIRED_SOURCES <= source_refs.keys():
        raise ValueError("WORKBENCH_SOURCE_REFS_MISSING")
    for ref in source_refs.values():
        if (not isinstance(ref, dict) or not SHA256.fullmatch(str(ref.get("sha256", "")))
                or not isinstance(ref.get("provenance"), str) or not ref["provenance"].strip()):
            raise ValueError("WORKBENCH_SOURCE_REF_UNBOUND")
    return source_refs


def _validated_history(symbol, rows, session_row, day):
    if not isinstance(rows, list) or not rows or len(rows) > 2048:
        raise ValueError(f"WORKBENCH_HISTORY_UNBOUND:{symbol}")
    bars = []
    for row in rows:
        row_date = trade_date(row["trade_date"])
        if row_date > day or bars and row_date <= bars[-1]["trade_date"]:
            raise ValueError(f"WORKBENCH_HISTORY_DATE_INVALID:{symbol}")
        prices = {field: _number(row[field], positive=True) for field in ("open", "high", "low", "close")}
        if not (prices["low"] <= min(prices["open"], prices["close"])
                <= max(prices["open"], prices["close"]) <= prices["high"]):
            raise ValueError(f"WORKBENCH_HISTORY_OHLC_INVALID:{symbol}")
        bars.append({"trade_date": row_date, **prices, "volume": _number(row["volume"]),
                     "amount_cny": _number(row["amount_cny"])})
    if bars[-1]["trade_date"] != day or bars[-1]["close"] != session_row["close"]:
        raise ValueError(f"WORKBENCH_HISTORY_END_BAR_UNBOUND:{symbol}")
    return bars


def validate_workbench_source_header(value, day, *, calendar=None, verified_backfill=False):
    if value.get("schema") not in (INPUT_SCHEMA, MANAGED_SCHEMA) or value.get("source_date") != day:
        raise ValueError("WORKBENCH_INPUT_DATE_OR_SCHEMA_UNBOUND")
    if value["schema"] == MANAGED_SCHEMA and calendar is None:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_CALENDAR_UNBOUND")
    observation = trade_date(value["observation_date"])
    if observation <= day or (calendar is not None and observation != calendar.next_session("A", day).date):
        raise ValueError("WORKBENCH_OBSERVATION_DATE_INVALID")
    if calendar is not None:
        session = calendar.session("A", day)
        if session is None or timestamp(value.get("source_timestamp"), day) < session.close_at:
            raise ValueError("A_DAILY_RUNTIME_SOURCE_PRE_CLOSE")
    if value.get("formula_sha256") != APPROVED_FORMULA_SHA256:
        raise ValueError("WORKBENCH_ORIGINAL_FORMULA_SHA_MISMATCH")
    refs = _validated_source_refs(value.get("source_refs"))
    if BACKFILL_ROLE in refs and not verified_backfill:
        raise ValueError("WORKBENCH_VERIFIED_BACKFILL_REQUIRES_EXPLICIT_ENTRY")
    evaluator = refs.get("formula_evaluation")
    if evaluator is not None and (evaluator.get("evaluation_date") != day or any(
        not SHA256.fullmatch(str(evaluator.get(key, "")))
        for key in ("evaluator_sha256", "adjusted_history_sha256", "adjustment_sha256")
    )):
        raise ValueError("WORKBENCH_EVALUATOR_OR_ADJUSTMENT_PROVENANCE_UNBOUND")
    if not isinstance(value.get("rows"), list) or not value["rows"]:
        raise ValueError("WORKBENCH_SESSION_ROWS_UNAVAILABLE")
    if not isinstance(value.get("history", {}), dict):
        raise ValueError("WORKBENCH_HISTORY_INDEX_INVALID")
    return observation, refs


def _canonical_close_quote(symbol, value, selector_sha):
    """Do not conflate exact official rank turnover with canonical chart turnover."""
    if (not isinstance(value, dict) or value.keys() != {"source_selector_sha256", "close", "amount_cny", "reference_pre_close"}
            or value["source_selector_sha256"] != selector_sha):
        raise ValueError(f"WORKBENCH_CANONICAL_CLOSE_QUOTE_UNBOUND:{symbol}")
    price = _number(value["close"], positive=True)
    amount = _number(value["amount_cny"])
    reference = value["reference_pre_close"]
    change = (price / _number(reference, positive=True) - 1) * 100 if reference is not None else None
    return {"symbol": symbol, "price": price, "amount_source": amount, "change_percent_source": change}


def validate_workbench_input(value, day, *, calendar=None, verified_backfill=False):
    observation, refs = validate_workbench_source_header(value, day, calendar=calendar, verified_backfill=verified_backfill)
    evaluator = refs.get("formula_evaluation")
    rank_ref = refs.get("top200_owner")
    if rank_ref is not None and (value["schema"] != MANAGED_SCHEMA or rank_ref.get("source_date") != day
                                 or rank_ref.get("rank_basis") != OFFICIAL_CLOSE_RANK_BASIS):
        raise ValueError("WORKBENCH_OFFICIAL_CLOSE_RANK_SOURCE_UNBOUND")
    session_rows, candidates, quote_rows, names, close_reference = {}, [], [], {}, {}
    for row in value["rows"]:
        symbol = _code(row["symbol"])
        if symbol in session_rows:
            raise ValueError(f"WORKBENCH_DUPLICATE_SYMBOL:{symbol}")
        name = row.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip()):
            raise ValueError(f"WORKBENCH_SECURITY_NAME_INVALID:{symbol}")
        if name and _CJK.search(name):
            names[symbol] = name
        close = _number(row["close"], positive=True)
        amount = _number(row["amount_cny"])
        states = row.get("group_states", {key: "UNKNOWN" for key in FORMULA_LABELS})
        if (not isinstance(states, dict) or states.keys() != FORMULA_LABELS.keys()
                or any(state not in _GROUP_STATES for state in states.values())):
            raise ValueError(f"WORKBENCH_FORMULA_ROW_INVALID:{symbol}")
        if any(state != "UNKNOWN" for state in states.values()) and "formula_evaluation" not in refs:
            raise ValueError(f"WORKBENCH_FORMULA_EVIDENCE_UNBOUND:{symbol}")
        rank_eligible = row.get("official_close_rank_eligible") if rank_ref else True
        if type(rank_eligible) is not bool:
            raise ValueError(f"WORKBENCH_OFFICIAL_CLOSE_RANK_ELIGIBILITY_UNKNOWN:{symbol}")
        reference = row.get("reference_pre_close")
        if rank_ref and rank_eligible and reference is None:
            raise ValueError(f"WORKBENCH_OFFICIAL_CLOSE_RANK_REFERENCE_MISSING:{symbol}")
        if reference is None and all(k in row for k in ("prior_close", "prior_factor", "target_factor")):
            reference = ex_rights_reference_close(row["prior_close"], row["prior_factor"], row["target_factor"])
        change = None
        if reference is not None:
            reference = _number(reference, positive=True)
            candidate_change = (close / reference - 1) * 100
            if math.isfinite(candidate_change):
                change = candidate_change
                if rank_eligible:
                    quote_rows.append({"symbol": symbol, "name": name or symbol, "close": close, "amount_cny": amount,
                                       "change_pct": change, "reference_pre_close": reference})
        chart_quote = row.get("canonical_close_quote") if rank_ref else None
        if chart_quote is not None:
            close_reference[symbol] = _canonical_close_quote(symbol, chart_quote, refs["selector_close"]["sha256"])
        elif not rank_ref:
            close_reference[symbol] = {"symbol": symbol, "price": close, "amount_source": amount,
                                       "change_percent_source": change}
        if "TRUE" in states.values():
            visible = close_reference.get(symbol, {})
            candidates.append({"symbol": symbol, "enriched_display_name": name or symbol,
                               "group_states": states, "eligible_candidate": True,
                               "source_close": visible.get("price"), "amount_cny": visible.get("amount_source")})
        session_rows[symbol] = {"close": close, "amount_cny": amount, "group_states": states}

    counts = {group: sum(row["group_states"][group] == "TRUE" for row in candidates) for group in FORMULA_LABELS}
    declared = (evaluator or {}).get("group_counts")
    if declared is not None:
        if not isinstance(declared, dict) or declared.keys() != counts.keys():
            raise ValueError("WORKBENCH_FORMULA_GROUP_COUNT_UNBOUND")
        for group, count in declared.items():
            if count is None and value["schema"] == MANAGED_SCHEMA:
                if any(row["group_states"][group] != "UNKNOWN" for row in session_rows.values()):
                    raise ValueError(f"WORKBENCH_UNKNOWN_FORMULA_GROUP_ROW_CONFLICT:{group}")
            elif type(count) is not int or count != counts[group]:
                raise ValueError("WORKBENCH_FORMULA_GROUP_COUNT_UNBOUND")
    # An empty result requires both an attested zero and an evaluated row.
    ready_groups = {
        group for group, count in counts.items()
        if count > 0 or (declared is not None and declared[group] == 0
                         and any(row["group_states"][group] == "FALSE" for row in session_rows.values()))
    }
    nominal_count = len(session_rows)
    if rank_ref:
        counts_source = {field: rank_ref.get(field) for field in ("directory_count", "missing_quote_count", "eligible_count")}
        if (any(type(count) is not int or count < 0 for count in counts_source.values())
                or counts_source["directory_count"] != nominal_count + counts_source["missing_quote_count"]
                or counts_source["eligible_count"] != len(quote_rows)):
            raise ValueError("WORKBENCH_OFFICIAL_CLOSE_RANK_COUNTS_UNBOUND")
        nominal_count = counts_source["directory_count"]
    if len(quote_rows) < 200:
        raise ValueError("WORKBENCH_FULL_TOP200_UNAVAILABLE")
    if rank_ref:
        quote_rows.sort(key=lambda row: (-row["change_pct"], row["symbol"]))
    else:
        quote_rows.sort(key=lambda row: (-row["change_pct"], -row["amount_cny"], row["symbol"]))
    candidates.sort(key=lambda row: row["symbol"])
    top200 = [{"rank": rank, "daily_gain_rank_eligibility": True, "source_date": day, **row}
              for rank, row in enumerate(quote_rows[:200], 1)]
    histories, history_gaps = {}, {}
    for symbol, bars in value.get("history", {}).items():
        try:
            _code(symbol)
        except ValueError:
            key_sha = sha256(json_bytes(symbol)).hexdigest()
            history_gaps[symbol] = f"WORKBENCH_HISTORY_SYMBOL_INVALID:{key_sha}"
            continue
        if symbol not in session_rows:
            history_gaps[symbol] = f"WORKBENCH_HISTORY_SESSION_SYMBOL_UNBOUND:{symbol}"
            continue
        try:
            histories[symbol] = _validated_history(symbol, bars, session_rows[symbol], day)
        except (KeyError, OverflowError, TypeError, ValueError) as exc:
            reason = str(exc)
            history_gaps[symbol] = (
                reason if reason.startswith("WORKBENCH_HISTORY_") and reason.endswith(f":{symbol}")
                else f"WORKBENCH_HISTORY_BAR_INVALID:{symbol}"
            )
    return (observation, refs, candidates, counts, ready_groups, top200, names, histories,
            nominal_count, len(quote_rows), close_reference, history_gaps)


class HistoryDependencyMoved(ValueError):
    """A single stock checkpoint continued changing across the bounded retry."""


def _materialize_stock_checkpoint(root, day, symbol, rows, source_sha, lease, *, display=False, original=None,
                                  authority_prefix=None):
    path = root.parent / chart_checkpoint_path(day, symbol, source_sha, display=display)
    if path.resolve() != path:
        raise ValueError(f"WORKBENCH_HISTORY_CHECKPOINT_SCOPE_INVALID:{symbol}")
    value = {"schema": "v4.native_workbench_stock_history.v1", "source_date": day, "symbol": symbol,
             "source_input_sha256": source_sha, "rows": rows, **SAFETY_FLAGS}
    if original is not None:
        value["original_d35c"] = original
    if authority_prefix is not None:
        value["authority_prefix"] = authority_prefix
    expected_bytes = json_bytes(value)
    status = "CREATED"
    for recovery_attempt in range(2):
        before = file_identity(path)
        try:
            current = path.read_bytes() if before is not None else None
        except FileNotFoundError:
            current = None
        if before != file_identity(path):
            status = "REBUILT"
            continue
        if current == expected_bytes and status != "REBUILT":
            return "REUSED", sha256(expected_bytes).hexdigest()
        if before is not None:
            status = "REBUILT"
        try:
            publish_json(path, value, lease=lease, expected=before)
        except ConcurrentHistoryChange:
            status = "REBUILT"
            continue
        return status, sha256(expected_bytes).hexdigest()
    raise HistoryDependencyMoved(f"HISTORY_CHECKPOINT_DEPENDENCY_MOVED:{symbol}")


def _score_history(day, symbol, history, history_sha):
    if len(history) < 120:
        return None
    bars = []
    for index, bar in enumerate(history):
        previous = history[index - 1]["close"] if index else None
        bars.append({**bar, "pre_close": previous,
                     "pct_chg": (bar["close"] / previous - 1) * 100 if previous is not None else None})
    score = score_symbol_from_bars(day, symbol, "NATIVE_WORKBENCH", bars)
    detail = json.loads(score.get("detail_json", "{}"))
    if not detail.get("hold_score"):
        return None
    return {"trade_date": day.replace("-", ""), "symbol": symbol, "hold_score": detail["hold_score"],
            "kb": detail["kb"], "action": detail["kb_action"], "n_structure": detail["n_structure"],
            "cache_identity": {"rules": detail["rule_contract_sha256"], "history_sha256": history_sha,
                               "input_prefix_sha256": detail["input_prefix_sha256"], "input_rows": detail["input_rows"]}}


def _five_score_ready(score):
    hold = score["hold_score"]
    value = hold.get("kb_hold_score")
    return hold.get("kb_hold_score_status") == "COMPLETE" and type(value) is int and 0 <= value <= 5


def _display_readiness(coverage, prices, histories, outcomes, marks, scores, *, managed=False,
                       gap_reasons=None):
    required = {symbol for symbol, groups in coverage["symbols"].items()
                if groups != ["perfect_pattern"]}
    chart_states = marks["chart_states"] if marks else {}
    daily_k = outcomes.keys() & histories.keys()
    if managed:
        daily_k = {symbol for symbol in daily_k if len(histories[symbol]) >= 120}
    available = {
        "source_close": {symbol for symbol, quote in prices.items() if quote["change_percent_source"] is not None},
        "daily_k": daily_k,
        "original_d35c": {symbol for symbol, state in chart_states.items()
                          if (state == "READY" or (managed and state == "PARTIAL_WITH_UNKNOWN"))
                          and symbol in (daily_k if managed else outcomes)},
        "five_score": scores.keys(),
    }
    complete = required.intersection(*available.values())
    minimum = min(3, len(required))
    if managed:
        snapshot_quotes = required & prices.keys()
        if not snapshot_quotes:
            raise ValueError("WORKBENCH_MANAGED_DAY_REAL_CLOSE_QUOTES_UNAVAILABLE")
    else:
        absent = [name for name, present in available.items() if not required & present]
        if absent:
            raise ValueError("WORKBENCH_REQUIRED_DISPLAY_ARTIFACTS_UNAVAILABLE:" + ",".join(absent))
        if len(complete) < max(minimum, len(required) - 1):
            raise ValueError(f"WORKBENCH_DISPLAY_COVERAGE_BELOW_MINIMUM:{len(complete)}/{len(required)}")
    representatives = {}
    for group in (*FORMULA_LABELS, "top200", "perfect_pattern"):
        eligible = [symbol for symbol, groups in coverage["symbols"].items()
                    if group in groups and all(symbol in present for present in available.values())]
        if eligible:
            representatives[group] = min(eligible)
    canaries = dict.fromkeys([*representatives.values(), *sorted(complete)[:minimum]])
    pending = {symbol: [name for name, present in available.items() if symbol not in present]
               for symbol in sorted(coverage["symbols"])}
    pending = {symbol: parts for symbol, parts in pending.items() if parts}
    result = {"status": "PARTIAL" if pending else "READY", "required_count": len(required),
              "complete_count": len(complete), "counts": {name: len(required & present) for name, present in available.items()},
              "missing_by_symbol": pending, "canary_symbols": list(canaries), "canaries_by_group": representatives}
    if managed:
        reasons = gap_reasons or {}
        result.update(snapshot_status="READY", snapshot_quote_count=len(snapshot_quotes), reasons_by_symbol={
            symbol: {artifact: reasons.get(symbol, {}).get(artifact, "WORKBENCH_BOUND_ARTIFACT_UNAVAILABLE")
                     for artifact in artifacts}
            for symbol, artifacts in pending.items()
        })
    return result


def _matches_close(last, quote):
    return bool(quote and (last["close"], last["amount_cny"]) == (quote["price"], quote["amount_source"]))


def _read_cached_chart(cfg, day, symbol, cache, quote):
    if cache is None:
        return None
    try:
        stored = read_chart_checkpoint(cfg.data_dir, day, symbol, cache["checkpoint_source_sha256"],
                                      cache["checkpoint_sha256"], display=True)
        marks = stored["original_d35c"]
        if (stored.get("authority_prefix") == cache["receipt"]
                and all(stored.get(key) is expected for key, expected in SAFETY_FLAGS.items())
                and _matches_close(stored["rows"][-1], quote)
                and marks["source_sha256"] == cache["receipt"]["prefix_sha256"]
                and valid_original_item(marks, stored["rows"])
                and drawable_chart_lines(marks["lines"])):
            return stored
    except (OSError, ValueError, IndexError, TypeError, KeyError):
        pass
    return None


def _managed_chart_inputs(cfg, day, symbol, authority, quote, cache, stored):
    generation, input_sha = authority["generation"], authority["input_sha256"]
    member = authority["members"].get(symbol)
    if stored is not None and member is not None and (
            cache["generation"], cache["input_sha256"], cache["receipt"]) == (generation, input_sha, member):
        # Confirm the signed bytes are still present and intact before bypassing
        # parsing, even when a release reruns the same input generation.
        digest = member["sha256"]
        _read_local(cfg.data_dir, authority_prefix_path(day, generation, digest), digest)
        return None, stored["rows"], member, cache["view_sha256"], True
    try:
        inputs, full, receipt = read_authority_prefix(cfg.data_dir, day, authority, symbol)
    except HistoricalNonpositivePrices as problem:
        if not _matches_close(problem.closing_bar, quote):
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_CLOSE_MISMATCH") from problem
        raise
    if not _matches_close(full[-1], quote):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_CLOSE_MISMATCH")
    view_sha = value_sha(full)
    reuse = (stored is not None and cache["receipt"]["prefix_sha256"] == receipt["prefix_sha256"]
             and cache["view_sha256"] == view_sha)
    return inputs, full, receipt, view_sha, reuse


def _materialize_authority_symbols(cfg, day, source_sha, authority, symbols, quotes, checkpoint_root, lease):
    """Validate bounded inputs in the owner and dispatch only pure formula math."""
    engine = formula_engine()
    recipe = chart_recipe_sha()
    checkpoint_data = checkpoint_root.parent
    histories, outcomes, scores, accepted, states, gaps = {}, {}, {}, {}, {}, {}
    roster = sorted(symbols)
    capacity = formula_worker_capacity(len(roster))
    renderer = None
    parallel = capacity > 1
    stock_errors = (OSError, ValueError, TypeError, KeyError, OverflowError, HistoryDependencyMoved)

    with ExitStack() as worker_scope:
        for start in range(0, len(roster), capacity):
            pending = []
            for symbol in roster[start:start + capacity]:
                try:
                    quote = quotes.get(symbol)
                    cache = read_chart_cache(checkpoint_data, day, symbol, recipe)
                    stored = _read_cached_chart(cfg, day, symbol, cache, quote)
                    inputs, full, receipt, view_sha, reuse = _managed_chart_inputs(
                        cfg, day, symbol, authority, quote, cache, stored,
                    )
                    result = None
                    if parallel and not reuse:
                        if renderer is None:
                            renderer = worker_scope.enter_context(formula_workers(
                                capacity, _read_local(ASSETS, "formula_engine.py", ORIGINAL_ENGINE_SHA256,
                                                      suffixes=(".py",)), ORIGINAL_ENGINE_SHA256,
                                _read_local(ASSETS, FORMULA_ASSET, ORIGINAL_FORMULA_SHA256, suffixes=(".txt",)),
                                ORIGINAL_FORMULA_SHA256,
                            ))
                        try:
                            result = renderer.submit(exact_formula_tail, inputs)
                        except FORMULA_WORKER_FAILURES:
                            parallel = False
                    pending.append((symbol, cache, stored, inputs, full, receipt, view_sha, reuse, result))
                except stock_errors as problem:
                    gaps[symbol] = (str(problem) if isinstance(problem, HistoricalNonpositivePrices)
                                    else bounded_error_reason(problem))

            for symbol, cache, stored, inputs, full, receipt, view_sha, reuse, result in pending:
                try:
                    if reuse:
                        marks = stored["original_d35c"]
                    elif result is None:
                        marks = compute_original_marks(engine, inputs, full, receipt)
                    else:
                        try:
                            marks = project_original_marks(result.result(), full, receipt)
                        except FORMULA_WORKER_FAILURES:
                            parallel = False
                            marks = compute_original_marks(engine, inputs, full, receipt)
                    if not drawable_chart_lines(marks["lines"]):
                        raise ValueError("WORKBENCH_D35C_LINES_UNAVAILABLE")
                    current_checkpoint = (reuse and cache["checkpoint_source_sha256"] == source_sha
                                          and stored["authority_prefix"] == receipt)
                    if current_checkpoint:
                        state, digest = "REUSED", cache["checkpoint_sha256"]
                    else:
                        state, digest = _materialize_stock_checkpoint(
                            checkpoint_root, day, symbol, full[-120:], source_sha, lease, display=True, original=marks,
                            authority_prefix=receipt,
                        )
                        stored = read_chart_checkpoint(cfg.data_dir, day, symbol, source_sha, digest, display=True)
                        if stored.get("authority_prefix") != receipt:
                            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_PREFIX_READBACK_INVALID")
                    score = cache["score"] if reuse else _score_history(day, symbol, full, digest)
                    if score is not None and score["cache_identity"]["history_sha256"] != digest:
                        score = {**score, "cache_identity": {**score["cache_identity"], "history_sha256": digest}}
                    if not current_checkpoint or (cache["generation"], cache["input_sha256"]) != (
                            authority["generation"], authority["input_sha256"]):
                        save_chart_cache(checkpoint_data, day, symbol, recipe, {
                            "generation": authority["generation"], "input_sha256": authority["input_sha256"],
                            "receipt": receipt, "view_sha256": view_sha, "score": score,
                            "checkpoint_source_sha256": source_sha, "checkpoint_sha256": digest,
                        }, lease)
                except stock_errors as problem:
                    gaps[symbol] = bounded_error_reason(problem)
                    continue
                histories[symbol], outcomes[symbol] = stored["rows"], (state, digest)
                accepted[symbol], states[symbol] = marks["chart_rows_sha256"], marks["status"]
                if score is not None:
                    scores[symbol] = score
                if receipt["rows"] < 120:
                    gaps[symbol] = "WORKBENCH_QFQ_EXACT_120_WINDOW_TOO_SHORT"
    return histories, outcomes, scores, {"charts": accepted, "chart_states": states}, gaps


def read_workbench_publication_inputs(data_root, day, value, *, calendar=None, verified_backfill=False):
    """Bind all read-only session rows, group rosters and managed authority before writes."""
    validated = validate_workbench_input(value, day, calendar=calendar, verified_backfill=verified_backfill)
    observation, refs, rows, _, ready_groups, top200, _, histories, *_ = validated
    basis = value.get("history_price_basis", "RAW")
    volume_basis = value.get("history_volume_basis", "SHARES")
    if basis != "RAW" and "history" not in refs:
        raise ValueError("WORKBENCH_ADJUSTED_HISTORY_SOURCE_UNBOUND")
    bound_qfq = basis == f"QFQ_ASOF_{day.replace('-', '')}" and volume_basis == "QFQ_EVENT_VOLUME"
    managed = value["schema"] == MANAGED_SCHEMA
    coverage = chart_universe(day, observation, rows, top200, refs, ready_groups,
                              perfect_root=data_root.joinpath(*PERFECT_PATTERN_ROOT) if managed else None)
    if calendar is not None:
        if not ready_groups:
            raise ValueError("WORKBENCH_REQUIRED_FORMULA_GROUPS_UNAVAILABLE")
        if not bound_qfq or (not managed and not histories):
            raise ValueError("WORKBENCH_REQUIRED_DISPLAY_ARTIFACTS_UNAVAILABLE:daily_k")
        if not managed and "original_d35c" not in refs:
            raise ValueError("WORKBENCH_REQUIRED_DISPLAY_ARTIFACTS_UNAVAILABLE:original_d35c")
    authority, authority_groups = None, None
    if managed:
        authority = read_authority_manifest(data_root, day, observation, value)
        authority_groups = validate_authority_rosters(data_root, authority, rows, top200, coverage, refs)
    return validated, coverage, (basis, volume_basis, bound_qfq), authority, authority_groups


def prepare_workbench_product(cfg, day, value, source_sha, *, calendar=None, verified_backfill=False):
    require_capture_config(cfg, day, roles=frozenset({ROLE}))
    if not SHA256.fullmatch(str(source_sha)):
        raise ValueError("WORKBENCH_INPUT_SHA256_INVALID")
    validated, coverage, history_basis, authority, authority_groups = read_workbench_publication_inputs(
        cfg.data_dir, day, value, calendar=calendar, verified_backfill=verified_backfill)
    (observation, refs, rows, counts, ready_groups, top200, names, histories, nominal,
     eligible, close_reference, history_gaps) = validated
    basis, volume_basis, bound_qfq = history_basis
    managed = authority is not None
    automatic = calendar is not None
    symbols = set(coverage["symbols"]) if automatic else {row["symbol"] for row in rows}
    if managed:
        details = stock_detail_members(day, refs, authority)
        if not details <= names.keys() & close_reference.keys():
            raise ValueError("WORKBENCH_EXACT_DETAIL_CLOSE_BINDING_UNAVAILABLE")
        symbols.update(details)
    close_reference = {symbol: close_reference[symbol] for symbol in symbols if symbol in close_reference}
    if automatic:
        histories = {symbol: bars for symbol, bars in histories.items() if symbol in symbols}
        history_gaps = {symbol: reason for symbol, reason in history_gaps.items() if symbol in symbols}
        for symbol in tuple(histories):
            if histories[symbol][-1]["amount_cny"] != close_reference[symbol]["amount_source"]:
                del histories[symbol]
                history_gaps[symbol] = f"WORKBENCH_HISTORY_END_BAR_UNBOUND:{symbol}"
    marks, mark_gaps, original_items = None, [], {}
    if "original_d35c" in refs:
        marks, mark_gaps, original_items = admit_original_d35c(cfg.data_dir, day, refs, histories,
                                                             coverage["symbols"], basis, volume_basis)
    if not managed and automatic:
        for symbol in tuple(original_items):
            if not drawable_chart_lines(original_items[symbol]["lines"]):
                del original_items[symbol], marks["charts"][symbol], marks["chart_states"][symbol]
                mark_gaps.append(f"WORKBENCH_D35C_LINES_UNAVAILABLE:{symbol}")
        if not original_items:
            raise ValueError("WORKBENCH_REQUIRED_DISPLAY_ARTIFACTS_UNAVAILABLE:original_d35c")
    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    checkpoint_root = cfg.data_dir / "workbench_history"
    lock = checkpoint_root / ".r16-writer.lock"
    if checkpoint_root.resolve() != checkpoint_root or lock.resolve() != lock:
        raise ValueError("WORKBENCH_HISTORY_ROOT_ESCAPE")
    outcomes, scores = {}, {}
    verified_histories = {} if automatic else histories
    with writer_lease(checkpoint_root, cfg.logs_dir, f"workbench-history-{day}") as lease:
        if managed:
            verified_histories, outcomes, scores, marks, history_gaps = _materialize_authority_symbols(
                cfg, day, source_sha, authority, symbols, close_reference, checkpoint_root, lease,
            )
        else:
            for symbol, bars in histories.items():
                try:
                    if automatic:
                        state, digest = _materialize_stock_checkpoint(checkpoint_root, day, symbol, bars, source_sha,
                                                                      lease, display=True,
                                                                      original=original_items.get(symbol))
                        stored = read_chart_checkpoint(cfg.data_dir, day, symbol, source_sha, digest, display=True)
                        verified_histories[symbol] = stored["rows"]
                        outcomes[symbol] = state, digest
                    else:
                        outcomes[symbol] = _materialize_stock_checkpoint(checkpoint_root, day, symbol, bars, source_sha, lease)
                except HistoryDependencyMoved as exc:
                    history_gaps[symbol] = str(exc)
                except (OSError, ValueError):
                    history_gaps[symbol] = f"WORKBENCH_HISTORY_CHECKPOINT_IO_UNAVAILABLE:{symbol}"
    group_evidence = {}
    for group in FORMULA_LABELS:
        if group in ready_groups:
            group_evidence[group] = {
                "status": "READY" if counts[group] else "READY_EMPTY", "count": counts[group],
                "source_sha256": refs["formula_evaluation"]["sha256"],
            }
        else:
            group_evidence[group] = {"status": "CANNOT_CONFIRM", "count": None,
                                     "reason": "WORKBENCH_FORMULA_GROUP_EVIDENCE_UNAVAILABLE"}
    if ready_groups == FORMULA_LABELS.keys():
        formula_status = "READY" if any(counts.values()) else "READY_EMPTY"
    elif ready_groups:
        formula_status = "PARTIAL"
    else:
        formula_status = "CANNOT_CONFIRM_NOT_MATERIALIZED"
    group_gaps = (["WORKBENCH_REQUIRED_FORMULA_GROUPS_UNAVAILABLE"]
                  if set(ready_groups) != set(FORMULA_LABELS) else [])
    if not managed and bound_qfq:
        for symbol in outcomes.keys() & symbols:
            if score := _score_history(day, symbol, verified_histories[symbol], outcomes[symbol][1]):
                scores[symbol] = score
    display = None
    if automatic:
        reasons = {symbol: dict.fromkeys(("daily_k", "original_d35c", "five_score"), reason)
                   for symbol, reason in history_gaps.items()} if managed else {}
        if managed:
            for symbol, row in scores.items():
                if not _five_score_ready(row):
                    hold = row["hold_score"]
                    code = hold.get("kb_hold_above_bbi_reason")
                    reasons.setdefault(symbol, {})["five_score"] = (
                        code if code == "BBI_EQUALITY_UNRESOLVED" else "WORKBENCH_FIVE_SCORE_INCOMPLETE")
        scores = {symbol: row for symbol, row in scores.items() if _five_score_ready(row)}
        display = _display_readiness(coverage, close_reference, verified_histories, outcomes, marks, scores,
                                     managed=managed, gap_reasons=reasons)
        if display["status"] == "PARTIAL":
            group_gaps.append("WORKBENCH_DISPLAY_SYMBOLS_UNAVAILABLE")
    if managed and authority_groups["perfect_pattern"]["risk_status"] != "BOUND":
        group_gaps.append("WORKBENCH_PERFECT_PATTERN_RISK_UNAVAILABLE")
    payload = {"schema": "v4.native_workbench_day.v1", "observation_date": observation, "rows": rows,
               "group_counts": counts, "formula_group_status": formula_status, "formula_group_evidence": group_evidence,
               "formula_sha256": APPROVED_FORMULA_SHA256, "top200": top200,
               "d35c_coverage": chart_coverage(coverage, verified_histories, outcomes, marks,
                                                history_gaps=history_gaps if managed else None),
               "security_names": names, "history_sha256": {symbol: digest for symbol, (_, digest) in outcomes.items()},
               "history_price_basis": basis, "history_volume_basis": volume_basis,
               "close_reference": close_reference, "daily_scores": scores,
               "directory_count": nominal, "eligible_count": eligible, "source_refs": refs,
               "status": "PARTIAL" if group_gaps or history_gaps or mark_gaps else "READY",
               "cannot_confirm": group_gaps + ([f"{reason}:{symbol}" for symbol, reason in history_gaps.items()]
                                                 if managed else list(history_gaps.values())) + mark_gaps, **SAFETY_FLAGS}
    if calendar is not None:
        payload["calendar_sha256"] = calendar.sha256
        payload["display_readiness"] = display
    if managed:
        payload["authority_panel"] = {**value["authority_panel"], "historical_fragment_dependencies": 0,
                                      "group_rosters": authority_groups}
    if "perfect_pattern_binding" in coverage:
        payload["perfect_pattern_binding"] = coverage["perfect_pattern_binding"]
    if marks is not None:
        payload["original_d35c"] = {**marks, "charts": {symbol: digest for symbol, digest in marks["charts"].items()
                                                       if symbol in outcomes}}
    return payload, {symbol: state for symbol, (state, _) in outcomes.items()}


def materialize_workbench(cfg, day, source_sha, *, clock=None, calendar=None, verified_backfill_sha=None):
    day = trade_date(day)
    require_capture_config(cfg, day, roles=frozenset({ROLE}))
    if not SHA256.fullmatch(str(source_sha)):
        raise ValueError("WORKBENCH_INPUT_SHA256_INVALID")
    value, observed_sha = read_json_file(cfg.data_dir, Path("native_inputs") / day / "staged" / (source_sha + ".json"))
    if observed_sha != source_sha:
        raise ValueError("WORKBENCH_INPUT_SHA256_MISMATCH")
    now = datetime.now(ZONE) if clock is None else clock
    refs = value.get("source_refs", {})
    if value.get("schema") in {HK_INPUT_SCHEMA, HK_INPUT_SCHEMA_V2}:
        if verified_backfill_sha is not None or BACKFILL_ROLE in refs:
            raise ValueError("WORKBENCH_VERIFIED_A_BACKFILL_SCOPE_INVALID")
        return _materialize_hk_workbench(cfg, day, value, source_sha, now)
    source_close = datetime.fromisoformat(day + "T15:00:00+08:00")
    if now < source_close:
        raise ValueError("WORKBENCH_CLOSE_NOT_YET_AVAILABLE")
    proof = refs.get(BACKFILL_ROLE)
    if proof is not None or verified_backfill_sha is not None:
        if (value.get("schema") != MANAGED_SCHEMA or calendar is None or clock is not None
                or not isinstance(proof, dict) or not isinstance(verified_backfill_sha, str)
                or not SHA256.fullmatch(verified_backfill_sha) or proof.get("sha256") != verified_backfill_sha
                or aware_timestamp(proof.get("observed_at")) > now):
            raise ValueError("WORKBENCH_VERIFIED_A_BACKFILL_SCOPE_INVALID")
        calendar = require_trusted_backfill_pin(day, verified_backfill_sha, calendar=calendar, source_sha=source_sha)
    payload, outcomes = prepare_workbench_product(cfg, day, value, source_sha, calendar=calendar,
                                                  verified_backfill=proof is not None)
    store = NativePublications(cfg.data_dir, cfg.logs_dir)
    with store.transaction():
        if proof is None:
            record = store.publish(day, KIND, SLOT, payload, input_sha256=source_sha,
                                   observed_at=source_close.isoformat(), mode="BACKFILL",
                                   run_id=f"wb-{source_sha[:16]}", executed_at=now.isoformat())
        else:
            record = store._publish_verified_a_workbench_backfill(day, payload, input_sha256=source_sha, calendar=calendar)
        if record["payload"] != payload or record["input_sha256"] != source_sha:
            raise ValueError("WORKBENCH_ACTIVE_PUBLICATION_CONFLICT")
        if proof is not None:
            from v4_core.read_models.workbench_native import verify_staged_display

            candidate = store.read(day, KIND, SLOT, publication_id=record["publication_id"])
            if candidate != record:
                raise ValueError("WORKBENCH_DISPLAY_CANDIDATE_NOT_BOUND")
            verify_staged_display(cfg.data_dir, candidate)
    return {"status": payload["status"], "trade_date": day, "observation_date": payload["observation_date"],
            "group_counts": payload["group_counts"], "top200_count": len(payload["top200"]),
            "publication_id": record["publication_id"], "cannot_confirm": payload["cannot_confirm"],
            "history_checkpoints": outcomes, **SAFETY_FLAGS}


def _hk_checkpoint_rows(item, sessions):
    bars = item.get("bars")
    if not isinstance(bars, list) or not bars or len(bars) > 180:
        raise ValueError("HK_WORKBENCH_HISTORY_ROWS_INVALID")
    dates = [trade_date(bar["trade_date"]) for bar in bars]
    if dates != sorted(set(dates)) or dates[-1] != sessions[-1]:
        raise ValueError("HK_WORKBENCH_HISTORY_SESSION_UNBOUND")
    # Normalize Yahoo factors to the comparison session. Tencent's verified
    # alternate series already supplies comparable prices and stays intact.
    last = bars[-1]
    comparable_series = item["adjustment"] in {HK_TENCENT_HISTORY_BASIS, HK_TENCENT_NO_ADJUSTMENT_BASIS}
    if comparable_series:
        if any(row["adjusted_close"] != row["close"] for row in bars):
            raise ValueError("HK_WORKBENCH_TENCENT_DOUBLE_ADJUSTMENT")
        if abs(_number(item["anchor_close"], positive=True) - _number(last["close"], positive=True)) > 0.005:
            raise ValueError("HK_WORKBENCH_TENCENT_ANCHOR_CLOSE_MISMATCH")
    anchor = _number(last["adjusted_close"], positive=True) / _number(last["close"], positive=True)
    normalized, quarantined = [], {}
    official_dates = set(sessions)
    for row, date in zip(bars, dates, strict=True):
        if date not in official_dates:
            continue
        prices = {field: _number(row[field], positive=True) for field in ("open", "high", "low", "close")}
        if not prices["low"] <= min(prices["open"], prices["close"]) <= max(prices["open"], prices["close"]) <= prices["high"]:
            quarantined[date] = "HK_WORKBENCH_HISTORY_OHLC_INVALID"
            continue
        factor = (_number(row["adjusted_close"], positive=True) / prices["close"]) / anchor
        normalized.append({"trade_date": date, **{field: price * factor for field, price in prices.items()},
                           "volume": _number(row["volume"])})
    if not normalized or normalized[-1]["trade_date"] != sessions[-1]:
        raise ValueError("HK_WORKBENCH_HISTORY_SESSION_UNBOUND")
    return normalized, quarantined


def _hk_source_profile(item, symbol, day):
    if (item.get("data_currency") != "HKD" or not SHA256.fullmatch(str(item.get("source_sha256", "")))
            or not isinstance(item.get("source_url"), str)):
        raise ValueError("HK_WORKBENCH_SOURCE_PROVENANCE_UNBOUND")
    price = item.get("adjustment")
    url = urlsplit(item["source_url"])
    if url.scheme != "https" or url.fragment:
        raise ValueError("HK_WORKBENCH_SOURCE_PROVENANCE_UNBOUND")
    if price == HK_HISTORY_BASIS and url.netloc in {"query1.finance.yahoo.com", "query2.finance.yahoo.com"}:
        return price, "RAW_SHARES"
    if price in {HK_TENCENT_HISTORY_BASIS, HK_TENCENT_NO_ADJUSTMENT_BASIS}:
        param = parse_qs(url.query).get("param", [])
        fields = param[0].split(",") if len(param) == 1 else []
        valid_capture = (url.netloc == "web.ifzq.gtimg.cn" and url.path == "/appstock/app/fqkline/get"
                         and len(fields) == 6 and fields[:2] == ["hk" + symbol[:5], "day"]
                         and trade_date(fields[2]) < day and fields[3] == day
                         and fields[4].isdigit() and 61 <= int(fields[4]) <= 180 and fields[5] == "qfq"
                         and item.get("volume_unit") == "TENCENT_REPORTED_VOLUME")
        valid_series = (item.get("provider_series_key") == "qfqday" if price == HK_TENCENT_HISTORY_BASIS else
                        item.get("provider_series_key") == "day" and item.get("reference_adjustment_invariant") is True
                        and SHA256.fullmatch(str(item.get("reference_adjustment_sha256", ""))))
        if valid_capture and valid_series:
            return price, item["volume_unit"]
    raise ValueError("HK_WORKBENCH_SOURCE_PROVENANCE_UNBOUND")


def build_hk_workbench(cfg, day, source, source_sha, now, *, sealed_calendar: SessionCalendar | None = None,
                       historical_replay: bool = False):
    """Publish HK bars through the same stock checkpoint owner as A-share bars."""
    require_capture_config(cfg, day, roles=frozenset({HK_DAILY_ROLE}))
    sealed_input = source.get("schema") == HK_INPUT_SCHEMA_V2
    if not historical_replay and not sealed_input:
        raise ValueError("HK_WORKBENCH_HISTORICAL_REPLAY_REQUIRED")
    captured = timestamp(source["captured_at"], day)
    now = aware_timestamp(now.isoformat())
    if (not safe_record(source) or source["observation_date"] != day
            or captured > now or now.date().isoformat() != day):
        raise ValueError("HK_WORKBENCH_CAPTURE_TIME_UNBOUND")
    source_date = trade_date(source["source_date"])
    calendar = source["calendar"]
    calendar_ref = source["source_refs"]["calendar"]
    calendar_url = calendar.get("source_url", calendar_ref.get("source_url"))
    sessions = calendar["sessions"]
    if (not SHA256.fullmatch(str(calendar_ref.get("sha256", ""))) or not calendar_ref.get("provenance")
            or calendar["sha256"] != calendar_ref["sha256"] or not isinstance(calendar_url, str)
            or not calendar_url.startswith("https://www.hkex.com.hk/")
            or not isinstance(sessions, list) or not 61 <= len(sessions) <= 180
            or sessions != sorted({trade_date(session) for session in sessions})
            or sessions[-1] != source_date or source_date >= day):
        raise ValueError("HK_WORKBENCH_OFFICIAL_CALENDAR_UNBOUND")
    staged = cfg.data_dir / "native_inputs" / day / "staged"
    signal_date = source_date
    date_context = None
    if sealed_input:
        raw = _read_local(staged, calendar_ref["path"], calendar_ref["sha256"], suffixes=(".json",))
        if sealed_calendar is None:
            sealed_calendar = (SessionCalendar.from_bytes(raw, calendar_ref["sha256"]) if historical_replay
                               else SessionCalendar.from_runtime())
        if not historical_replay:
            sealed_calendar.require_native()
        hk_scope = sealed_calendar.date_context("HK", captured, observation_session=day)
        connect_scope = sealed_calendar.date_context("HK_CONNECT", captured, observation_session=day)
        date_context = {"HK": asdict(hk_scope), "HK_CONNECT": asdict(connect_scope)}
        start = (date.fromisoformat(hk_scope.source_session) - timedelta(days=120)).isoformat()
        if (date_context != source.get("date_context") or source_date != hk_scope.source_session
                or source.get("source_timestamp") != hk_scope.source_close_at
                or calendar_url != sealed_calendar.authority_url("HK", source_date)
                or sessions != sealed_calendar.session_window("HK", start, hk_scope.source_session)
                or raw != sealed_calendar.raw or calendar["sha256"] != sealed_calendar.sha256):
            raise ValueError("HK_WORKBENCH_SEALED_CALENDAR_UNBOUND")
        signal_date = connect_scope.source_session
    else:
        path = calendar_ref.get("path")
        if not path:
            raise ValueError("HK_WORKBENCH_HISTORICAL_CALENDAR_UNPINNED")
        _read_local(staged, path, calendar_ref["sha256"], suffixes=(".pdf",))
    publications = NativePublications(cfg.data_dir, cfg.logs_dir)
    pool = publications.read(day, "pool", "d1")
    pool_group = pool["payload"]["pools"].get("hk_connect_pool", {}) if pool else {}
    pool_rows = pool_group.get("rows", [])
    names = {row["symbol"]: row.get("name") for row in pool_rows}
    if (pool_group.get("status") != "READY" or pool_group.get("cannot_confirm")
            or pool_group.get("source_binding", {}).get("role") != "HK_CONNECT_D1_TOP100_0_2"
            or pool_group["source_binding"].get("signal_date") != signal_date
            or len(pool_rows) != 100 or len(names) != 100
            or any(not _HK_SYMBOL.fullmatch(symbol) for symbol in names)):
        raise ValueError("HK_WORKBENCH_D1_CORE_SCOPE_UNBOUND")
    securities = source["securities"]
    if not isinstance(securities, list) or not securities:
        raise ValueError("HK_WORKBENCH_SECURITY_HISTORY_UNAVAILABLE")
    if len(securities) > 120:
        raise ValueError("HK_WORKBENCH_HISTORY_SCOPE_LIMIT")
    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    checkpoint_root = cfg.data_dir / "workbench_history"
    if checkpoint_root.resolve() != checkpoint_root or (checkpoint_root / ".r16-writer.lock").resolve() != checkpoint_root / ".r16-writer.lock":
        raise ValueError("WORKBENCH_HISTORY_ROOT_ESCAPE")
    index, errors, states, window_gaps = {}, {}, {}, {}
    seen = set()
    with writer_lease(checkpoint_root, cfg.logs_dir, f"workbench-hk-history-{source_date}") as lease:
        for item in securities:
            symbol = item["symbol"]
            if not isinstance(symbol, str) or not _HK_SYMBOL.fullmatch(symbol) or symbol in seen:
                raise ValueError("HK_WORKBENCH_SYMBOL_SCOPE_OR_DUPLICATE")
            seen.add(symbol)
            try:
                basis, volume = _hk_source_profile(item, symbol, source_date)
                bars, quarantined = _hk_checkpoint_rows(item, sessions)
                status, digest = _materialize_stock_checkpoint(checkpoint_root, source_date, symbol, bars, source_sha, lease)
            except (KeyError, TypeError, ValueError) as exc:
                errors[symbol] = str(exc)
                continue
            states[symbol] = status
            if [bar["trade_date"] for bar in bars[-61:]] != sessions[-61:]:
                window_gaps[symbol] = ("HK_WORKBENCH_61_WINDOW_OHLC_QUARANTINE"
                    if set(quarantined).intersection(sessions[-61:])
                    else "HK_WORKBENCH_EXACT_61_SESSIONS_UNAVAILABLE")
            index[symbol] = {"name": names.get(symbol) or item.get("name"), "sha256": digest,
                             "count": len(bars), "provider_sha256": item["source_sha256"],
                             "source_url": item["source_url"], "quarantined_dates": quarantined,
                             "price_basis": basis, "volume_basis": volume}
    if not index:
        raise ValueError("HK_WORKBENCH_NO_VERIFIED_HISTORY")
    source_gaps = {item["symbol"]: item["reason"] for item in source.get("gaps", [])
                   if isinstance(item, dict) and isinstance(item.get("symbol"), str)
                   and _HK_SYMBOL.fullmatch(item["symbol"]) and isinstance(item.get("reason"), str)}
    for symbol in names.keys() - seen:
        errors[symbol] = source_gaps.get(symbol, "HK_WORKBENCH_TOP100_SOURCE_ROW_MISSING")
    payload = {"schema": "v4.native_workbench_hk_history.v1", "source_date": source_date,
               "observation_date": day, "source_pool_publication_id": pool["publication_id"],
               "history": index, "scope": names, "calendar": {"sessions": sessions,
                   "source_url": calendar_url, "sha256": calendar["sha256"]},
               "status": "PARTIAL" if errors or window_gaps or any(x["quarantined_dates"] for x in index.values()) else "READY",
               "gaps": errors, "window_gaps": window_gaps, **SAFETY_FLAGS}
    if date_context:
        payload["date_context"] = date_context
    details = {"status": payload["status"], "trade_date": day, "source_date": source_date,
                "history_checkpoints": states, "chart_count": len(index),
                "core_chart_count": len(names.keys() & index.keys()), "required_count": len(names),
                "gaps": errors, "window_gaps": window_gaps,
                "OHLC_quarantined_symbols": sum(bool(x["quarantined_dates"]) for x in index.values()),
                **SAFETY_FLAGS}
    return payload, details


def _materialize_hk_workbench(cfg, day, source, source_sha, now):
    """Backfill wrapper: build the HK payload and publish it explicitly."""
    payload, details = build_hk_workbench(cfg, day, source, source_sha, now, historical_replay=True)
    publications = NativePublications(cfg.data_dir, cfg.logs_dir)
    captured = timestamp(source["captured_at"], day)
    record = publications.publish(day, KIND, HK_DAILY_SLOT, payload, input_sha256=source_sha,
                                  observed_at=captured.isoformat(), mode="BACKFILL",
                                  run_id=f"workbench-hk-{source_sha[:16]}", executed_at=now.isoformat())
    if record["payload"] != payload or record["input_sha256"] != source_sha:
        raise ValueError("HK_WORKBENCH_ACTIVE_PUBLICATION_CONFLICT")
    return {**details, "publication_id": record["publication_id"]}
