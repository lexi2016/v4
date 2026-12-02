"""Project the verified native PlanLedger without opening a second writer."""
from pathlib import Path
import re

from v4_core.composite_manifest import PublicationUnavailable
from v4_core.contracts.workflows import SHA256, timestamp
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.slots import SIX_SLOT_DEFS

_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_NATIVE_REF = re.compile(r"native:([a-z_]+)/([A-Za-z0-9_-]+)(?::(\d{4}-\d\d-\d\d))?:([0-9a-f]{64})\Z")
_ATTEMPT_MODES = {"NATURAL", "RECOVERY"}
_ATTEMPT_STATES = {"RUNNING", "DONE", "PARTIAL", "FAILED"}
_IDLE_STATES = {"NOT_DUE", "WAITING_INPUT", "MISSED", "DEFERRED_USER", "SKIPPED", "RECOVERY"}


def _bound_products(native, head, day, attempt):
    refs = []
    if head is None:
        return refs
    for ref in attempt["refs"]:
        match = _NATIVE_REF.fullmatch(ref)
        if not match:
            continue
        kind, slot, dated_ref, digest = match.groups()
        if dated_ref not in (None, day) or head.references.get(f"{day}/{kind}/{slot}") != digest:
            continue
        try:
            product = native.read_pinned(head, day, kind, slot)
        except (PublicationUnavailable, ValueError, OSError):
            continue
        allowed_run = (attempt["attempt_id"], f"{attempt['attempt_id']}-{kind}-{slot}")
        if (product and product.get("trade_date") == day and product.get("run_id") in allowed_run
                and product.get("execution_mode") == attempt["execution_mode"]):
            refs.append(f"native:{kind}/{slot}:{digest}")
    return sorted(set(refs))


def _attempt_row(native, head, event, day, release):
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
    started = timestamp(attempt["started_at"], day)
    scheduled = timestamp(event["spec"]["scheduled_for"], day)
    if started < scheduled:
        raise ValueError("PLAN_ATTEMPT_START_OUTSIDE_CLOCK")
    completed = None if attempt["status"] == "RUNNING" else timestamp(attempt["completed_at"], day)
    if completed is not None and completed < started:
        raise ValueError("PLAN_ATTEMPT_COMPLETION_OUTSIDE_CLOCK")
    bound = _bound_products(native, head, day, attempt)
    state = attempt["status"]
    if state in {"DONE", "PARTIAL"} and not bound:
        state = "CANNOT_CONFIRM"
    return {
        "status": state if event["state"] != "RECOVERY" else "RECOVERY",
        "declared_plan_state": event["state"], "declared_attempt_status": attempt["status"],
        "result_code": state, "attempt_id": attempt["attempt_id"],
        "run_id": attempt["attempt_id"], "event_key": key,
        "execution_mode": attempt["execution_mode"], "release_manifest_sha256": release,
        "started_at": started.isoformat(), "finished_at": completed.isoformat() if completed else None,
        "last_run": completed.isoformat() if completed else started.isoformat(),
        "execution_ref": bound[0] if bound else None, "native_publications": bound,
        "publication_id": head.publication_id if head and bound else None,
        "business_evidence_status": "NATIVE_PUBLICATION_BOUND" if bound else "CANNOT_CONFIRM",
        "reason": "PLAN_PUBLICATION_REF_NOT_BOUND_TO_READ_PIN" if state == "CANNOT_CONFIRM" else None,
    }


def read_plan_status(logs: Path, day: str, native, head, release: str | None) -> dict:
    ledger = PlanLedger(logs / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    try:
        events = ledger.read(day)["events"]
        ledger_status = "PLAN_LEDGER_READ"
    except (OSError, ValueError, KeyError, TypeError):
        events = {}
        ledger_status = "CANNOT_CONFIRM"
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
        if isinstance(event, dict):
            idle = event.get("state")
            if not event.get("attempts") and idle in _IDLE_STATES:
                latest_state = "SCHEDULED" if idle == "NOT_DUE" else idle
                row.update(status=latest_state, result_code=latest_state, declared_plan_state=idle)
            else:
                try:
                    row.update(_attempt_row(native, head, event, day, release))
                except (ValueError, KeyError, TypeError, IndexError):
                    row.update(status="CANNOT_CONFIRM", result_code="CANNOT_CONFIRM",
                               reason="PLAN_ATTEMPT_NOT_ATTESTED")
        registrations.append(row)
    registrations.sort(key=lambda row: (row["scheduled_for"], row["workload_id"]))
    slots = {}
    for key in SIX_SLOT_DEFS:
        planned = [row for row in registrations if row["display_slot"] == key]
        done = [row for row in planned if row.get("execution_ref") and row.get("finished_at")]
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
    return {"status": ledger_status, "registrations": registrations, "slots": slots,
            "task_runs": [row for row in registrations if row.get("attempt_id")],
            "recorded_window_count": sum(row["receipt_path"] is not None for row in registrations)}
