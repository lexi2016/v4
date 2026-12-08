"""Read the isolated daily workbench revision consumed by the archived UI."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from threading import Lock

from v4_core.composite_manifest import CompositeSnapshot, PublicationUnavailable, sealed_file_identity
from v4_core.contracts.workbench import CONTEXT_SLOT, FORMULA_LABELS, HK_DAILY_SLOT, KIND, SAFETY_FLAGS, SLOT
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SHA256, ZONE
from v4_core.publications import NativePublications, freeze_json, read_json_file, verified_record_file_sha256
from v4_core.runner.a_daily_verified_backfill import BACKFILL_ROLE
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_authority import (
    MANAGED_SCHEMA, STOCK_DETAIL_ROLE, read_authority_manifest, read_authority_prefix, read_positive_authority_suffix,
    _path as authority_path, stock_detail_members, validate_workbench_history,
)
from v4_core.runner.workbench_original_chart import (
    ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256, ORIGINAL_MARK_SCHEMA, _decimal,
    chart_checkpoint_path, chart_rows_sha256, drawable_chart_lines, original_chart_marks,
    project_chart_marks, read_chart_checkpoint, read_original_bundle, valid_chart_lines, valid_original_item,
)


@dataclass(frozen=True)
class _ReleaseProjection:
    path: Path
    digest: str
    identity: tuple[int, ...]
    header: dict
    members: dict[str, bytes]


class WorkbenchReleaseProjections:
    """Read optional, immutable Web display assets from a verified release."""

    _SCHEMAS = {
        "close_prices": "v4.workbench_bound_close_chart_projection.v1",
        "original_display": "v4.workbench_bound_original_display.v1",
        "original_scores": "v4.workbench_bound_original_score_projection.v1",
    }

    def __init__(self, root: Path, registrations: dict):
        if not isinstance(registrations, dict) or not registrations.keys() <= self._SCHEMAS.keys():
            raise ValueError("WORKBENCH_RELEASE_PROJECTION_REGISTRATION_INVALID")
        self.root = root.resolve(strict=True)
        self.entries = {}
        self._chart_bindings = OrderedDict()
        self._chart_binding_lock = Lock()
        for role, ref in registrations.items():
            if (not isinstance(ref, dict) or ref.keys() != {"path", "sha256"}
                    or not isinstance(ref["path"], str) or not isinstance(ref["sha256"], str)
                    or not SHA256.fullmatch(ref["sha256"])):
                raise ValueError("WORKBENCH_RELEASE_PROJECTION_REFERENCE_INVALID")
            relative = Path(ref["path"])
            if (relative.is_absolute() or relative.as_posix() != ref["path"] or len(relative.parts) < 2
                    or relative.parts[0] != "assets" or ".." in relative.parts or relative.suffix != ".json"):
                raise ValueError("WORKBENCH_RELEASE_PROJECTION_PATH_INVALID")
            identity = sealed_file_identity(self.root, self.root / relative)
            bundle, digest = read_json_file(self.root, relative)
            if digest != ref["sha256"] or identity != sealed_file_identity(self.root, self.root / relative):
                raise ValueError("WORKBENCH_RELEASE_PROJECTION_SHA_MISMATCH")
            members = bundle.pop("members", None)
            if (bundle.get("schema") != self._SCHEMAS[role] or trade_date(bundle.get("source_date")) != bundle["source_date"]
                    or not isinstance(members, dict)):
                raise ValueError("WORKBENCH_RELEASE_PROJECTION_SCHEMA_INVALID")
            # Retain compact symbol payloads from the verified bytes. A chart read
            # should never decode or allocate every other stock in the release.
            self.entries[role] = _ReleaseProjection(
                relative, digest, identity, freeze_json(bundle),
                {symbol: json_bytes(value) for symbol, value in members.items()},
            )
            del members

    def chart_authority(self, data_root, record):
        """Reuse a verified same-record chart binding while its three input stamps hold."""
        record_digest = verified_record_file_sha256(record)
        if record_digest is None:
            return _bound_chart_authority(data_root, record)
        day, payload = record["trade_date"], record["payload"]
        panel = payload["authority_panel"]
        generation, authority_digest = panel["generation"], panel["sha256"]
        staged_digest = record["input_sha256"]
        files = [_chart_staged_path(day, staged_digest), Path(authority_path(day, generation, authority_digest))]
        if backfill := payload["source_refs"].get(BACKFILL_ROLE):
            files.append(Path(authority_path(day, generation, backfill["sha256"])))
        key = (data_root, day, record["publication_id"], record_digest, staged_digest,
               generation, panel["input_sha256"], authority_digest)

        def stamps():
            return tuple(sealed_file_identity(data_root, data_root / path) for path in files)

        with self._chart_binding_lock:
            identity = stamps()
            cached = self._chart_bindings.get(key)
            if cached is not None and cached[0] == identity:
                self._chart_bindings.move_to_end(key)
                return cached[1], dict(cached[2])
            manifest, bound = _bound_chart_authority(data_root, record)
            if identity != stamps():
                raise ValueError("WORKBENCH_CHART_AUTHORITY_CHANGED_DURING_READ")
            manifest = freeze_json(manifest)
            self._chart_bindings[key] = (identity, manifest, freeze_json(bound))
            self._chart_bindings.move_to_end(key)
            if len(self._chart_bindings) > 2:
                self._chart_bindings.popitem(last=False)
            return manifest, bound

    def _matching_entry(self, role, expected):
        entry = self.entries.get(role)
        if entry is None or expected is None or any(entry.header.get(key) != value for key, value in expected.items()):
            return None
        return entry

    def _verify_entry(self, entry):
        if entry.identity != sealed_file_identity(self.root, self.root / entry.path):
            raise ValueError("WORKBENCH_RELEASE_PROJECTION_SHA_MISMATCH")

    def reference(self, role, expected):
        entry = self._matching_entry(role, expected)
        if entry is None:
            return None
        try:
            self._verify_entry(entry)
        except (OSError, ValueError):
            return None
        return {"sha256": entry.digest, "path": f"v4_core://release/{entry.path.as_posix()}",
                "schema": entry.header["schema"]}

    def read_member(self, role, expected, symbol):
        entry = self._matching_entry(role, expected)
        if entry is None:
            return None
        self._verify_entry(entry)
        member = entry.members.get(symbol)
        return (entry.header, json.loads(member)) if member is not None else None


def read_workbench(index, source_date, revision=None):
    record = index.native.read(source_date, KIND, SLOT, publication_id=revision) if index is not None else None
    return record if record is not None and record["payload"].get("schema") == "v4.native_workbench_day.v1" else None


@dataclass(frozen=True)
class WorkbenchRead:
    snapshot: CompositeSnapshot
    record: dict
    requested_owner_id: str | None = None

    def __post_init__(self):
        if (self.record["kind"] == KIND
                and self.record["payload"].get("schema") != "v4.native_workbench_day.v1"):
            raise PublicationUnavailable("NATIVE_COMPOSITE_WORKBENCH_SCHEMA_INVALID")

    @property
    def revision(self) -> str:
        return self.requested_owner_id or self.snapshot.publication_id

    def identity(self) -> dict:
        if self.requested_owner_id is not None:
            return {"revision": self.revision, "composite_publication_id": None, "revision_scope": "OWNER_ONLY"}
        return {"revision": self.revision, "composite_publication_id": self.snapshot.publication_id}


def bind_workbench(native: NativePublications, source_date: str, revision: str | None = None, *,
                   head: CompositeSnapshot | None = None) -> WorkbenchRead | None:
    """Capture one commit, or a single verified owner for a legacy owner-id URL."""
    head = head if head is not None else native.manifests.active()
    if head is None:
        return None
    products = ((KIND, SLOT), ("pool", "d1"))
    if revision is not None:
        try:
            head = native.manifests.resolve(revision, head=head)
        except PublicationUnavailable as original:
            # Old, already-issued owner-id links can address only their one
            # immutable owner. They never authorize any companion read.
            for snapshot in native.manifests.history(head):
                for kind, slot in products:
                    if snapshot.references.get(f"{source_date}/{kind}/{slot}") == revision:
                        record = native.read_pinned(snapshot, source_date, kind, slot)
                        return WorkbenchRead(snapshot, record, revision)
            raise original
    for kind, slot in products:
        if record := native.read_pinned(head, source_date, kind, slot):
            return WorkbenchRead(head, record)
    raise PublicationUnavailable("NATIVE_COMPOSITE_WORKBENCH_DATE_UNBOUND")


def day_identity(record, binding=None):
    date, revision = record["trade_date"], record["publication_id"]
    identity = {"source_date": date, "observation_date": record["payload"]["observation_date"], "generation": revision,
            "revision": revision, "input_sha256": record["input_sha256"],
            "numeric_manifest": {"path": f"v4_core://publications/{date}/{KIND}/{SLOT}/{revision}.json",
                                 "sha256": verified_record_file_sha256(record) or sha256(json_bytes(record)).hexdigest()}}
    return {**identity, **binding.identity()} if binding else identity


def _read_formula_group_evidence(payload):
    """Bind each visible group to its own verified count and evaluator digest."""
    digest = payload["source_refs"].get("formula_evaluation", {}).get("sha256")
    stored = payload.get("formula_group_evidence")
    counts = payload["group_counts"]
    membership = {group: 0 for group in FORMULA_LABELS}
    for row in payload["rows"]:
        states = row.get("group_states")
        if isinstance(states, dict):
            for group in membership:
                membership[group] += states.get(group) == "TRUE"
    result = {}
    for group in FORMULA_LABELS:
        count = counts.get(group)
        expected = {"status": "READY" if count else "READY_EMPTY", "count": count, "source_sha256": digest}
        legacy_ready = stored is None and (bool(count) or payload.get("formula_group_status") in {"READY", "READY_EMPTY"})
        if (digest and type(count) is int and count == membership[group]
                and (legacy_ready or (isinstance(stored, dict) and stored.get(group) == expected))):
            result[group] = expected
        else:
            result[group] = {"status": "CANNOT_CONFIRM", "count": None,
                             "reason": "WORKBENCH_FORMULA_GROUP_EVIDENCE_UNAVAILABLE"}
    return result


def _source_references(record):
    date, input_sha256 = record["trade_date"], record["input_sha256"]
    selector = {"path": f"v4_core://admitted/{date}/selector_close",
                "sha256": record["payload"]["source_refs"]["selector_close"]["sha256"]}
    snapshot = {"path": f"v4_core://admitted/{date}/{input_sha256}", "sha256": input_sha256}
    return selector, snapshot


def day_view(record, binding=None, release_projections=None):
    payload, identity = record["payload"], day_identity(record, binding)
    refs = payload["source_refs"]
    selector, snapshot = _source_references(record)
    evidence = _read_formula_group_evidence(payload)
    ready = {group for group, item in evidence.items() if item["status"] in {"READY", "READY_EMPTY"}}
    counts = {group: item["count"] for group, item in evidence.items()}
    if ready == FORMULA_LABELS.keys():
        formula_status = "READY" if any(counts.values()) else "READY_EMPTY"
    elif ready:
        formula_status = "PARTIAL"
    else:
        formula_status = "CANNOT_CONFIRM_NOT_MATERIALIZED"
    rows = [
        {**row, "group_states": {group: state if group in ready else "UNKNOWN"
                                 for group, state in row["group_states"].items()}}
        for row in payload["rows"]
        if isinstance(row.get("group_states"), dict) and any(row["group_states"].get(group) == "TRUE" for group in ready)
    ]
    group_ref = {"path": f"v4_core://admitted/{identity['source_date']}/formula_evaluation",
                 "sha256": refs["formula_evaluation"]["sha256"]} if ready else None
    coverage = payload.get("d35c_coverage")
    detail_symbols = refs.get(STOCK_DETAIL_ROLE, {}).get("members", {})
    detail_names = {symbol: name for symbol, name in payload["security_names"].items() if symbol in detail_symbols}
    prices = payload.get("close_reference", {})
    price_basis = f"QFQ_ASOF_{identity['source_date'].replace('-', '')}"
    close_reference = {"source_date": identity["source_date"], "selector": selector, "snapshot": snapshot}
    if prices and payload.get("history_price_basis") == price_basis:
        close_reference = {**identity, **close_reference, "schema": "V4_WORKBENCH_SOURCE_CLOSE_REFERENCE_V1",
                           "status": "BOUND_SOURCE_CLOSE", "quote_role": "SOURCE_DATE_CLOSE_REFERENCE",
                           "currency": "CNY", "source_asof": None, "source_asof_precision": "DATE_ONLY",
                           "price_basis": price_basis, "amount_basis": "RAW_TURNOVER", "rows": prices, **SAFETY_FLAGS}
    original_display_asset = (release_projections.reference("original_display", _original_display_header(record))
                              if release_projections is not None else None)
    return {"schema": "RESEARCH_SYSTEM_DAY_V1", **identity, "source_selector_sha256": selector["sha256"],
            "count": len(rows), "scope_count": len(rows), "rows": rows,
            **({"original_display_asset": original_display_asset} if original_display_asset is not None else {}),
            **({"stock_detail_names": detail_names} if detail_names else {}),
            "observation_date_basis": "PINNED_NATIVE_SESSION_INPUT", "formula_review": "PENDING",
            "chart_review": "UNKNOWN_NOT_REVIEWED",
            "formula_groups": {"labels": FORMULA_LABELS, "group_counts": counts, "group_evidence": evidence,
                               "formula_sha256": payload["formula_sha256"],
                               "status": formula_status, "artifact": group_ref},
            **({"d35c_coverage": {**coverage,
                                  "formula_group_sha256": refs.get("formula_evaluation", {}).get("sha256")}}
               if coverage is not None else {}),
            "workflow": [], "materials": [], "reference_links": [],
            "source_close_reference": close_reference,
            **({"status": payload["status"], "cannot_confirm": payload["cannot_confirm"],
                "display_readiness": payload["display_readiness"]} if "display_readiness" in payload else {}),
            **({"authority_panel": payload["authority_panel"]} if "authority_panel" in payload else {}),
            "native_evidence": {"input_refs": refs, "execution_mode": record["execution_mode"]}, **SAFETY_FLAGS}


def _read_market_context(index, day, binding=None):
    if binding and binding.requested_owner_id is not None:
        return None
    if binding:
        record = index.native.read_pinned(binding.snapshot, day["observation_date"], KIND, CONTEXT_SLOT)
    else:
        record = index.native.read(day["observation_date"], KIND, CONTEXT_SLOT)
    if record:
        body = record["payload"]
        if (body.get("schema") == "v4.native_workbench_market_context.v1"
                and body.get("source_date") == day["source_date"] and body.get("observation_date") == day["observation_date"]
                and body.get("workbench_input_sha256") == day["input_sha256"]):
            return record
    return None


def context_view(day, index, binding=None):
    markets = {name: {"status": "UNKNOWN", "summary": "当日市场来源未绑定 · CANNOT_CONFIRM"}
               for name in ("US", "JP", "KR")}
    record = _read_market_context(index, day, binding)
    us_context = {"status": "US_SESSION_UNBOUND", "benchmark_reason": "FUTU_DATED_CLOSE_SOURCE_UNAVAILABLE"}
    us = None
    if record:
        body = record["payload"]
        if us := body.get("us_benchmarks"):
            markets["US"] = {"status": us["status"], "summary": "富途三大指数对应交易日收盘已绑定",
                             "provider": us["provider"], "source_asof": us["session_close_at"],
                             "recorded_at": us["recorded_at"], **SAFETY_FLAGS}
            us_context = {"status": "SESSION_BOUND", "session_completed": True,
                          "us_session_date": us["us_session_date"], "session_close_at": us["session_close_at"],
                          "capture_research_date": us["market_context_research_date"],
                          "context_cutoff_at": record["observed_at"], "calendar_ref": us["calendar_ref"]}
        quotes = body["asia"]
        if jp := quotes.get("^N225"):
            markets["JP"] = {**jp, "schema": "V4_WORKBENCH_JAPAN_V1", "status": "DATED_INDEX_OBSERVATION", "symbol": "JP..N225",
                             "observation_date": day["observation_date"], "summary": f"日本日经225 {jp['change_pct']:+.2f}%",
                             "source_time_beijing": datetime.fromisoformat(jp["source_asof"]).astimezone(ZONE).strftime("%H:%M"),
                             "provider": "Yahoo", **SAFETY_FLAGS}
        if all(code in quotes for code in ("^KS11", "^KQ11")):
            korea = [quotes[code] for code in ("^KS11", "^KQ11")]
            detail = " / ".join(f"{row['symbol']} {row['value']} ({row['change_pct']:+.2f}%)" for row in korea)
            markets["KR"] = {"status": "DATED_INDEX_OBSERVATION", "summary": f"{detail} · 后到留档",
                             "source_asof": " / ".join(row["source_asof"] for row in korea),
                             "recorded_at": max(row["recorded_at"] for row in korea), "provider": "Yahoo", "rows": korea,
                             "source": {"path": f"/publications/{day['observation_date']}/{KIND}/{CONTEXT_SLOT}/{record['publication_id']}.json",
                                        "sha256": sha256(json_bytes(record)).hexdigest()}, **SAFETY_FLAGS}
    issuers = record["payload"].get("us_issuer_observations") if record else None
    owner_only = bool(binding and binding.requested_owner_id is not None)
    return {**day, "markets": markets, "us_context": us_context,
            **({"cannot_confirm": ["WORKBENCH_COMPOSITE_PIN_REQUIRED"]} if owner_only else {}),
            **({"us_issuer_observations": issuers} if issuers else {}),
            **({"us_benchmarks": us} if us else {}), **SAFETY_FLAGS}


def observations_view(day, requested=None, *, index=None, binding=None):
    keys = ("source_date", "observation_date", "generation", "input_sha256", "numeric_manifest")
    identity = {k: day.get(k) for k in keys}
    if binding:
        identity.update(binding.identity())
    exact = requested in (None, day.get("observation_date"))
    record = _read_market_context(index, day, binding) if exact and index is not None else None
    observation = record["payload"]["a_observation"] if record else None
    if observation:
        rows = [
            {**row, "change_percent_source": round(change, 2)}
            if type(change := row.get("change_percent_source")) in (int, float) else row
            for row in observation["rows"]
        ]
        observed = len(rows)
        expected = day["scope_count"]
        missing = expected - observed
        snapshot = {"schema": "OBSERVATION_SNAPSHOT_VIEW_V1", **identity, "source_generation": day["generation"],
                    "parent_admission_sha256": day["generation"], "daily_contract_sha256": record["input_sha256"],
                    "snapshot_sha256": record["publication_id"], "recorded_at": observation["recorded_at"],
                    "slot": datetime.fromisoformat(observation["recorded_at"]).strftime("%H%M"),
                    "analysis_admission": "NOT_GRANTED", "formula_review": "PENDING", "context": {}, "rows": rows,
                    "source_ref": observation["source_ref"], **SAFETY_FLAGS}
        coverage = {"schema": "V4_WORKBENCH_OBSERVATION_COVERAGE_V1", "scope_kind": "SOURCE_PRODUCT", **identity,
                    "status": "PARTIAL" if missing else "COMPLETE", "expected_count": expected,
                    "observed_count": observed, "valid_count": observed, "missing_count": missing,
                    "reasons": ["BOUNDED_NATIVE_FUTU_CAPTURE"] if missing else [], **SAFETY_FLAGS}
        return {**identity, "status": "STORED_ONLY", "latest": snapshot, "count": observed, "coverage": coverage, **SAFETY_FLAGS}
    if binding and binding.requested_owner_id is not None and exact:
        reasons = ["WORKBENCH_COMPOSITE_PIN_REQUIRED"]
    else:
        reasons = ["NO_BOUND_INTRADAY_SNAPSHOT" if exact else "OBSERVATION_DATE_NOT_MATERIALIZED"]
    return {**identity, "status": "UNKNOWN_NO_BOUND_INTRADAY_SNAPSHOT", "latest": None, "count": None,
            "coverage": {"schema": "V4_WORKBENCH_OBSERVATION_COVERAGE_V1", "scope_kind": "SOURCE_PRODUCT",
                         **identity, "status": "UNKNOWN_MISSING", "expected_count": day.get("scope_count"),
                         "observed_count": None, "valid_count": None, "missing_count": None, "reasons": reasons,
                         **SAFETY_FLAGS}, **SAFETY_FLAGS}


def top200_view(record, binding=None):
    payload = record["payload"]
    rank_ref = payload.get("source_refs", {}).get("top200_owner")
    directory_count, eligible_count = payload["directory_count"], payload["eligible_count"]
    counts = {"valid_quote_count": eligible_count, "missing_quote_count": directory_count - eligible_count}
    if rank_ref:
        missing = rank_ref["missing_quote_count"]
        positive = directory_count - missing
        counts = {
            "valid_quote_count": positive, "positive_price_record_count": positive, "missing_quote_count": missing,
            "valid_daily_gain_rank_record_count": eligible_count,
            "excluded_nontrading_or_invalid_bar_count": positive - eligible_count,
            "rank_basis": rank_ref["rank_basis"], "rank_owner_sha256": rank_ref["sha256"],
        }
    return {**day_identity(record, binding), "status": "READY", "data_date": record["trade_date"].replace("-", ""),
            "source_generation": record["publication_id"], "top200": payload["top200"],
            "top200_count": len(payload["top200"]), "directory_count": directory_count, **counts,
            "historical_PIT": False, **SAFETY_FLAGS}


def _display_gap(payload, symbol, artifact):
    return payload.get("display_readiness", {}).get("reasons_by_symbol", {}).get(symbol, {}).get(artifact)


def single_research_view(record, symbol, binding=None, release_projections=None):
    payload = record["payload"]
    identity = {**day_identity(record, binding), "schema": "v4.workbench.daily_kb_research.v1", "symbol": symbol,
                "name": payload["security_names"].get(symbol), "historical_PIT": False, **SAFETY_FLAGS}
    row = payload.get("daily_scores", {}).get(symbol)
    projection = {}
    if not row or row["cache_identity"]["history_sha256"] != payload["history_sha256"].get(symbol):
        recovered = _bound_original_score(record, symbol, release_projections)
        if recovered is None:
            return {**identity, "status": "CANNOT_CONFIRM", "row": None,
                    "reason": _display_gap(payload, symbol, "five_score") or "BOUND_SINGLE_STOCK_RESEARCH_UNAVAILABLE"}
        row, ref = recovered
        projection = {"score_projection": ref}
    rules = row["cache_identity"]["rules"]
    return {**identity, "status": "MATERIALIZED", "row": row, "action_contract_sha256": rules["a_share_kb_action_v1.json"],
            "hold_score_contract_sha256": rules["a_share_kb_hold_score_v1.json"],
            "score_row_sha256": sha256(json_bytes(row)).hexdigest(), **projection}


PARTIAL_POSITIVE_QFQ = "PARTIAL_TRUNCATED_NON_POSITIVE_QFQ"
CHART_ONLY_CANARY_ROLE = "chart_only_canary"
_CHART_ONLY_CANARY = ("2026-12-07", "600004.SH",
                      "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79")


def _chart_staged_path(day, digest):
    return Path("native_inputs", day, "staged", f"{digest}.json")


def _bound_chart_authority(data_root, record, release_projections=None):
    if release_projections is not None:
        return release_projections.chart_authority(data_root, record)
    day, payload = record["trade_date"], record["payload"]
    input_sha = record["input_sha256"]
    staged, observed = read_json_file(data_root, _chart_staged_path(day, input_sha))
    panel = payload["authority_panel"]
    bound = {key: panel[key] for key in ("generation", "input_sha256", "sha256")}
    if (observed != input_sha or staged["schema"] != MANAGED_SCHEMA or staged["authority_panel"] != bound
            or any(staged[key] != payload[key] for key in (
                "observation_date", "source_refs", "history_price_basis", "history_volume_basis"
            ))):
        raise ValueError("WORKBENCH_TRUNCATED_QFQ_AUTHORITY_UNBOUND")
    return read_authority_manifest(data_root, day, payload["observation_date"], staged), bound


def _truncated_authority_history(data_root, record, symbol, release_projections=None):
    manifest, bound = _bound_chart_authority(data_root, record, release_projections)
    day = record["trade_date"]
    if STOCK_DETAIL_ROLE in record["payload"]["source_refs"]:
        stock_detail_members(day, record["payload"]["source_refs"], manifest)
    rows, truncation = read_positive_authority_suffix(data_root, day, manifest, symbol)
    return rows, {**truncation, "authority_panel": bound}


def _chart_only_canary(data_root, record, symbol, limit, result, basis, evaluation, release_projections=None):
    payload = record["payload"]
    day = record["trade_date"]
    chart_ref = payload["source_refs"].get(CHART_ONLY_CANARY_ROLE)
    source_generation = payload.get("authority_panel", {}).get("generation")
    if (day, symbol, source_generation) != _CHART_ONLY_CANARY or not isinstance(chart_ref, dict):
        return result
    if (chart_ref.get("symbol") != symbol or chart_ref.get("source_date") != day or not evaluation
            or payload.get("history_price_basis") != basis
            or payload.get("history_volume_basis") != "QFQ_EVENT_VOLUME"):
        return result
    try:
        manifest, _ = _bound_chart_authority(data_root, record, release_projections)
        member = manifest["members"][symbol]
        if manifest["generation"] != source_generation or chart_ref["sha256"] != member["sha256"]:
            return result
        _, rows, source = read_authority_prefix(data_root, day, manifest, symbol)
    except (OSError, ValueError, KeyError, TypeError):
        return result
    selector, snapshot = _source_references(record)
    requested = max(1, min(120, limit))
    return {**result, "schema": "V4_WORKBENCH_DAILY_K_V1", "status": "READY", "chart_only": True,
            "chart_source_sha256": source["sha256"], "historical_PIT": False, "selector": selector, "snapshot": snapshot,
            "formula_group_sha256": evaluation["sha256"], "price_basis": basis, "volume_basis": "QFQ_EVENT_VOLUME",
            "rows": [{**row, "trade_date": row["trade_date"].replace("-", "")} for row in rows[-requested:]],
            "cannot_confirm": [], "d35c_coverage": {"status": "CANNOT_CONFIRM", "groups": [],
                                                    "reason": "WORKBENCH_PRICE_ONLY_CANARY"}}


# Precomputed by the original engine on the complete, verified signed prefix.
# The existing daily candle reader still uses only its contiguous positive end.
_SIGNED_PREFIX_D35C_INPUT = (
    "2026-12-07",
    "4e2009341fee913bf9c2e946a18a800729fd34a89edc630c9d3fa07a3869b590",
    "e1983b31819fdc633d79543491868f31d3854726bb64c202a62ca883e7262e06",
)
_SIGNED_PREFIX_D35C = {
    "600060.SH": (
        "ba0a68bc62ff5fda868e2d9769cc6019c70c847caddc7c20555816fbad437ebe",
        "fbdc1b7a6e1b3d7653cbb2b061882c1abf4afb36ffda171295c0e09522a33f91",
        "5f0e7984078cc0160c5af11834fab8136eae7770ff0b3f4f97614dd3320d5c0c",
    ),
    "600827.SH": (
        "8ad0466515e3220acd10c6a57896432216f2f8af9b4debf3323ab9277a2add85",
        "8fd1987955c79fbfe09697c9a1d6ba0337f6b2ff335c14584fef134a96b8aa8c",
        "a0282c56faec26042048eba7daec47f8c2808e73aa09aeb031b3f23ffa9dcec5",
    ),
}


def _signed_prefix_d35c(data_root, record, symbol, truncation, full_rows, display_rows):
    day = record["trade_date"]
    authority, prefix = truncation["authority_panel"], truncation["prefix"]
    binding = _SIGNED_PREFIX_D35C.get(symbol)
    if (not binding or (day, record["input_sha256"], authority["sha256"]) != _SIGNED_PREFIX_D35C_INPUT
            or (prefix["sha256"], prefix["prefix_sha256"]) != binding[:2]):
        return None
    pin = binding[2]
    payload = record["payload"]
    expected = {
        "schema": ORIGINAL_MARK_SCHEMA, "formula_sha256": ORIGINAL_FORMULA_SHA256,
        "engine_sha256": ORIGINAL_ENGINE_SHA256, "source_date": day,
        "published_input_sha256": record["input_sha256"], "authority_panel": authority, "prefix": prefix,
        "historical_PIT": False, "price_basis": payload["history_price_basis"],
        "volume_basis": payload["history_volume_basis"], **SAFETY_FLAGS,
    }
    try:
        bundle = read_original_bundle(data_root, day, pin)
        if any(bundle.get(field) != value for field, value in expected.items()):
            return None
        items = bundle["items"]
        if not isinstance(items, dict) or set(items) != {symbol}:
            return None
        item = items[symbol]
        if (not valid_original_item(item, full_rows) or item["status"] != "READY"
                or item["source_sha256"] != prefix["prefix_sha256"] or not drawable_chart_lines(item["lines"])):
            return None
        sidecar = {"path": f"v4_core://native_inputs/{day}/staged/{pin}.json", "sha256": pin}
        return project_chart_marks(sidecar, item, display_rows)
    except (OSError, ValueError, KeyError, TypeError, PublicationUnavailable):
        return None


def _native_daily_chart(data_root, record, symbol, limit, binding=None, release_projections=None):
    payload = record["payload"]
    identity = day_identity(record, binding)
    unavailable = {"status": "CANNOT_CONFIRM", "groups": [],
                   "reason": "WORKBENCH_D35C_COVERAGE_UNATTESTED"}
    coverage = payload.get("d35c_coverage", {}).get("symbols", {}).get(symbol, unavailable)
    groups = coverage["groups"]
    result = {**identity, "symbol": symbol, "status": "CANNOT_CONFIRM", "rows": [],
              "cannot_confirm": [_display_gap(payload, symbol, "daily_k") or "BOUND_QFQ_DAILY_CHART_UNAVAILABLE"],
              "d35c_coverage": {"status": "CANNOT_CONFIRM", "groups": groups,
                                "reason": _display_gap(payload, symbol, "original_d35c")
                                or "WORKBENCH_D35C_HISTORY_UNAVAILABLE"}, **SAFETY_FLAGS}
    basis = f"QFQ_ASOF_{record['trade_date'].replace('-', '')}"
    digest = payload["history_sha256"].get(symbol)
    evaluation = payload["source_refs"].get("formula_evaluation")
    detail = symbol in payload["source_refs"].get(STOCK_DETAIL_ROLE, {}).get("members", {})
    if not detail and "d35c_coverage" in payload and symbol not in payload["d35c_coverage"]["symbols"]:
        return _chart_only_canary(data_root, record, symbol, limit, result, basis, evaluation, release_projections)
    if (not evaluation or payload["history_price_basis"] != basis
            or payload["history_volume_basis"] != "QFQ_EVENT_VOLUME"):
        return result
    if not digest:
        reason = "WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE"
        if not payload.get("authority_panel") or (not detail and _display_gap(payload, symbol, "daily_k") != reason):
            return result
        try:
            suffix, truncation = _truncated_authority_history(data_root, record, symbol, release_projections)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return result
        requested = max(1, min(120, limit))
        selector, snapshot = _source_references(record)
        display_rows = [{**row, "trade_date": row["trade_date"].replace("-", "")}
                        for row in suffix[-requested:]]
        response = {
            **result, "schema": "V4_WORKBENCH_DAILY_K_V1", "status": PARTIAL_POSITIVE_QFQ,
            "cannot_confirm": [reason],
            "d35c_coverage": {"status": "CANNOT_CONFIRM", "groups": groups, "reason": reason},
            "historical_PIT": False, "selector": selector, "snapshot": snapshot,
            "formula_group_sha256": evaluation["sha256"], "price_basis": basis,
            "volume_basis": "QFQ_EVENT_VOLUME", "truncation": truncation,
            "rows": display_rows,
        }
        original = _signed_prefix_d35c(data_root, record, symbol, truncation, suffix[-120:], display_rows)
        if original is not None:
            chart_bindings = {key: response[key] for key in (
                "symbol", "selector", "snapshot", "formula_group_sha256", "price_basis", "volume_basis")}
            response["original_marks"] = {**identity, **chart_bindings, **original}
        return response
    display = "display_readiness" in payload
    try:
        history = read_chart_checkpoint(data_root, record["trade_date"], symbol, record["input_sha256"],
                                        digest, display=display)
    except (OSError, ValueError, KeyError, IndexError):
        return result
    full_rows = history["rows"][-120:]
    requested = max(1, min(120, limit))
    if (_display_gap(payload, symbol, "daily_k") == "WORKBENCH_QFQ_EXACT_120_WINDOW_TOO_SHORT"
            and len(full_rows) < requested):
        return result
    display_rows = [{**row, "trade_date": row["trade_date"].replace("-", "")}
                    for row in full_rows[-requested:]]
    selector, snapshot = _source_references(record)
    chart_bindings = {"symbol": symbol, "selector": selector, "snapshot": snapshot,
                      "formula_group_sha256": evaluation["sha256"], "price_basis": basis,
                      "volume_basis": "QFQ_EVENT_VOLUME"}
    original = None
    if display:
        item = history.get("original_d35c")
        if item and item["chart_rows_sha256"] == chart_rows_sha256(full_rows):
            path = chart_checkpoint_path(record["trade_date"], symbol, record["input_sha256"], display=True)
            original = project_chart_marks({"path": f"v4_core://{path}", "sha256": digest}, item, display_rows)
    else:
        original = original_chart_marks(data_root, record["trade_date"], payload.get("original_d35c"),
                                        symbol, full_rows, display_rows)
    if original is not None:
        coverage = {**coverage, "status": original["status"], "chart_rows_sha256": original["chart_rows_sha256"],
                    "reason": None if original["status"] == "READY" else "WORKBENCH_D35C_UNRESOLVED_CONDITIONS"}
    elif coverage["status"] in {"READY", "PARTIAL_WITH_UNKNOWN"}:
        coverage = {"groups": groups, "status": "CANNOT_CONFIRM", "reason": "WORKBENCH_D35C_EXACT_VIEWPORT_UNAVAILABLE"}
    return {**identity, **chart_bindings, "schema": "V4_WORKBENCH_DAILY_K_V1", "status": "READY",
            "d35c_coverage": coverage,
            "historical_PIT": False, "rows": display_rows,
            **({"original_marks": {**identity, **chart_bindings, **original}} if original else {}), **SAFETY_FLAGS}


def _bound_original_score(record, symbol, release_projections):
    """Read a gap-only score artifact produced by the dated original scorer."""
    header = _original_display_header(record) if release_projections is not None else None
    if header is None:
        return None
    day = header["source_date"]
    panel = header["authority_panel"]
    payload = record["payload"]
    refs = payload.get("source_refs", {})
    formula = refs.get("formula_evaluation", {})
    numeric = formula.get("numeric_manifest_sha256")
    if (not SHA256.fullmatch(str(numeric)) or formula.get("numeric_input_sha256") != panel["input_sha256"]
            or formula.get("numeric_selector_sha256") != header["selector_sha256"]
            or not any(row["symbol"] == symbol and row.get("eligible_candidate") is True for row in payload.get("rows", ()))):
        return None
    day_number = day.replace("-", "")
    basis = {"asof_date": int(day_number), "price_basis": "QFQ_ASOF", "volume_basis": header["history_volume_basis"],
             "amount_basis": "RAW_TURNOVER"}
    expected = {
        "schema": "v4.workbench_bound_original_score_projection.v1", "source_date": day,
        "observation_date": header["observation_date"], "source_input_sha256": header["source_input_sha256"],
        "source_generation": panel["generation"], "authority_input_sha256": panel["input_sha256"],
        "numeric_manifest_sha256": numeric, "selector_sha256": header["selector_sha256"], "price_basis": basis,
    }
    try:
        ref = release_projections.reference("original_scores", expected)
        selected = release_projections.read_member("original_scores", expected, symbol)
        if ref is None or selected is None:
            return None
        bundle, row = selected
        if (bundle.keys() != expected.keys() | SAFETY_FLAGS.keys() | {"rules"}
                or any(bundle[key] is not value for key, value in SAFETY_FLAGS.items())):
            return None
        rules = bundle["rules"]
        cache, action, hold = row["cache_identity"], row["action"], row["hold_score"]
        qualification = cache["qualification"]
        writer = row["writer_provenance"]
        if (row["trade_date"] != day_number or row["symbol"] != symbol or row["historical_PIT"] is not False
                or row["status"] != "MATERIALIZED" or writer["module"] != "materialize_workbench_score_action.py"
                or not SHA256.fullmatch(writer["sha256"])
                or any(row.get(key) is not value for key, value in SAFETY_FLAGS.items())
                or cache["trade_date"] != day_number or cache["symbol"] != symbol or cache["price_basis"] != basis
                or cache["rules"] != rules or not SHA256.fullmatch(cache["prefix_sha256"])
                or not all(SHA256.fullmatch(digest) for digest in rules.values())
                or not {"a_share_kb_hold_score_v1.json", "a_share_kb_action_v1.json"} <= rules.keys()
                or qualification["status"] != "CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH"
                or not SHA256.fullmatch(qualification["evidence_sha256"])
                or action["kb_action_rule_sha256"] != rules["a_share_kb_action_v1.json"]):
            return None
        score, low, high = (hold[f"kb_hold_score{suffix}"] for suffix in ("", "_min", "_max"))
        status = hold["kb_hold_score_status"]
        if (type(low) is not int or type(high) is not int or not 0 <= low <= high <= 5
                or not ((status == "COMPLETE" and type(score) is int and low == high == score)
                        or (status == "PARTIAL_UNKNOWN" and score is None and low < high))):
            return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return row, {**ref, "numeric_manifest_sha256": numeric}


def _bound_close_chart_projection(record, symbol, limit, result, release_projections):
    """Read a release-pinned price projection without modifying the owner record."""
    if release_projections is None:
        return result
    day, payload = record["trade_date"], record["payload"]
    if _display_gap(payload, symbol, "daily_k") != "WORKBENCH_CURRENT_AUTHORITY_PREFIX_UNBOUND":
        return result
    source = _original_display_header(record)
    if source is None:
        return result
    header = {key: value for key, value in source.items() if key not in {"formula_sha256", "engine_sha256"}}
    header["schema"] = "v4.workbench_bound_close_chart_projection.v1"
    panel = header["authority_panel"]
    candidate = next((row for row in payload["rows"] if row["symbol"] == symbol and row.get("eligible_candidate") is True), None)
    quote = payload.get("close_reference", {}).get(symbol)
    if (not candidate or not quote or quote["price"] != candidate.get("source_close")
            or quote["amount_source"] != candidate.get("amount_cny")):
        return result
    try:
        ref = release_projections.reference("close_prices", header)
        selected = release_projections.read_member("close_prices", header, symbol)
        if ref is None or selected is None:
            return result
        bundle, member = selected
        if (bundle.keys() != header.keys() | SAFETY_FLAGS.keys()
                or any(bundle[key] is not value for key, value in SAFETY_FLAGS.items())):
            return result
        fields = {"rows", "prefix_file_sha256", "prefix_sha256", "full_prefix_rows", "positive_suffix_rows",
                  "last_nonpositive_date"}
        bars = member["rows"]
        count, suffix, cutoff = (member[key] for key in ("full_prefix_rows", "positive_suffix_rows", "last_nonpositive_date"))
        if (member.keys() != fields or len(bars) != 120 or type(count) is not int or type(suffix) is not int
                or not 120 <= suffix < count or trade_date(cutoff) != cutoff or cutoff >= bars[0]["trade_date"]
                or any(not SHA256.fullmatch(member[key]) for key in ("prefix_file_sha256", "prefix_sha256"))):
            return result
        rows = validate_workbench_history(symbol, bars, {"close": quote["price"]}, day)
        if rows != bars or rows[-1]["amount_cny"] != quote["amount_source"]:
            return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        return result
    reason = "WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE"
    selector, snapshot = _source_references(record)
    return {**result, "schema": "V4_WORKBENCH_DAILY_K_V1", "status": PARTIAL_POSITIVE_QFQ,
            "chart_source_sha256": ref["sha256"], "historical_PIT": False, "selector": selector, "snapshot": snapshot,
            "formula_group_sha256": payload["source_refs"].get("formula_evaluation", {}).get("sha256"),
            "price_basis": header["history_price_basis"], "volume_basis": header["history_volume_basis"],
            "cannot_confirm": [reason],
            "d35c_coverage": {**result["d35c_coverage"], "status": "CANNOT_CONFIRM", "reason": reason},
            "truncation": {"authority_panel": panel, "prefix": {"sha256": member["prefix_file_sha256"],
                           "prefix_sha256": member["prefix_sha256"], "rows": count},
                           "discarded_rows": count - suffix, "positive_suffix_rows": suffix,
                           "last_nonpositive_date": cutoff},
            "rows": [{**row, "trade_date": row["trade_date"].replace("-", "")} for row in rows[-max(1, min(120, limit)):]]}


def _daily_chart_with_prices(data_root, record, symbol, limit, binding, release_projections):
    result = _native_daily_chart(data_root, record, symbol, limit, binding, release_projections)
    return result if result["rows"] else _bound_close_chart_projection(record, symbol, limit, result, release_projections)


_ORIGINAL_INDICATOR_NAMES = frozenset({"BBI", "K", "D", "J"})


def _original_display_header(record):
    day, payload = record["trade_date"], record["payload"]
    panel = payload.get("authority_panel", {})
    authority = {key: panel.get(key) for key in ("generation", "input_sha256", "sha256")}
    selector = payload.get("source_refs", {}).get("selector_close", {}).get("sha256")
    basis = f"QFQ_ASOF_{day.replace('-', '')}"
    if (not all(SHA256.fullmatch(str(value)) for value in (*authority.values(), selector, record["input_sha256"]))
            or payload.get("history_price_basis") != basis or payload.get("history_volume_basis") != "QFQ_EVENT_VOLUME"
            or any(payload.get(key) is not value for key, value in SAFETY_FLAGS.items())):
        return None
    return {
        "schema": "v4.workbench_bound_original_display.v1", "source_date": day,
        "observation_date": payload["observation_date"], "source_input_sha256": record["input_sha256"],
        "authority_panel": authority, "selector_sha256": selector,
        "history_price_basis": basis, "history_volume_basis": "QFQ_EVENT_VOLUME",
        "formula_sha256": ORIGINAL_FORMULA_SHA256, "engine_sha256": ORIGINAL_ENGINE_SHA256,
    }


def _valid_original_indicators(indicators, rows):
    if not isinstance(indicators, dict) or indicators.keys() != _ORIGINAL_INDICATOR_NAMES:
        return False
    dates = [row["trade_date"] for row in rows]
    return all(
        isinstance(points, list) and len(points) == len(dates)
        and all(isinstance(point, dict) and point.keys() == {"trade_date", "y"}
                and point["trade_date"] == date and (point["y"] is None or _decimal(point["y"]))
                for date, point in zip(dates, points, strict=True))
        for points in indicators.values()
    )


def _bound_original_display(data_root, record, result, binding, release_projections):
    if release_projections is None or not result["rows"]:
        return result
    header = _original_display_header(record)
    if header is None:
        return result
    symbol = result["symbol"]
    panel = header["authority_panel"]
    try:
        ref = release_projections.reference("original_display", header)
        selected = release_projections.read_member("original_display", header, symbol)
        if ref is None or selected is None:
            return result
        bundle, member = selected
        if (bundle.keys() != header.keys() | SAFETY_FLAGS.keys()
                or any(bundle[key] is not value for key, value in SAFETY_FLAGS.items())):
            return result
        if member.keys() != {"prefix_file_sha256", "prefix_sha256", "original_item", "original_indicators"}:
            return result
        display_rows = result["rows"]
        full_rows = (display_rows if len(display_rows) == 120
                     else _daily_chart_with_prices(data_root, record, symbol, 120, binding, release_projections)["rows"])
        if len(full_rows) != 120 or display_rows != full_rows[-len(display_rows):]:
            return result
        if result["status"] == PARTIAL_POSITIVE_QFQ:
            truncation = result["truncation"]
            if truncation["authority_panel"] != panel:
                return result
            prefix = truncation["prefix"]
        else:
            manifest, _ = _bound_chart_authority(data_root, record, release_projections)
            prefix = manifest["members"][symbol]
        item, indicators = member["original_item"], member["original_indicators"]
        if (member["prefix_file_sha256"] != prefix["sha256"] or member["prefix_sha256"] != prefix["prefix_sha256"]
                or item["source_sha256"] != prefix["prefix_sha256"] or not valid_original_item(item, full_rows)
                or not drawable_chart_lines(item["lines"]) or not _valid_original_indicators(indicators, full_rows)):
            return result
        sidecar = {key: ref[key] for key in ("path", "sha256")}
        marks = project_chart_marks(sidecar, item, display_rows)
        if marks is None:
            return result
        old_marks = result.get("original_marks")
        if old_marks is not None and any(old_marks[key] != marks[key] for key in (
                "source_sha256", "chart_rows_sha256", "marks", "lines", "status", "unresolved_conditions")):
            return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        return result
    if old_marks is None:
        chart_bindings = {key: result[key] for key in (
            "symbol", "source_date", "generation", "input_sha256", "numeric_manifest", "selector", "snapshot",
            "formula_group_sha256", "price_basis", "volume_basis") if key in result}
        result = {**result, "original_marks": {**chart_bindings, **marks}}
    return {**result, "original_display": {
        "schema": header["schema"], "sha256": ref["sha256"], "authority_panel": panel,
        "source_sha256": member["prefix_sha256"], "prefix_file_sha256": member["prefix_file_sha256"],
        "indicators": {name: points[-len(display_rows):] for name, points in indicators.items()},
    }}


def native_daily_chart(data_root, record, symbol, limit, binding=None, release_projections=None):
    if binding is not None and binding.requested_owner_id is not None:
        release_projections = None
    result = _daily_chart_with_prices(data_root, record, symbol, limit, binding, release_projections)
    return _bound_original_display(data_root, record, result, binding, release_projections)


class DisplayReadbackFailure(PublicationUnavailable):
    """The staged record failed the projections shared with the default UI routes."""


def _verify_price_only_canary(data_root, record, bound, marks_date):
    payload = record["payload"]
    refs = payload["source_refs"]
    chart_only = refs.get(CHART_ONLY_CANARY_ROLE)
    if chart_only is None:
        return
    symbol = chart_only.get("symbol")
    detail = refs.get(STOCK_DETAIL_ROLE, {}).get("members", {}).get(symbol)
    has_checkpoint = symbol in payload["history_sha256"]
    if (symbol in payload["d35c_coverage"]["symbols"]
            or any(row["symbol"] == symbol for row in payload["rows"] + payload["top200"])
            or has_checkpoint and (detail is None or detail != chart_only.get("sha256"))):
        raise DisplayReadbackFailure("WORKBENCH_PRICE_ONLY_CANARY_SCOPE_CONFLICT")
    for limit in (60, 120):
        chart = native_daily_chart(data_root, record, symbol, limit)
        dates = [row["trade_date"] for row in chart["rows"]]
        if (not bound(chart) or chart["symbol"] != symbol or chart["status"] != "READY"
                or len(dates) != limit or dates != sorted(set(dates)) or dates[-1] != marks_date
                or chart["d35c_coverage"]["groups"] != []):
            raise DisplayReadbackFailure("WORKBENCH_PRICE_ONLY_CANARY_READBACK_INVALID")
        if has_checkpoint:
            original = chart.get("original_marks", {})
            lines = original.get("lines")
            if (chart.get("chart_only") is True or not bound(original)
                    or original.get("status") not in {"READY", "PARTIAL_WITH_UNKNOWN"}
                    or not valid_chart_lines(lines, dates) or not drawable_chart_lines(lines)):
                raise DisplayReadbackFailure("WORKBENCH_EXACT_DETAIL_CANARY_READBACK_INVALID")
        elif chart.get("chart_only") is not True or chart.get("chart_source_sha256") != chart_only.get("sha256"):
            raise DisplayReadbackFailure("WORKBENCH_PRICE_ONLY_CANARY_READBACK_INVALID")


def verify_staged_display(data_root, record):
    """Check the candidate's actual page reads while its composite commit is still private."""
    payload = record["payload"]
    identity = day_identity(record)
    day = day_view(record)
    top = top200_view(record)
    quotes = day["source_close_reference"]
    readiness = payload["display_readiness"]
    managed_snapshot = ("authority_panel" in payload and readiness.get("snapshot_status") == "READY")
    marks_date = record["trade_date"].replace("-", "")
    allowed_marks = {"READY", "PARTIAL_WITH_UNKNOWN"} if "authority_panel" in payload else {"READY"}

    def bound(value):
        return all(value.get(key) == expected for key, expected in identity.items())

    if (not bound(day) or not bound(quotes) or not bound(top)
            or day["schema"] != "RESEARCH_SYSTEM_DAY_V1"
            or day["formula_groups"]["status"] not in {"READY", "READY_EMPTY", "PARTIAL"}
            or day["formula_groups"]["group_counts"] != {
                group: item["count"] for group, item in _read_formula_group_evidence(payload).items()
            }
            or quotes.get("status") != "BOUND_SOURCE_CLOSE"
            or top["status"] != "READY"
            or top["top200_count"] != 200 or len(top["top200"]) != 200
            or len({row["symbol"] for row in top["top200"]}) != 200):
        raise DisplayReadbackFailure("WORKBENCH_DISPLAY_DAY_READBACK_INVALID")

    if managed_snapshot:
        required = {symbol for symbol, info in payload["d35c_coverage"]["symbols"].items()
                    if info["groups"] != ["perfect_pattern"]}
        snapshot_quotes = quotes.get("rows", {})
        if (not required & snapshot_quotes.keys() or readiness["snapshot_quote_count"] != len(required & snapshot_quotes.keys())
                or any(row.get("symbol") != symbol or any(type(row.get(field)) not in (int, float)
                       or not isfinite(row[field]) for field in ("price", "amount_source"))
                       or row["price"] <= 0 or row["amount_source"] < 0 for symbol, row in snapshot_quotes.items())):
            raise DisplayReadbackFailure("WORKBENCH_MANAGED_DAY_CLOSE_READBACK_INVALID")
    _verify_price_only_canary(data_root, record, bound, marks_date)
    canaries = readiness["canary_symbols"]
    expected_canaries = readiness["complete_count"] if managed_snapshot else readiness["required_count"]
    if len(set(canaries)) != len(canaries) or len(canaries) < min(3, expected_canaries):
        raise DisplayReadbackFailure("WORKBENCH_DISPLAY_CANARIES_UNBOUND")
    for symbol in canaries:
        quote = quotes["rows"].get(symbol, {})
        values = tuple(quote.get(field) for field in ("price", "change_percent_source", "amount_source"))
        if (quote.get("symbol") != symbol or any(type(val) not in (int, float) or not isfinite(val) for val in values)
                or values[0] <= 0 or values[2] < 0):
            raise DisplayReadbackFailure(f"WORKBENCH_DISPLAY_QUOTE_READBACK_INVALID:{symbol}")
        for limit in (60, 120):
            chart = native_daily_chart(data_root, record, symbol, limit)
            rows = chart["rows"]
            dates = [row["trade_date"] for row in rows]
            original = chart.get("original_marks", {})
            lines = original.get("lines")
            if (not bound(chart) or not bound(original) or chart.get("schema") != "V4_WORKBENCH_DAILY_K_V1"
                    or chart["status"] != "READY" or chart["symbol"] != symbol or len(rows) != limit
                    or dates != sorted(set(dates)) or dates[-1] != marks_date
                    or rows[-1]["close"] != values[0] or rows[-1]["amount_cny"] != values[2]
                    or original.get("status") not in allowed_marks or not valid_chart_lines(lines, dates)
                    or not drawable_chart_lines(lines)):
                raise DisplayReadbackFailure(f"WORKBENCH_DISPLAY_CHART_READBACK_INVALID:{symbol}:{limit}")
        research = single_research_view(record, symbol)
        hold = (research["row"] or {}).get("hold_score", {})
        value = hold.get("kb_hold_score")
        if (not bound(research) or research["status"] != "MATERIALIZED" or research["symbol"] != symbol
                or hold.get("kb_hold_score_status") != "COMPLETE" or type(value) is not int or not 0 <= value <= 5):
            raise DisplayReadbackFailure(f"WORKBENCH_DISPLAY_SCORE_READBACK_INVALID:{symbol}")


