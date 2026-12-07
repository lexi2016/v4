"""Project the original A-share owner's settled close into the native intake."""
from collections import defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re

from v4_core.config import assert_disk_space
from v4_core.contracts.workbench import APPROVED_FORMULA_SHA256, FORMULA_LABELS, SAFETY_FLAGS
from v4_core.contracts.workflows import SAFE, aware_timestamp, safe_record
from v4_core.read_models import perfect_pattern
from v4_core.runner.native_capture import submit_a_workbench_completion
from v4_core.runner.native_workbench import chart_universe, validate_workbench_input
from v4_core.runner.state import json_bytes, publish_bytes, writer_lease
from v4_core.runner.workbench_authority import (
    AUTHORITY_SCHEMA, MANAGED_SCHEMA, MAX_PREFIX_ROWS, OFFICIAL_CLOSE_RANK_BASIS, PREFIX_SCHEMA,
)

OWNER_APP = Path("Library/Application Support/com.lexi.v4.local/candidates/v4-r2-20261201-workbench-perfect-pattern-scheduler-r1/app")
OWNER_STATE = Path("Library/Application Support/com.lexi.v35.local/state")
PRODUCT_BASE = Path("Desktop/学习/因子工厂/research/a_daily_update_path_20261029_r1/dashboard_completion_r1")
PRODUCT = PRODUCT_BASE / "today_full_r1/daily_products/a_share"
FORMULA = PRODUCT_BASE / "dashboard_resume_20261030/workbench_engineering_rectification_20261030/formula_groups"
READER = OWNER_APP / "ops/research_panel_logical.py"
EVALUATOR_SHA = "8ed647524c70ae2b7f57bde27bbed91e7c84c3864b33d1cbfe1ae589a48f003e"
OWNER_SLOTS = ("1540", "1610", "1640")
SELECTOR_ROOT = Path("workspace/数据/selector_ready_panels/data_layer_daily_formula_increment_update_v1")
LOGICAL_MAGIC = b"V4_LOGICAL_PANEL_V1\n"
A_SYMBOL = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
JSON_LIMIT = 32 * 1024 * 1024
DATED_RECEIPT_LIMIT = 192 * 1024 * 1024
MAX_PREFIX_SYMBOLS = 1_024
MAX_PROJECTED_ROWS = 3_000_000
MAX_PREFIX_BYTES = 512 * 1024 * 1024
PREFIX_COLUMNS = ("ts_code", "trade_date", "open", "high", "low", "close", "volume", "amount", "pre_close")
OHLC = ("open", "high", "low", "close")


class OwnerPending(LookupError):
    """The original owner's close completion receipt has not landed."""


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def owner_window(now):
    start = now.replace(hour=15, minute=40, second=0, microsecond=0)
    deadline = now.replace(hour=18, minute=30, second=0, microsecond=0)
    return start, deadline


def owner_read_scope(home, day):
    compact = day.replace("-", "")
    state = home / OWNER_STATE
    return (
        *(state / "dispatcher/receipts/live" / compact / slot for slot in OWNER_SLOTS),
        state / "research_panel_daily/receipts" / f"a-{compact}.json",
        state / SELECTOR_ROOT,
        home / PRODUCT,
        home / FORMULA / day,
        home / READER,
    )


def _raw(path, *, root, limit=JSON_LIMIT, digest=None):
    _require(path.is_absolute() and path.is_relative_to(root) and path.resolve() == path,
             "A_WORKBENCH_OWNER_PATH_UNBOUND")
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    _require(0 < len(raw) <= limit and (digest is None or sha256(raw).hexdigest() == digest),
             "A_WORKBENCH_OWNER_FILE_IDENTITY_UNBOUND")
    return raw


def _ref(value, root, *, limit=JSON_LIMIT):
    return _raw(Path(value["path"]), root=root, limit=limit, digest=value["sha256"])


