"""Pure due-slot and catch-up resolution for the V4 macOS scheduler."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

try:
    from .run_scheduled_slot import ALL_SLOTS, SHANGHAI
except ImportError:  # pragma: no cover - direct script imports
    from run_scheduled_slot import ALL_SLOTS, SHANGHAI

CATCHUP_HOURLY_SLOTS = tuple(f"{hour:02d}00" for hour in range(7, 24))
# Research-panel A/H lanes are fixed canonical producer slots.  They receive
# the same fairness treatment as hourly work; executor-level dependencies are
# evaluated only after a slot is selected.
CATCHUP_EXACT_PRIORITY_SLOTS = frozenset(CATCHUP_HOURLY_SLOTS) | frozenset({"1530", "1540", "1610", "1630", "1700", "1720"})
# Fixed non-hourly owners must be recoverable after a five-minute launchd
# heartbeat without being confused with the neighbouring hourly workload.
# Morning stage/pre-stage slots are listed explicitly because a retryable
# 09:01 receipt must not monopolize the dispatcher after launchd wakes late.
# The post-close owners remain in ``POST_CLOSE_CATCHUP_SLOTS``; the dedicated
# branch below only orders due work fairly and leaves business dependencies to
# each executor's existing gate.
CATCHUP_FIXED_SLOTS = (
    "0415",
    "0515",
    "0830",
    "0833",
    "0840",
    "0901",
    "0915",
    "0925",
    "0935",
    "0940",
    "0945",
    "1030",
    "1730",
    "2001",
    "2115",
)
POST_CLOSE_CATCHUP_SLOTS = (
    "1500", "1530", "1540", "1555", "1605", "1610", "1630", "1640", "1700", "1710", "1720", "1730", "1800", "2030", "2040",
    "2050", "2105", "2108", "2110", "2115", "2140",
)
# The post-close nodes remain the fixed candidate order used for tie-breaking.
# 21:40 remains the final same-day materializer slot in this sequence.
CRITICAL_SAME_DAY_SLOT = "2140"
CRITICAL_SAME_DAY_CATCHUP_END_HOUR = 23
DEFAULT_CATCHUP_WINDOW_MINUTES = 59
FAILED_SLOT_RETRY_BACKOFF_SECONDS = 300
MAX_FAILED_SLOT_ATTEMPTS = 3
PANEL_EVIDENCE_SLOT = "1730"
PANEL_EVIDENCE_MAX_ATTEMPTS = 3
PANEL_EVIDENCE_RETRY_BACKOFF_SECONDS = 300
RETRYABLE_FAILURE_CLASSES = frozenset(
    {"UPSTREAM_NOT_READY", "INPUT_MISSING", "NETWORK", "EXTERNAL_SOURCE", "RESEARCH_SOURCE_REFRESH_RETRY_REQUIRED"}
)
TERMINAL_FAILURE_CLASSES = frozenset(
    {"CONTRACT", "INVALID_INPUT", "SAFETY", "NON_TRADING_DAY", "NOT_DUE"}
)

def _fixed_slot_catchup_allowed(slot: str, moment: datetime) -> bool:
    """Apply slot-specific catch-up deadlines to non-hourly owners.

    The 09:15 HK auction capture is an opening-window input.  A late wake can
    recover it only while the capture window is still open; after 09:19:59 a
    retry of that slot would be a false representation of the live auction.
    Other fixed slots retain the caller's normal bounded catch-up window.
    """

    if slot == PANEL_EVIDENCE_SLOT:
        return moment.hour == 17 and 30 <= moment.minute < 45
    if slot != "0915":
        return True
    return moment.hour == 9 and moment.minute <= 19

def _slot_retry_deadline(business_date: str, slot: str,
                         catchup_window_minutes: int = DEFAULT_CATCHUP_WINDOW_MINUTES) -> datetime:
    scheduled = datetime.strptime(business_date + slot, "%Y%m%d%H%M").replace(tzinfo=SHANGHAI)
    if slot == PANEL_EVIDENCE_SLOT:
        return scheduled.replace(minute=45) - timedelta(microseconds=1)
    if slot in {"1540", "1630", "1640"}:
        return scheduled.replace(hour=16, minute=59, second=59, microsecond=999999)
    if slot == "0915":
        return scheduled.replace(hour=9, minute=19, second=59, microsecond=999999)
    if slot in POST_CLOSE_CATCHUP_SLOTS:
        return scheduled.replace(hour=CRITICAL_SAME_DAY_CATCHUP_END_HOUR, minute=59, second=59, microsecond=999999)
    return scheduled + timedelta(minutes=max(0, catchup_window_minutes), seconds=59, microseconds=999999)


def current_slot(now: datetime | None = None) -> tuple[str, str]:
    moment = now or datetime.now(SHANGHAI)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SHANGHAI)
    else:
        moment = moment.astimezone(SHANGHAI)
    return moment.strftime("%Y%m%d"), moment.strftime("%H%M")


def _primary_dispatch_receipts(root: Path, business_date: str, slot: str) -> list[dict[str, Any]] | None:
    receipts = root / "receipts" / "live" / business_date / slot
    observed: list[dict[str, Any]] = []
    try:
        for path in receipts.glob("*.dispatch-receipt.json"):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return None
            if not payload.get("completion_only"):
                observed.append(payload)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return observed


def _panel_evidence_start_reservation(root: Path, business_date: str) -> tuple[int, datetime | None] | None:
    """Read high-water start authorization; process exits without receipts still consume a try."""
    observations = root / "scheduler_observations" / "live" / business_date / PANEL_EVIDENCE_SLOT
    from infrastructure.scheduling.execution_ledger import _ledger_digest

    attempts: dict[int, datetime] = {}
    deadline = _slot_retry_deadline(business_date, PANEL_EVIDENCE_SLOT)
    start = deadline.replace(minute=30, second=0, microsecond=0)
    try:
        for path in observations.glob("*.observation.json"):
            payload = json.loads(path.read_bytes())
            if not isinstance(payload, dict):
                return None
            if payload.get("status") != "START_AUTHORIZED":
                continue
            number = payload["retry_attempt_number"]
            observed = datetime.fromisoformat(payload["observed_at"])
            if (payload["schema_version"] != "v4.scheduler_observation.v1"
                    or payload["business_date"] != business_date or payload["slot"] != PANEL_EVIDENCE_SLOT
                    or type(number) is not int or not 0 < number <= PANEL_EVIDENCE_MAX_ATTEMPTS
                    or payload.get("ledger_sha256") != _ledger_digest(payload)
                    or observed.tzinfo is None or not start <= observed <= deadline
                    or number in attempts):
                return None
            attempts[number] = observed
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        return None
    if not attempts:
        return (0, None)
    ordered = sorted(attempts)
    if any(attempts[previous] >= attempts[current] for previous, current in zip(ordered, ordered[1:])):
        return None
    return ordered[-1], attempts[ordered[-1]]


def panel_evidence_retry_contract(root: Path, business_date: str, moment: datetime) -> dict[str, Any]:
    observed = _primary_dispatch_receipts(root, business_date, PANEL_EVIDENCE_SLOT)
    reserved = _panel_evidence_start_reservation(root, business_date)
    return _panel_evidence_retry_contract(business_date, moment, observed, reserved)


def _panel_evidence_retry_contract(
    business_date: str, moment: datetime, observed: list[dict[str, Any]] | None,
    reserved: tuple[int, datetime | None] | None,
) -> dict[str, Any]:
    deadline = _slot_retry_deadline(business_date, PANEL_EVIDENCE_SLOT) + timedelta(microseconds=1)
    result = {
        "workload_id": "research_panel_runtime_evidence",
        "slot": PANEL_EVIDENCE_SLOT,
        "counted_attempts": None if observed is None or reserved is None else max(len(observed), reserved[0]),
        "max_attempts": PANEL_EVIDENCE_MAX_ATTEMPTS,
        "retry_backoff_seconds": PANEL_EVIDENCE_RETRY_BACKOFF_SECONDS,
        "deadline_exclusive": deadline.isoformat(),
    }
    if observed is None:
        return {**result, "status": "CANNOT_CONFIRM", "reason": "DISPATCH_RECEIPT_UNREADABLE"}
    if reserved is None:
        return {**result, "status": "CANNOT_CONFIRM", "reason": "START_AUTHORIZATION_UNREADABLE"}
    classes = {str(receipt.get("failure_class") or "").upper() for receipt in observed}
    if any(str(receipt.get("status") or "") != "FAILED" for receipt in observed):
        return {**result, "status": "DISPATCH_RECEIPT_FINAL"}
    if classes & TERMINAL_FAILURE_CLASSES:
        return {**result, "status": "RETRY_TERMINAL_FAILURE"}
    if classes - RETRYABLE_FAILURE_CLASSES - {""}:
        return {**result, "status": "CANNOT_CONFIRM", "reason": "DISPATCH_FAILURE_CLASS_UNKNOWN"}
    if result["counted_attempts"] >= PANEL_EVIDENCE_MAX_ATTEMPTS:
        return {**result, "status": "RETRY_LIMIT_REACHED"}
    if moment >= deadline:
        return {**result, "status": "RETRY_DEADLINE_REACHED"}
    if reserved[1] is not None and moment - reserved[1] < timedelta(seconds=PANEL_EVIDENCE_RETRY_BACKOFF_SECONDS):
        return {**result, "status": "RETRY_BACKOFF"}
    return {**result, "status": "WITHIN_RETRY_BUDGET"}


def _slot_blocks_retry(
    ledger_root: Path,
    business_date: str,
    slot: str,
    *,
    moment: datetime,
    retry_backoff_seconds: int = FAILED_SLOT_RETRY_BACKOFF_SECONDS,
    max_failed_attempts: int = MAX_FAILED_SLOT_ATTEMPTS,
    upstream_fingerprint: str | None = None,
    release_id: str | None = None,
) -> bool:
    claim = (
        ledger_root
        / "claims"
        / "live"
        / business_date
        / slot
        / "dispatch.claim.json"
    )
    from infrastructure.scheduling.execution_ledger import ExecutionLedger
    if claim.is_file() and ExecutionLedger(ledger_root).dispatch_claim_blocks_retry(business_date, slot):
        return True
    observed = _primary_dispatch_receipts(ledger_root, business_date, slot)
    if observed is None:
        return True
    if slot == PANEL_EVIDENCE_SLOT:
        reserved = _panel_evidence_start_reservation(ledger_root, business_date)
        contract = _panel_evidence_retry_contract(business_date, moment, observed, reserved)
        if contract["status"] != "WITHIN_RETRY_BUDGET":
            return True
        retry_backoff_seconds = PANEL_EVIDENCE_RETRY_BACKOFF_SECONDS
    if not observed:
        return False
    if any(str(payload.get("status") or "") != "FAILED" for payload in observed):
        return True
    # Data dependency retries use source identity below. Release fingerprints
    # remain diagnostic metadata; changing code cannot fabricate changed data.
    def finished_at(payload):
        try:
            value = datetime.fromisoformat(str(payload["finished_at"]).replace("Z", "+00:00"))
            return value.astimezone(UTC) if value.tzinfo else datetime.max.replace(tzinfo=UTC)
        except (KeyError, ValueError):
            return datetime.max.replace(tzinfo=UTC)
    observed.sort(key=finished_at)
    if slot == PANEL_EVIDENCE_SLOT and (
        moment.astimezone(UTC) - finished_at(observed[-1]) < timedelta(seconds=retry_backoff_seconds)
    ):
        return True
    data_classes = {"UPSTREAM_NOT_READY", "INPUT_MISSING"}
    if str(observed[-1].get("failure_class") or "").upper() in data_classes:
        # Current continuous data-failure episode only: an older NETWORK
        # cannot exempt a later unchanged-data failure from its finite budget.
        episode = []
        for payload in reversed(observed):
            if str(payload.get("failure_class") or "").upper() not in data_classes:
                break
            episode.append(payload)
        observed = list(reversed(episode))
    failure_classes = {str(payload.get("failure_class") or "").upper() for payload in observed}
    if failure_classes & TERMINAL_FAILURE_CLASSES:
        return True
    legacy_receipts = [payload for payload in observed if not str(payload.get("failure_class") or "").strip()]
    typed_classes = failure_classes - {""}
    if typed_classes and not typed_classes.issubset(RETRYABLE_FAILURE_CLASSES):
        # Unknown failure types stay fail-closed until the executor classifies
        # them; they must not be retried blindly by the minute launcher.
        return True
    if legacy_receipts and len(legacy_receipts) >= max(0, int(max_failed_attempts)):
        # Receipts emitted before typed failure metadata existed retain the
        # historical bounded-attempt contract.  A current release or exact
        # upstream fingerprint was handled above and intentionally resets this
        # compatibility cap without rewriting the old receipts.
        return True
    if typed_classes and typed_classes.issubset({"UPSTREAM_NOT_READY", "INPUT_MISSING"}):
        from infrastructure.scheduling.dispatcher import refresh_retry_source_identity
        latest = observed[-1]
        current = moment.astimezone(UTC)
        if current - finished_at(latest) < timedelta(seconds=max(0, int(retry_backoff_seconds))):
            return True
        retry_value = latest.get("retry_after")
        if retry_value:
            try:
                retry_at = datetime.fromisoformat(str(retry_value).replace("Z", "+00:00"))
                if retry_at.tzinfo is None or current < retry_at.astimezone(UTC): return True
            except ValueError:
                return True
        deadline = _slot_retry_deadline(business_date, slot)
        if moment > deadline:
            return True
        source = latest.get("source_identity")
        known = isinstance(source, dict) and source.get("status") == "IDENTIFIED"
        if known:
            refreshed = refresh_retry_source_identity(source)
            if refreshed["status"] == "IDENTIFIED" and refreshed["fingerprint"] != source.get("fingerprint"):
                return False
            same_source = [p for p in observed if isinstance(p.get("source_identity"), dict)
                and p["source_identity"].get("fingerprint") == source.get("fingerprint")]
        else:
            same_source = [p for p in observed if not isinstance(p.get("source_identity"), dict)
                or p["source_identity"].get("status") != "IDENTIFIED"]
        # One last check in the original deadline minute; no repeated fallback.
        if moment >= deadline.replace(second=0, microsecond=0):
            return any(finished_at(p) >= deadline.replace(second=0, microsecond=0).astimezone(UTC)
                       for p in same_source)
        # Unknown identity is explicit in the receipt. Allow one 300s recovery
        # attempt, then the deadline fallback, rather than permanently blocking
        # data that this bounded observer cannot identify.
        return known or len(same_source) >= 2
    # Retryable upstream/network failures are governed by time backoff, not a
    # permanent attempt ceiling.  ``max_failed_attempts`` remains accepted for
    # compatibility with older callers but is intentionally not used to turn
    # a recoverable input outage into a terminal receipt.
    finished: list[datetime] = []
    retry_after: list[datetime] = []
    for payload in observed:
        retry_value = str(payload.get("retry_after") or "")
        if retry_value:
            try:
                parsed_retry = datetime.fromisoformat(retry_value.replace("Z", "+00:00"))
            except ValueError:
                return True
            if parsed_retry.tzinfo is None or parsed_retry.utcoffset() is None:
                return True
            retry_after.append(parsed_retry.astimezone(UTC))
            continue
        raw = str(payload.get("finished_at") or "")
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return True
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return True
        finished.append(parsed.astimezone(UTC))
    current = moment.astimezone(UTC)
    if retry_after:
        return current < max(retry_after)
    return current - max(finished) < timedelta(
        seconds=max(0, int(retry_backoff_seconds))
    )


def _slot_has_retryable_failure(
    ledger_root: Path,
    business_date: str,
    slot: str,
    *,
    upstream_fingerprint: str | None = None,
    release_id: str | None = None,
) -> bool:
    """Return whether a slot has a retryable failure for this identity."""

    receipts = Path(ledger_root) / "receipts" / "live" / business_date / slot
    if not receipts.is_dir():
        return False
    for path in receipts.glob("*.dispatch-receipt.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or payload.get("completion_only") or str(payload.get("status") or "") != "FAILED":
            continue
        if upstream_fingerprint is not None and str(
            payload.get("upstream_fingerprint") or ""
        ) != upstream_fingerprint:
            continue
        if release_id is not None and str(payload.get("release_id") or "") != release_id:
            continue
        if str(payload.get("failure_class") or "").upper() in RETRYABLE_FAILURE_CLASSES:
            return True
    return False


def _resolve_due_slot(
    *,
    ledger_root: Path,
    now: datetime | None = None,
    catchup_window_minutes: int = DEFAULT_CATCHUP_WINDOW_MINUTES,
    upstream_fingerprint: str | None = None,
    release_id: str | None = None,
    excluded_slots: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Resolve an exact slot or the earliest bounded unclaimed catch-up.

    Only the most recent hour and only a bounded sub-hour window are eligible.
    Claims and successful receipts block duplicates. Failed hourly receipts are
    eligible for a bounded, backoff-controlled retry so a temporary network
    outage can recover after wake. Special stage and pool slots are never
    synthesized.
    """
    moment = now or datetime.now(SHANGHAI)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SHANGHAI)
    else:
        moment = moment.astimezone(SHANGHAI)
    def _blocks_retry(root, day, slot, **kwargs):
        return slot in excluded_slots or _slot_blocks_retry(root, day, slot, **kwargs)
    def _past_cutoff(day, slot):
        # Mirror the lane adapter's strict enqueue guard.  A candidate that
        # would be observed EXPIRED there can never start; returning it here
        # would only starve a later slot whose original cutoff is still open.
        return moment > _slot_retry_deadline(day, slot)

    business_date = moment.strftime("%Y%m%d")
    observed_slot = moment.strftime("%H%M")
    exact = {
        "business_date": business_date,
        "observed_slot": observed_slot,
        "slot": observed_slot,
        "catchup": False,
        "lag_minutes": 0,
    }
    # Do not let an older post-close retry monopolize the dispatcher at an
    # exact hourly wake.  The current hourly workload is independent of the
    # prior close node and must get one attempt; the ordered post-close list
    # remains eligible on the next five-minute wake.  This prevents a failed
    # 15:00 receipt from starving 16:00/17:00 research indefinitely while
    # preserving each executor's existing dependency gate for fixed evidence.
    if observed_slot in CATCHUP_EXACT_PRIORITY_SLOTS and not _blocks_retry(
        Path(ledger_root),
        business_date,
        observed_slot,
        moment=moment,
        upstream_fingerprint=upstream_fingerprint,
        release_id=release_id,
    ):
        return exact
    window = max(0, int(catchup_window_minutes))
    if 15 <= int(observed_slot[:2]) <= CRITICAL_SAME_DAY_CATCHUP_END_HOUR:
        current_hour_slot = f"{int(observed_slot[:2]):02d}00"
        current_hour_scheduled = moment.replace(
            hour=int(observed_slot[:2]),
            minute=0,
            second=0,
            microsecond=0,
        )
        current_hour_lag = int(
            (moment - current_hour_scheduled).total_seconds() // 60
        )
        if (
            current_hour_slot in CATCHUP_HOURLY_SLOTS
            and 0 <= current_hour_lag <= window
            and not _blocks_retry(
                Path(ledger_root),
                business_date,
                current_hour_slot,
                moment=moment,
                upstream_fingerprint=upstream_fingerprint,
                release_id=release_id,
            )
            and any(
                slot < current_hour_slot
                and _slot_has_retryable_failure(
                    Path(ledger_root),
                    business_date,
                    slot,
                    upstream_fingerprint=upstream_fingerprint,
                    release_id=release_id,
                )
                for slot in POST_CLOSE_CATCHUP_SLOTS
            )
        ):
            return {
                "business_date": business_date,
                "observed_slot": observed_slot,
                "slot": current_hour_slot,
                "catchup": True,
                "lag_minutes": current_hour_lag,
            }
        def _attempted(slot: str) -> bool:
            claim = (
                Path(ledger_root)
                / "claims"
                / "live"
                / business_date
                / slot
                / "dispatch.claim.json"
            )
            if claim.is_file():
                return True
            receipts = Path(ledger_root) / "receipts" / "live" / business_date / slot
            if not receipts.is_dir():
                return False
            identity_requested = upstream_fingerprint is not None or release_id is not None
            for path in receipts.glob("*.dispatch-receipt.json"):
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError):
                    return True
                if not isinstance(payload, dict):
                    return True
                if identity_requested and (
                    (
                        upstream_fingerprint is not None
                        and str(payload.get("upstream_fingerprint") or "")
                        != upstream_fingerprint
                    )
                    or (
                        release_id is not None
                        and str(payload.get("release_id") or "") != release_id
                    )
                ):
                    continue
                return True
            return False

        def _last_attempt(slot: str) -> datetime:
            receipts = Path(ledger_root) / "receipts" / "live" / business_date / slot
            latest = datetime.min.replace(tzinfo=UTC)
            if not receipts.is_dir():
                return latest
            identity_requested = upstream_fingerprint is not None or release_id is not None
            for path in receipts.glob("*.dispatch-receipt.json"):
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                if identity_requested and (
                    (
                        upstream_fingerprint is not None
                        and str(payload.get("upstream_fingerprint") or "")
                        != upstream_fingerprint
                    )
                    or (
                        release_id is not None
                        and str(payload.get("release_id") or "") != release_id
                    )
                ):
                    continue
                for field in ("finished_at", "started_at", "created_at"):
                    value = str(payload.get(field) or "")
                    if not value:
                        continue
                    try:
                        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    except ValueError:
                        continue
                    if parsed.tzinfo is None or parsed.utcoffset() is None:
                        continue
                    latest = max(latest, parsed.astimezone(UTC))
                    break
            return latest

        untried_candidates: list[tuple[int, str, int]] = []
        retry_candidates: list[tuple[datetime, int, str, int]] = []
        for index, slot in enumerate(POST_CLOSE_CATCHUP_SLOTS):
            if observed_slot < slot:
                continue
            if _past_cutoff(business_date, slot):
                continue
            scheduled = moment.replace(
                hour=int(slot[:2]), minute=int(slot[2:]), second=0, microsecond=0
            )
            lag_minutes = int((moment - scheduled).total_seconds() // 60)
            if _blocks_retry(
                Path(ledger_root),
                business_date,
                slot,
                moment=moment,
                upstream_fingerprint=upstream_fingerprint,
                release_id=release_id,
            ):
                continue
            # An untried due slot always wins over a retry, regardless of
            # whether it is hourly or fixed.  The original post-close list is
            # the only tie-breaker for never-attempted work; hourly work still
            # retains the current-hour branch above and the fallback scan
            # below when no untried candidate is available.
            attempted = _attempted(slot)
            if not attempted:
                untried_candidates.append((index, slot, lag_minutes))
            elif attempted:
                retry_candidates.append(
                    (_last_attempt(slot), index, slot, lag_minutes)
                )
        if untried_candidates:
            _, slot, lag_minutes = min(untried_candidates, key=lambda candidate: candidate[0])
            if slot == observed_slot:
                return exact
            return {
                "business_date": business_date,
                "observed_slot": observed_slot,
                "slot": slot,
                "catchup": True,
                "lag_minutes": lag_minutes,
            }
        if retry_candidates:
            _, _, slot, lag_minutes = min(
                retry_candidates, key=lambda candidate: (candidate[0], candidate[1])
            )
            if slot == observed_slot:
                return exact
            return {
                "business_date": business_date,
                "observed_slot": observed_slot,
                "slot": slot,
                "catchup": True,
                "lag_minutes": lag_minutes,
            }
        for slot in POST_CLOSE_CATCHUP_SLOTS:
            if observed_slot < slot:
                continue
            if _past_cutoff(business_date, slot):
                continue
            if _blocks_retry(
                Path(ledger_root),
                business_date,
                slot,
                moment=moment,
                upstream_fingerprint=upstream_fingerprint,
                release_id=release_id,
            ):
                continue
            scheduled = moment.replace(
                hour=int(slot[:2]), minute=int(slot[2:]), second=0, microsecond=0
            )
            if slot == observed_slot:
                return exact
            return {
                "business_date": business_date,
                "observed_slot": observed_slot,
                "slot": slot,
                "catchup": True,
                "lag_minutes": int((moment - scheduled).total_seconds() // 60),
            }
    if observed_slot in ALL_SLOTS:
        if _blocks_retry(
            Path(ledger_root),
            business_date,
            observed_slot,
            moment=moment,
            upstream_fingerprint=upstream_fingerprint,
            release_id=release_id,
        ):
            return {
                **exact,
                "slot": None,
                "status": "RETRY_BACKOFF",
                "retry_blocked": True,
            }
        return exact
    for slot in reversed(CATCHUP_FIXED_SLOTS):
        if not _fixed_slot_catchup_allowed(slot, moment):
            continue
        scheduled = moment.replace(
            hour=int(slot[:2]),
            minute=int(slot[2:]),
            second=0,
            microsecond=0,
        )
        lag_minutes = int((moment - scheduled).total_seconds() // 60)
        if lag_minutes < 0 or lag_minutes > window:
            continue
        if _blocks_retry(
            Path(ledger_root),
            business_date,
            slot,
            moment=moment,
            upstream_fingerprint=upstream_fingerprint,
            release_id=release_id,
        ):
            continue
        return {
            "business_date": business_date,
            "observed_slot": observed_slot,
            "slot": slot,
            "catchup": True,
            "lag_minutes": lag_minutes,
        }
    for slot in reversed(CATCHUP_HOURLY_SLOTS):
        scheduled = moment.replace(
            hour=int(slot[:2]),
            minute=0,
            second=0,
            microsecond=0,
        )
        lag_minutes = int((moment - scheduled).total_seconds() // 60)
        if lag_minutes < 0 or lag_minutes > window:
            continue
        if _blocks_retry(
            Path(ledger_root),
            business_date,
            slot,
            moment=moment,
            upstream_fingerprint=upstream_fingerprint,
            release_id=release_id,
        ):
            continue
        return {
            "business_date": business_date,
            "observed_slot": observed_slot,
            "slot": slot,
            "catchup": True,
            "lag_minutes": lag_minutes,
        }
    return exact


def resolve_due_slot(
    *,
    ledger_root: Path,
    now: datetime | None = None,
    catchup_window_minutes: int = DEFAULT_CATCHUP_WINDOW_MINUTES,
    upstream_fingerprint: str | None = None,
    release_id: str | None = None,
    excluded_slots: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Expose the dated 17:30 research-evidence disposition alongside due work."""
    moment = now or datetime.now(SHANGHAI)
    moment = moment.replace(tzinfo=SHANGHAI) if moment.tzinfo is None else moment.astimezone(SHANGHAI)
    due = _resolve_due_slot(
        ledger_root=ledger_root, now=moment, catchup_window_minutes=catchup_window_minutes,
        upstream_fingerprint=upstream_fingerprint, release_id=release_id, excluded_slots=excluded_slots,
    )
    if due["observed_slot"] >= PANEL_EVIDENCE_SLOT:
        day = due["business_date"]
        due["research_panel_runtime_evidence_retry"] = panel_evidence_retry_contract(Path(ledger_root), day, moment)
    return due
