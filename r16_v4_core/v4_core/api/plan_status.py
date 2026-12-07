"""Project the verified native PlanLedger without opening a second writer."""
from datetime import datetime, timedelta
from pathlib import Path
import re

from v4_core.api.native_business_date import dated_directories
from v4_core.composite_manifest import PublicationUnavailable, read_json_file, sealed_file_identity
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workbench import CONTEXT_SLOT
from v4_core.contracts.workflows import SHA256, ZONE, aware_timestamp, timestamp
from v4_core.runner.native_capture import role_cutoff
from v4_core.runner.native_d1 import PREPARED_MODE
from v4_core.runner.plan import (
    CLAIM_WINDOW, POST_CLOSE_FALLBACKS, USER_DEFERRED_KEYS, plan_for_date, post_close_last_claim, post_close_peer,
)
from v4_core.runner.plan_dynamic_events import US_CLOSE_BUFFER
from v4_core.runner.plan_native_owner import NativePlanOwners, _DOMAIN_PRODUCTS, _OVERNIGHT_SLOTS, _product_run
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.slots import SIX_SLOT_DEFS

_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_NATIVE_REF = re.compile(r"native:([a-z_]+)/([A-Za-z0-9_-]+)(?::(\d{4}-\d\d-\d\d))?:([0-9a-f]{64})\Z")
_ATTEMPT_MODES = {"NATURAL", "RECOVERY"}
_ATTEMPT_STATES = {"RUNNING", "DONE", "PARTIAL", "FAILED"}
_IDLE_STATES = {"NOT_DUE", "WAITING_INPUT", "MISSED", "DEFERRED_USER", "SKIPPED", "RECOVERY"}


_COMPOSITE_REF = re.compile(r"native:composite:([0-9a-f]{64})\Z")
_CONTEXT_ROLE = f"workbench/{CONTEXT_SLOT}"
_OBSERVER_TASKS = {"opening_visibility", "us_close_verification", "preopen_asia_context"}
_PREPARED_D1_TASKS = {"evening", "review", "d1_late_refresh", "stage7_carry"}
_PREOPEN_PRODUCTS = {**_OVERNIGHT_SLOTS, "formal_preopen_publish": "0810", "preopen_pool_freeze": "0850"}
_HOURLY_RECOVERY_MARKERS = {"recovery_stage_manifest_sha256", "recovery_executed_at", "natural_publication_id"}


def _observer_product(task, day, role, product, observed, scheduled, spec, attempt):
    mode = attempt["execution_mode"]
    if task == "opening_visibility":
        return (role == NativePlanOwners.role(task, scheduled)
                and spec["key"] == "dynamic:opening_visibility:opening-stage"
                and mode == product["execution_mode"] == "NATURAL"
                and role_cutoff(day, role) <= observed <= scheduled)
    if role != _CONTEXT_ROLE:
        return False
    body = product["payload"]
    if body.get("observation_date") != day or body.get("schema") != "v4.native_workbench_market_context.v1":
        return False
    if task == "preopen_asia_context":
        return (spec["key"] == "fixed:0800:preopen_asia_context" and scheduled.strftime("%H%M") == "0800"
                and mode == product["execution_mode"] == "NATURAL"
                and scheduled - timedelta(minutes=15) <= observed < scheduled + CLAIM_WINDOW
                and {"^N225", "^KS11"} <= body.get("asia", {}).keys())
    scopes = attempt.get("session_scopes", [])
    if len(scopes) != 1 or scopes[0]["market"] != "US":
        return False
    period = scopes[0]["source_session"]
    us = body.get("us_benchmarks") or {}
    dates = body.get("date_context", {}).get("US", {})
    close = aware_timestamp(us["session_close_at"])
    if (not isinstance(dates.get("calendar_sha256"), str) or not SHA256.fullmatch(dates["calendar_sha256"])
            or spec.get("condition_ref") != f"nyse-calendar:{dates['calendar_sha256']}:{period}"
            or spec["key"] != f"dynamic:us_close_verification:nyse-{period}"
            or dates.get("market") != "US" or dates.get("source_session") != period
            or dates.get("execution_date") != day or aware_timestamp(dates["source_close_at"]) != close
            or close + US_CLOSE_BUFFER != scheduled
            or not close <= timestamp(us["recorded_at"], day) <= observed):
        return False
    if mode == "NATURAL":
        return product["execution_mode"] == "NATURAL" and observed < scheduled + CLAIM_WINDOW
    recovery = attempt.get("recovery_input") or {}
    return (product["execution_mode"] in {"NATURAL", "RECOVERY"}
            and product["input_sha256"] == recovery.get("source_sha256")
            and observed <= aware_timestamp(recovery["available_at"]))


