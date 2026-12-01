"""Materialize a research-only daily workbench from pinned same-session inputs."""

from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from v4_core.config import assert_disk_space
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workbench import APPROVED_FORMULA_SHA256, FORMULA_LABELS, KIND, ROLE, SAFETY_FLAGS, SLOT
from v4_core.contracts.workflows import SHA256, ZONE
from v4_core.publications import NativePublications, read_json_file
from v4_core.qfq.engine import ex_rights_reference_close
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.state import ConcurrentHistoryChange, file_identity, json_bytes, publish_json, writer_lease
from v4_core.strategies.workbench_score import score_symbol_from_bars

INPUT_SCHEMA = "v4.native_workbench_session_input.v1"
_SYMBOL = re.compile(r"\d{6}\.(SH|SZ|BJ)")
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


def _validate_input(value, day):
    if value.get("schema") != INPUT_SCHEMA or value.get("source_date") != day:
        raise ValueError("WORKBENCH_INPUT_DATE_OR_SCHEMA_UNBOUND")
    observation = trade_date(value["observation_date"])
    if observation <= day:
        raise ValueError("WORKBENCH_OBSERVATION_DATE_INVALID")
    if value.get("formula_sha256") != APPROVED_FORMULA_SHA256:
        raise ValueError("WORKBENCH_ORIGINAL_FORMULA_SHA_MISMATCH")
    refs = _validated_source_refs(value.get("source_refs"))
    evaluator = refs.get("formula_evaluation")
    if evaluator is not None and (evaluator.get("evaluation_date") != day or any(
        not SHA256.fullmatch(str(evaluator.get(key, "")))
        for key in ("evaluator_sha256", "adjusted_history_sha256", "adjustment_sha256")
    )):
        raise ValueError("WORKBENCH_EVALUATOR_OR_ADJUSTMENT_PROVENANCE_UNBOUND")
    if not isinstance(value.get("rows"), list) or not value["rows"]:
        raise ValueError("WORKBENCH_SESSION_ROWS_UNAVAILABLE")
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
        if "TRUE" in states.values():
            candidates.append({"symbol": symbol, "enriched_display_name": name or symbol,
                               "group_states": states, "eligible_candidate": True,
                               "source_close": close, "amount_cny": amount})
        reference = row.get("reference_pre_close")
        if reference is None and all(k in row for k in ("prior_close", "prior_factor", "target_factor")):
            reference = ex_rights_reference_close(row["prior_close"], row["prior_factor"], row["target_factor"])
        if reference is not None:
            reference = _number(reference, positive=True)
            quote_rows.append({"symbol": symbol, "name": name or symbol, "close": close, "amount_cny": amount,
                               "change_pct": (close / reference - 1) * 100, "reference_pre_close": reference})
        if "TRUE" in states.values():
            close_reference[symbol] = {"symbol": symbol, "price": close, "amount_source": amount,
                                       "change_percent_source": (close / reference - 1) * 100 if reference else None}
        session_rows[symbol] = {"close": close, "amount_cny": amount, "group_states": states}

    counts = {group: sum(row["group_states"][group] == "TRUE" for row in candidates) for group in FORMULA_LABELS}
    if len(quote_rows) < 200:
        raise ValueError("WORKBENCH_FULL_TOP200_UNAVAILABLE")
    quote_rows.sort(key=lambda row: (-row["change_pct"], -row["amount_cny"], row["symbol"]))
    candidates.sort(key=lambda row: row["symbol"])
    top200 = [{"rank": rank, "daily_gain_rank_eligibility": True, "source_date": day, **row}
              for rank, row in enumerate(quote_rows[:200], 1)]
    histories = {symbol: _validated_history(symbol, bars, session_rows[symbol], day)
                 for symbol, bars in value.get("history", {}).items()}
    return observation, refs, candidates, counts, top200, names, histories, len(session_rows), len(quote_rows), close_reference


class HistoryDependencyMoved(ValueError):
    """A single stock checkpoint continued changing across the bounded retry."""


def _materialize_stock_checkpoint(root, day, symbol, rows, source_sha, lease):
    path = root / symbol / f"{day}-{source_sha}.json"
    if path.resolve() != path:
        raise ValueError(f"WORKBENCH_HISTORY_CHECKPOINT_SCOPE_INVALID:{symbol}")
    value = {"schema": "v4.native_workbench_stock_history.v1", "source_date": day, "symbol": symbol,
             "source_input_sha256": source_sha, "rows": rows, **SAFETY_FLAGS}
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