def _completion(receipts, compact, now):
    _, deadline = owner_window(now)
    for slot in reversed(OWNER_SLOTS):
        earliest = now.replace(hour=int(slot[:2]), minute=int(slot[2:]), second=0, microsecond=0)
        for index, path in enumerate(sorted((receipts / slot).glob("*.dispatch-receipt.json")), 1):
            _require(index <= 16, "A_WORKBENCH_OWNER_RECEIPTS_LIMIT")
            raw = _raw(path, root=receipts)
            event = json.loads(raw)
            if (event.get("mode"), event.get("target_date"), event.get("slot")) != ("LIVE", compact, slot):
                continue
            finished = aware_timestamp(event["finished_at"])
            if not earliest <= finished <= now < deadline:
                continue
            for result in event.get("workload_results", ()):
                if (result.get("workload_id") == "research_panel_daily_a" and result.get("status") == "SUCCEEDED"
                        and result.get("daily_derivatives", {}).get("top200", {}).get("status") in {"PUBLISHED_TOP200", "REUSED"}
                        and result.get("formula_groups", {}).get("status") in {"COMMITTED", "ALREADY_COMMITTED"}
                        and result.get("perfect_pattern", {}).get("status") in {"PUBLISHED", "ALREADY_PUBLISHED"}
                        and safe_record(event) and safe_record(result)):
                    return finished, result, {"slot": slot, "sha256": sha256(raw).hexdigest()}
    raise OwnerPending("A_WORKBENCH_OWNER_COMPLETION_NOT_READY")


def _selector(home, day, result, formula):
    compact = day.replace("-", "")
    state = home / OWNER_STATE
    expected_path = state / "research_panel_daily/receipts" / f"a-{compact}.json"
    source_ref = result.get("dated_source_receipt")
    if source_ref is None and result.get("migration_reuse") is True:
        source_ref = {"path": result["source_receipt"], "sha256": result["source_receipt_sha256"]}
    _require(isinstance(source_ref, dict), "A_WORKBENCH_OWNER_DATED_RECEIPT_UNAVAILABLE")
    _require(source_ref["path"] == str(expected_path), "A_WORKBENCH_OWNER_DATED_RECEIPT_UNBOUND")
    dated = json.loads(_ref(source_ref, expected_path, limit=DATED_RECEIPT_LIMIT))
    source = dated["formula"]
    for saved, expected in (
        (dated["selector_sha256"], formula["selector_sha256"]),
        (source["generation_id"], formula["generation"]),
        (source["input_sha256"], formula["input_sha256"]),
    ):
        _require(saved == expected, "A_WORKBENCH_OWNER_SELECTOR_GENERATION_UNBOUND")
    basis = source["market_basis"]["A"]
    _require(basis["asof_date"] == int(compact) and basis["price_basis"] == "QFQ_ASOF"
             and basis["volume_basis"] == "QFQ_EVENT_VOLUME" and basis["amount_basis"] == "RAW_TURNOVER",
             "A_WORKBENCH_OWNER_SELECTOR_BASIS_UNBOUND")
    selector = Path(dated["selector"])
    root = state / SELECTOR_ROOT
    raw = _raw(selector, root=root, digest=formula["selector_sha256"])
    _require(raw.startswith(LOGICAL_MAGIC), "A_WORKBENCH_OWNER_LOGICAL_SELECTOR_REQUIRED")
    blocks = json.loads(raw[len(LOGICAL_MAGIC):])["blocks"]
    _require(0 < len(blocks) <= 24_000, "A_WORKBENCH_OWNER_LOGICAL_BLOCK_COUNT_UNBOUND")
    for block in blocks:
        path = Path(block["path"])
        _require(path.is_relative_to(root) and path.resolve() == path,
                 "A_WORKBENCH_OWNER_LOGICAL_BLOCK_PATH_UNBOUND")
    return source, selector


