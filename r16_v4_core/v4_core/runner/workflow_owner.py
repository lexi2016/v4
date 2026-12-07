"""Scheduled native V4 owner for the four research workflows.

Collectors provide dated SHA-256-bound inputs under the isolated data root.
Publications and receipts are produced locally even when no legacy service exists.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from unicodedata import normalize

from v4_core.config import V4Config, assert_disk_space
from v4_core.contracts.a_share_instruments import a_share_instrument_rejection
from v4_core.contracts.native_stock_evidence import native_stock_evidence, post_close_quote
from v4_core.contracts.publication import trade_date
from v4_core.contracts.research_day import bound_daily_archive, daily_row_matches_hourly_ref
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.contracts.workbench import CONTEXT_ROLE, CONTEXT_SLOT, HK_DAILY_ROLE, HK_DAILY_SLOT, KIND as WORKBENCH_KIND
from v4_core.contracts.workbench import SLOT as WORKBENCH_SLOT
from v4_core.contracts.workflows import (
    HK_CLOSE_ROLES,
    EXECUTION_MODES, HOURLY_RESEARCH_SLOTS, SAFE, SHA256, STAGE_CLOCKS, ZONE, aware_timestamp, safe_record, timestamp,
)
from v4_core.publications import NativePublications, PublicationUnavailable, read_json_file
from v4_core.read_models.workbench_native import DisplayReadbackFailure, verify_staged_display
from v4_core.runner.a_daily_verified_backfill import BACKFILL_ROLE
from v4_core.read_models.manager_evidence import workbench_oversold_inputs, workbench_us_issuer_lane
from v4_core.runner.evidence import DatedInputs, EvidenceError, FileEvidence, symbol
from v4_core.runner.main_windows import _stage_symbol, verify_native_stage7_minutes
from v4_core.runner.native_d1 import (
    POOL_MARKETS as _POOL_MARKETS, PREPARED_MODE, STAGE7_CARRY_SCHEMA, STAGE7_POOL, authority_bound_prior, build_d1,
    available_adjacent_sessions, next_market_session_binding, next_stage7_calendar, stage7_review_pool, stage7_supplement,
)
from v4_core.runner.native_capture import (
    REAL_CAPTURE, STAGING_SCHEMA, _read_local, _staged, bounded_error_reason, d1_preparation_cutoff,
    futu_close_review, replay_asof,
    role_cutoff, validate_capture_member,
)
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.native_workbench import (
    ROLE as WORKBENCH_ROLE, build_hk_workbench, prepare_workbench_product,
    read_workbench_publication_inputs, validate_workbench_input, validate_workbench_source_header,
)
from v4_core.runner.workbench_authority import MANAGED_SCHEMA, read_authority_manifest
from v4_core.runner.native_research import build_hk_close, build_hourly_archive
from v4_core.runner.hourly_transform import build_research_lane_snapshot
from v4_core.runner.replay_transform import FORMAL_POOL_PROXY_SCOPE, build_daily_replay_payload
from v4_core.runner.plan import CLAIM_WINDOW, POST_CLOSE_FALLBACKS
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_post_close import admitted_workbench, d1_has_a_input, exact_product, review_board_materialized
from v4_core.runner.state import ConcurrentHistoryChange, WriterBusy, file_identity, json_bytes, publish_json, writer_lease
from v4_core.strategies.manager_oversold import run_oversold
from v4_core.strategies.manager_us.common import validate_context
from v4_core.strategies.manager_us.mapping import run_us_mapping
from v4_core.strategies.stage_scoring import rank_a_stage_rows, rank_hk_stage_rows

_REVIEW_CLOCKS = ("09:25", "09:35", "10:00", "11:30", "14:00", "15:00")
_MANAGER_LANES = ("us_mapping", "oversold", "announcement", "hk_core", "review")
_MANAGER_PHASE = {"0925": "PREOPEN", "1630": "NEXT_DAY"}
_MANAGER_WORKBENCH_ROLE = "manager/workbench-research"
_CONTRACT = "v4.native_workflow_inputs.v1"
_DROP_CONTRACT = "v4.native_workflow_input_drop.v1"
_STAGE_DERIVED_ROLES = frozenset({
    *(f"review/{clock.replace(':', '')}" for clock in _REVIEW_CLOCKS),
    "manager/0925", "manager/0940", "manager/1630",
})
_INGRESS_ROLES = frozenset({
    *(f"stage/{key}" for key in STAGE_CLOCKS), *(f"observation/{key}" for key in STAGE_CLOCKS),
    *(f"research/{slot}" for slot in HOURLY_RESEARCH_SLOTS),
    "pool/d1", "preopen/0700", "stocks/exact", "review/close", WORKBENCH_ROLE,
    HK_DAILY_ROLE, CONTEXT_ROLE, HK_CLOSE_ROLES["hk_ingest"], HK_CLOSE_ROLES["hk_cache_write"],
    *_STAGE_DERIVED_ROLES, "announcements/exact", "announcements/connect-membership", "announcements/connect-membership-late", _MANAGER_WORKBENCH_ROLE,
})


def role_window(role: str) -> str:
    kind, slot = role.split("/")
    if kind in {"stage", "observation"}:
        return STAGE_CLOCKS.get(slot, "").replace(":", "")
    return {"pool/d1": "0925", "preopen/0700": "0700", "review/close": "2115", "stocks/exact": "1540",
            "announcements/exact": "1540", "announcements/connect-membership": "0800", "announcements/connect-membership-late": "1540",
            HK_DAILY_ROLE: "0800", CONTEXT_ROLE: "0830",
            WORKBENCH_ROLE: "1610", _MANAGER_WORKBENCH_ROLE: "1610"}.get(role, slot)


def _object(value, error: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(error)
    return value


def _array(value, error: str) -> list:
    if not isinstance(value, list):
        raise ValueError(error)
    return value


def _selection(row: dict, day: str, market: str) -> dict:
    if not safe_record(row) or trade_date(row.get("trade_date", day)) != day:
        raise ValueError("NATIVE_SECURITY_DATE_OR_SAFETY_INVALID")
    if market not in {"A", "HK"} or row.get("market", market) != market:
        raise ValueError("NATIVE_SECURITY_MARKET_INVALID")
    code = symbol(row.get("symbol") or row.get("stock_code"), market)
    name = row.get("name") or row.get("stock_name")
    name = name.strip() if isinstance(name, str) else None
    if name and name.upper() in {code, code.split(".")[0], ".".join(reversed(code.split(".")))}:
        name = None
    recommendation = row.get("recommendation_status") or row.get("owner_selection_status") or "CANNOT_CONFIRM"
    if recommendation not in {"WATCH_ONLY", "CANNOT_CONFIRM", "RESEARCH_ONLY"}:
        raise ValueError("NATIVE_SECURITY_RECOMMENDATION_INVALID")
    return {**row, "symbol": code, "market": market, "trade_date": day, "name": name,
            "recommendation_status": recommendation, **SAFE}


def _stage(day: str, stage: str, source: dict, asof: datetime, *, afterfact: bool = False) -> dict:
    output = {}
    groups = _object(source.get("markets"), "NATIVE_STAGE_MARKETS_UNAVAILABLE")
    for market, value in groups.items():
        group = _object(value, "NATIVE_STAGE_MARKET_INVALID")
        if not safe_record(group):
            raise ValueError("NATIVE_STAGE_SAFETY_INVALID")
        cutoff_value = group.get("cutoff_at")
        cutoff = timestamp(cutoff_value, day)
        if cutoff > asof:
            raise ValueError("NATIVE_STAGE_CUTOFF_AFTER_OBSERVATION")
        scheduled = datetime.fromisoformat(f"{day}T{STAGE_CLOCKS[stage]}:00+08:00")
        if not afterfact and cutoff > scheduled:
            raise ValueError("FORMAL_STAGE_SOURCE_AFTER_SCHEDULED_CUTOFF")
        if "candidate_rows" in group:
            if "rows" in group:
                raise ValueError("NATIVE_STAGE_AMBIGUOUS_RAW_AND_PRESELECTED")
            candidates = _array(group["candidate_rows"], "NATIVE_STAGE_RAW_CANDIDATES_UNAVAILABLE")
            validated = []
            for record in candidates:
                item = _object(record, "NATIVE_STAGE_RAW_ROW_INVALID")
                if timestamp(item.get("available_at"), day) > cutoff:
                    raise ValueError("NATIVE_STAGE_RAW_INCLUDED_AFTER_CUTOFF")
                validated.append({**_selection(item, day, market), "recommendation_status": "WATCH_ONLY"})
            if len({row["symbol"] for row in validated}) != len(validated):
                raise ValueError("NATIVE_STAGE_DUPLICATE_SECURITY")
            raw = (rank_a_stage_rows(validated, stage, limit=10) if market == "A"
                   else rank_hk_stage_rows(validated, limit=10))
            data_origin = "NATIVE_RAW_RANKED"
        else:
            raw = _array(group.get("rows"), "NATIVE_STAGE_ROWS_UNAVAILABLE")
            data_origin = "ATTESTED_PRESELECTED_INPUT"
        rows = []
        codes = set()
        for row in raw:
            item = _selection(_object(row, "NATIVE_STAGE_ROW_INVALID"), day, market)
            if item["symbol"] in codes:
                raise ValueError("NATIVE_STAGE_DUPLICATE_SECURITY")
            codes.add(item["symbol"])
            rows.append({**item, "rank": len(rows) + 1, "data_cutoff": cutoff_value,
                         "owner_selection_status": item["recommendation_status"]})
        if not rows and group.get("status") != "READY_EMPTY":
            raise ValueError("NATIVE_STAGE_EMPTY_WITHOUT_PROOF")
        output[market] = {
            "rows": rows, "data_completeness": ("READY_EMPTY" if not rows else "READY" if group.get("status") == "READY" else "PARTIAL"),
            "gaps": _array(group.get("gaps", []), "NATIVE_STAGE_GAPS_INVALID"), "cutoff_at": cutoff_value,
            "data_origin": data_origin, "source_rows": len(validated) if data_origin == "NATIVE_RAW_RANKED" else len(raw),
        }
    if not output or stage not in STAGE_CLOCKS:
        raise ValueError("NATIVE_STAGE_SCOPE_UNAVAILABLE")
    return {"stage": stage, "markets": output}


def _pools(day: str, source: dict) -> dict:
    groups = _object(source.get("pools"), "NATIVE_PRESELECTION_POOLS_UNAVAILABLE")
    if not groups:
        raise ValueError("NATIVE_PRESELECTION_UNVERIFIED_EMPTY")
    output, rejected = {}, {}
    for lane, value in groups.items():
        market = _POOL_MARKETS.get(lane)
        if market is None:
            rejected[lane] = "NATIVE_PRESELECTION_SCOPE_UNKNOWN"
            continue
        try:
            rows = _array(value, "NATIVE_PRESELECTION_ROWS_UNAVAILABLE")
            unique = {}
            for row in rows:
                item = _selection(_object(row, "NATIVE_PRESELECTION_ROW_INVALID"), day, market)
                previous = unique.get(item["symbol"])
                if previous is not None and item != previous:
                    raise ValueError("NATIVE_PRESELECTION_CONFLICTING_DUPLICATE")
                unique[item["symbol"]] = item
        except (EvidenceError, TypeError, ValueError) as exc:
            rejected[lane] = str(exc)
            continue
        output[lane] = {"market": market, "rows": list(unique.values())}
    gaps = sorted(set(_POOL_MARKETS) - groups.keys())
    gaps.extend(f"{lane}:{rejected[lane]}" for lane in sorted(rejected))
    return {"pools": output, "cannot_confirm": gaps, "rejected_pools": rejected}


def _manager_unavailable(reason: str) -> dict:
    return {"status": "CANNOT_CONFIRM", "count": None, "rows": [], "cannot_confirm": [reason]}


def _compute_manager_lane(day: str, phase: str, cutoff: datetime, lane: str, source: dict) -> dict:
    raw = _object(source, f"NATIVE_MANAGER_{lane.upper()}_INPUT_INVALID")
    context = validate_context(raw.get("context"))
    batch = _object(raw.get("batch"), f"NATIVE_MANAGER_{lane.upper()}_BATCH_INVALID")
    _array(batch.get("records"), f"NATIVE_MANAGER_{lane.upper()}_RECORDS_INVALID")
    if (trade_date(context["target_date"]) != day or context["phase"] != phase
            or timestamp(context["cutoff"], day) > cutoff):
        raise ValueError(f"NATIVE_MANAGER_{lane.upper()}_CONTEXT_DATE_OR_CUTOFF_MISMATCH")
    mapping = lane == "us_mapping"
    computed = run_us_mapping(context, batch) if mapping else run_oversold(context, batch)
    allowed = {"CONDITIONAL_WATCH", "STRICT_WATCH" if mapping else "SELECTED"}
    rows = [_selection({**record, "market": "HK", "recommendation_status": "WATCH_ONLY"}, day, "HK")
            for record in computed["rows"] if record.get("symbol") and record.get("decision") in allowed]
    state = "READY_EMPTY" if computed["state"] == "READY" and not rows else computed["state"]
    return {
        "status": state, "rows": rows, "count": len(rows) if state in {"READY", "READY_EMPTY"} else None,
        "cannot_confirm": computed["gaps"], "data_origin": f"NATIVE_{lane.upper()}_ENGINE",
        "coverage": computed["coverage"], "diagnostic_rows": computed["rows"],
    }


def _manager(day: str, slot: str, source: dict, stage: dict | None, asof: datetime) -> dict:
    phase = _MANAGER_PHASE.get(slot, "INTRADAY")
    computed_sources = {"us_mapping": source.get("us_mapping_inputs"), "oversold": source.get("oversold_inputs")}
    if phase == "INTRADAY" and stage is None and not any(computed_sources.values()):
        raise ValueError("NATIVE_MANAGER_STAGE_PUBLICATION_REQUIRED")
    source_lanes = _object(source.get("lanes", {}), "NATIVE_MANAGER_LANES_UNAVAILABLE")
    stage_hk = stage["payload"]["markets"].get("HK") if stage else None
    if not (source_lanes or any(computed_sources.values()) or stage_hk):
        raise ValueError("NATIVE_MANAGER_LANES_UNAVAILABLE")
    if source_lanes.keys() - set(_MANAGER_LANES):
        raise ValueError("NATIVE_MANAGER_LANE_UNKNOWN")
    output = {}
    for lane in _MANAGER_LANES:
        evidence = source_lanes.get(lane)
        if evidence is None:
            output[lane] = _manager_unavailable(f"MANAGER_SOURCE_UNAVAILABLE:{lane}")
            continue
        group = _object(evidence, "NATIVE_MANAGER_EVIDENCE_INVALID")
        raw = _array(group.get("rows"), "NATIVE_MANAGER_ROWS_UNAVAILABLE")
        rows = [_selection(_object(row, "NATIVE_MANAGER_ROW_INVALID"), day, row.get("market", "HK")) for row in raw]
        if not rows and group.get("status") != "READY_EMPTY":
            raise ValueError("NATIVE_MANAGER_EMPTY_WITHOUT_PROOF")
        gaps = _array(group.get("cannot_confirm", []), "NATIVE_MANAGER_GAPS_INVALID")
        state = "PARTIAL" if gaps or group.get("status") in {"PARTIAL", "PARTIAL_WITH_ROWS"} else "READY" if rows else "READY_EMPTY"
        output[lane] = {"status": state, "count": len(rows) if state != "PARTIAL" else None, "rows": rows,
                        "cannot_confirm": gaps,
                        "data_origin": "ATTESTED_PRESELECTED_INPUT"}
    for lane, raw in computed_sources.items():
        if raw is None:
            continue
        if lane in source_lanes:
            output[lane] = _manager_unavailable(f"NATIVE_MANAGER_{lane.upper()}_AMBIGUOUS_SOURCE")
            continue
        try:
            output[lane] = _compute_manager_lane(day, phase, asof, lane, raw)
        except (EvidenceError, ValueError, TypeError, AttributeError, KeyError) as exc:
            output[lane] = _manager_unavailable(str(exc))
    if stage_hk is not None and "hk_core" not in source_lanes:
        state = stage_hk["data_completeness"]
        rows = stage_hk["rows"]
        if state in {"READY", "READY_EMPTY"} and (stage_hk.get("gaps") or stage_hk.get("data_origin") != "NATIVE_RAW_RANKED"):
            state = "PARTIAL"
        output["hk_core"] = {
            "status": state, "count": len(rows) if state in {"READY", "READY_EMPTY"} else None, "rows": rows,
            "cannot_confirm": stage_hk.get("gaps", []), "data_origin": "NATIVE_STAGE_PUBLICATION",
            "publication_id": stage["publication_id"], "execution_mode": stage["execution_mode"],
        }
    return {"phase": phase, "lanes": output, "stage_publication_id": stage["publication_id"] if stage else None}


class WorkflowOwner:
    """Reuse native archived research, stage selection and review evidence in one storage namespace."""

    def __init__(self, cfg: V4Config):
        self.config = cfg
        self.inputs = (cfg.data_dir / "native_inputs").resolve()
        if self.inputs != cfg.data_dir.resolve() / "native_inputs":
            raise ValueError("NATIVE_INPUT_ROOT_MUST_BE_LOCAL")
        self.publications = NativePublications(cfg.data_dir, cfg.logs_dir)

    def _publication_folder(self, day):
        folder = self.inputs / day
        if any(path.resolve() != path for path in (folder, folder / "manifest.json", folder / ".r16-writer.lock")):
            raise ValueError("NATIVE_WORKFLOW_INPUT_PATH_INVALID")
        return folder

    def admit_input_drop(self, day: str, expected_sha256: str, *, asof: datetime, prepare_d1: bool = False,
                         a_daily_retry: tuple[datetime, SessionCalendar] | None = None,
                         requested_roles: frozenset[str] | None = None,
                         a_daily_recovery_attempt_id: str | None = None) -> dict:
        """Admit a date-bound collector drop identified by an independently supplied digest."""
        if not self.config.enable_native_workflows or self.config.api_host != "127.0.0.1" or self.config.api_port != 18874:
            raise ValueError("NATIVE_WORKFLOW_INGRESS_REQUIRES_ISOLATED_18874")
        day = trade_date(day)
        allowed_roles = frozenset({"pool/d1"}) if prepare_d1 else _INGRESS_ROLES
        validate_roles = allowed_roles if requested_roles is None else requested_roles
        if not validate_roles or not validate_roles <= allowed_roles:
            raise ValueError("NATIVE_WORKFLOW_DROP_ROLES_INVALID")
        require_capture_config(self.config, day, roles=validate_roles)
        acquired_asof = aware_timestamp(asof.isoformat())
        if prepare_d1 and acquired_asof >= d1_preparation_cutoff(day):
            raise ValueError("D1_PREPARATION_TARGET_FROZEN")
        asof = acquired_asof if prepare_d1 else replay_asof(day, acquired_asof)
        recovery_sha256 = None
        if a_daily_recovery_attempt_id is not None and a_daily_retry is None:
            raise ValueError("A_DAILY_RECOVERY_ADMISSION_SCOPE_INVALID")
        if a_daily_retry is not None:
            scheduled, calendar = a_daily_retry
            scheduled = timestamp(scheduled.isoformat(), day)
            if prepare_d1 or scheduled.time() != time(16, 10) or acquired_asof.date().isoformat() != day:
                raise ValueError("A_DAILY_RETRY_ADMISSION_SCOPE_INVALID")
            if a_daily_recovery_attempt_id is None:
                if not scheduled <= acquired_asof < scheduled + CLAIM_WINDOW:
                    raise ValueError("A_DAILY_RETRY_ADMISSION_SCOPE_INVALID")
            else:
                ledger = PlanLedger(self.config.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
                event = ledger.read(day)["events"]["fixed:1610:a_daily_retry"]
                attempt = event["attempts"][-1] if event["attempts"] else {}
                proof = attempt.get("recovery_input") or {}
                recovery_sha256 = proof.get("source_sha256")
                if (event["state"] != "RUNNING" or attempt.get("status") != "RUNNING"
                        or attempt.get("attempt_id") != a_daily_recovery_attempt_id
                        or attempt.get("execution_mode") != "RECOVERY"
                        or not isinstance(recovery_sha256, str) or not SHA256.fullmatch(recovery_sha256)
                        or proof.get("execution_date") != day or proof.get("event_key") != "fixed:1610:a_daily_retry"
                        or not scheduled + CLAIM_WINDOW <= timestamp(attempt["started_at"], day) <= acquired_asof
                        or acquired_asof >= aware_timestamp(attempt["lease_expires_at"])):
                    raise ValueError("A_DAILY_RECOVERY_ADMISSION_SCOPE_INVALID")
        if not SHA256.fullmatch(expected_sha256):
            raise ValueError("NATIVE_WORKFLOW_DROP_DIGEST_UNPINNED")
        folder = self.inputs / day
        relative = Path("inbox") / f"{expected_sha256}.json"
        drop, actual = read_json_file(folder, relative)
        exported = aware_timestamp(drop.get("exported_at"))
        if (actual != expected_sha256 or drop.get("schema") != _DROP_CONTRACT
                or trade_date(drop.get("trade_date")) != day
                or not drop.get("capture_owner") or not isinstance(drop["capture_owner"], str)
                or (not prepare_d1 and exported.date().isoformat() < day) or exported > acquired_asof
                or not safe_record(drop)):
            raise ValueError("NATIVE_WORKFLOW_DROP_INVALID")
        sources = _object(drop.get("sources"), "NATIVE_WORKFLOW_DROP_SOURCES_INVALID")
        if not sources or not set(sources) <= validate_roles:
            raise ValueError("NATIVE_WORKFLOW_DROP_ROLES_INVALID")
        if prepare_d1 and set(sources) != {"pool/d1"}:
            raise ValueError("D1_PREPARATION_REQUIRES_POOL_ONLY")
        if a_daily_retry is not None and set(sources) != {WORKBENCH_ROLE}:
            raise ValueError("A_DAILY_RETRY_ADMISSION_SCOPE_INVALID")
        for role, ref in sources.items():
            ref = _object(ref, "NATIVE_WORKFLOW_DROP_REFERENCE_INVALID")
            digest = ref.get("sha256")
            if (not isinstance(digest, str) or not SHA256.fullmatch(digest)
                    or ref.get("path") != f"inbox/payloads/{digest}.json"):
                raise ValueError("NATIVE_WORKFLOW_DROP_PAYLOAD_NOT_CONTENT_ADDRESSED")
            data, _ = self._source(day, role, ref, asof, workbench_runtime=a_daily_retry is not None)
            if aware_timestamp(data["observed_at"]) > exported or (
                prepare_d1 and data.get("d1_preparation") is not True
            ):
                raise ValueError("NATIVE_WORKFLOW_DROP_CONTAINS_LATER_DATA")
            if a_daily_retry is not None:
                if aware_timestamp(data["observed_at"]) < scheduled - timedelta(minutes=15):
                    raise ValueError("A_DAILY_RETRY_INPUT_PRECEDES_WINDOW")
                if recovery_sha256 is not None:
                    if digest != recovery_sha256 or data.get("schema") != MANAGED_SCHEMA:
                        raise ValueError("A_DAILY_RECOVERY_ADMISSION_SOURCE_MISMATCH")
                    read_workbench_publication_inputs(self.config.data_dir, day, data, calendar=calendar)
                else:
                    validate_workbench_input(data, day, calendar=calendar)
        assert_disk_space(self.config.base_dir, self.config.min_free_gib)
        folder = self._publication_folder(day)
        current_path = folder / "manifest.json"
        with writer_lease(folder, self.config.logs_dir, f"native-workflow-ingress-{day}") as lease:
            expected = file_identity(current_path)
            current = self._manifest_data(day) if expected is not None else {}
            installed = _object(current.get("sources"), "NATIVE_WORKFLOW_SOURCE_BINDINGS_UNAVAILABLE") if current else {}
            conflicts = {role for role, ref in sources.items() if role in installed and installed[role] != ref}
            ledger = _object(current.get("collector_drops", {}), "NATIVE_WORKFLOW_DROP_LEDGER_INVALID")
            versions = current.get("d1_source_versions", [])
            receipt = {"capture_owner": drop["capture_owner"], "exported_at": drop["exported_at"],
                       "sha256": actual, "roles": sorted(sources)}
            if prepare_d1:
                if actual in ledger:
                    return {"status": "ADMITTED", "trade_date": day, **ledger[actual], **SAFE}
                versions = self._extend_d1_sources(day, versions, installed.get("pool/d1"), ledger,
                                                  sources["pool/d1"], actual, data, acquired_asof)
                receipt["d1_generation"] = versions[-1]["generation"]
            elif a_daily_retry is not None:
                previous = installed.get(WORKBENCH_ROLE)
                if actual in ledger and not conflicts and previous is not None:
                    return {"status": "ADMITTED", "trade_date": day, **ledger[actual], **SAFE}
                if previous != sources[WORKBENCH_ROLE]:
                    quarantined = self._verify_a_daily_retry(day, data, previous, asof, calendar, ledger)
                    if quarantined is not None:
                        receipt.update(quarantined_workbench_source_sha256=previous["sha256"],
                                       quarantined_workbench_drop_sha256=quarantined)
                receipt.update(retry_scheduled_for=scheduled.isoformat(), calendar_sha256=calendar.sha256)
                if conflicts:
                    receipt["superseded_workbench_source_sha256"] = previous["sha256"]
            elif conflicts:
                raise ValueError("NATIVE_WORKFLOW_DROP_ROLE_ALREADY_ADMITTED")
            if actual not in ledger:
                manifest = {"schema": _CONTRACT, "trade_date": day, "sources": {**installed, **sources},
                            "collector_drops": {**ledger, actual: receipt}, **SAFE}
                if versions:
                    manifest["d1_source_versions"] = versions
                publish_json(current_path, manifest, lease=lease, expected=expected)
        return {"status": "ADMITTED", "trade_date": day, **receipt, **SAFE}

    def _extend_d1_sources(self, day, versions, previous, ledger, binding, drop_sha, source, asof):
        previous_source = None
        if previous is not None:
            previous_source, _ = self._source(day, "pool/d1", previous, asof)
            if not versions:
                # Old one-generation manifests retain the original content-addressed drop.
                candidates = []
                for digest, receipt in ledger.items():
                    if "pool/d1" not in receipt.get("roles", ()):
                        continue
                    original, actual = read_json_file(self.inputs / day, Path("inbox") / f"{digest}.json")
                    exported = aware_timestamp(receipt["exported_at"])
                    if (actual == digest == receipt.get("sha256") and original.get("schema") == _DROP_CONTRACT
                            and original.get("trade_date") == day and safe_record(original)
                            and original.get("exported_at") == receipt["exported_at"]
                            and original.get("sources", {}).get("pool/d1") == previous
                            and aware_timestamp(previous_source["observed_at"]) <= exported <= asof):
                        candidates.append((exported, digest))
                if not candidates:
                    raise ValueError("NATIVE_D1_PREVIOUS_SOURCE_GENERATION_UNVERIFIED")
                exported, prior_drop = min(candidates)
                versions = [{"generation": 1, "binding": previous, "drop_sha256": prior_drop,
                             "available_at": exported.isoformat()}]
            if versions[-1]["binding"] != previous:
                raise ValueError("NATIVE_D1_ACTIVE_SOURCE_GENERATION_INVALID")
            if binding == previous:
                return versions
            if (any(item["binding"] == binding for item in versions)
                    or asof <= aware_timestamp(versions[-1]["available_at"])
                    or aware_timestamp(source["observed_at"]) <= aware_timestamp(previous_source["observed_at"])):
                raise ValueError("NATIVE_D1_SOURCE_GENERATION_NOT_ADVANCED")
        return [*versions, {"generation": len(versions) + 1, "binding": binding, "drop_sha256": drop_sha,
                            "available_at": asof.isoformat()}]

    def _d1_source_at(self, day, asof, *, require_current=False):
        data = self._manifest_data(day)
        installed = _object(data.get("sources"), "NATIVE_WORKFLOW_SOURCE_BINDINGS_UNAVAILABLE")["pool/d1"]
        versions = data.get("d1_source_versions", [])
        if not versions:
            return installed, None
        selected = None
        previous = None
        for generation, version in enumerate(versions, start=1):
            binding = version["binding"]
            available = aware_timestamp(version["available_at"])
            if (version["generation"] != generation or (previous is not None and available <= previous)
                    or not SHA256.fullmatch(version["drop_sha256"]) or not SHA256.fullmatch(binding["sha256"])
                    or binding["path"] != f"inbox/payloads/{binding['sha256']}.json"):
                raise ValueError("NATIVE_D1_SOURCE_GENERATION_INVALID")
            previous = available
            if available <= asof:
                selected = version
        if versions[-1]["binding"] != installed:
            raise ValueError("NATIVE_D1_ACTIVE_SOURCE_GENERATION_INVALID")
        if selected is None:
            raise ValueError("NATIVE_D1_SOURCE_NOT_YET_ADMITTED")
        if require_current and selected is not versions[-1]:
            raise ValueError("NATIVE_D1_SOURCE_GENERATION_SUPERSEDED")
        drop_sha = selected["drop_sha256"]
        receipt = data.get("collector_drops", {}).get(drop_sha, {})
        drop, actual = read_json_file(self.inputs / day, Path("inbox") / f"{drop_sha}.json")
        if (drop_sha != actual or receipt.get("sha256") != actual or drop.get("schema") != _DROP_CONTRACT
                or drop.get("trade_date") != day or not safe_record(drop)
                or drop.get("capture_owner") != receipt.get("capture_owner")
                or drop.get("exported_at") != receipt.get("exported_at")
                or aware_timestamp(drop.get("exported_at")) > aware_timestamp(selected["available_at"])
                or drop.get("sources", {}).get("pool/d1") != selected["binding"]):
            raise ValueError("NATIVE_D1_SOURCE_GENERATION_DROP_INVALID")
        return selected["binding"], selected

    def _sealed_previous_workbench_drop(self, day, installed, ledger, asof):
        matches = []
        for digest, receipt in ledger.items():
            if (not SHA256.fullmatch(digest) or not isinstance(receipt, dict) or receipt.get("sha256") != digest
                    or not isinstance(receipt.get("roles"), list) or WORKBENCH_ROLE not in receipt["roles"]):
                continue
            try:
                raw = _read_local(self.inputs / day, f"inbox/{digest}.json", digest)
                drop = _object(json.loads(raw), "A_DAILY_RETRY_PREVIOUS_DROP_INVALID")
                exported = timestamp(drop.get("exported_at"), day)
                sources = _object(drop.get("sources"), "A_DAILY_RETRY_PREVIOUS_DROP_INVALID")
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if (drop.get("schema") == _DROP_CONTRACT and drop.get("trade_date") == day and safe_record(drop)
                    and drop.get("capture_owner") == receipt.get("capture_owner")
                    and isinstance(drop.get("capture_owner"), str) and drop["capture_owner"]
                    and drop["exported_at"] == receipt.get("exported_at") and exported <= asof
                    and sorted(sources) == receipt["roles"] and sources.get(WORKBENCH_ROLE) == installed):
                matches.append((exported, digest))
        if not matches:
            raise ValueError("A_DAILY_RETRY_PREVIOUS_DROP_UNVERIFIED")
        return max(matches)

    def _verify_a_daily_retry(self, day, incoming, installed, asof, calendar, ledger):
        current = self.publications.read(day, WORKBENCH_KIND, WORKBENCH_SLOT)
        if current and self.product_status(current) in {"READY", "READY_EMPTY"}:
            raise ValueError("A_DAILY_RETRY_VALID_PRODUCT_ALREADY_PRESENT")
        if current and (not installed or installed.get("sha256") != current["input_sha256"]):
            raise ValueError("A_DAILY_RETRY_CURRENT_PRODUCT_INPUT_UNBOUND")
        if installed is None:
            return
        try:
            previous, _ = self._source(day, WORKBENCH_ROLE, installed, asof, workbench_runtime=True)
        except (OSError, ValueError, TypeError, KeyError):
            # A damaged current product must not look absent just because its reader returned None.
            head = self.publications.manifests.active()
            refs = head.references if head else self.publications._legacy_refs(day)
            if current or f"{day}/{WORKBENCH_ROLE}" in refs:
                raise ValueError("A_DAILY_RETRY_PREVIOUS_PRODUCT_INPUT_INVALID") from None
            exported, source_drop = self._sealed_previous_workbench_drop(day, installed, ledger, asof)
            if aware_timestamp(incoming["observed_at"]) <= exported:
                raise ValueError("A_DAILY_RETRY_INPUT_NOT_NEWER")
            return source_drop
        if (aware_timestamp(incoming["observed_at"]) <= aware_timestamp(previous["observed_at"])
                or aware_timestamp(incoming["source_timestamp"]) < aware_timestamp(previous["source_timestamp"])):
            raise ValueError("A_DAILY_RETRY_INPUT_NOT_NEWER")
        try:
            validate_workbench_input(previous, day, calendar=calendar)
        except (KeyError, TypeError, ValueError):
            if current is None:
                return
            raise ValueError("A_DAILY_RETRY_PREVIOUS_PRODUCT_INPUT_INVALID") from None
        # An already admitted exact close anchors the market roster and quotes.
        # A successor may repair per-stock history or formula evidence.
        def close_rows(source):
            return {row["symbol"]: {key: value for key, value in row.items() if key != "group_states"}
                    for row in source["rows"]}

        if (close_rows(incoming) != close_rows(previous) or any(
                incoming["source_refs"][key]["sha256"] != previous["source_refs"][key]["sha256"]
                for key in ("selector_close", "security_master"))):
            raise ValueError("A_DAILY_RETRY_CLOSE_AUTHORITY_CHANGED")
        if previous.get("schema") == MANAGED_SCHEMA and (
            incoming.get("schema") != MANAGED_SCHEMA or any(
                incoming.get("authority_panel", {}).get(key) != previous.get("authority_panel", {}).get(key)
                for key in ("generation", "input_sha256")
            )
        ):
            raise ValueError("A_DAILY_RETRY_CLOSE_AUTHORITY_CHANGED")

    def _manifest_data(self, day: str) -> dict:
        data, _ = read_json_file(self.inputs, Path(day) / "manifest.json")
        if (data.get("schema") != _CONTRACT or trade_date(data.get("trade_date")) != day
                or not safe_record(data)):
            raise ValueError("NATIVE_WORKFLOW_INPUT_MANIFEST_INVALID")
        return data

    def _manifest(self, day: str) -> dict:
        return _object(self._manifest_data(day).get("sources"), "NATIVE_WORKFLOW_SOURCE_BINDINGS_UNAVAILABLE")

    def _source(self, day: str, role: str, binding: dict, asof: datetime, *,
                workbench_runtime: bool = False) -> tuple[dict, str]:
        path = binding.get("path")
        if not isinstance(path, str) or not path or Path(path).is_absolute() or ".." in Path(path).parts:
            raise ValueError("NATIVE_WORKFLOW_INPUT_PATH_INVALID")
        if workbench_runtime:
            digest = binding.get("sha256")
            if (not isinstance(digest, str) or not SHA256.fullmatch(digest)
                    or path != f"inbox/payloads/{digest}.json"):
                raise ValueError("A_DAILY_RUNTIME_INPUT_UNBOUND")
            data = _object(json.loads(_read_local(self.inputs / day, path, digest)), "A_DAILY_RUNTIME_INPUT_INVALID")
        else:
            data, digest = read_json_file(self.inputs, Path(day) / path)
        if (binding.get("sha256") != digest or trade_date(data.get("trade_date")) != day
                or data.get("role") != role or aware_timestamp(data.get("observed_at")) > asof
                or not safe_record(data)):
            raise ValueError("NATIVE_WORKFLOW_INPUT_BINDING_INVALID")
        if isinstance(data.get("source_refs"), dict) and BACKFILL_ROLE in data["source_refs"]:
            raise ValueError("WORKBENCH_VERIFIED_BACKFILL_REQUIRES_EXPLICIT_ENTRY")
        if "capture_mode" in data or "source_timestamp" in data or data.get("fixture") is True:
            validate_capture_member(data, day, role, asof)
        else:
            timestamp(data.get("observed_at"), day)
        if role in {"announcements/connect-membership", "announcements/connect-membership-late"}:
            from v4_core.runner.hkex_capture import validate_connect_membership

            validate_connect_membership(day, data)
        return data, digest

    def _workbench_manager(self, day, slot, source, asof):
        if source.get("schema") != "v4.native_workbench_manager_input.v1":
            raise ValueError("WORKBENCH_MANAGER_INPUT_SCHEMA_INVALID")
        cutoff = timestamp(source["observed_at"], day)
        dependencies = {}
        for key, kind, product_slot, required in (
            ("hk_history", WORKBENCH_KIND, HK_DAILY_SLOT, True),
            ("membership", "announcements", "connect-membership", True),
            ("market_context", WORKBENCH_KIND, CONTEXT_SLOT, False),
            ("announcements_exact", "announcements", "exact", False),
            ("review_close", "review", "close", False),
        ):
            pin = source.get(key + "_publication_id")
            if pin is None and not required:
                continue
            if not isinstance(pin, str) or not SHA256.fullmatch(pin):
                raise ValueError(f"WORKBENCH_MANAGER_DEPENDENCY_ID_UNBOUND:{key}")
            record = self.publications.read(day, kind, product_slot, publication_id=pin)
            if not record or not timestamp(record["observed_at"], day) <= cutoff <= asof:
                raise ValueError(f"WORKBENCH_MANAGER_DEPENDENCY_AFTER_CUTOFF_OR_MISSING:{key}")
            dependencies[key] = record
        history, membership = dependencies["hk_history"], dependencies["membership"]
        market = dependencies.get("market_context")
        pool = self.publications.read(day, "pool", "d1", publication_id=history["payload"]["source_pool_publication_id"])
        if not pool:
            raise ValueError("WORKBENCH_MANAGER_EXACT_CORE_POOL_UNAVAILABLE")
        core = pool["payload"]["pools"]["hk_connect_pool"]["rows"]
        inputs, members = workbench_oversold_inputs(self.publications, history, membership, cutoff)
        payload = _manager(day, slot, {
            "lanes": {"hk_core": {"status": "PARTIAL", "rows": core,
                "cannot_confirm": ["HK_CORE_D1_TOP100_ONLY_NO_FULL_QUOTE_STAGE_SCOPE"]}},
            "oversold_inputs": inputs,
        }, self.latest_stage(day, asof=cutoff), cutoff)
        body = history["payload"]
        history_symbols = set(body.get("history") or {})
        scope_symbols = set(body.get("scope") or {})
        complete = len((history_symbols & scope_symbols) - (body.get("window_gaps") or {}).keys())
        charts, scope = len(history_symbols), len(scope_symbols)
        window_gaps = scope - complete
        label = f"{charts} 图 / {scope} 核心 / {complete} 完整 61 日 / {window_gaps} 待核"
        payload["lanes"]["hk_core"].update(count=len(core), scope="MODEL_TOP100_ONLY",
                                           publication_id=pool["publication_id"],
                                           coverage={"scope": "MODEL_TOP100_ONLY", "scope_count": scope,
                                                     "observed_count": len(core), "chart_count": charts,
                                                     "window_gaps": window_gaps, "window_coverage_label": label})
        payload["lanes"]["oversold"]["coverage"].update(
            scope="MODEL_TOP100_ONLY", connect_authority_count=len(members),
            chart_count=charts, window_gaps=window_gaps, window_coverage_label=label)
        if market:
            if lane := workbench_us_issuer_lane(market, membership, members):
                payload["lanes"]["us_mapping"] = lane
        else:
            payload["lanes"]["us_mapping"] = {
                **_manager_unavailable("WORKBENCH_MARKET_CONTEXT_PUBLICATION_UNAVAILABLE"),
                "data_origin": "NATIVE_WORKBENCH_MARKET_CONTEXT",
                "coverage": {"scope": "US_ISSUER_OBSERVATIONS_UNAVAILABLE", "scope_count": None,
                             "observed_count": 0, "assessed_count": 0, "unassessed_count": 0},
            }
        disclosure = dependencies.get("announcements_exact")
        if disclosure:
            evidence = disclosure["payload"]
            payload["lanes"]["announcement"] = {
                "status": "PARTIAL", "count": None, "rows": [],
                "cannot_confirm": ["MANAGER_ANNOUNCEMENT_SELECTION_UNVERIFIED",
                                   *(evidence.get("cannot_confirm") or [])],
                "data_origin": "NATIVE_HKEX_OFFICIAL_DISCLOSURE",
                "publication_id": disclosure["publication_id"], "input_sha256": disclosure["input_sha256"],
                "publication_cutoff_at": evidence.get("publication_cutoff_at"),
                "coverage": {key: evidence.get(key) for key in ("directory_rows", "pdf_candidates", "body_count")},
            }
        review = dependencies.get("review_close")
        if review:
            model = ((review["payload"].get("market_reviews") or {}).get("HK") or {}).get("model_selection_review") or {}
            status = model.get("status") if model.get("status") in {"READY", "PARTIAL", "CANNOT_CONFIRM"} else "CANNOT_CONFIRM"
            payload["lanes"]["review"] = {
                "status": status, "count": None, "rows": [],
                "cannot_confirm": model.get("cannot_confirm") or ["MANAGER_REVIEW_CLOSE_EVIDENCE_UNAVAILABLE"],
                "data_origin": "NATIVE_HK_CLOSE_REVIEW", "publication_id": review["publication_id"],
                "input_sha256": review["input_sha256"],
                "coverage": model.get("close_quote_evidence") or {},
            }
        payload["cutoff_at"] = cutoff.isoformat()
        payload["workbench_bindings"] = {k: record["publication_id"] for k, record in dependencies.items()}
        payload["workbench_source_sha256s"] = {k: record["input_sha256"] for k, record in dependencies.items()}
        return payload

    def _project(self, day: str, role: str, binding: dict, asof: datetime, *,
                 require_stage7_raw: bool = False,
                 calendar: SessionCalendar | None = None, a_daily_require_managed: bool = False,
                 historical_replay: bool = False) -> tuple[str, str, dict, str]:
        kind, slot = role.split("/", 1)
        source, digest = self._source(day, role, binding, asof,
                                      workbench_runtime=role == WORKBENCH_ROLE and calendar is not None)
        if role == WORKBENCH_ROLE:
            if a_daily_require_managed and source.get("schema") != MANAGED_SCHEMA:
                raise ValueError("WORKBENCH_CURRENT_AUTHORITY_REQUIRED_FOR_FORMAL_SCHEDULE")
            payload, _ = prepare_workbench_product(self.config, day, source, digest, calendar=calendar)
        elif role == HK_DAILY_ROLE:
            payload, _ = build_hk_workbench(self.config, day, source, digest, asof, sealed_calendar=calendar,
                                            historical_replay=historical_replay)
        elif role == CONTEXT_ROLE:
            from v4_core.runner.native_market_context import build_market_context_payload

            payload, _, _ = build_market_context_payload(self.config, day, source, digest, asof, calendar=calendar,
                                                         historical_replay=historical_replay)
        elif kind in {"stage", "observation"}:
            payload = _stage(day, slot, source, asof, afterfact=kind == "observation")
        elif kind == "pool" and slot == "d1":
            if source.get("native_d1_inputs") is not None:
                if source.get("pools"):
                    raise ValueError("NATIVE_D1_SOURCE_AMBIGUOUS")
                lane_cutoff = aware_timestamp(source["observed_at"]) if source.get("d1_preparation") is True else asof
                pools, rejected = build_d1(day, source["native_d1_inputs"], lane_cutoff, calendar=calendar)
                stage7_ref = None
                try:
                    a_binding = source["native_d1_inputs"]["calendars"]["A"]
                    prior = authority_bound_prior(day, "A", a_binding, calendar)
                    if calendar is not None:
                        carry = self.publications.read(day, "pool", "d1_stage7")
                        lane = stage7_supplement({"trade_date": day, "execution_mode": PREPARED_MODE,
                                                  "payload": {"pools": pools}}, carry, cutoff=asof)
                        if not lane or lane["source_binding"].get("signal_date") != prior or (
                                lane["source_binding"].get("calendar_sha256") != calendar.sha256):
                            raise ValueError("D1_STAGE7_INDEPENDENT_CARRY_UNBOUND")
                        stage7_ref = carry["publication_id"]
                        digest = sha256(json_bytes({"source": digest, "stage7_carry": stage7_ref})).hexdigest()
                    else:
                        stage_role = "stage/STAGE_1445_1500"
                        prior_source, prior_sha = self._source(prior, stage_role, self._manifest(prior)[stage_role], asof)
                        lane = stage7_review_pool(day, prior, prior_source, prior_sha, a_binding)
                        proof = verify_native_stage7_minutes(self.inputs / prior, prior, prior_source) if require_stage7_raw else {}
                        lane["source_binding"].update(proof)
                        pools[STAGE7_POOL] = lane
                        digest = sha256(json_bytes({"source": digest, "stage7": prior_sha, **proof})).hexdigest()
                    rejected.pop(STAGE7_POOL, None)
                except (EvidenceError, OSError, TypeError, ValueError, KeyError) as exc:
                    rejected[STAGE7_POOL] = (str(exc) if isinstance(exc, (ValueError, EvidenceError))
                                             else "D1_STAGE7_PRIOR_SESSION_SOURCE_UNAVAILABLE")
                payload = {
                    "pools": pools,
                    "cannot_confirm": sorted(set(_POOL_MARKETS) - pools.keys()) +
                        [f"{key}:{gap}" for key, data in pools.items() for gap in data["cannot_confirm"]] +
                        [f"{key}:{value}" for key, value in rejected.items()],
                    "rejected_pools": rejected,
                }
                if stage7_ref is not None:
                    payload["stage7_carry_publication_id"] = stage7_ref
            else:
                payload = _pools(day, source) if source.get("pools") else {"pools": {}, "cannot_confirm": list(_POOL_MARKETS)}
            if source.get("a_session_binding") is not None:
                prepare = asof.date().isoformat() < day
                research, inputs = self._research_pool(day, source["a_session_binding"], asof, prepare=prepare)
                key = "a_share_research_recommendation_pool"
                if inputs:
                    payload["pools"][key] = {"market": "A", "rows": research, "source_publication_ids": inputs,
                                             "data_origin": "NATIVE_HOURLY_RECOMMENDATION_WINDOW"}
                    payload["cannot_confirm"] = [gap for gap in payload["cannot_confirm"] if gap != key]
                    if prepare:
                        reason = "D1_RESEARCH_OPENING_WINDOW_NOT_COMPLETE"
                        payload["pools"][key].update(status="PARTIAL_WITH_ROWS" if research else "PARTIAL",
                                                      cannot_confirm=[reason])
                        payload["cannot_confirm"].append(f"{key}:{reason}")
                    digest = sha256(json_bytes({"source": digest, "research": inputs})).hexdigest()
            if not payload["pools"]:
                raise ValueError("NATIVE_PRESELECTION_POOLS_UNAVAILABLE")
        elif kind == "research" and slot in HOURLY_RESEARCH_SLOTS:
            payload = self._research(day, slot, source, binding["path"], digest, asof)
        elif kind == "announcements" and slot == "exact":
            from v4_core.runner.hkex_capture import validate_hkex_documents

            payload = validate_hkex_documents(day, source)
        elif role in {"announcements/connect-membership", "announcements/connect-membership-late"}:
            from v4_core.runner.hkex_capture import validate_connect_membership

            payload = validate_connect_membership(day, source)
            slot = "connect-membership"
        elif role == _MANAGER_WORKBENCH_ROLE:
            payload = self._workbench_manager(day, slot, source, asof)
        elif kind == "manager":
            cutoff = role_cutoff(day, role) if source.get("capture_mode") == REAL_CAPTURE else None
            best = self.latest_stage(day, asof=asof, cutoff=cutoff)
            payload = _manager(day, slot, source, best, cutoff or asof)
            if best:
                digest = sha256(json_bytes({"source": digest, "stage_publication_id": best["publication_id"]})).hexdigest()
        elif kind in {"review", "stocks", "preopen"}:
            payload = self._direct_evidence(day, kind, slot, source)
            if kind == "review" and slot == "close" and source.get("hk_close_inputs") is not None:
                entry = _object(source["hk_close_inputs"], "NATIVE_HK_CLOSE_BINDINGS_INVALID")
                context = DatedInputs(self.inputs / day, day, {}, digest)
                records = {key: self.publications.read(day, "stage", key) for key in STAGE_CLOCKS}
                summary, rows = build_hk_close(context, entry, asof, native_stage_publications=records)
                pit_verified = summary["model_pit_status"] == "READY"
                stages_verified = summary["stage_evidence_status"] == "READY"
                compact = day.replace("-", "")
                model_hits = set(summary["model_hit_codes"])
                stage_codes = {row["code"] for row in rows["stage_rows"]}
                stages = summary["stage_evidence"]["stages"]
                attribution = []
                for row in rows["close_top20"]:
                    model_hit = row["code"] in model_hits if pit_verified else None
                    stage_hit = row["code"] in stage_codes if stages_verified else None
                    group = ("both" if model_hit and stage_hit else "model_only" if model_hit else
                             "stage_only" if stage_hit else "neither") if pit_verified and stages_verified else "CANNOT_CONFIRM"
                    attribution.append({**row, "model_0_2_hit": model_hit, "stage_union_hit": stage_hit,
                                        "classification": group})
                model = {
                        "status": summary["source_status"], "trade_date": compact,
                    "primary_kpi": "全港股通收盘涨幅Top20覆盖率",
                    "close_top20": rows["close_top20"], "top20_attribution": attribution,
                    "stage_rows": rows["stage_rows"], "stage_input_evidence": stages,
                    "stages": {key: {"evidence_status": evidence["status"]} for key, evidence in stages.items()},
                    "missing_stages": [key for key, evidence in stages.items() if evidence["status"] != "READY"],
                    "row_counts": {
                        "close_top20": summary["close_top20"], "model_0_2": summary["model_rows"],
                        "stage_rows": summary["stage_row_count"] if stages_verified else None,
                    },
                    "models": {"0.2_prob_active": {"evidence_status": "READY" if pit_verified else "CANNOT_CONFIRM",
                        "selected_count": summary["model_rows"] if pit_verified else None,
                        "hit_count": summary["model_hit_count"] if pit_verified else None}},
                    "stage_union": {"evidence_status": "READY" if stages_verified else "CANNOT_CONFIRM",
                                    "selected_count": len(stage_codes) if stages_verified else None,
                                    "hit_count": summary["stage_hit_count"] if stages_verified else None},
                    "cannot_confirm": summary["cannot_confirm"], "source_identity": summary["source_identity"],
                }
                payload["market_reviews"] = {**payload.get("market_reviews", {}), "HK": {
                    "market": "HK", "trade_date": compact, "status": summary["status"],
                    "model_selection_review": model, **SAFE,
                }}
                digest = sha256(json_bytes({"source": digest, "stage_evidence": stages})).hexdigest()
        else:
            raise ValueError("NATIVE_WORKFLOW_ROLE_UNKNOWN")
        return kind, slot, payload, digest

    def _research(self, day: str, slot: str, source: dict, path: str, digest: str, asof: datetime) -> dict:
        candidate_day = self.inputs / day
        owner_files = {}
        if "source_rows" in source:
            rows = _array(source["source_rows"], "NATIVE_HOURLY_RAW_ROWS_UNAVAILABLE")
            cutoff = (role_cutoff(day, f"research/{slot}") if source.get("capture_mode") == REAL_CAPTURE else None)
            bound = min(asof, cutoff, aware_timestamp(source["source_timestamp"])) if cutoff else asof
            for row in rows:
                record = _object(row, "NATIVE_HOURLY_RAW_ROW_INVALID")
                observed = aware_timestamp(record.get("first_seen_at") or record.get("crawl_time"))
                published = aware_timestamp(record.get("published_at") or record.get("event_time"))
                if not published <= observed <= bound:
                    raise ValueError("NATIVE_HOURLY_RAW_AFTER_CUTOFF")
            snapshot = build_research_lane_snapshot(day, rows,
                _object(source.get("stock_master"), "NATIVE_HOURLY_STOCK_MASTER_UNAVAILABLE"),
                _array(source.get("pool_rows", []), "NATIVE_HOURLY_POOL_ROWS_INVALID"))
            snapshot["source_manifest"] = {"trade_date": day, "hourly_slot": slot, "generated_at": source["observed_at"],
                                           "natural_execution_verified": False}
            snapshot["slot"] = slot
            source_gaps = _array(source["cannot_confirm"], "NATIVE_HOURLY_RAW_GAPS_UNAVAILABLE")
            snapshot["cannot_confirm"] = [*source_gaps, *snapshot["cannot_confirm"]]
            data = json_bytes(snapshot)
            derived = sha256(data).hexdigest()
            owner_files[path] = (FileEvidence(path, derived, data), None)
        else:
            derived = digest
        context = DatedInputs(candidate_day, day, {}, derived, owner_files)
        summary, items = build_hourly_archive(context, {
            "source": {"path": path, "sha256": derived}, "slot": slot, "observed_at": source["observed_at"],
            "status": source.get("status"),
        }, asof)
        chronology = ({"source_observed_at": source["observed_at"], "source_timestamp": source["source_timestamp"],
                       "source_cutoff_at": role_cutoff(day, f"research/{slot}").isoformat()}
                      if source.get("capture_mode") == REAL_CAPTURE else {})
        raw_counts = ({"raw_source_row_count": len(rows),
                       "normalized_research_item_count": snapshot["research_quality_summary"]["research_item_count"]}
                      if owner_files else {})
        return {**summary, **items, **chronology, **raw_counts,
                "raw_collector_sha256": digest, "derived_snapshot_sha256": derived,
                "cannot_confirm": snapshot["cannot_confirm"] if owner_files else source["cannot_confirm"],
                "market_articles": _array(source.get("morning_news", []), "NATIVE_MORNING_NEWS_INVALID"),
                "machine_cards": _array(source.get("machine_cards", []), "NATIVE_MACHINE_CARDS_INVALID")}

    def _hourly_recovery_payload(self, day, slot, pin, asof, start):
        role = f"research/{slot}"
        roles = frozenset({role})
        root = self.inputs / day / "staged"
        members, evidence = _staged(root, pin, day, asof, roles, earliest=start - timedelta(minutes=15))
        identity = evidence[role]
        digest = identity["sha256"]
        member = json.loads(members[role])
        payload = self._research(day, slot, member, f"staged/{digest}.json", digest, asof)
        return digest, identity, payload

    def _hourly_recovery_improves(self, day, slot, source, payload):
        original = self.publications.read(day, "research", slot)
        prior = self.publications.read(day, "research", f"{slot}-recovery") or original
        if prior is None:
            return True
        previous = prior["payload"]
        prior_keys = {item["dedupe_key"] for item in previous["articles"]}
        keys = {item["dedupe_key"] for item in payload["articles"]}
        return (previous.get("status") != "READY" and prior["input_sha256"] != source
                and previous.get("raw_collector_sha256") != source and prior_keys <= keys
                and (prior_keys != keys or payload["status"] == "READY"))

    def hourly_recovery_source(self, day, slot, *, start, asof, used) -> tuple[str, str] | None:
        """Identify one new, improving, immutable input in the existing hourly intake."""
        day = trade_date(day)
        role = f"research/{slot}"
        require_capture_config(self.config, day, roles=frozenset({role}))
        root = self.inputs / day / "staged"
        if not root.is_dir():
            return None
        selected = None
        evidence_asof = replay_asof(day, asof)
        for checked, path in enumerate(root.iterdir(), start=1):
            if checked > 512:
                raise ValueError("NATIVE_HOURLY_RECOVERY_SEARCH_LIMIT")
            if (path.suffix != ".json" or not SHA256.fullmatch(path.stem) or path.is_symlink()
                    or not path.is_file() or path.stat().st_size > 64 * 1024):
                continue
            try:
                index = json.loads(_read_local(root, path.name, path.stem))
                if (not isinstance(index, dict) or index.get("schema") != STAGING_SCHEMA
                        or set(index["sources"]) != {role} or index["sources"][role]["sha256"] in used):
                    continue
                digest, _, payload = self._hourly_recovery_payload(day, slot, path.stem, evidence_asof, start)
            except (KeyError, OSError, TypeError, ValueError):
                continue
            if self._hourly_recovery_improves(day, slot, digest, payload):
                if selected is not None:
                    raise ValueError("NATIVE_HOURLY_RECOVERY_INPUT_AMBIGUOUS")
                selected = (path.stem, digest)
        return selected

    def recover_hourly_research(self, day, slot, *, start, asof, run_id, staging_pin, source_sha256):
        """Publish the recovered work item while retaining any original natural publication."""
        day, actual = trade_date(day), aware_timestamp(asof.isoformat())
        require_capture_config(self.config, day, roles=frozenset({f"research/{slot}"}))
        evidence_asof = replay_asof(day, actual)
        digest, evidence, payload = self._hourly_recovery_payload(day, slot, staging_pin, evidence_asof, start)
        if digest != source_sha256:
            raise ValueError("NATIVE_PLAN_RECOVERY_INPUT_SHA_MISMATCH")
        with self.publications.transaction() as commit:
            original = self.publications.read(day, "research", slot)
            if not self._hourly_recovery_improves(day, slot, digest, payload):
                raise ValueError("NATIVE_HOURLY_RECOVERY_NO_EVIDENCE_ADVANCE")
            natural = original is not None and original["execution_mode"] == "NATURAL"
            result_slot = f"{slot}-recovery" if natural else slot
            if natural:
                payload["natural_publication_id"] = original["publication_id"]
            payload.update(recovery_executed_at=actual.isoformat(), recovery_stage_manifest_sha256=staging_pin)
            record = self.publications.publish(day, "research", result_slot, payload, input_sha256=digest,
                observed_at=evidence_asof.isoformat(), mode="RECOVERY", run_id=run_id)
            if record["run_id"] != run_id:
                raise ValueError("NATIVE_HOURLY_RECOVERY_PUBLICATION_UNBOUND")
        return record, commit.publication_id, evidence

    def _research_pool(self, day: str, binding: dict, asof: datetime, *, prepare: bool = False) -> tuple[list, list]:
        """Preserve the source producer's prior-session-to-opening-window convention."""
        prior_day = trade_date(binding.get("prior_session"))
        first_day, last_day = date.fromisoformat(prior_day), date.fromisoformat(day)
        span = (last_day - first_day).days
        sessions = binding.get("sessions")
        if (binding.get("market") != "A" or trade_date(binding.get("target_date")) != day
                or not 1 <= span <= 10 or not isinstance(sessions, list) or len(sessions) != span + 1):
            raise ValueError("NATIVE_D1_CALENDAR_BINDING_INVALID")
        expected = [{"trade_date": (first_day + timedelta(days=n)).isoformat(), "is_session": n in {0, span}}
                    for n in range(span + 1)]
        if sessions != expected:
            raise ValueError("NATIVE_D1_CALENDAR_SESSION_COVERAGE_INVALID")
        start = datetime.combine(first_day, time(0) if span > 1 else time(8, 30), ZONE)
        end = datetime.combine(last_day, time(9) if span > 1 else time(8, 30), ZONE)
        if asof < end and not prepare:
            raise ValueError("NATIVE_D1_RESEARCH_CUTOFF_NOT_REACHED")
        end = min(end, asof)
        articles, references = {}, []
        for session in sessions:
            archive = session["trade_date"]
            for slot in self.publications.slots(archive, "research"):
                if slot.removesuffix("-recovery") not in HOURLY_RESEARCH_SLOTS:
                    continue
                record = self.publications.read(archive, "research", slot)
                if not record:
                    continue
                payload = record["payload"]
                retrospect = record["execution_mode"] == "BACKFILL" and payload.get("source_cutoff_at")
                available = timestamp(retrospect or record["observed_at"], archive)
                if available > end:
                    continue
                references.append(record["publication_id"])
                for article in payload["articles"]:
                    try:
                        seen = aware_timestamp(article.get("published_at")) if retrospect else timestamp(
                            article.get("published_at"), archive)
                        if retrospect and not seen <= aware_timestamp(article.get("first_seen_at")) <= available:
                            continue
                        code = symbol(article.get("stock_code"), "A")
                    except (EvidenceError, TypeError, ValueError):
                        continue
                    if start <= seen < end and not a_share_instrument_rejection(code, article):
                        articles.setdefault(article["article_id"], (code, seen, article))
        grouped = defaultdict(list)
        for article_id, (code, seen, article) in articles.items():
            grouped[code].append((seen, article_id, article))
        result = []
        for code, matched in grouped.items():
            matched.sort(key=lambda row: (row[0], row[1]))
            first, _, article = matched[0]
            result.append(_selection({
                "symbol": code, "stock_name": article.get("stock_name"), "market": "A",
                "recommendation_status": "RESEARCH_ONLY", "pool_score": len(matched), "article_count": len(matched),
                "signal_date": prior_day, "target_date": day, "first_source_dt": first.isoformat(),
                "research_title": article.get("source_title"), "source_article_ids": [entry[1] for entry in matched],
            }, day, "A"))
        result.sort(key=lambda row: (-row["article_count"], row["first_source_dt"], row["symbol"]))
        return [{**row, "pool_rank": rank} for rank, row in enumerate(result, 1)], references

    @staticmethod
    def _direct_evidence(day: str, kind: str, slot: str, source: dict) -> dict:
        if kind == "stocks":
            records = _array(source.get("rows"), "NATIVE_STOCK_RECORDS_UNAVAILABLE")
            rows = []
            for raw in records:
                record = _object(raw, "NATIVE_STOCK_RECORD_INVALID")
                exact = _selection(record, day, record.get("market", "A"))
                f10 = exact.get("f10")
                if f10 is not None and (not isinstance(f10, dict) or trade_date(f10.get("source_date")) != day):
                    raise ValueError("NATIVE_F10_SOURCE_DATE_MISMATCH")
                observed = timestamp(source.get("observed_at"), day)
                native_stock_evidence(exact, day, exact["symbol"], observed)
                post_close_quote(exact, day, observed)
                rows.append(exact)
            if len({row["symbol"] for row in rows}) != len(rows):
                raise ValueError("NATIVE_STOCK_DUPLICATE_SYMBOL")
            return {"rows": rows}
        if kind == "preopen":
            roles = ("materials", "announcements", "morning_news", "us_market")
            return {key: _array(source[key], f"NATIVE_PREOPEN_{key.upper()}_INVALID") if key in source else None
                    for key in roles}
        if kind == "review" and slot in {clock.replace(":", "") for clock in _REVIEW_CLOCKS} | {"close"}:
            if slot == "close" and "replay_rows" in source:
                rows = _array(source["replay_rows"], "NATIVE_REVIEW_RAW_ROWS_MISSING")
                if not rows:
                    raise ValueError("NATIVE_REVIEW_RAW_ROWS_MISSING")
                replay = build_daily_replay_payload(day, rows, universe_scope=FORMAL_POOL_PROXY_SCOPE)
                compact = day.replace("-", "")
                payload = {"trade_date": compact, "status": "PARTIAL", **SAFE,
                        "market_reviews": {"A": {"trade_date": compact, "status": "PARTIAL_REVIEW",
                                                 "replay_model": replay, **SAFE}},
                        "research_review": {"trade_date": compact, "status": "PARTIAL_REVIEW",
                                            "replay_model": replay, **SAFE}}
                if "hk_close_observation" in source:
                    payload["market_reviews"].update(futu_close_review(day, source)["market_reviews"])
                return payload
            if slot == "close" and "hk_close_observation" in source:
                return futu_close_review(day, source)
            if slot == "close" and "hk_close_inputs" in source and "review" not in source:
                return {"trade_date": day, "status": "PARTIAL", **SAFE}
            payload = _object(source.get("review"), "NATIVE_REVIEW_EVIDENCE_INVALID")
            if trade_date(payload.get("trade_date")) != day or not safe_record(payload):
                raise ValueError("NATIVE_REVIEW_EVIDENCE_DATE_OR_SAFETY_INVALID")
            return {**payload, "trade_date": day, **SAFE}
        raise ValueError("NATIVE_WORKFLOW_ROLE_UNKNOWN")

    def latest_stage(self, day: str, *, asof: datetime, cutoff: datetime | None = None) -> dict | None:
        slots = (stage for stage in self.publications.slots(day, "stage") if stage in STAGE_CLOCKS)
        for stage in sorted(slots, key=STAGE_CLOCKS.get, reverse=True):
            if cutoff and STAGE_CLOCKS[stage] > cutoff.strftime("%H:%M"):
                continue
            record = self.publications.read(day, "stage", stage)
            if record and timestamp(record["observed_at"], day) <= asof:
                return record
        return None

    def _manager_hk_pool(self, day: str, asof: datetime):
        record = self.publications.read(day, "pool", "d1")
        if not record or aware_timestamp(record["observed_at"]) > asof:
            return None
        group = record["payload"]["pools"].get("hk_connect_pool")
        if not group or group.get("status") != "READY" or len(group["rows"]) != 100:
            return None
        binding = group.get("source_binding") or {}
        if binding.get("role") != "HK_CONNECT_D1_TOP100_0_2":
            return None
        return {"status": "PARTIAL", "count": len(group["rows"]), "rows": group["rows"],
                "cannot_confirm": ["MANAGER_FULL_HK_CONNECT_QUOTE_AND_STAGE_SCOPE_UNAVAILABLE"],
                "data_origin": "NATIVE_D1_HK_MODEL_TOP100", "scope": "MODEL_TOP100_ONLY", "source_binding": binding,
                "publication_id": record["publication_id"], "input_sha256": record["input_sha256"],
                "execution_mode": record["execution_mode"]}

    def _derive_stage_role(self, day: str, role: str, asof: datetime, mode: str) -> tuple[str, str, dict, str]:
        kind, slot = role.split("/")
        cutoff = role_cutoff(day, role)
        stage = self.latest_stage(day, asof=asof, cutoff=cutoff)
        markets = stage["payload"]["markets"] if stage else {}
        raw_markets = {market: record for market, record in markets.items()
                       if record["data_origin"] == "NATIVE_RAW_RANKED"}
        stage_usable = bool(raw_markets) and (mode != "NATURAL" or stage["execution_mode"] == "NATURAL")
        model_pool = self._manager_hk_pool(day, asof) if kind == "manager" else None
        disclosure = self.publications.read(day, "announcements", "exact") if kind == "manager" else None
        if disclosure and timestamp(disclosure["observed_at"], day) > cutoff:
            disclosure = None
        if not stage_usable and not model_pool and not disclosure:
            raise ValueError("NATIVE_STAGE_DEPENDENCY_UNAVAILABLE")
        dependency = {
            "kind": "stage", "slot": stage["slot"], "publication_id": stage["publication_id"],
            "input_sha256": stage["input_sha256"], "execution_mode": stage["execution_mode"],
        } if stage_usable else None
        if kind == "manager":
            if stage_usable and "HK" in raw_markets:
                raw_stage = {**stage, "payload": {**stage["payload"], "markets": raw_markets}}
                payload = _manager(day, slot, {}, raw_stage, cutoff)
            elif model_pool or disclosure:
                payload = {"phase": _MANAGER_PHASE.get(slot, "INTRADAY"), "stage_publication_id": None,
                           "lanes": {lane: _manager_unavailable(f"MANAGER_SOURCE_UNAVAILABLE:{lane}") for lane in _MANAGER_LANES}}
            else:
                raise ValueError("NATIVE_HK_STAGE_DEPENDENCY_UNAVAILABLE")
            if model_pool:
                stage_rows = {row["symbol"]: row for row in raw_markets.get("HK", {}).get("rows", [])} if stage_usable else {}
                model_pool["stage_join_count"] = sum(row["symbol"] in stage_rows for row in model_pool["rows"])
                model_pool["stage_publication_id"] = dependency["publication_id"] if stage_rows else None
                model_pool["rows"] = [{**row, **{key: stage_rows[row["symbol"]].get(key) for key in
                                                   ("stage_rtdata_score", "last_price", "current_change_pct", "data_cutoff")}}
                                      if row["symbol"] in stage_rows else row for row in model_pool["rows"]]
                payload["lanes"]["hk_core"] = model_pool
            if disclosure:
                evidence = disclosure["payload"]
                payload["lanes"]["announcement"] = {
                    "status": "PARTIAL", "count": None, "rows": [],
                    "cannot_confirm": ["MANAGER_ANNOUNCEMENT_SELECTION_UNVERIFIED", *evidence["cannot_confirm"]],
                    "data_origin": "NATIVE_HKEX_OFFICIAL_DISCLOSURE", "publication_id": disclosure["publication_id"],
                    "input_sha256": disclosure["input_sha256"], "publication_cutoff_at": evidence["publication_cutoff_at"],
                    "coverage": {key: evidence[key] for key in ("directory_rows", "pdf_candidates", "body_count")},
                }
        else:
            payload = {"trade_date": day, "status": "PARTIAL", "summary": "阶段候选与来源证据",
                       "market_evidence": {market: {"rows": record["rows"], "row_count": len(record["rows"]),
                            "data_completeness": record["data_completeness"], "cutoff_at": record["cutoff_at"],
                            "cannot_confirm": record["gaps"]} for market, record in raw_markets.items()},
                       "cannot_confirm": ["INTRADAY_OUTCOME_EVIDENCE_UNAVAILABLE"], **SAFE}
        data = {"role": role, "cutoff_at": cutoff.isoformat(), "source_binding": dependency,
                "data_origin": "NATIVE_STAGE_PUBLICATION" if dependency else "NATIVE_D1_HK_MODEL_TOP100"}
        if model_pool:
            data["model_pool_publication_id"] = model_pool["publication_id"]
        return kind, slot, {**payload, **data}, sha256(json_bytes(data)).hexdigest()

    def a_daily_preflight(self, day: str, *, asof: datetime, calendar: SessionCalendar,
                          require_managed: bool = False) -> str:
        """Check the admitted runtime package identity without materializing any row."""
        day = trade_date(day)
        require_capture_config(self.config, day, roles=frozenset({WORKBENCH_ROLE}))
        try:
            binding = self._manifest(day)[WORKBENCH_ROLE]
        except (FileNotFoundError, KeyError, PublicationUnavailable) as exc:
            if isinstance(exc, PublicationUnavailable) and str(exc) != "NATIVE_EVIDENCE_PATH_UNAVAILABLE":
                raise
            raise ValueError("A_DAILY_PREFLIGHT_INPUT_NOT_ADMITTED") from exc
        source, digest = self._source(day, WORKBENCH_ROLE, binding, asof, workbench_runtime=True)
        if require_managed and source.get("schema") != MANAGED_SCHEMA:
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_REQUIRED_FOR_FORMAL_SCHEDULE")
        observation, _ = validate_workbench_source_header(source, day, calendar=calendar)
        if source["schema"] == MANAGED_SCHEMA:
            read_authority_manifest(self.config.data_dir, day, observation, source)
        return digest

    def workbench_recovery_source(self, start: datetime, role: str, *, asof: datetime,
                                  calendar: SessionCalendar, used: frozenset[str | None]) -> tuple[str, str | None] | None:
        """Select one qualified digest across the admitted manifest and retained staged drops."""
        day = start.date().isoformat()
        require_capture_config(self.config, day, roles=frozenset({role}))
        candidates: dict[str, str | None] = {}

        def consider(pin):
            try:
                digest = self.workbench_recovery_digest(
                    start, role, asof=asof, calendar=calendar, staging_pin=pin, excluded=used)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, ArithmeticError, RecursionError):
                return
            if digest is not None:
                candidates.setdefault(digest, pin)

        consider(None)
        staged = self.inputs / day / "staged"
        if staged.is_dir() and staged.resolve() == staged:
            pins = []
            for checked, path in enumerate(staged.iterdir(), 1):
                if checked > 512:
                    raise ValueError("WORKBENCH_RECOVERY_STAGING_SEARCH_LIMIT")
                if path.suffix != ".json" or not SHA256.fullmatch(path.stem):
                    continue
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_size <= 64 * 1024:
                    pins.append(path.stem)
            for pin in sorted(pins):
                consider(pin)
                if len(candidates) > 1:
                    raise ValueError("WORKBENCH_RECOVERY_SOURCE_AMBIGUOUS")
        return next(iter(candidates.items()), None)

    def workbench_recovery_digest(self, start: datetime, role: str, *, asof: datetime,
                                  calendar: SessionCalendar, staging_pin: str | None = None,
                                  excluded: frozenset[str | None] = frozenset()) -> str | None:
        """Verify a late exact-session owner drop without admitting or publishing it."""
        day = start.date().isoformat()
        roles = frozenset({role})
        if start.strftime("%H%M") != "1610" or role not in {WORKBENCH_ROLE, _MANAGER_WORKBENCH_ROLE}:
            raise ValueError("WORKBENCH_RECOVERY_ROLE_UNBOUND")
        require_capture_config(self.config, day, roles=roles)
        if staging_pin is not None:
            members, evidence = _staged(self.inputs / day / "staged", staging_pin, day, asof, _INGRESS_ROLES,
                                        role_filter=roles)
            value = _object(json.loads(members[role]), "WORKBENCH_RECOVERY_MEMBER_INVALID")
            digest = evidence[role]["sha256"]
        else:
            binding = self._manifest(day)[role]
            value, digest = self._source(day, role, binding, asof, workbench_runtime=True)
        if digest in excluded:
            return None
        validate_capture_member(value, day, role, asof)
        market = "A" if role == WORKBENCH_ROLE else "HK_CONNECT"
        session = calendar.session(market, day)
        if (session is None or timestamp(value["source_timestamp"], day) < session.close_at
                or timestamp(value["observed_at"], day) < start - timedelta(minutes=15)):
            raise ValueError("WORKBENCH_RECOVERY_FRESH_SESSION_UNBOUND")
        if role == WORKBENCH_ROLE:
            if value.get("schema") != MANAGED_SCHEMA:
                raise ValueError("WORKBENCH_CURRENT_AUTHORITY_REQUIRED_FOR_FORMAL_SCHEDULE")
            read_workbench_publication_inputs(self.config.data_dir, day, value, calendar=calendar)
        else:
            self._workbench_manager(day, "workbench-research", value, asof)
        return digest

    def source_digest(self, day: str, role: str, *, asof: datetime) -> str | None:
        """Read the current exact input identity for idempotent early backfill."""
        day = trade_date(day)
        try:
            binding = self._d1_source_at(day, asof)[0] if role == "pool/d1" else self._manifest(day)[role]
            _, digest = self._source(day, role, binding, asof)
            return digest
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return None

    def staged_d1_source(self, day: str, *, asof: datetime, calendar: SessionCalendar) -> tuple[str, str] | None:
        """Find one advancing receipt-bound generation in the exact target-day intake."""
        day, asof = trade_date(day), aware_timestamp(asof.isoformat())
        sessions, _ = available_adjacent_sessions(calendar, day, previous=True)
        cutoff = d1_preparation_cutoff(day)
        if not sessions or asof >= cutoff:
            raise ValueError("D1_STAGED_SOURCE_SESSION_UNBOUND")
        role = "pool/d1"
        roles = frozenset({role})
        require_capture_config(self.config, day, roles=roles)
        folder = self.inputs / day
        staged = folder / "staged"
        if not staged.is_dir():
            return None

        previous_sha, previous_at = None, None
        if (folder / "manifest.json").exists() and role in self._manifest(day):
            try:
                binding, _ = self._d1_source_at(day, asof)
            except ValueError as exc:
                if str(exc) != "NATIVE_D1_SOURCE_NOT_YET_ADMITTED":
                    raise
            else:
                previous, previous_sha = self._source(day, role, binding, asof)
                previous_at = aware_timestamp(previous["observed_at"])

        match = None
        dated_indexes = 0
        for checked, path in enumerate(staged.iterdir(), 1):
            if checked > 512:
                raise ValueError("D1_STAGED_INDEX_SEARCH_LIMIT")
            pin = path.stem
            if (path.suffix != ".json" or not SHA256.fullmatch(pin) or path.is_symlink()
                    or not path.is_file() or path.stat().st_size > 64 * 1024):
                continue
            try:
                index = json.loads(_read_local(staged, path.name, pin))
            except (OSError, ValueError):
                continue
            if not isinstance(index, dict) or index.get("schema") != STAGING_SCHEMA:
                continue
            sources = index.get("sources")
            if not isinstance(sources, dict) or role not in sources:
                continue
            dated_indexes += 1
            if dated_indexes > 32:
                raise ValueError("D1_STAGED_GENERATION_SEARCH_LIMIT")
            if isinstance(ref := sources[role], dict) and ref.get("sha256") == previous_sha and previous_sha is not None:
                continue
            members, evidence = _staged(staged, pin, day, cutoff, roles, role_filter=roles)
            observed = aware_timestamp(evidence[role]["observed_at"])
            if observed > asof or (previous_at and observed < previous_at):
                continue
            if match is not None or observed == previous_at:
                raise ValueError("D1_STAGED_GENERATION_AMBIGUOUS")
            source = json.loads(members[role])
            lanes, _ = build_d1(day, source["native_d1_inputs"], observed, calendar=calendar)
            if not lanes or any(lane["source_binding"]["signal_date"] !=
                    sessions.get("HK_CONNECT" if lane["market"] == "HK" else lane["market"])
                    for lane in lanes.values()):
                raise ValueError("D1_STAGED_GENERATION_NO_EXACT_OWNER_LANES")
            match = (pin, evidence[role]["sha256"])
        return match

    def prepare_d1(self, day: str, *, asof: datetime, calendar: SessionCalendar | None = None,
                   expected_source_sha256: str | None = None) -> dict:
        """Publish only prior-session D-1 evidence ahead of an authorized target."""
        day = trade_date(day)
        require_capture_config(self.config, day, roles=frozenset({"pool/d1"}))
        asof = aware_timestamp(asof.isoformat())
        if asof >= d1_preparation_cutoff(day):
            raise ValueError("D1_PREPARATION_TARGET_FROZEN")
        folder = self._publication_folder(day)
        current_path = folder / "manifest.json"
        with (writer_lease(folder, self.config.logs_dir, f"native-d1-publication-{day}"),
              self.publications.transaction() as commit):
            expected = file_identity(current_path)
            role = "pool/d1"
            binding, generation = self._d1_source_at(day, asof, require_current=True)
            source, source_sha = self._source(day, role, binding, asof)
            if expected_source_sha256 is not None and source_sha != expected_source_sha256:
                raise ValueError("D1_PREPARATION_SOURCE_PIN_MISMATCH")
            if source.get("d1_preparation") is not True or not source.get("native_d1_inputs"):
                raise ValueError("D1_PREPARATION_SOURCE_NOT_ATTESTED")
            kind, slot, payload, digest = self._project(day, role, binding, asof,
                                                        require_stage7_raw=True, calendar=calendar)
            if calendar is not None:
                payload["calendar_sha256"] = calendar.sha256
            payload["target_date"] = day
            payload["owner_source_sha256"] = source_sha
            if generation is not None:
                payload["owner_source_generation"] = generation["generation"]
                payload["owner_drop_sha256"] = generation["drop_sha256"]
                payload["owner_source_observed_at"] = source["observed_at"]
                payload["owner_source_admitted_at"] = generation["available_at"]
            previous = self.publications.read(day, kind, slot)
            if previous and previous["execution_mode"] == PREPARED_MODE:
                old = previous["payload"]
                old_generation = old.get("owner_source_generation", 0)
                new_generation = payload.get("owner_source_generation", 0)
                if old.get("target_date") != day or type(old_generation) is not int or old_generation > new_generation:
                    raise ValueError("NATIVE_D1_PUBLICATION_GENERATION_SUPERSEDED")
                if old_generation == new_generation and old.get("owner_source_sha256") != source_sha:
                    raise ValueError("NATIVE_D1_PUBLICATION_GENERATION_CONFLICT")
            if (previous and previous["execution_mode"] == PREPARED_MODE
                    and aware_timestamp(previous["observed_at"]) <= asof
                    and previous["payload"].get("calendar_sha256") == payload.get("calendar_sha256")
                    and previous["payload"].get("target_date") == day):
                retained = {}
                old_generation = previous["payload"].get("owner_source_generation", 0)
                if generation is not None and old_generation < generation["generation"]:
                    payload["prior_d1_publication_id"] = previous["publication_id"]
                elif prior_id := previous["payload"].get("prior_d1_publication_id"):
                    payload["prior_d1_publication_id"] = prior_id
                prior_refs = previous["payload"].get("retained_lane_publications", {})
                for lane, rows in previous["payload"]["pools"].items():
                    if lane not in payload["pools"]:
                        payload["pools"][lane] = rows
                        retained[lane] = prior_refs.get(lane, previous["publication_id"])
                if retained:
                    payload["retained_lane_publications"] = retained
                    digest = sha256(json_bytes({"source": digest, "retained_lanes": retained})).hexdigest()
            if previous and previous["execution_mode"] == PREPARED_MODE and old_generation == new_generation:
                old_payload = {key: value for key, value in previous["payload"].items() if key != "prepared_evidence_asof"}
                if previous["input_sha256"] != digest or old_payload != payload:
                    raise ValueError("NATIVE_D1_PUBLICATION_GENERATION_CONFLICT")
                asof = aware_timestamp(previous["observed_at"])
            payload["prepared_evidence_asof"] = asof.isoformat()
            record = self.publications.publish(day, kind, slot, payload, input_sha256=digest,
                observed_at=asof.isoformat(), mode=PREPARED_MODE, run_id=f"prepared-d1-{digest[:16]}")
            if (record["execution_mode"] != PREPARED_MODE or
                    record["payload"].get("owner_source_sha256") != source_sha or
                    (calendar is not None and record["payload"].get("calendar_sha256") != calendar.sha256)):
                raise ValueError("D1_PREPARATION_PUBLICATION_NOT_BOUND")
            if file_identity(current_path) != expected:
                raise ConcurrentHistoryChange("NATIVE_D1_PUBLICATION_INPUT_CHANGED")
        return {"trade_date": day, "status": self.product_status(record), "execution_mode": record["execution_mode"],
                "publication_id": record["publication_id"], "composite_publication_id": commit.publication_id,
                "owner_source_sha256": source_sha,
                "counts": {lane: len(value["rows"]) for lane, value in record["payload"]["pools"].items()},
                "cannot_confirm": record["payload"]["cannot_confirm"], **SAFE}

    def _supplement_stage7(self, record, payload, asof, executed_at):
        lane = payload["pools"].get(STAGE7_POOL)
        if (record["execution_mode"] != "NATURAL" or STAGE7_POOL in record["payload"]["pools"] or not lane):
            return None
        source = lane["source_binding"]
        body = {"schema": "v4.native_d1_stage7_supplement.v1", "trade_date": record["trade_date"],
                "base_publication_id": record["publication_id"], "stage7_source_sha256": source["source_sha256"],
                "signal_date": source["signal_date"], "pool": lane, **SAFE}
        digest = sha256(json_bytes(body)).hexdigest()
        return self.publications.publish(record["trade_date"], "pool", "d1_stage7", body, input_sha256=digest,
            observed_at=asof.isoformat(), mode="BACKFILL", run_id=f"d1-stage7-{digest[:16]}",
            executed_at=executed_at.isoformat() if executed_at else None)

    def _prepare_next_stage7(self, record, binding, asof, *, calendar: SessionCalendar | None = None,
                             available_at: datetime | None = None, recovery_sha: str | None = None):
        day = record["trade_date"]
        source, source_sha, proof = self._stage7_input(record, binding, asof)
        if recovery_sha is not None and recovery_sha not in {record["publication_id"], proof["raw_receipt_sha256"]}:
            raise ValueError("NATIVE_STAGE7_RECOVERY_SOURCE_PIN_MISMATCH")
        if calendar is None:
            calendar_path = os.getenv("V4_NATIVE_STAGE7_CALENDAR")
            calendar_sha = os.getenv("V4_NATIVE_STAGE7_CALENDAR_SHA256")
            if not calendar_path or not calendar_sha:
                raise ValueError("D1_STAGE7_CALENDAR_UNAVAILABLE")
            binding_dates = next_stage7_calendar(day, Path(calendar_path), calendar_sha)
        else:
            binding_dates = next_market_session_binding(day, "A", calendar)
        target = binding_dates["target_date"]
        require_capture_config(self.config, target, roles=frozenset({"pool/d1_stage7"}))
        lane = stage7_review_pool(target, day, source, source_sha, binding_dates)
        lane["source_binding"].update(proof)
        previous = self.publications.read(target, "pool", "d1_stage7")
        if previous and previous["execution_mode"] == PREPARED_MODE:
            payload = previous["payload"]
            if payload.get("stage_publication_id") == record["publication_id"] and payload.get("pool") == lane:
                return previous
        observed_at = record["observed_at"]
        carry = {
            "schema": STAGE7_CARRY_SCHEMA, "trade_date": target, "target_date": target,
            "signal_date": day, "stage7_source_sha256": source_sha, "stage_publication_id": record["publication_id"],
            "prepared_evidence_asof": observed_at, "carry_available_at": (available_at or asof).isoformat(),
            "pool": lane, **SAFE,
        }
        digest = sha256(json_bytes(carry)).hexdigest()
        return self.publications.publish(target, "pool", "d1_stage7", carry, input_sha256=digest,
            observed_at=observed_at, mode=PREPARED_MODE, run_id=f"d1-stage7-{digest[:16]}")

    def _stage7_input(self, record, binding, asof):
        day = record["trade_date"]
        source, source_sha = self._source(day, "stage/STAGE_1445_1500", binding, asof)
        if record["input_sha256"] != source_sha or not source.get("upstream_evidence", {}).get("A"):
            raise ValueError("D1_STAGE7_EXACT_A_MINUTE_SOURCE_UNAVAILABLE")
        return source, source_sha, verify_native_stage7_minutes(self.inputs / day, day, source)

    def _stage7_carry_scope(self, day, stage_publication_id, bound, calendar):
        role = "stage/STAGE_1445_1500"
        require_capture_config(self.config, day, roles=frozenset({role}))
        target = next_market_session_binding(day, "A", calendar)["target_date"]
        if bound >= d1_preparation_cutoff(target):
            raise ValueError("D1_STAGE7_CARRY_TARGET_FREEZE_PASSED")
        require_capture_config(self.config, target, roles=frozenset({"pool/d1_stage7"}))
        original = self.publications.read(day, "stage", "STAGE_1445_1500", publication_id=stage_publication_id)
        cutoff = role_cutoff(day, role)
        if (not original or original["execution_mode"] != "NATURAL"
                or not cutoff <= timestamp(original["observed_at"], day) <= bound):
            raise ValueError("D1_STAGE7_PINNED_NATURAL_STAGE_UNAVAILABLE")
        return original, self._manifest(day)[role], target

    def stage7_recovery_sha(self, day, stage_publication_id, *, asof, calendar) -> str:
        """Verify every authoritative minute member without publishing or acquiring."""
        day, bound = trade_date(day), aware_timestamp(asof.isoformat())
        original, binding, _ = self._stage7_carry_scope(day, stage_publication_id, bound, calendar)
        _, _, proof = self._stage7_input(original, binding, replay_asof(day, bound))
        return proof["raw_receipt_sha256"]

    def carry_stage7(self, day: str, *, stage_publication_id: str, asof: datetime, calendar: SessionCalendar,
                     recovery_sha: str | None = None) -> dict:
        """Independently carry an exact committed Natural stage with verified minutes."""
        day, bound = trade_date(day), aware_timestamp(asof.isoformat())
        with self.publications.transaction() as commit:
            original, binding, target = self._stage7_carry_scope(day, stage_publication_id, bound, calendar)
            carry = self._prepare_next_stage7(original, binding, replay_asof(day, bound), calendar=calendar,
                                               available_at=bound, recovery_sha=recovery_sha)
            if carry["execution_mode"] != PREPARED_MODE or carry["payload"].get("stage_publication_id") != stage_publication_id:
                raise ValueError("D1_STAGE7_CARRY_PUBLICATION_NOT_BOUND")
        return {"trade_date": target, "status": "READY", "execution_mode": carry["execution_mode"],
                "publication_id": carry["publication_id"], "composite_publication_id": commit.publication_id,
                "stage_publication_id": stage_publication_id, **SAFE}

    def _available_overnight_product(self, day, kind, slot, cutoff, *, snapshot=None):
        record = (self.publications.read_pinned(snapshot, day, kind, slot) if snapshot is not None
                  else self.publications.read(day, kind, slot))
        if not record:
            return None

        def available(item):
            mode = item["execution_mode"]
            executed = item.get("executed_at")
            if mode == "RECOVERY" or (kind == "research" and mode == "BACKFILL" and not executed):
                return False
            observed = aware_timestamp(item["observed_at"])
            return observed <= aware_timestamp(executed or item["observed_at"]) <= cutoff
        if available(record):
            return record
        inspected = {record["publication_id"]}
        head = snapshot if snapshot is not None else self.publications.manifests.active()
        if head:
            key = f"{day}/{kind}/{slot}"
            for snapshot in self.publications.manifests.history(head):
                identifier = snapshot.references.get(key)
                if identifier is None or identifier in inspected:
                    continue
                inspected.add(identifier)
                previous = self.publications.read_pinned(snapshot, day, kind, slot)
                if previous and available(previous):
                    return previous
        return None

    def _checkpoint_d1(self, day, cutoff, moment, calendar, refreshed_d1):
        if refreshed_d1 is None:
            return self._available_overnight_product(day, "pool", "d1", cutoff)
        base = self.publications.read(day, "pool", "d1", publication_id=refreshed_d1)
        if not base:
            raise ValueError("NATIVE_PREOPEN_REFRESHED_D1_UNBOUND")
        body = base["payload"]
        binding, generation = self._d1_source_at(day, moment)
        if (not generation or base["execution_mode"] != PREPARED_MODE
                or body.get("calendar_sha256") != calendar.sha256
                or body.get("owner_source_sha256") != binding["sha256"]
                or body.get("owner_drop_sha256") != generation["drop_sha256"]
                or body.get("owner_source_generation") != generation["generation"]
                or not aware_timestamp(body.get("owner_source_observed_at")) <= cutoff
                or not aware_timestamp(body.get("owner_source_admitted_at")) ==
                    aware_timestamp(generation["available_at"]) <= aware_timestamp(base["observed_at"]) <= moment):
            raise ValueError("NATIVE_PREOPEN_REFRESHED_D1_UNBOUND")
        return base

    def _d1_is_predecessor(self, base, predecessor):
        """Validate the exact prior publication, preserving earlier checkpoint inputs."""
        if not base or not isinstance(predecessor, str) or not SHA256.fullmatch(predecessor):
            return False
        day, calendar = base["trade_date"], base["payload"].get("calendar_sha256")
        for _ in range(32):
            if base["publication_id"] == predecessor:
                return True
            prior_id = base["payload"].get("prior_d1_publication_id")
            if not isinstance(prior_id, str) or not SHA256.fullmatch(prior_id):
                return False
            prior = self.publications.read(day, "pool", "d1", publication_id=prior_id)
            if (not prior or prior["execution_mode"] != PREPARED_MODE
                    or prior["payload"].get("target_date") != day
                    or prior["payload"].get("calendar_sha256") != calendar
                    or aware_timestamp(prior["observed_at"]) >= aware_timestamp(base["observed_at"])):
                return False
            base = prior
        return False

    def _overnight_materials(self, active, day, cutoff, *, snapshot=None):
        # Inspect only the preceding market sessions and intervening natural days.
        snapshot = snapshot if snapshot is not None else self.publications.manifests.active()
        if snapshot is None:
            return [], []
        start = date.fromisoformat(min(active.values()))
        days = (start + timedelta(days=i) for i in range((date.fromisoformat(day) - start).days + 1))
        hourly_materials, daily_materials, gaps = {}, {}, []
        hourly_pairs = set()
        empty_digest = sha256(b"").hexdigest()
        slots = sorted((*HOURLY_RESEARCH_SLOTS, "day"))
        for archive in days:
            source_day = archive.isoformat()
            for slot in slots:
                owner = f"{source_day}/{slot}"
                try:
                    record = self._available_overnight_product(source_day, "research", slot, cutoff, snapshot=snapshot)
                except PublicationUnavailable:
                    gaps.append(f"OVERNIGHT_RESEARCH_INPUT_UNBOUND:{owner}")
                    continue
                if not record:
                    continue
                body = record["payload"]
                publication_id, input_sha = record.get("publication_id"), record.get("input_sha256")
                daily = bound_daily_archive(record, source_day) if slot == "day" else None
                if slot == "day":
                    input_bound = daily is not None and (
                        record["execution_mode"] != "BACKFILL" or "source_transfer" in daily)
                else:
                    input_bound = body.get("raw_collector_sha256") == input_sha
                if (not all(isinstance(value, str) and SHA256.fullmatch(value) and value != empty_digest
                            for value in (publication_id, input_sha)) or not input_bound):
                    gaps.append(f"OVERNIGHT_RESEARCH_INPUT_UNBOUND:{owner}")
                    continue
                status_fields = ("status",) if daily is not None else ("status", "source_status")
                for status in dict.fromkeys(str(body.get(field) or "CANNOT_CONFIRM") for field in status_fields):
                    if status not in {"READY", "READY_EMPTY"}:
                        gaps.append(f"OVERNIGHT_RESEARCH_STATUS:{owner}:{status[:40]}")
                for issue in body.get("cannot_confirm", ()):
                    reason = issue.get("reason") if isinstance(issue, dict) else issue
                    if isinstance(reason, str) and reason.strip() and reason.strip() != "RESEARCH_ONLY_NO_BUY_GATE":
                        gaps.append(f"OVERNIGHT_RESEARCH_GAP:{owner}:{reason.strip()[:120]}")
                rejected = 0
                if daily is not None:
                    archive_rows = {row["source_row_ref"]: row for row in daily["evidence_rows"]}
                    rows = ((pair["winner"], pair["normalized_url"]) for pair in daily["mention_pairs"])
                else:
                    rows = ((item, None) for item in body.get("articles", ()))
                observed = aware_timestamp(record["observed_at"])
                for item, archive_url in rows:
                    try:
                        published = aware_timestamp(item["published_at"])
                        seen = aware_timestamp(item["first_seen_at"])
                        article_id = item["article_id"]
                        raw_code = item["stock_code"]
                        url = item.get("url")
                        url = normalize("NFKC", url.strip()) if isinstance(url, str) else ""
                        if daily is not None:
                            if (archive_rows.get(item["source_row_ref"]) != item
                                    or not url or url != archive_url or not daily_row_matches_hourly_ref(item, daily)
                                    or item.get("identity_status") != "READY"
                                    or a_share_instrument_rejection(raw_code, item)
                                    or seen.date() != archive
                                    or not seen <= timestamp(item.get("collected_at"), source_day) <= observed):
                                raise ValueError("OVERNIGHT_DAILY_MATERIAL_SOURCE_UNBOUND")
                            if raw_code.isascii() and raw_code.isdigit():
                                raw_code = f"A.{raw_code}"
                        code = _stage_symbol(raw_code, "A") if daily is not None else symbol(raw_code, "A")
                        sentence = item.get("evidence_sentence")
                        if (not published <= seen <= observed or not SHA256.fullmatch(article_id)
                                or not isinstance(sentence, str) or not sentence.strip()):
                            raise ValueError("OVERNIGHT_MATERIAL_IDENTITY_OR_EVIDENCE_INVALID")
                    except (EvidenceError, TypeError, ValueError, KeyError):
                        rejected += 1
                        continue
                    path_sha = item.get("source_path_sha256")
                    material = {
                        "article_id": article_id, "symbol": code, "research_date": source_day,
                        "publication_id": publication_id, "source_input_sha256": input_sha,
                        "source_path_sha256": (path_sha if isinstance(path_sha, str) and path_sha != empty_digest
                                               and SHA256.fullmatch(path_sha) else None),
                        "published_at": published.isoformat(), "first_seen_at": seen.isoformat(),
                    }
                    if daily is not None:
                        material.update(source_slot=item["slot"], source_row_ref=item["source_row_ref"],
                                        source_hourly_input_sha256=item["source_input_sha256"])
                        daily_materials[url, code] = ((article_id, code), material)
                    else:
                        hourly_materials[article_id, code] = material
                        if url:
                            hourly_pairs.add((url, code))
                if rejected:
                    gaps.append(f"OVERNIGHT_RESEARCH_REJECTED_ROWS:{owner}:{rejected}")
        for pair, (identity, material) in daily_materials.items():
            if pair not in hourly_pairs:
                hourly_materials.setdefault(identity, material)
        return list(hourly_materials.values()), list(dict.fromkeys(gaps))

    def _overnight_mapping(self, active, day, cutoff, calendar):
        if "HK_CONNECT" not in active:
            return None, []
        session = calendar.latest_completed("US", cutoff)
        for source_day in sorted({day, *active.values()}, reverse=True):
            record = self._available_overnight_product(source_day, WORKBENCH_KIND, CONTEXT_SLOT, cutoff)
            if not record:
                continue
            body = record["payload"]
            issuers = body.get("us_issuer_observations") or {}
            if (body.get("observation_date") != source_day
                    or issuers.get("schema") != "v4.native_workbench_us_issuer_observations.v1"
                    or issuers.get("session_date") != session.date):
                continue
            try:
                if not session.close_at <= aware_timestamp(issuers.get("captured_at")) <= cutoff:
                    continue
            except (TypeError, ValueError):
                continue
            rows = []
            for item in issuers.get("rows", ()):
                try:
                    relation, quote = item["relation_source"], item["quote_source"]
                    if (item["relation_type"] == "SAME_ISSUER_CROSS_LISTING"
                            and trade_date(relation["published_date"]) <= session.date
                            and SHA256.fullmatch(relation["sha256"]) and SHA256.fullmatch(quote["sha256"])):
                        rows.append({key: item[key] for key in
                                     ("us_symbol", "hk_symbol", "name", "relation_type", "relation_source")})
                except (TypeError, ValueError, KeyError):
                    continue
            if rows:
                return record["publication_id"], rows
        return None, []

    def publish_overnight_checkpoint(self, day, slot, *, asof, scheduled_for, run_id, calendar, verified_us=(),
                                     us_close=None, refreshed_d1=None):
        """Publish cutoff-bound references to native evidence already produced by its owner."""
        day = trade_date(day)
        moment, cutoff = timestamp(asof.isoformat(), day), timestamp(scheduled_for.isoformat(), day)
        if (slot not in {"0100", "0200", "0630"} or cutoff.strftime("%H%M") != slot
                or not cutoff <= moment < cutoff + timedelta(minutes=2)):
            raise ValueError("NATIVE_OVERNIGHT_CHECKPOINT_WINDOW_INVALID")
        require_capture_config(self.config, day, roles=frozenset({"pool/d1", f"preopen/{slot}"}))
        active, calendar_gaps = available_adjacent_sessions(calendar, day, previous=True)
        if not active:
            raise ValueError("NATIVE_OVERNIGHT_MARKETS_CLOSED")

        with self.publications.transaction() as commit:
            refs, gaps, evidence = {}, list(calendar_gaps), {}
            base = self._checkpoint_d1(day, cutoff, moment, calendar, refreshed_d1)
            if (base and base["execution_mode"] == PREPARED_MODE and base["payload"].get("target_date") == day
                    and base["payload"].get("calendar_sha256") == calendar.sha256):
                refs["d1"] = base["publication_id"]
            else:
                gaps.append("OVERNIGHT_T1_PREPARED_D1_UNBOUND")

            if slot == "0100":
                evidence["materials"], research_gaps = self._overnight_materials(active, day, cutoff)
                gaps.extend(research_gaps)
                if not evidence["materials"]:
                    gaps.append("OVERNIGHT_MATERIAL_IDENTITY_AND_LOGIC_UNBOUND")
            else:
                for previous in (("0100",) if slot == "0200" else ("0100", "0200")):
                    prior = self._available_overnight_product(day, "preopen", previous, cutoff)
                    body = prior["payload"] if prior else {}
                    if (body.get("schema") == "v4.native_overnight_checkpoint.v1"
                            and body.get("source_sessions") == active
                            and self._d1_is_predecessor(base, body.get("refs", {}).get("d1"))):
                        refs[previous] = prior["publication_id"]
                        gaps.extend(f"{previous}:{gap}" for gap in body["cannot_confirm"])
                    else:
                        gaps.append(f"OVERNIGHT_{previous}_CHECKPOINT_UNBOUND")
                if slot == "0200":
                    mapping, evidence["issuer_relationships"] = self._overnight_mapping(active, day, cutoff, calendar)
                    if mapping:
                        refs["issuer_relationships"] = mapping
                        gaps.append("OVERNIGHT_INDUSTRY_SCOPE_SAME_ISSUER_ONLY")
                    else:
                        gaps.append("OVERNIGHT_ATTRIBUTED_BUSINESS_MAPPING_UNBOUND")
                else:
                    if verified_us:
                        refs["verified_us"] = list(verified_us)
                    if us_close is None:
                        gaps.append("OVERNIGHT_COMPLETED_US_SESSION_CONTEXT_UNBOUND")
                    else:
                        if us_close["us_close_refs"] != refs.get("verified_us"):
                            raise ValueError("NATIVE_OVERNIGHT_US_CLOSE_REFERENCE_MISMATCH")
                        for key in ("us_close_benchmarks", "source_session", "us_close_refs"):
                            evidence[key] = us_close[key]

            if not refs and not any(evidence.values()):
                raise ValueError("NATIVE_OVERNIGHT_NO_VERIFIED_EVIDENCE:" + "|".join(gaps))
            payload = {"schema": "v4.native_overnight_checkpoint.v1", "checkpoint": slot, "trade_date": day,
                       "calendar_sha256": calendar.sha256, "cutoff_at": cutoff.isoformat(), "source_sessions": active,
                       "refs": refs, "status": "PARTIAL" if gaps else "READY", "cannot_confirm": gaps, **evidence, **SAFE}
            digest = sha256(json_bytes(payload)).hexdigest()
            record = self.publications.publish(day, "preopen", slot, payload, input_sha256=digest,
                observed_at=moment.isoformat(), mode="NATURAL", run_id=run_id)
            if record["input_sha256"] != digest or record["run_id"] != run_id:
                raise ValueError("NATIVE_OVERNIGHT_CHECKPOINT_PUBLICATION_UNBOUND")
        return {"status": payload["status"], "execution_mode": "NATURAL", "publication_id": record["publication_id"],
                "composite_publication_id": commit.publication_id, "cannot_confirm": gaps, **SAFE}

    def publish_preopen_checkpoint(self, day: str, slot: str, *, asof: datetime, scheduled_for: datetime,
                                  run_id: str, calendar: SessionCalendar, verified_asia: str | None = None,
                                  refreshed_d1: str | None = None) -> dict:
        """Publish an exact formal delivery or freeze using durable owner references."""
        day = trade_date(day)
        moment, scheduled = timestamp(asof.isoformat(), day), timestamp(scheduled_for.isoformat(), day)
        if (slot not in {"0810", "0850"} or scheduled.strftime("%H%M") != slot
                or not scheduled <= moment < scheduled + timedelta(minutes=2)):
            raise ValueError("NATIVE_PREOPEN_CHECKPOINT_WINDOW_INVALID")
        require_capture_config(self.config, day, roles=frozenset({"pool/d1", f"preopen/{slot}"}))
        active, calendar_gaps = available_adjacent_sessions(calendar, day, previous=True)
        if not active:
            raise ValueError("NATIVE_PREOPEN_MARKETS_CLOSED")
        with self.publications.transaction() as commit:
            refs, gaps = {}, list(calendar_gaps)
            base_id = None
            if slot == "0850":
                delivered = self.publications.read(day, "preopen", "0810")
                body = delivered.get("payload", {}) if delivered else {}
                if (not delivered or delivered["execution_mode"] != "NATURAL"
                        or body.get("schema") != "v4.native_preopen_checkpoint.v1"
                        or body.get("calendar_sha256") != calendar.sha256
                        or body.get("source_sessions") != active
                        or not timestamp(delivered["observed_at"], day) < scheduled
                        or not isinstance(body.get("refs", {}).get("d1"), str)):
                    raise ValueError("NATIVE_PREOPEN_0810_DELIVERY_UNBOUND")
                base_id = body["refs"]["d1"]
                refs["formal_delivery"] = delivered["publication_id"]
                gaps.extend(f"0810:{gap}" for gap in body["cannot_confirm"])

            base = (self.publications.read(day, "pool", "d1", publication_id=base_id) if base_id
                    else self._checkpoint_d1(day, scheduled, moment, calendar, refreshed_d1))
            if (not base or base["execution_mode"] != PREPARED_MODE
                    or base["payload"].get("calendar_sha256") != calendar.sha256
                    or base["payload"].get("target_date") != day):
                raise ValueError("NATIVE_PREOPEN_PREPARED_D1_UNBOUND")
            refs["d1"] = base["publication_id"]
            counts = {}
            for name, lane in base["payload"]["pools"].items():
                market = "HK_CONNECT" if lane.get("market") == "HK" else lane.get("market")
                source = lane.get("source_binding") or {}
                source_calendar = source.get("calendar_sha256")
                if (market in active and source.get("signal_date") == active[market]
                        and isinstance(source_calendar, str) and SHA256.fullmatch(source_calendar)):
                    counts[name] = len(lane["rows"])
            if carry_id := base["payload"].get("stage7_carry_publication_id"):
                carry = self.publications.read(day, "pool", "d1_stage7", publication_id=carry_id)
                lane = stage7_supplement(base, carry, cutoff=scheduled)
                source = lane.get("source_binding", {}) if lane else {}
                if ("A" in active and source.get("signal_date") == active["A"]
                        and source.get("calendar_sha256") == calendar.sha256):
                    refs["stage7_carry"] = carry_id
                    counts[STAGE7_POOL] = len(lane["rows"])
                else:
                    gaps.append("PREOPEN_STAGE7_CARRY_REFERENCE_UNBOUND")
            if not counts:
                raise ValueError("NATIVE_PREOPEN_VERIFIED_D1_LANES_UNAVAILABLE")
            for market, lane in {"A": "a_share_main_pool", "HK_CONNECT": "hk_connect_pool"}.items():
                if market in active and lane not in counts:
                    gaps.append(f"PREOPEN_D1_PRIMARY_LANE_MISSING:{market}")
            gaps.extend(base["payload"]["cannot_confirm"])
            overnight = self._available_overnight_product(day, "preopen", "0630", scheduled)
            summary = overnight["payload"] if overnight else {}
            if (summary.get("schema") == "v4.native_overnight_checkpoint.v1"
                    and summary.get("source_sessions") == active
                    and self._d1_is_predecessor(base, summary.get("refs", {}).get("d1"))):
                refs["overnight_0630"] = overnight["publication_id"]
                gaps.extend(f"0630:{gap}" for gap in summary["cannot_confirm"])
            else:
                gaps.append("PREOPEN_OVERNIGHT_0630_UNBOUND")
            for prior in sorted(set(active.values())):
                review = self.publications.read(prior, "review", "close")
                if review and review["execution_mode"] == "NATURAL" and self.product_status(review) in {"READY", "READY_EMPTY"}:
                    refs[f"review/{prior}"] = review["publication_id"]
                else:
                    gaps.append(f"PREOPEN_PRIOR_CLOSE_REVIEW_UNREADY:{prior}")
            if "A" in active:
                board = self.publications.read(active["A"], WORKBENCH_KIND, WORKBENCH_SLOT)
                if board and board["payload"].get("observation_date") == day:
                    refs["workbench"] = board["publication_id"]
                else:
                    gaps.append("PREOPEN_T1_WORKBENCH_UNBOUND")
            materials = self._available_overnight_product(day, "preopen", "0700", scheduled)
            if materials and materials["execution_mode"] == "NATURAL" and self.product_status(materials) in {"READY", "READY_EMPTY"}:
                refs["materials"] = materials["publication_id"]
            else:
                gaps.append("PREOPEN_MATERIALS_UNBOUND")
            if verified_asia and verified_asia.startswith("staged:"):
                from v4_core.runner.native_source_capture import ASIA_OPEN_ROLE, timed_context_ref

                asia_start = timestamp(f"{day}T08:00:00+08:00", day)
                original = timed_context_ref(self.config.base_dir, ASIA_OPEN_ROLE, asia_start,
                    scheduled, expected=verified_asia, calendar=calendar)
                if original is None:
                    raise ValueError("NATIVE_PREOPEN_TIMED_ASIA_CONTEXT_UNBOUND")
                refs["jp_kr_context"] = original
            else:
                context = (self.publications.read(day, WORKBENCH_KIND, CONTEXT_SLOT, publication_id=verified_asia)
                           if verified_asia else None)
                if context and context["execution_mode"] == "NATURAL" and timestamp(context["observed_at"], day) <= scheduled:
                    refs["market_context"] = context["publication_id"]
                else:
                    gaps.append("PREOPEN_MARKET_CONTEXT_UNBOUND")
            payload = {"schema": "v4.native_preopen_checkpoint.v1", "checkpoint": slot,
                       "trade_date": day, "calendar_sha256": calendar.sha256,
                       "source_sessions": active, "refs": refs, "lane_counts": counts,
                       "status": "PARTIAL" if gaps else "READY", "cannot_confirm": sorted(set(gaps)), **SAFE}
            digest = sha256(json_bytes(payload)).hexdigest()
            record = self.publications.publish(day, "preopen", slot, payload, input_sha256=digest,
                observed_at=moment.isoformat(), mode="NATURAL", run_id=run_id)
            if record["input_sha256"] != digest or record["run_id"] != run_id:
                raise ValueError("NATIVE_PREOPEN_CHECKPOINT_PUBLICATION_NOT_BOUND")
        return {"status": payload["status"], "execution_mode": "NATURAL", "publication_id": record["publication_id"],
                "composite_publication_id": commit.publication_id, **SAFE}

    @staticmethod
    def product_status(record: dict | None) -> str:
        if not record:
            return "CANNOT_CONFIRM"
        kind, payload = record["kind"], record["payload"]
        if kind == "stage":
            markets = payload["markets"]
            expected = {"HK"} if record["slot"] == "STAGE_1545_1555" else {"A", "HK"}
            if expected <= markets.keys() and all(
                item["data_completeness"] in {"READY", "READY_EMPTY"} and not item["gaps"]
                and item["data_origin"] == "NATIVE_RAW_RANKED" for item in markets.values()
            ):
                return "READY" if any(item["rows"] for item in markets.values()) else "READY_EMPTY"
            return "PARTIAL"
        if kind == "observation":
            return "PARTIAL"
        if kind == "pool":
            if payload["cannot_confirm"]:
                return "PARTIAL" if payload["pools"] else "CANNOT_CONFIRM"
            return "READY" if any(group["rows"] for group in payload["pools"].values()) else "READY_EMPTY"
        if kind == "preopen":
            if payload.get("schema") == "v4.native_preopen_checkpoint.v1":
                return "READY" if payload.get("status") == "READY" else "PARTIAL"
            if record["slot"] == "0700":
                articles = payload.get("morning_news")
                return "READY" if isinstance(payload.get("announcements"), list) and isinstance(articles, list) and len(articles) == 3 else "PARTIAL"
            return "READY" if all(value is not None for value in payload.values()) else "PARTIAL"
        if kind == "manager":
            return "READY" if all(
                lane["status"] in {"READY", "READY_EMPTY"} and not lane["cannot_confirm"]
                for lane in payload["lanes"].values()
            ) else "PARTIAL"
        if kind == "stocks":
            rows = payload["rows"]
            return "READY" if rows and all(row.get("f10") and row.get("bars") for row in rows) else "PARTIAL"
        status = payload.get("status")
        return status if status in {"READY", "READY_EMPTY", "PARTIAL", "CANNOT_CONFIRM"} else "PARTIAL"

    def _verify_post_close_review(self, day, asof, calendar, sources, proof):
        role = "review/close"
        a_publication, d1_date, d1_publication, source_sha = proof
        session = calendar.session("A", day)
        active = self.publications.manifests.active()
        if (session is None or asof < session.close_at or d1_date != calendar.next_session("A", day).date
                or active is None or sources.get(role, {}).get("sha256") != source_sha):
            raise ValueError("POST_CLOSE_REVIEW_DEPENDENCY_PIN_UNBOUND")
        a_board = admitted_workbench(self.publications, active, day, asof)
        d1_board = exact_product(self.publications, active, d1_date, "pool", "d1", asof,
                                 modes={PREPARED_MODE}, statuses=None)
        if (a_board is None or a_board["publication_id"] != a_publication or not d1_has_a_input(d1_board, day, d1_date)
                or d1_board["publication_id"] != d1_publication):
            raise ValueError("POST_CLOSE_REVIEW_DEPENDENCY_PIN_UNBOUND")
        member, digest = self._source(day, role, sources[role], asof)
        if digest != source_sha or timestamp(member["source_timestamp"], day) < session.close_at:
            raise ValueError("POST_CLOSE_REVIEW_ORIGINAL_SOURCE_UNBOUND")

    def run_date(self, day: str, *, asof: datetime, mode: str = "BACKFILL", run_id: str | None = None,
                 scheduled_for: datetime | None = None, roles: frozenset[str] | None = None,
                 executed_at: datetime | None = None, derive_missing: bool = False,
                 defer_stage7_carry: bool = False, a_daily_primary: bool = False,
                 calendar: SessionCalendar | None = None, a_daily_require_managed: bool = False,
                 report_hourly_partial: bool = False, expected_source_sha256: str | None = None,
                 post_close_review: tuple[str, str, str, str] | None = None) -> dict:
        """Publish every result of one producer invocation through a single commit."""
        day = trade_date(day)
        try:
            with self.publications.transaction() as commit:
                result = self._run_date(day, asof=asof, mode=mode, run_id=run_id, scheduled_for=scheduled_for,
                                        roles=roles, executed_at=executed_at, derive_missing=derive_missing,
                                        defer_stage7_carry=defer_stage7_carry, a_daily_primary=a_daily_primary,
                                        calendar=calendar, a_daily_require_managed=a_daily_require_managed,
                                        report_hourly_partial=report_hourly_partial,
                                        expected_source_sha256=expected_source_sha256, post_close_review=post_close_review)
        except DisplayReadbackFailure as exc:
            return {"trade_date": day, "status": "CANNOT_CONFIRM", "publications": [],
                    "cannot_confirm": {WORKBENCH_ROLE: bounded_error_reason(exc)}, **SAFE}
        except (PublicationUnavailable, ConcurrentHistoryChange, WriterBusy, OSError) as exc:
            return {"trade_date": day, "status": "CANNOT_CONFIRM", "publications": [],
                    "cannot_confirm": {"commit": bounded_error_reason(exc)}, **SAFE}
        return {**result, "composite_publication_id": commit.publication_id}

    def _run_date(self, day: str, *, asof: datetime, mode: str, run_id: str | None,
                  scheduled_for: datetime | None, roles: frozenset[str] | None,
                  executed_at: datetime | None, derive_missing: bool, defer_stage7_carry: bool,
                  a_daily_primary: bool = False, calendar: SessionCalendar | None = None,
                  a_daily_require_managed: bool = False, report_hourly_partial: bool = False,
                  expected_source_sha256: str | None = None,
                  post_close_review: tuple[str, str, str, str] | None = None) -> dict:
        day = trade_date(day)
        asof = timestamp(asof.isoformat(), day)
        if mode not in EXECUTION_MODES or (mode == "NATURAL" and (not run_id or scheduled_for is None)):
            raise ValueError("NATIVE_WORKFLOW_EXECUTION_PROVENANCE_REQUIRED")
        assert_disk_space(self.config.base_dir, self.config.min_free_gib)
        published, gaps = [], {}
        try:
            sources = self._manifest(day)
        except (OSError, ValueError, TypeError):
            return {"trade_date": day, "status": "CANNOT_CONFIRM", "publications": [],
                    "cannot_confirm": {"inputs": "NATIVE_WORKFLOW_INPUT_MANIFEST_UNAVAILABLE"}, **SAFE}
        bounded_clock = asof.strftime("%H%M")
        scheduled = timestamp(scheduled_for.isoformat(), day) if scheduled_for else None
        scheduled_clock = scheduled.strftime("%H%M") if scheduled else None
        if post_close_review is not None:
            if (roles != {"review/close"} or mode != "NATURAL" or derive_missing or calendar is None
                    or scheduled is None or not scheduled <= asof < scheduled + CLAIM_WINDOW
                    or asof.time() >= POST_CLOSE_FALLBACKS["review"]):
                raise ValueError("POST_CLOSE_REVIEW_CLOCK_OR_SCOPE_UNBOUND")
            self._verify_post_close_review(day, asof, calendar, sources, post_close_review)
        if a_daily_primary and (roles != {WORKBENCH_ROLE} or scheduled_clock != "1540"
                                or mode not in {"NATURAL", "RECOVERY"} or derive_missing):
            raise ValueError("NATIVE_A_DAILY_PRIMARY_SCOPE_INVALID")
        if expected_source_sha256 is not None and (
                not isinstance(expected_source_sha256, str) or not SHA256.fullmatch(expected_source_sha256)
                or mode != "RECOVERY" or scheduled_clock != "1610"
                or roles not in ({WORKBENCH_ROLE}, {_MANAGER_WORKBENCH_ROLE}) or derive_missing):
            raise ValueError("WORKBENCH_RECOVERY_PUBLISH_SCOPE_UNBOUND")
        # An opening research recommendation pool can depend on same-day
        # research publications. Manager and review depend on stage outputs.
        order = {"preopen": 0, "research": 1, "pool": 2, "stage": 3, "stocks": 4,
                 "observation": 5, "announcements": 6, "manager": 7, "review": 8}
        candidates = sources.keys() | _STAGE_DERIVED_ROLES if derive_missing else sources.keys()
        for role in sorted(candidates, key=lambda role: (order.get(role.partition("/")[0], 9), role)):
            if roles is not None and role not in roles:
                continue
            if not isinstance(role, str) or role.count("/") != 1:
                gaps[str(role)] = "NATIVE_WORKFLOW_ROLE_UNKNOWN"
                continue
            kind, slot = role.split("/")
            clock = "1540" if a_daily_primary else role_window(role)
            if scheduled_clock and clock != scheduled_clock and post_close_review is None:
                continue
            standalone_disclosure = (kind == "announcements" and mode == "BACKFILL"
                                     and roles == {role} and not scheduled)
            if clock.isdecimal() and clock > bounded_clock and not standalone_disclosure and post_close_review is None:
                continue
            if expected_source_sha256 is not None and (
                    sources.get(role, {}).get("sha256") != expected_source_sha256):
                gaps[role] = "WORKBENCH_RECOVERY_SOURCE_PIN_MISMATCH"
                continue
            if role == WORKBENCH_ROLE and calendar is not None and scheduled_clock == "1610":
                current = self.publications.read(day, kind, slot)
                if current and self.product_status(current) in {"READY", "READY_EMPTY"}:
                    gaps[role] = "A_DAILY_RETRY_VALID_PRODUCT_ALREADY_PRESENT"
                    continue
                if current and (previous_sha := current["input_sha256"]) != sources[role].get("sha256"):
                    previous_ref = {"path": f"inbox/payloads/{previous_sha}.json", "sha256": previous_sha}
                    try:
                        self._source(day, role, previous_ref, asof, workbench_runtime=True)
                    except (OSError, ValueError, TypeError, KeyError):
                        gaps[role] = "A_DAILY_RETRY_PREVIOUS_PRODUCT_INPUT_INVALID"
                        continue
            try:
                kind, slot, payload, digest = (
                    self._project(day, role, sources[role], asof, require_stage7_raw=mode == "NATURAL", calendar=calendar,
                                  a_daily_require_managed=a_daily_require_managed, historical_replay=mode == "BACKFILL")
                    if role in sources else self._derive_stage_role(day, role, asof, mode)
                )
                if expected_source_sha256 is not None and digest != expected_source_sha256:
                    raise ValueError("WORKBENCH_RECOVERY_SOURCE_PIN_MISMATCH")
                if post_close_review is not None and not review_board_materialized(payload, day):
                    declared = payload.get("cannot_confirm")
                    gaps_set = declared if isinstance(declared, list) else []
                    payload = {**payload, "status": "PARTIAL",
                               "cannot_confirm": [*gaps_set, "POST_CLOSE_A_REVIEW_CARD_COMPONENTS_UNBOUND"]}
                if kind == "observation" and mode == "NATURAL":
                    gaps[role] = "AFTERFACT_OBSERVATION_REQUIRES_EXPLICIT_BACKFILL"
                    continue
                record = self.publications.publish(day, kind, slot, payload, input_sha256=digest,
                    observed_at=asof.isoformat(), mode=mode, run_id=run_id or f"backfill-{digest[:16]}",
                    executed_at=executed_at.isoformat() if executed_at else None)
                if role == WORKBENCH_ROLE and calendar is not None:
                    # This read resolves the transaction's candidate record,
                    # not the committed pointer still visible to the web.
                    try:
                        candidate = self.publications.read(day, kind, slot, publication_id=record["publication_id"])
                        if not candidate or candidate["input_sha256"] != digest or candidate["payload"] != payload:
                            raise DisplayReadbackFailure("WORKBENCH_DISPLAY_CANDIDATE_NOT_BOUND")
                        verify_staged_display(self.publications.root, candidate)
                    except DisplayReadbackFailure:
                        raise
                    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
                        raise DisplayReadbackFailure("WORKBENCH_DISPLAY_PROJECTION_UNAVAILABLE") from exc
                if scheduled and (record["execution_mode"] != mode
                                  or not scheduled <= timestamp(record["observed_at"], day) <= asof
                                  or record["input_sha256"] != digest):
                    gaps[role] = "CURRENT_WINDOW_PUBLICATION_NOT_BOUND"
                    continue
                published.append({key: record[key] for key in ("kind", "slot", "run_id", "publication_id", "input_sha256")})
                if mode == "NATURAL" and role == "stage/STAGE_1445_1500" and not defer_stage7_carry:
                    try:
                        carry = self._prepare_next_stage7(record, sources[role], asof)
                        published.append({key: carry[key] for key in
                                          ("kind", "slot", "run_id", "publication_id", "input_sha256", "trade_date")})
                    except (EvidenceError, OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                        gaps["pool/d1-stage7-next"] = bounded_error_reason(exc)
                if role == "pool/d1" and mode == "BACKFILL":
                    if supplement := self._supplement_stage7(record, payload, asof, executed_at):
                        published.append({key: supplement[key] for key in
                                          ("kind", "slot", "run_id", "publication_id", "input_sha256")})
                if role == WORKBENCH_ROLE and record["payload"]["status"] == "PARTIAL":
                    gaps[role] = ",".join(record["payload"]["cannot_confirm"]) or "WORKBENCH_PARTIAL"
                if report_hourly_partial and kind == "research" and record["payload"]["status"] == "PARTIAL":
                    gaps[role] = "NATIVE_HOURLY_ARCHIVE_PARTIAL"
            except DisplayReadbackFailure:
                # Abort the transaction, including its staged pointer update.
                raise
            except (EvidenceError, OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                gaps[role] = str(exc)
        return {"trade_date": day, "status": "PARTIAL" if published and gaps else "READY" if published else "CANNOT_CONFIRM",
                "publications": published, "cannot_confirm": gaps, **SAFE}