def _materialize_scores(day, rows, histories, outcomes):
    scores = {}
    for row in rows:
        symbol = row["symbol"]
        history = histories.get(symbol, [])
        if len(history) < 120 or symbol not in outcomes:
            continue
        bars = []
        for index, bar in enumerate(history):
            previous = history[index - 1]["close"] if index else None
            bars.append({**bar, "pre_close": previous,
                         "pct_chg": (bar["close"] / previous - 1) * 100 if previous is not None else None})
        score = score_symbol_from_bars(day, symbol, "NATIVE_WORKBENCH", bars)
        detail = json.loads(score.get("detail_json", "{}"))
        if not detail.get("hold_score"):
            continue
        scores[symbol] = {"trade_date": day.replace("-", ""), "symbol": symbol, "hold_score": detail["hold_score"],
                          "kb": detail["kb"], "action": detail["kb_action"], "n_structure": detail["n_structure"],
                          "cache_identity": {"rules": detail["rule_contract_sha256"],
                                             "history_sha256": outcomes[symbol][1],
                                             "input_prefix_sha256": detail["input_prefix_sha256"],
                                             "input_rows": detail["input_rows"]}}
    return scores


def prepare_workbench_product(cfg, day, value, source_sha):
    require_capture_config(cfg, day, roles=frozenset({ROLE}))
    if not SHA256.fullmatch(str(source_sha)):
        raise ValueError("WORKBENCH_INPUT_SHA256_INVALID")
    observation, refs, rows, counts, top200, names, histories, nominal, eligible, close_reference = _validate_input(value, day)
    if value.get("history_price_basis", "RAW") != "RAW" and "history" not in refs:
        raise ValueError("WORKBENCH_ADJUSTED_HISTORY_SOURCE_UNBOUND")
    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    checkpoint_root = cfg.data_dir / "workbench_history"
    lock = checkpoint_root / ".r16-writer.lock"
    if checkpoint_root.resolve() != checkpoint_root or lock.resolve() != lock:
        raise ValueError("WORKBENCH_HISTORY_ROOT_ESCAPE")
    outcomes, history_gaps = {}, {}
    with writer_lease(checkpoint_root, cfg.logs_dir, f"workbench-history-{day}") as lease:
        for symbol, bars in histories.items():
            try:
                outcomes[symbol] = _materialize_stock_checkpoint(checkpoint_root, day, symbol, bars, source_sha, lease)
            except HistoryDependencyMoved as exc:
                history_gaps[symbol] = str(exc)
    group_gaps = [] if all(counts.values()) else ["WORKBENCH_REQUIRED_FORMULA_GROUPS_UNAVAILABLE"]
    basis = value.get("history_price_basis", "RAW")
    volume_basis = value.get("history_volume_basis", "SHARES")
    scores = (_materialize_scores(day, rows, histories, outcomes)
              if basis == f"QFQ_ASOF_{day.replace('-', '')}" and volume_basis == "QFQ_EVENT_VOLUME" else {})
    payload = {"schema": "v4.native_workbench_day.v1", "observation_date": observation, "rows": rows,
               "group_counts": counts, "formula_sha256": APPROVED_FORMULA_SHA256, "top200": top200,
               "security_names": names, "history_sha256": {symbol: digest for symbol, (_, digest) in outcomes.items()},
               "history_price_basis": basis, "history_volume_basis": volume_basis,
               "close_reference": close_reference, "daily_scores": scores,
               "directory_count": nominal, "eligible_count": eligible, "source_refs": refs,
               "status": "PARTIAL" if group_gaps or history_gaps else "READY",
               "cannot_confirm": group_gaps + list(history_gaps.values()), **SAFETY_FLAGS}
    return payload, {symbol: state for symbol, (state, _) in outcomes.items()}


def materialize_workbench(cfg, day, source_sha, *, clock=None):
    day = trade_date(day)
    require_capture_config(cfg, day, roles=frozenset({ROLE}))
    if not SHA256.fullmatch(str(source_sha)):
        raise ValueError("WORKBENCH_INPUT_SHA256_INVALID")
    value, observed_sha = read_json_file(cfg.data_dir, Path("native_inputs") / day / "staged" / (source_sha + ".json"))
    if observed_sha != source_sha:
        raise ValueError("WORKBENCH_INPUT_SHA256_MISMATCH")
    now = datetime.now(ZONE) if clock is None else clock
    source_close = datetime.fromisoformat(day + "T15:00:00+08:00")
    if now < source_close:
        raise ValueError("WORKBENCH_CLOSE_NOT_YET_AVAILABLE")
    payload, outcomes = prepare_workbench_product(cfg, day, value, source_sha)
    store = NativePublications(cfg.data_dir, cfg.logs_dir)
    record = store.publish(day, KIND, SLOT, payload, input_sha256=source_sha,
                           observed_at=source_close.isoformat(), mode="BACKFILL",
                           run_id=f"wb-{source_sha[:16]}", executed_at=now.isoformat())
    if record["payload"] != payload or record["input_sha256"] != source_sha:
        raise ValueError("WORKBENCH_ACTIVE_PUBLICATION_CONFLICT")
    return {"status": payload["status"], "trade_date": day, "observation_date": payload["observation_date"],
            "group_counts": payload["group_counts"], "top200_count": len(payload["top200"]),
            "publication_id": record["publication_id"], "cannot_confirm": payload["cannot_confirm"],
            "history_checkpoints": outcomes, **SAFETY_FLAGS}