def _original_products(home, day, observation, result):
    compact = day.replace("-", "")
    root = home / PRODUCT
    deriv = result["daily_derivatives"]
    groups = result["formula_groups"]
    numeric = groups["numeric_manifest"]
    evaluation_raw = _ref(groups["artifact"], home / FORMULA / day)
    formula = json.loads(evaluation_raw)
    generation, input_sha = formula["generation"], formula["input_sha256"]
    _require(formula["source_date"] == day and formula["observation_date"] == observation
             and formula["numeric_manifest"] == numeric == deriv["completed_source_provenance"]["numeric_manifest"]
             and generation == groups["source_generation"] == deriv["source_generation"]
             and formula["formula_sha256"] == APPROVED_FORMULA_SHA256,
             "A_WORKBENCH_OWNER_FORMULA_GENERATION_UNBOUND")
    top_result = deriv["top200"]
    if top_result["status"] == "REUSED":
        top_ref = top_result["artifact"]
    else:
        continuation = root / "continuations" / compact / generation / "top200"

        def published_snapshot(ref, pointer, name):
            _require(ref["path"] == str(pointer), "A_WORKBENCH_OWNER_TOP200_POINTER_UNBOUND")
            original = continuation / name
            # Later owner products can advance the shared pointer after Top200.
            # The owner retained the exact bytes cited by the completion receipt.
            if original.exists():
                return json.loads(_raw(original, root=continuation, digest=ref["sha256"]))
            return json.loads(_ref(ref, pointer))

        event = published_snapshot(top_result["event"], root / "events/latest.json", "event.json")
        _require(event["data_date"] == compact and event["source_generation"] == generation
                 and event["input_sha256"] == input_sha and event["manifest"] == numeric,
                 "A_WORKBENCH_OWNER_NUMERIC_GENERATION_UNBOUND")
        top_ref = event.get("top200")
        if top_ref is None:
            index = published_snapshot(top_result["index"], root / "index.json", "index.json")
            top_ref = index["top200"][compact]
    top_raw = _ref(top_ref, root / "top200" / compact)
    top = json.loads(top_raw)
    _require(top["numeric_manifest"] == numeric and top["source_generation"] == generation
             and top["input_sha256"] == input_sha and top["data_date"] == compact,
             "A_WORKBENCH_OWNER_TOP200_GENERATION_UNBOUND")
    pattern = perfect_pattern.read(root / "perfect_pattern", day, observation)
    view = pattern["manifest"]["view"]
    _require(view["source_generation"] == generation and view["input_sha256"] == input_sha,
             "A_WORKBENCH_OWNER_PERFECT_PATTERN_GENERATION_UNBOUND")
    return formula, evaluation_raw, top, top_raw, pattern


def _session_rows(top, formula):
    groups = defaultdict(set)
    formula_rows = {item["symbol"]: item for item in formula["rows"]}
    _require(len(formula_rows) == len(formula["rows"]), "A_WORKBENCH_OWNER_DUPLICATE_FORMULA_SYMBOL")
    for row in formula_rows.values():
        for group in row["groups"]:
            groups[group].add(row["symbol"])
    counts = formula["group_counts"]
    _require(set(counts) == set(FORMULA_LABELS) and set(groups) <= counts.keys(),
             "A_WORKBENCH_OWNER_FORMULA_SCOPE_UNBOUND")
    rows = {}
    unavailable = 0
    for evidence in top["coverage"]:
        symbol = evidence["symbol"]
        close = evidence.get("close")
        if not isinstance(close, (int, float)) or close <= 0:
            unavailable += 1
            continue
        _require(A_SYMBOL.fullmatch(symbol) and symbol not in rows and evidence["price_status"] == "VALID",
                 "A_WORKBENCH_OWNER_COVERAGE_UNBOUND")
        eligible = evidence["eligible_for_daily_gain_rank"]
        _require(type(eligible) is bool and eligible is evidence["daily_gain_rank_eligibility"],
                 "A_WORKBENCH_OWNER_RANK_ELIGIBILITY_UNBOUND")
        saved_states = formula_rows.get(symbol, {}).get("group_states", {})
        states = {key: saved_states.get(key, "UNKNOWN" if count is None else
                                        "TRUE" if symbol in groups[key] else "FALSE")
                  for key, count in counts.items()}
        row = {"symbol": symbol, "close": close, "amount_cny": evidence["amount_cny"],
               "official_close_rank_eligible": eligible, "group_states": states}
        if evidence.get("name"):
            row["name"] = evidence["name"]
        reference = evidence.get("prev_close")
        if isinstance(reference, (int, float)) and reference > 0:
            row["reference_pre_close"] = reference
        rows[symbol] = row
    _require(unavailable == top["missing_quote_count"]
             and len(rows) + unavailable == top["directory_count"]
             and set(formula_rows) <= rows.keys(), "A_WORKBENCH_OWNER_COVERAGE_COUNTS_UNBOUND")
    return rows, groups