def _prepared_d1_product(native, head, task, day, target, role, product, observed, completed, attempt):
    stage7 = task == "stage7_carry"
    digest = product["input_sha256"]
    expected_role = "pool/d1_stage7" if stage7 else "pool/d1"
    expected_run = f"d1-stage7-{digest[:16]}" if stage7 else f"prepared-d1-{digest[:16]}"
    if (task not in _PREPARED_D1_TASKS or role != expected_role or target <= day
            or product["execution_mode"] != PREPARED_MODE or product["run_id"] != expected_run):
        return False
    body = product["payload"]
    if (body.get("target_date") != target or observed.date().isoformat() != day
            or aware_timestamp(body["prepared_evidence_asof"]) != observed):
        return False
    scopes = {
        scope["market"] for scope in attempt.get("session_scopes", [])
        if scope["source_session"] == day and scope["observation_date"] == target
    }
    if stage7:
        if (scopes != {"A"} or body.get("signal_date") != day or
                not observed <= aware_timestamp(body["carry_available_at"]) <= completed):
            return False
        parent = native.read_pinned(head, day, "stage", "STAGE_1445_1500")
        return bool(parent and parent["execution_mode"] == "NATURAL"
                    and parent["publication_id"] == body.get("stage_publication_id")
                    and parent["input_sha256"] == body.get("stage7_source_sha256"))
    if (not SHA256.fullmatch(str(body.get("calendar_sha256", "")))
            or not SHA256.fullmatch(str(body.get("owner_source_sha256", "")))):
        return False
    if attempt["execution_mode"] == "RECOVERY":
        if body["owner_source_sha256"] != (attempt.get("recovery_input") or {}).get("source_sha256"):
            return False
    for lane in body.get("pools", {}).values():
        market = "HK_CONNECT" if lane["market"] == "HK" else lane["market"]
        if market in scopes and trade_date(lane["source_binding"]["signal_date"]) == day:
            return True
    return False


def _producer_roles(task, scheduled):
    role = NativePlanOwners.role(task, scheduled)
    if role:
        return {role}
    if task == "review":
        return {"review/close"}
    if task in _PREOPEN_PRODUCTS:
        return {f"preopen/{_PREOPEN_PRODUCTS[task]}"}
    return _DOMAIN_PRODUCTS.get((task, scheduled.strftime("%H%M")), ())


def _hourly_recovery_product(native, head, citations, day, spec, attempt, scheduled, completed, product):
    base_role = NativePlanOwners.role(spec["task"], scheduled)
    role = f"{product['kind']}/{product['slot']}"
    if base_role is None or role not in {base_role, f"{base_role}-recovery"}:
        return False
    recovery = attempt["recovery_input"]
    body = product["payload"]
    source, staging = recovery["source_sha256"], recovery.get("staging_pin")
    if (recovery["execution_date"] != day or recovery["event_key"] != spec["key"]
            or not SHA256.fullmatch(source) or product["input_sha256"] != source
            or product["execution_mode"] != "RECOVERY" or product["run_id"] != attempt["attempt_id"]
            or (attempt["status"] == "DONE" and body.get("status") not in {"READY", "READY_EMPTY"})):
        return False
    staged = role != base_role or staging is not None or bool(_HOURLY_RECOVERY_MARKERS.intersection(body))
    if not staged:
        return True
    if (not citations or not isinstance(staging, str) or not SHA256.fullmatch(staging)
            or body.get("raw_collector_sha256") != source or body.get("recovery_stage_manifest_sha256") != staging):
        return False
    executed = aware_timestamp(body["recovery_executed_at"])
    start = aware_timestamp(attempt["started_at"])
    available = aware_timestamp(recovery["available_at"])
    if not (timestamp(body["source_observed_at"], day) <= available <= start <= executed <= completed):
        return False
    parent = body.get("natural_publication_id")
    if role == base_role:
        return "natural_publication_id" not in body
    parent_scope = f"{day}/{base_role}"
    if (not isinstance(parent, str) or not SHA256.fullmatch(parent)
            or head.references.get(parent_scope) != parent
            or not any(snapshot.references.get(parent_scope) == parent for snapshot in citations)):
        return False
    original = native.read_pinned(head, day, "research", base_role.split("/")[1])
    return bool(original and original["publication_id"] == parent and original["execution_mode"] == "NATURAL"
                and scheduled <= aware_timestamp(original["observed_at"]) <= executed)