def read_hk_checkpoint(native, record, symbol):
    body = record["payload"]
    entry = body.get("history", {}).get(symbol)
    if not entry:
        return None
    filename = f"{body['source_date']}-{record['input_sha256']}.json"
    try:
        obj, digest = read_json_file(native.root, Path("workbench_history") / symbol / filename)
    except (OSError, ValueError):
        return None
    if (digest != entry["sha256"] or obj.get("symbol") != symbol
            or obj.get("source_date") != body["source_date"]
            or obj.get("source_input_sha256") != record["input_sha256"]
            or len(obj.get("rows", [])) != entry["count"]):
        return None
    return obj["rows"]


def native_hk_daily_chart(index, source_date, symbol, limit, revision=None):
    result = {"schema": "v4.native_workbench_hk_daily_chart.v1", "source_date": source_date,
              "symbol": symbol, "market": "HK", "status": "CANNOT_CONFIRM", "rows": [],
              "cannot_confirm": ["BOUND_HK_DAILY_CHART_UNAVAILABLE"], **SAFETY_FLAGS}
    if index is None:
        return result
    native = index.native
    head = native.manifests.active()
    suffix = f"/{KIND}/{HK_DAILY_SLOT}"
    owner_date = None
    if head and revision is not None:
        try:
            head = native.manifests.resolve(revision, head=head)
        except PublicationUnavailable as original:
            for snapshot in native.manifests.history(head):
                owner_date = next((key.split("/", 1)[0] for key, identifier in snapshot.references.items()
                                   if key.endswith(suffix) and identifier == revision), None)
                if owner_date is not None:
                    head = snapshot
                    break
            if owner_date is None:
                raise original
    if head:
        if owner_date:
            dates = [owner_date]
            result.update({"revision": revision, "revision_scope": "OWNER_ONLY", "composite_publication_id": None})
        else:
            dates = sorted((key.split("/", 1)[0] for key in head.references if key.endswith(suffix)), reverse=True)
            result.update({"revision": head.publication_id, "composite_publication_id": head.publication_id})
    else:
        dates = native.dates_for(KIND, HK_DAILY_SLOT)
    source_bound = False
    for observation in dates:
        record = (native.read_pinned(head, observation, KIND, HK_DAILY_SLOT) if head else
                  native.read(observation, KIND, HK_DAILY_SLOT, publication_id=revision))
        if not record or record["payload"].get("source_date") != source_date:
            continue
        source_bound = True
        bars = read_hk_checkpoint(native, record, symbol)
        if bars:
            body = record["payload"]
            entry = body["history"][symbol]
            quarantine = entry.get("quarantined_dates", {})
            return {**result, "status": "PARTIAL" if quarantine else "READY",
                    "cannot_confirm": sorted(set(quarantine.values())), "rows": bars[-max(1, min(120, limit)):],
                    "observation_date": observation, "generation": record["publication_id"],
                    "input_sha256": record["input_sha256"], "price_basis": entry["price_basis"],
                    "volume_basis": entry["volume_basis"], "currency": "HKD", "historical_PIT": False,
                    "history": entry, "window_limit": body["window_gaps"].get(symbol)}
    if head and revision is not None and not source_bound:
        raise PublicationUnavailable("NATIVE_COMPOSITE_HK_DATE_UNBOUND")
    return result