def _prefixes(reader, selector, compact, selected, selector_sha):
    _require(0 < len(selected) <= MAX_PREFIX_SYMBOLS, "A_WORKBENCH_OWNER_PREFIX_SCOPE_LIMIT")
    table = reader.parquet.read_table(selector, columns=PREFIX_COLUMNS,
                                      filters=[("ts_code", "in", sorted(selected)), ("trade_date", "<=", compact)])
    _require(table.num_rows <= MAX_PROJECTED_ROWS, "A_WORKBENCH_OWNER_PREFIX_ROW_BUDGET")
    table = table.sort_by([("ts_code", "ascending"), ("trade_date", "ascending")])
    bars, quotes, invalid = defaultdict(list), {}, set()
    for batch in table.to_batches(max_chunksize=24576):
        for source in batch.to_pylist():
            symbol, session = source["ts_code"], int(source["trade_date"])
            _require(symbol in selected and session <= int(compact), "A_WORKBENCH_OWNER_PREFIX_SCOPE_UNBOUND")
            try:
                open_, high, low, close = (float(source[key]) for key in OHLC)
                volume, amount = (float(source[key]) for key in ("volume", "amount"))
                if (not all(map(isfinite, (open_, high, low, close, volume, amount)))
                        or not low <= min(open_, close) <= max(open_, close) <= high
                        or min(volume, amount) < 0):
                    invalid.add(symbol)
                    continue
                if session == int(compact) and min(open_, high, low, close) > 0:
                    previous = source["pre_close"]
                    previous = float(previous) if previous is not None else None
                    quotes[symbol] = {"source_selector_sha256": selector_sha, "close": close, "amount_cny": amount,
                                      "reference_pre_close": previous if previous and isfinite(previous) and previous > 0 else None}
                bars[symbol].append({"trade_date": session, **{key: str(source[key]) for key in OHLC},
                                     "vol": str(source["volume"]), "amount_cny": str(source["amount"])})
            except (TypeError, ValueError):
                invalid.add(symbol)
    return {code: rows for code, rows in bars.items()
            if code in quotes and code not in invalid and 120 <= len(rows) <= MAX_PREFIX_ROWS}, quotes


def _immutable(path, raw, lease):
    digest = sha256(raw).hexdigest()
    if path.exists():
        _raw(path, root=path.parent, digest=digest)
    else:
        publish_bytes(path, raw, lease=lease, expected=None)
    return digest


def _write_prefixes(authority_dir, bars, identity, lease):
    members = {}
    size = 0
    for symbol, rows in bars.items():
        _require(len({row["trade_date"] for row in rows}) == len(rows), "A_WORKBENCH_OWNER_PREFIX_DUPLICATE")
        raw = json_bytes({"schema": PREFIX_SCHEMA, "symbol": symbol, **identity, "bars": rows, **SAFETY_FLAGS})
        size += len(raw)
        _require(size <= MAX_PREFIX_BYTES, "A_WORKBENCH_OWNER_PREFIX_BYTE_BUDGET")
        digest = sha256(raw).hexdigest()
        _immutable(authority_dir / f"{digest}.json", raw, lease)
        engine_rows = [{key: row[key] for key in ("trade_date", *OHLC, "vol")} for row in rows]
        first = str(rows[0]["trade_date"])
        members[symbol] = {"sha256": digest, "rows": len(rows), "first_date": f"{first[:4]}-{first[4:6]}-{first[6:]}",
                           "prefix_sha256": sha256(json_bytes(engine_rows).removesuffix(b"\n")).hexdigest()}
    return members, size