def _bound_products(native, head, day, spec, attempt, scheduled, completed, snapshots):
    refs = []
    expected = [ref for ref in attempt["refs"] if ref.startswith("native:") and not ref.startswith("native:composite:")]
    if head is None or completed is None:
        return refs, len(expected)
    cited = []
    declared_composite = any(ref.startswith("native:composite:") for ref in attempt["refs"])
    for ref in attempt["refs"]:
        if not (match := _COMPOSITE_REF.fullmatch(ref)):
            continue
        pin = match[1]
        if pin not in snapshots:
            try:
                snapshots[pin] = native.manifests.resolve(pin, head=head)
            except (PublicationUnavailable, ValueError, OSError):
                snapshots[pin] = None
        if snapshots[pin] is not None:
            cited.append(snapshots[pin])
    task = spec["task"]
    producer_roles = _producer_roles(task, scheduled)
    if spec.get("trigger") == "post_close":
        if (spec["key"] != f"dynamic:post_close:{task}" or task not in POST_CLOSE_FALLBACKS
                or not re.fullmatch(r"post-close:[0-9a-f]{64}", str(spec.get("condition_ref")))
                or scheduled >= post_close_last_claim(task, scheduled)
                or timestamp(spec["claim_before"], day) > post_close_last_claim(task, scheduled)
                or attempt["execution_mode"] != "NATURAL"):
            return refs, len(expected)
        if task == "hk_cache_read":
            producer_roles = {"hk/1800"}
    allow_uncited = not declared_composite and (task == "opening_visibility" or attempt["status"] == "PARTIAL")
    for ref in expected:
        if not (match := _NATIVE_REF.fullmatch(ref)):
            continue
        kind, slot, dated_ref, digest = match.groups()
        target = dated_ref or day
        scope = f"{target}/{kind}/{slot}"
        role = f"{kind}/{slot}"
        if head.references.get(scope) != digest:
            continue
        citations = [snapshot for snapshot in cited if snapshot.references.get(scope) == digest]
        if not citations and not (allow_uncited and not cited):
            continue
        try:
            product = native.read_pinned(head, target, kind, slot)
            if not product or product["trade_date"] != target or product["publication_id"] != digest:
                continue
            observed = aware_timestamp(product["observed_at"])
            if observed > completed:
                continue
            if target != day:
                valid = _prepared_d1_product(native, head, task, day, target, role, product, observed, completed, attempt)
                attribution = "PREPARED_D1"
            elif task in _OBSERVER_TASKS:
                valid = _observer_product(task, day, role, product, observed, scheduled, spec, attempt)
                attribution = "OBSERVER"
            else:
                if task == "hourly_research" and attempt["execution_mode"] == "RECOVERY":
                    valid = (scheduled <= observed and _hourly_recovery_product(
                        native, head, citations, day, spec, attempt, scheduled, completed, product,
                    ))
                else:
                    valid = (role in producer_roles and scheduled <= observed
                             and product["execution_mode"] == attempt["execution_mode"]
                             and product["run_id"] in {attempt["attempt_id"], _product_run(attempt["attempt_id"], role)})
                attribution = "PRODUCER"
        except (PublicationUnavailable, ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
        if valid:
            version = f"{target}:{digest}" if target != day else digest
            refs.append({"ref": f"native:{role}:{version}", "role": attribution, "trade_date": target})
    return sorted(refs, key=lambda ref: ref["ref"]), len(expected)


def _early_reuse(native, head, event, day, release, snapshots, started, events):
    spec = event["spec"]
    peer = post_close_peer(spec)
    if spec.get("trigger") != "fixed" or peer is None:
        return []
    early = events.get(peer)
    if not early or early["state"] != "DONE" or not early.get("attempts"):
        return []
    proof = early["attempts"][-1]
    if (proof["status"] != "DONE" or proof["execution_mode"] != "NATURAL"
            or proof["release_sha256"] != release or early["spec"]["execution_date"] != day
            or not _ATTEMPT_ID.fullmatch(str(proof.get("attempt_id")))):
        return []
    scheduled = timestamp(early["spec"]["scheduled_for"], day)
    claimed, finished = aware_timestamp(proof["started_at"]), aware_timestamp(proof["completed_at"])
    if not scheduled <= claimed <= finished <= started or claimed >= timestamp(early["spec"]["claim_before"], day):
        return []
    evidence, expected = _bound_products(native, head, day, early["spec"], proof, scheduled, finished, snapshots)
    if not evidence or len(evidence) != expected:
        return []
    fallback_refs = set()
    for ref in event["attempts"][-1]["refs"]:
        if match := _NATIVE_REF.fullmatch(ref):
            kind, slot, target, digest = match.groups()
            version = f"{target}:{digest}" if target and target != day else digest
            fallback_refs.add(f"native:{kind}/{slot}:{version}")
    return [{**item, "role": "POST_CLOSE_VERIFIED_REUSE"} for item in evidence if item["ref"] in fallback_refs]


def _attempt_row(native, head, event, day, release, snapshots, now, events):
    key = event["spec"]["key"]
    attempt = event["attempts"][-1]
    if (not isinstance(attempt, dict) or not isinstance(attempt.get("attempt_id"), str)
            or not _ATTEMPT_ID.fullmatch(attempt["attempt_id"])
            or attempt.get("release_sha256") != release
            or not isinstance(release, str) or not SHA256.fullmatch(release)
            or attempt.get("execution_mode") not in _ATTEMPT_MODES
            or attempt.get("status") not in _ATTEMPT_STATES
            or event["state"] not in {attempt["status"], "RECOVERY"}
            or not isinstance(attempt.get("refs"), list) or any(not isinstance(ref, str) for ref in attempt["refs"])):
        raise ValueError("PLAN_ATTEMPT_NOT_ATTESTED")
    started = aware_timestamp(attempt["started_at"])
    scheduled = timestamp(event["spec"]["scheduled_for"], day)
    if (started < scheduled or (attempt["execution_mode"] == "NATURAL"
                                and started >= aware_timestamp(event["spec"]["claim_before"]))):
        raise ValueError("PLAN_ATTEMPT_START_OUTSIDE_CLOCK")
    completed = None if attempt["status"] == "RUNNING" else aware_timestamp(attempt["completed_at"])
    if completed is not None and completed < started:
        raise ValueError("PLAN_ATTEMPT_COMPLETION_OUTSIDE_CLOCK")
    state = attempt["status"]
    evidence, expected = [], 0
    if started > now or (completed is not None and completed > now):
        state = "NOT_DUE"
    else:
        evidence, expected = _bound_products(native, head, day, event["spec"], attempt, scheduled, completed, snapshots)
        if state == "DONE" and attempt.get("reason") == "POST_CLOSE_DEPENDENCY_PRODUCT_ALREADY_CURRENT":
            evidence = _early_reuse(native, head, event, day, release, snapshots, started, events)
    bound = sorted({item["ref"] for item in evidence})
    if state in {"DONE", "PARTIAL"} and not bound:
        state = "CANNOT_CONFIRM"
    elif state == "DONE" and len(bound) != expected:
        state = "PARTIAL"
    return {
        "status": state if event["state"] != "RECOVERY" else "RECOVERY",
        "declared_plan_state": event["state"], "declared_attempt_status": attempt["status"],
        "result_code": state, "attempt_id": attempt["attempt_id"],
        "run_id": attempt["attempt_id"], "event_key": key,
        "execution_mode": attempt["execution_mode"], "release_manifest_sha256": release,
        "started_at": started.isoformat(), "finished_at": completed.isoformat() if completed else None,
        "last_run": completed.isoformat() if completed else started.isoformat(),
        "execution_ref": bound[0] if bound else None, "native_publications": bound,
        "native_publication_evidence": evidence,
        "publication_id": head.publication_id if head and bound else None,
        "business_evidence_status": "NATIVE_PUBLICATION_BOUND" if bound else "CANNOT_CONFIRM",
        "reason": "PLAN_PUBLICATION_REF_NOT_BOUND_TO_READ_PIN" if state == "CANNOT_CONFIRM" else None,
    }


def read_isolated_owner_plan_source(index, day: str | None = None) -> tuple[Path, str] | None:
    """Resolve the owner seal adjacent to the already bound publication volume."""
    data = getattr(index, "data", None)
    logs = getattr(index, "logs", None)
    if data is None or logs is None:
        return None
    home = data.parent
    if logs != home / "logs" or home.name != "home":
        return None
    release_root = home.parent / "runtime_source"
    try:
        if day is not None:
            ledger = logs / "plan_ledger" / day / "plan.json"
            sealed_file_identity(home, ledger)
        manifest, seal = read_json_file(release_root, Path("release_manifest.json"))
    except (OSError, ValueError):
        return None
    if (
        manifest.get("schema") != "v4.plan_candidate_bundle.v1"
        or manifest.get("track") != "r21_isolated_readonly_18874"
        or manifest.get("production_switch") != "NO_GO"
        or manifest.get("RESEARCH_ONLY") is not True
        or any(manifest.get(key) is not False for key in ("production_allowed", "buy_gate_updated", "orders_sent"))
    ):
        return None
    return logs, seal


def _recorded_attempts(events, day, release, now):
    """Expose the signed producer's recorded attempts separately from business attestation."""
    rows = []
    for key, event in events.items():
        if event["spec"]["execution_date"] != day or event["spec"]["key"] != key:
            raise ValueError("PLAN_RECORDED_ATTEMPT_DATE_OR_EVENT_MISMATCH")
        for attempt in event["attempts"]:
            attempt_id = attempt["attempt_id"]
            attempt_release = attempt["release_sha256"]
            result = attempt["status"]
            mode = attempt["execution_mode"]
            if not (_ATTEMPT_ID.fullmatch(attempt_id) and SHA256.fullmatch(attempt_release)
                    and result in _ATTEMPT_STATES and mode in _ATTEMPT_MODES):
                raise ValueError("PLAN_RECORDED_ATTEMPT_IDENTITY_INVALID")
            started = aware_timestamp(attempt["started_at"])
            finished = None if result == "RUNNING" else aware_timestamp(attempt["completed_at"])
            if finished is not None and finished < started:
                raise ValueError("PLAN_RECORDED_ATTEMPT_CLOCK_INVALID")
            if started > now or (finished is not None and finished > now):
                continue
            reason = attempt.get("reason")
            reason_code = reason if isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_:-]{1,160}", reason) else None
            rows.append({"execution_date": day, "event_key": key, "attempt_id": attempt_id,
                         "declared_status": result, "execution_mode": mode, "started_at": started.isoformat(),
                         "completed_at": finished.isoformat() if finished else None,
                         "release_manifest_sha256": attempt_release, "declared_reason": reason_code,
                         "release_scope": "SAME_OWNER_RELEASE" if attempt_release == release else "RECORDED_UNATTESTED_RELEASE"})
    return sorted(rows, key=lambda row: (row["started_at"], row["event_key"], row["attempt_id"]))


def read_plan_status(logs: Path, day: str, native, head, release: str | None, *, asof=None,
                     read_evidence: bool = True) -> dict:
    ledger = PlanLedger(logs / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    now = asof if asof is not None else datetime.now(ZONE)
    snapshots = {head.publication_id: head} if head is not None else {}
    path = ledger._path(day)
    version = None
    raw_attempts = None
    events = {}
    ledger_status = "CANNOT_CONFIRM"
    if read_evidence:
        try:
            identity = sealed_file_identity(ledger.root, path)
            events = ledger.read(day)["events"]
            _, digest = read_json_file(ledger.root, path.relative_to(ledger.root))
            if sealed_file_identity(ledger.root, path) != identity:
                raise ValueError("PLAN_LEDGER_VERSION_CHANGED")
            raw_attempts = _recorded_attempts(events, day, release, now)
            version = digest
            ledger_status = "PLAN_LEDGER_READ"
        except (OSError, ValueError, KeyError, TypeError):
            events = {}
    by_key = {item.key: {"key": item.key, "display_slot": item.display_slot, "task": item.task,
                        "execution_date": day, "scheduled_for": item.scheduled_for.isoformat()}
              for item in plan_for_date(day)}
    registrations = []
    for key in sorted(set(by_key) | set(events)):
        event = events.get(key)
        spec = event.get("spec") if isinstance(event, dict) else by_key.get(key)
        if (not isinstance(spec, dict) or spec.get("key") != key or spec.get("execution_date") != day
                or spec.get("display_slot") not in SIX_SLOT_DEFS
                or not isinstance(spec.get("task"), str)):
            continue
        fixed = by_key.get(key)
        if fixed is not None and any(spec.get(field) != value for field, value in fixed.items()):
            continue
        try:
            scheduled = timestamp(spec["scheduled_for"], day)
        except (ValueError, KeyError, TypeError):
            continue
        row = {
            "workload_id": key, "task": spec["task"], "enabled": True, "owner": "v4_core.workflow_owner",
            "display_slot": spec["display_slot"], "scheduled_for": scheduled.isoformat(),
            "next_due": scheduled.strftime("%H:%M"), "status": "SCHEDULED", "result_code": "SCHEDULED",
            "receipt_path": "plan_ledger" if event else None,
        }
        if (key in USER_DEFERRED_KEYS and (day >= now.date().isoformat()
                                          or (isinstance(event, dict) and event.get("state") == "DEFERRED_USER"))):
            row.update(enabled=False, status="DEFERRED_USER", result_code="DEFERRED_BY_USER",
                       reason="DEFERRED_BY_USER", declared_plan_state="DEFERRED_USER")
            registrations.append(row)
            continue
        if isinstance(event, dict):
            idle = event.get("state")
            if not event.get("attempts") and idle in _IDLE_STATES:
                latest_state = "SCHEDULED" if idle == "NOT_DUE" else idle
                row.update(status=latest_state, result_code=latest_state, declared_plan_state=idle)
            else:
                try:
                    row.update(_attempt_row(native, head, event, day, release, snapshots, now, events))
                except (ValueError, KeyError, TypeError, IndexError):
                    row.update(status="CANNOT_CONFIRM", result_code="CANNOT_CONFIRM",
                               reason="PLAN_ATTEMPT_NOT_ATTESTED")
        registrations.append(row)
    registrations.sort(key=lambda row: (row["scheduled_for"], row["workload_id"]))
    slots = {}
    for key in SIX_SLOT_DEFS:
        planned = [row for row in registrations if row["display_slot"] == key]
        done = [row for row in planned if row.get("execution_ref") and row.get("finished_at")
                and row["status"] in {"DONE", "PARTIAL"}]
        execution = [row for row in planned if row.get("attempt_id")]
        latest = max(execution, key=lambda row: row["last_run"], default=None)
        if done:
            state = "DONE" if len(done) == len(planned) and all(row["status"] == "DONE" for row in done) else "PARTIAL"
        elif latest:
            state = latest["status"] if latest["status"] != "DONE" else "CANNOT_CONFIRM"
        else:
            state = "SCHEDULED" if any(row["status"] in {"SCHEDULED", "WAITING_INPUT"} for row in planned) else "CANNOT_CONFIRM"
        newest = max(done, key=lambda row: row["finished_at"], default=None)
        slots[key] = {
            "status": state, "planned_window_count": len(planned),
            "attempted_window_count": len(execution), "publication_bound_window_count": len(done),
            "run_id": (newest or latest or {}).get("run_id"),
            "execution_ref": newest.get("execution_ref") if newest else None,
            "finished_at": (newest or latest or {}).get("finished_at"), "detail": {},
        }
    return {"status": ledger_status, "ledger_present": read_evidence and (ledger_status == "PLAN_LEDGER_READ" or path.exists()),
            "registrations": registrations, "slots": slots, "recorded_attempts": raw_attempts,
            "execution_date": day, "owner_release_sha256": release, "ledger_sha256": version,
            "task_runs": [row for row in registrations if row.get("attempt_id")],
            "recorded_window_count": sum(row["receipt_path"] is not None for row in registrations)}


def plan_readback(plan):
    attempts = plan["recorded_attempts"]
    return {
        "execution_date": plan["execution_date"],
        "status": plan["status"] if attempts is not None else "CANNOT_CONFIRM",
        "source": "NATIVE_PLAN_LEDGER",
        "owner_release_sha256": plan["owner_release_sha256"],
        "ledger_sha256": plan["ledger_sha256"],
        "recorded_attempt_count": len(attempts) if attempts is not None else None,
        "recorded_attempts": attempts,
        "task_runs": plan["task_runs"],
    }


def read_latest_completed_plan(logs, through, native, head, release, *, asof):
    root = logs / "plan_ledger"
    try:
        for day in dated_directories(root, through):
            if day == through:
                continue
            try:
                (root / day / "plan.json").lstat()
            except FileNotFoundError:
                continue
            plan = read_plan_status(logs, day, native, head, release, asof=asof)
            attempts = plan["recorded_attempts"]
            # A corrupt or unreadable newer file makes "latest" unknown.
            if attempts is None:
                return None, "CANNOT_CONFIRM"
            if any(item["completed_at"] is not None for item in attempts):
                return plan_readback(plan), "READY"
    except (OSError, RuntimeError):
        return None, "CANNOT_CONFIRM"
    return None, "NO_COMPLETED_NATIVE_PLAN_FOUND"