def stage_original_workbench(cfg, home, calendar, now, reader_factory, *, clock):
    day = now.date().isoformat()
    compact = day.replace("-", "")
    session = calendar.session("A", day)
    start, deadline = owner_window(now)
    _require(session is not None and session.close_at <= start and start <= now < deadline,
             "A_WORKBENCH_OWNER_OUTSIDE_SESSION_WINDOW")
    observation = calendar.next_session("A", day).date
    receipts = home / OWNER_STATE / "dispatcher/receipts/live" / compact
    completed, result, owner_dispatch = _completion(receipts, compact, now)
    formula, evaluation_raw, top, top_raw, pattern = _original_products(home, day, observation, result)
    source, selector = _selector(home, day, result, formula)
    reader = reader_factory(source["logical_reader_sha256"])
    rows, groups = _session_rows(top, formula)
    ranked = [item["symbol"] for item in top["top200"]]
    pattern_roster = {item["code"] for key in ("CORE_LE35", "RESERVE_GT35_LE45", "unknown")
                      for item in pattern["tables"][key]}
    wanted = set(ranked).union(pattern_roster, *groups.values()) & rows.keys()
    bars, quotes = _prefixes(reader, selector, compact, wanted, formula["selector_sha256"])
    for symbol, quote in quotes.items():
        rows[symbol]["canonical_close_quote"] = quote
    manifest = pattern["manifest"]
    perfect_ref = {"sha256": manifest["files"]["result"]["sha256"], "publication_version": manifest["version"],
                   "provenance": "Original A-share close Perfect Pattern"}
    perfect_ref["manifest"] = perfect_pattern.attest(pattern, perfect_ref)
    digest = lambda value: sha256(json_bytes(value)).hexdigest()
    formula_sha, top_sha = (sha256(raw).hexdigest() for raw in (evaluation_raw, top_raw))
    selector_sha = formula["selector_sha256"]
    source_refs = {
        "security_master": {"sha256": top["official_package"]["sha256"], "provenance": "Original TDX close package"},
        "selector_close": {"sha256": selector_sha, "provenance": "Existing A-share logical selector"},
        "history": {"sha256": selector_sha, "provenance": "Existing A-share logical prefix"},
        "formula_evaluation": {"sha256": formula_sha, "provenance": "Original formula roster",
                               "evaluation_date": day, "evaluator_sha256": EVALUATOR_SHA,
                               "adjusted_history_sha256": selector_sha, "adjustment_sha256": source["adjustment_snapshot"]["sha256"],
                               "numeric_generation": formula["generation"], "numeric_input_sha256": formula["input_sha256"],
                               "numeric_selector_sha256": selector_sha, "numeric_manifest_sha256": formula["numeric_manifest"]["sha256"],
                               "group_counts": formula["group_counts"]},
        "top200_owner": {"sha256": top_sha, "rank_basis": OFFICIAL_CLOSE_RANK_BASIS, "provenance": "Original official Top200",
                         "source_date": day, "directory_count": top["directory_count"], "missing_quote_count": top["missing_quote_count"],
                         "eligible_count": top["valid_daily_gain_rank_record_count"], "official_input_sha256": top["official_input"]["sha256"]},
        "perfect_pattern": perfect_ref,
    }
    value = {"schema": MANAGED_SCHEMA, "source_date": day, "observation_date": observation,
             "source_timestamp": session.close_at.isoformat(), "formula_sha256": APPROVED_FORMULA_SHA256,
             "history_price_basis": f"QFQ_ASOF_{compact}", "history_volume_basis": "QFQ_EVENT_VOLUME",
             "source_refs": source_refs, "rows": [rows[code] for code in sorted(rows)]}

    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    pattern_root = cfg.data_dir.joinpath(*perfect_pattern.ROOT_SUFFIX)
    pattern_base = pattern_root / compact / manifest["version"]
    authority_dir = cfg.data_dir / "native_inputs" / day / "authority" / formula["generation"]
    _require(authority_dir.resolve() == authority_dir and pattern_base.resolve() == pattern_base,
             "A_WORKBENCH_OWNER_OUTPUT_PATH_UNBOUND")
    with writer_lease(authority_dir, cfg.logs_dir, f"a-workbench-owner-export-{day}") as lease:
        for kind, raw in pattern["originals"].items():
            _immutable(pattern_base / manifest["files"][kind]["name"], raw, lease)
        verified = validate_workbench_input(value, day, calendar=calendar)
        _, refs, candidates, _, ready, top200, *_ = verified
        coverage = chart_universe(day, observation, candidates, top200, refs, ready, perfect_root=pattern_root)
        _require([row["symbol"] for row in top200] == ranked and set(bars) <= coverage["symbols"].keys(),
                 "A_WORKBENCH_OWNER_PROJECTION_UNBOUND")
        identity = {"source_date": day, "market": "A", "generation": formula["generation"], "input_sha256": formula["input_sha256"]}
        members, prefix_bytes = _write_prefixes(authority_dir, bars, identity, lease)
        _immutable(authority_dir / f"{formula_sha}.json", evaluation_raw, lease)
        rosters = {
            group: {"count": count, "symbols_sha256": digest(sorted(groups[group])), "source_sha256": formula_sha}
            if count is not None else {"count": None, "status": "CANNOT_CONFIRM", "source_sha256": formula_sha}
            for group, count in formula["group_counts"].items()
        }
        rosters["top200"] = {"count": len(ranked), "symbols_sha256": digest(ranked), "source_sha256": top_sha}
        rosters["perfect_pattern"] = {"count": len(pattern_roster), "symbols_sha256": digest(sorted(pattern_roster)),
                                      "source_sha256": perfect_ref["sha256"], "version": manifest["version"],
                                      "risk_status": manifest["view"]["risk_status"]}
        authority = {"schema": AUTHORITY_SCHEMA, "producer": "CANONICAL_A_PANEL_AUTHORITY", "observation_date": observation,
                     "source_timestamp": value["source_timestamp"], "selector_sha256": selector_sha,
                     "security_master_sha256": source_refs["security_master"]["sha256"], "adjusted_history_sha256": selector_sha,
                     "adjustment_sha256": source["adjustment_snapshot"]["sha256"], "formula_evaluation_sha256": formula_sha,
                     "numeric_manifest_sha256": formula["numeric_manifest"]["sha256"], "price_basis": value["history_price_basis"],
                     "volume_basis": value["history_volume_basis"], "amount_basis": "RAW_TURNOVER",
                     "session_rows_sha256": digest(value["rows"]), "group_rosters": rosters, "members": members,
                     **identity, **SAFETY_FLAGS}
        authority_sha = digest(authority)
        _immutable(authority_dir / f"{authority_sha}.json", json_bytes(authority), lease)
        value["authority_panel"] = {"generation": formula["generation"], "input_sha256": formula["input_sha256"], "sha256": authority_sha}
        _require(clock() < deadline, "A_WORKBENCH_OWNER_EXPORT_WINDOW_CLOSED")
        return {**submit_a_workbench_completion(cfg, day, value, top200_raw=top_raw, completed_at=completed,
                                                calendar=calendar, clock=clock, original_owner_dispatch=owner_dispatch),
                "prefix_count": len(members), "prefix_bytes": prefix_bytes, "quote_count": len(quotes),
                "owner_source_date": day, **SAFE}
