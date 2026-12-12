"""Same-day 15:45-15:55 Futu RT_DATA collection for HK Stage 8."""
from __future__ import annotations

import json
import hashlib
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from ..acquisition import AcquisitionPlan, SourceResult
from ..live_collectors import _canonical_hk_code, _exact_market_timestamp, _safe_number
from .snapshot import (
    _canonical_snapshot_codes,
    _snapshot_codes_sha,
    _snapshot_path,
    _snapshot_rows_sha,
    load_hk_active_snapshot,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_STAGE8_START_AT = "15:45:00"
_STAGE8_CAPTURE_START_AT = "15:50:00"
_STAGE8_CUTOFF_AT = "15:55:00"
_STAGE8_RT_DATA_BATCH_SIZE = 30
# Installed Futu sync requests wait for at most 20 seconds for a reply.
_FUTU_SYNC_WAIT_SECONDS = 20.0
_FUTU_CONNECT_WAIT_SECONDS = 1.0
_FUTU_MIN_SUBSCRIPTION_AGE_SECONDS = 60
_FUTU_LEASE_CLEANUP_BUDGET_SECONDS = 150.0
_STAGE8_NATURAL_SOURCE = "FUTU_RTDATA_NATURAL"


def _persist_stage8_rtdata_capture(snapshot_root, *, trade_date, stage_id, codes,
                                  fetched, provider_started_at, provider_finished_at):
    """Preserve the existing provider response for independent readback."""
    from infrastructure.owned_io import SafeRoot
    if not re.fullmatch(r"\d{8}", trade_date) or stage_id != "STAGE_1545_1555":
        raise ValueError("invalid Stage8 capture scope")
    release_id = os.environ.get("V4_RELEASE_ID")
    release_sha = os.environ.get("V4_RELEASE_MANIFEST_SHA256")
    if any((release_id, release_sha)) and not (release_id and release_sha and re.fullmatch(r"[0-9a-f]{64}", release_sha)):
        raise ValueError("Stage8 release binding incomplete")
    generation = ({"stage_release_id": release_id, "stage_release_manifest_sha256": release_sha}
                  if release_id else {})
    payload = {
        "schema_version": "stage_center.hk_stage8_rtdata_capture.v1",
        "source_role": "FUTU_RTDATA_NATURAL",
        **generation,
        "trade_date": trade_date, "stage_id": stage_id, "market": "HK_CONNECT",
        "codes": list(codes), "provider_started_at": provider_started_at,
        "provider_finished_at": provider_finished_at, "captured_at": provider_finished_at,
        "rows": list(fetched.get("rows") or ()),
        "raw_rows": list(fetched.get("raw_rows", fetched.get("rows")) or ()),
        "duplicate_rows_discarded": fetched.get("duplicate_rows", 0), "errors": list(fetched.get("errors") or ()),
        "cleanup_warnings": list(fetched.get("cleanup_warnings") or ()),
        "missing_codes": list(fetched.get("missing_codes") or ()),
        "batch_evidence": list(fetched.get("batch_evidence") or ()),
        "provider_diagnostics": list(fetched.get("provider_diagnostics") or ()),
        "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
    }
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(raw) > 64 * 1024 * 1024:
        raise ValueError("Stage8 capture exceeds bounded size")
    digest = hashlib.sha256(raw).hexdigest()
    relative = f".hk_stage8_rtdata_captures/{trade_date}/{stage_id}/{digest}.json"
    root = Path(snapshot_root).expanduser().resolve()
    owned = SafeRoot(root)
    try:
        owned.write_bytes(relative, raw, require_absent=True)
    except FileExistsError:
        if owned.read_bytes(relative, max_bytes=64 * 1024 * 1024) != raw:
            raise ValueError("Stage8 capture immutable SHA conflict")
    return (f"stage8_rtdata_capture_path={root / relative}",
            f"stage8_rtdata_capture_sha256={digest}",
            f"stage8_rtdata_provider_started_at={provider_started_at}",
            f"stage8_rtdata_provider_finished_at={provider_finished_at}",
            *(f"stage8_rtdata_{key}={value}" for key, value in generation.items()))

def _stage8_market_timestamp(value: Any, trade_date: str) -> datetime | None:
    """Parse an RT_DATA timestamp and normalize explicit offsets to Shanghai."""
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("/", "-").replace("Z", "+00:00")
    if re.fullmatch(r"\d{8}.*", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if not re.search(r"\d{4}-\d{2}-\d{2}", text):
        text = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]} {text}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_SHANGHAI)
    else:
        parsed = parsed.astimezone(_SHANGHAI)
    return parsed.replace(tzinfo=None)
def _rt_data_records(frame: Any) -> list[dict[str, Any]]:
    """Convert one Futu RT_DATA response without importing pandas here."""
    if frame is None:
        return []
    if hasattr(frame, "to_dict"):
        try:
            values = frame.to_dict(orient="records")
        except TypeError:
            values = frame.to_dict("records")
        return [dict(row) for row in values if isinstance(row, Mapping)]
    if isinstance(frame, Mapping):
        return [dict(frame)]
    if isinstance(frame, Sequence) and not isinstance(frame, (str, bytes, bytearray)):
        return [dict(row) for row in frame if isinstance(row, Mapping)]
    return []


def _subscribe_stage8_batch(context, batch, subtype, ret_ok, observation):
    try:
        ret, message = context.subscribe(batch, [subtype], subscribe_push=False)
    except Exception as error:
        observation.update(exception_type=type(error).__name__, message=str(error))
        return False
    observation.update(return_code=str(ret), message=None if message is None else str(message))
    return ret == ret_ok


def _query_stage8_quota(context, subtype, ret_ok, scope, phase, clock, deadline, has_request_budget, diagnostics):
    started = clock()
    observation = {**scope, "operation": "query_subscription", "phase": phase,
                   "request_monotonic": started, "connection_scope": "CURRENT_CONTEXT"}
    diagnostics.append(observation)
    if not has_request_budget(started):
        observation["status"] = "ACQUISITION_DEADLINE"
        return None
    try:
        # False scopes the code list to this connection. total_used and
        # remain still come from the global QotGetSubInfo response.
        code, reply = context.query_subscription(is_all_conn=False)
    except Exception as error:
        observation.update(status="ERROR", exception_type=type(error).__name__, message=str(error))
        return None
    ended = clock()
    observation.update(return_code=str(code), response_monotonic=ended)
    if deadline is not None and ended >= deadline:
        observation.update(status="ACQUISITION_DEADLINE", message=repr(reply))
        return None
    if code != ret_ok or not isinstance(reply, Mapping):
        observation.update(status="REJECTED", message=str(reply))
        return None
    total, remain, own_used = (reply.get(name) for name in ("total_used", "remain", "own_used"))
    code_map = reply.get("sub_list")
    candidates = code_map.get(subtype, ()) if isinstance(code_map, Mapping) else None
    if (any(type(n) is not int or n < 0 for n in (total, remain, own_used)) or own_used > total
            or not isinstance(candidates, (list, tuple))):
        observation.update(status="INVALID_RESPONSE", message=repr(reply))
        return None
    own = {_canonical_hk_code(value) for value in candidates}
    if not all(own) or len(own) > own_used:
        observation.update(status="INVALID_RESPONSE", message=repr(reply))
        return None
    observation.update(status="OBSERVED", total_used=total, remain=remain, own_used=own_used, own_rtdata=sorted(own))
    return total, remain, own


def _stage8_quote_context_class(futu_module):
    """Keep Stage 8 on one transport, including inside Futu's synchronous dispatcher."""
    from futu.common.constant import ProtoId

    class Stage8QuoteContext(futu_module.OpenQuoteContext):
        def __init__(self, *, host, port):
            self._initial_connect_scheduled = False
            self._lease_transport = None
            self._transport_ready = Event()
            super().__init__(host=host, port=port, is_async_connect=True)

        def _wait_reconnect(self, wait_reconnect_interval=6):
            with self._lock:
                if self._initial_connect_scheduled:
                    return
                self._initial_connect_scheduled = True
                # Futu uses this same hook to schedule its first async connection.
                super()._wait_reconnect(wait_reconnect_interval)

        def on_api_socket_reconnected(self):
            with self._lock:
                self._auto_reconnect = False
                if self._lease_transport is None and self._conn_id and self._opend_conn_id:
                    self._lease_transport = (self._conn_id, self._opend_conn_id)
                    self._transport_ready.set()
            # The default quote hook automatically replays all prior subscriptions.
            return futu_module.RET_OK, ""

        def can_send_proto(self, proto_id):
            # Futu holds this same lock through can_send_proto and net_mgr.send.
            with self._lock:
                if proto_id == ProtoId.InitConnect:
                    return self._lease_transport is None and super().can_send_proto(proto_id)
                return self.get_lease_transport() is not None and super().can_send_proto(proto_id)

        def wait_for_lease_transport(self, timeout):
            return self._transport_ready.wait(timeout) and self.get_lease_transport() is not None

        def get_lease_transport(self):
            with self._lock:
                if self._lease_transport == (self._conn_id, self._opend_conn_id):
                    return self._lease_transport
            return None

    return Stage8QuoteContext


def _stage8_owned_connection(context):
    """Reconnecting a quote context does not carry ownership of the old leases."""
    lease_transport = getattr(context, "get_lease_transport", None)
    return lease_transport() if lease_transport is not None else context.get_sync_conn_id()


def _retire_stage8_leases(context, leases, subtype, ret_ok, connection, initial, clock, sleep):
    """Retire the observed owned batches on the same socket, never by closing it."""
    diagnostics = []
    released = set()
    owned = {code for batch, _ in leases for code in batch}
    final = None
    if leases:
        deadline = max(ack for _, ack in leases) + _FUTU_MIN_SUBSCRIPTION_AGE_SECONDS + _FUTU_LEASE_CLEANUP_BUDGET_SECONDS

        def has_budget(at):
            return at + _FUTU_CONNECT_WAIT_SECONDS + _FUTU_SYNC_WAIT_SECONDS < deadline

        def same_connection():
            return bool(connection) and _stage8_owned_connection(context) == connection

        for batch_no, (codes, acknowledged_at) in enumerate(leases, 1):
            eligible_at = acknowledged_at + _FUTU_MIN_SUBSCRIPTION_AGE_SECONDS
            pause = max(0.0, eligible_at - clock())
            if pause:
                sleep(pause)
            scope = {"batch": batch_no, "codes": list(codes)}
            observation = {**scope, "operation": "unsubscribe",
                           "subscription_age_seconds": max(0.0, clock() - acknowledged_at),
                           "required_subscription_age_seconds": _FUTU_MIN_SUBSCRIPTION_AGE_SECONDS,
                           "server_quota_release_verified": False, "attempts": []}
            diagnostics.append(observation)
            if clock() < eligible_at:
                observation["status"] = "LEASE_NOT_MATURE"
                continue
            if not same_connection():
                observation["status"] = "CONNECTION_CHANGED"
                break
            before = _query_stage8_quota(context, subtype, ret_ok, scope, "cleanup_before",
                                         clock, deadline, has_budget, diagnostics)
            for attempt in range(2):
                if before is not None or not same_connection() or not has_budget(clock()):
                    break
                before = _query_stage8_quota(context, subtype, ret_ok, scope, "cleanup_before_retry",
                                             clock, deadline, has_budget, diagnostics)
            if before is None or not same_connection():
                observation["status"] = "CLEANUP_OWNERSHIP_UNVERIFIED"
                continue
            # A departed member cannot be ACKed retrospectively. Never resend
            # unsubscribe against an absent member, including on a rerun.
            if not set(codes).issubset(before[2]):
                observation["status"] = "LEASE_MEMBERSHIP_UNVERIFIED"
                continue
            if not has_budget(clock()):
                observation["status"] = "CLEANUP_DEADLINE"
                break
            try:
                code, reply = context.unsubscribe(list(codes), [subtype])
                observation["attempts"].append({"return_code": str(code), "message": str(reply)})
                acknowledged = code == ret_ok
            except Exception as error:
                observation["attempts"].append({"exception_type": type(error).__name__, "message": str(error)})
                acknowledged = False
            after = _query_stage8_quota(context, subtype, ret_ok, scope, "cleanup_after",
                                        clock, deadline, has_budget, diagnostics) if same_connection() else None
            final = after
            membership_cleared = after is not None and set(codes).isdisjoint(after[2])
            credit_restored = after is not None and after[0] <= before[0] - len(codes) and after[1] >= before[1] + len(codes)
            # ACKed requests are never sent twice. Allow one fresh quota query
            # if the members left but the gateway has yet to reflect credits.
            if acknowledged and membership_cleared and not credit_restored and same_connection() and has_budget(clock()):
                sleep(0.1)
                after = _query_stage8_quota(context, subtype, ret_ok, scope, "cleanup_credit_recheck",
                                            clock, deadline, has_budget, diagnostics)
                final = after
                membership_cleared = after is not None and set(codes).isdisjoint(after[2])
                credit_restored = after is not None and after[0] <= before[0] - len(codes) and after[1] >= before[1] + len(codes)
            verified = acknowledged and membership_cleared and credit_restored and same_connection()
            observation.update(acknowledged=acknowledged, own_rtdata_retired=membership_cleared,
                               global_quota_credit_verified=credit_restored,
                               global_remain_before=before[1], global_remain_after=after[1] if after else None,
                               server_quota_release_verified=verified,
                               status="VERIFIED" if verified else "CANNOT_CONFIRM")
            if verified:
                released.update(codes)
    restored = (initial is not None and final is not None and bool(owned)
                and final[1] >= initial[1] and final[0] <= initial[0] and not final[2]
                and _stage8_owned_connection(context) == connection)
    return {"owned_codes": sorted(owned), "verified_released_codes": sorted(released),
            "pending_reconciliation": sorted(owned - released),
            "initial_global_remain": initial[1] if initial else None,
            "final_global_remain": final[1] if final else None,
            "global_capacity_restored": restored,
            "status": "VERIFIED" if restored and released == owned else
                      "NOOP_NO_LEASES" if not owned else "CANNOT_CONFIRM",
            "provider_diagnostics": diagnostics}


def _fetch_hk_stage8_rtdata(
    codes: Sequence[str],
    *,
    batch_size: int = _STAGE8_RT_DATA_BATCH_SIZE,
    quote_context_factory: Callable[..., Any] | None = None,
    futu_module: Any | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    deadline: float | None = None,
    on_acquired: Callable[[Mapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Freeze acquisition before the same context waits for lease maturity."""
    requested = _canonical_snapshot_codes(codes)
    if batch_size != _STAGE8_RT_DATA_BATCH_SIZE or len(requested) > 100:
        raise ValueError("Stage 8 RT_DATA requires batches of 30 and at most 100 codes")
    errors: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    batches: list[str] = []
    raw_rows: list[dict[str, Any]] = []
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    conflicts: set[str] = set()
    leases = []
    ambiguous = set()
    duplicates = 0

    def result():
        accepted = tuple(row for (code, _), row in rows.items() if code not in conflicts)
        completed = {code for code, _ in rows if code not in conflicts}
        return {"rows": accepted, "raw_rows": tuple(raw_rows), "duplicate_rows": duplicates,
                "errors": tuple(dict.fromkeys(errors)), "cleanup_warnings": (),
                "missing_codes": tuple(code for code in requested if code not in completed),
                "batch_evidence": tuple(batches), "provider_diagnostics": tuple(diagnostics),
                "requested_code_count": len(requested), "completed_code_count": len(completed)}

    def has_request_budget(at):
        return deadline is None or at + _FUTU_CONNECT_WAIT_SECONDS + _FUTU_SYNC_WAIT_SECONDS < deadline

    if not requested or not has_request_budget(clock()):
        errors.append("HK_STAGE8_RTDATA_CODE_SET_EMPTY" if not requested else "HK_STAGE8_RTDATA_ACQUISITION_DEADLINE")
        return result()
    try:
        if futu_module is None:
            import futu as futu_module  # type: ignore[import-not-found]
    except Exception as error:
        errors.append(f"HK_STAGE8_RTDATA_FUTU_IMPORT:{type(error).__name__}")
        diagnostics.append({"operation": "futu_import", "exception_type": type(error).__name__, "message": str(error)})
        return result()
    try:
        if quote_context_factory is None:
            context = _stage8_quote_context_class(futu_module)(host="127.0.0.1", port=11111)
            try:
                context.set_sync_query_connect_timeout(_FUTU_CONNECT_WAIT_SECONDS)
                if not context.wait_for_lease_transport(_FUTU_CONNECT_WAIT_SECONDS):
                    raise TimeoutError("exclusive Futu quote transport unavailable")
            except Exception:
                context.close()
                raise
        else:
            context = quote_context_factory(host="127.0.0.1", port=11111)
    except Exception as error:
        errors.append(f"HK_STAGE8_RTDATA_CONTEXT:{type(error).__name__}")
        diagnostics.append({"operation": "context", "exception_type": type(error).__name__, "message": str(error)})
        return result()

    subtype = getattr(getattr(futu_module, "SubType", object), "RT_DATA", "RT_DATA")
    ret_ok = getattr(futu_module, "RET_OK", 0)
    initial = None
    connection = None
    captured = None
    cleanup = None
    try:
        initial = _query_stage8_quota(context, subtype, ret_ok, {}, "initial", clock, deadline, has_request_budget, diagnostics)
        connection = _stage8_owned_connection(context)
        if initial is None or not connection or diagnostics[-1].get("own_used") != 0:
            errors.append("HK_STAGE8_RTDATA_EXCLUSIVE_CONTEXT_UNVERIFIED")
        else:
            quota = initial
            for offset in range(0, len(requested), batch_size):
                batch_no = offset // batch_size + 1
                pending = list(requested[offset:offset + batch_size])
                scope = {"batch": batch_no, "attempt": 1, "codes": pending}
                if _stage8_owned_connection(context) != connection:
                    errors.append("HK_STAGE8_RTDATA_CONNECTION_CHANGED")
                    break
                if not has_request_budget(clock()):
                    errors.append("HK_STAGE8_RTDATA_ACQUISITION_DEADLINE")
                    break
                if offset:
                    quota = _query_stage8_quota(context, subtype, ret_ok, scope, "before", clock, deadline,
                                                has_request_budget, diagnostics)
                if quota is None or _stage8_owned_connection(context) != connection:
                    errors.append("HK_STAGE8_RTDATA_QUOTA_UNVERIFIED")
                    break
                # Do not borrow or rotate slots during acquisition. An unexpected
                # capacity contraction may produce a truthful partial snapshot.
                batch = pending[:quota[1]]
                if len(batch) != len(pending):
                    errors.append("HK_STAGE8_RTDATA_QUOTA_EXHAUSTED")
                if not batch or not has_request_budget(clock()):
                    break
                if set(batch).intersection(quota[2]):
                    errors.append("HK_STAGE8_RTDATA_EXCLUSIVE_CONTEXT_UNVERIFIED")
                    break
                observation = {**scope, "codes": batch, "operation": "subscribe",
                               "request_monotonic": clock(), "global_remain_before": quota[1]}
                subscribed = _subscribe_stage8_batch(context, batch, subtype, ret_ok, observation)
                acknowledged_at = clock()
                observation.update(response_monotonic=acknowledged_at, acknowledged=subscribed)
                diagnostics.append(observation)
                batches.append(f"stage8_rtdata_batch={batch_no};attempt=1;requested={len(batch)};subscribe_ok={str(subscribed).lower()}")
                if not subscribed:
                    errors.append(f"HK_STAGE8_RTDATA_SUBSCRIBE_FAILED:batch={batch_no}")
                    after = _query_stage8_quota(context, subtype, ret_ok, scope, "negative_subscribe_ack",
                                                clock, deadline, has_request_budget, diagnostics)
                    if after is None or _stage8_owned_connection(context) != connection:
                        ambiguous.update(batch)
                        break
                    batch = [code for code in batch if code in after[2]]
                    # The observed subset may have been applied with an absent
                    # ACK. Use the later ownership proof for conservative aging.
                    acknowledged_at = clock()
                if batch:
                    leases.append((tuple(batch), acknowledged_at))
                for code in batch:
                    if not has_request_budget(clock()) or _stage8_owned_connection(context) != connection:
                        errors.append("HK_STAGE8_RTDATA_ACQUISITION_DEADLINE_OR_CONNECTION_CHANGED")
                        break
                    got = {"batch": batch_no, "operation": "get_rt_data", "code": code,
                           "request_monotonic": clock()}
                    diagnostics.append(got)
                    try:
                        code_ret, response = context.get_rt_data(code)
                        records = _rt_data_records(response) if code_ret == ret_ok else []
                    except Exception as error:
                        got.update(exception_type=type(error).__name__, message=str(error), response_monotonic=clock())
                        errors.append(f"HK_STAGE8_RTDATA_GET_ERROR:{code}:{type(error).__name__}")
                        continue
                    got.update(return_code=str(code_ret), response_monotonic=clock(),
                               message=None if code_ret == ret_ok else str(response), returned_rows=len(records))
                    if _stage8_owned_connection(context) != connection or (deadline is not None and clock() >= deadline):
                        got["rejected_after_cutoff_or_disconnect"] = True
                        errors.append("HK_STAGE8_RTDATA_ACQUISITION_DEADLINE_OR_CONNECTION_CHANGED")
                        break
                    raw_rows.extend(records)
                    if not records:
                        prefix = "EMPTY" if code_ret == ret_ok else "GET_FAILED"
                        errors.append(f"HK_STAGE8_RTDATA_{prefix}:{code}")
                    for row in records:
                        reported = _canonical_hk_code(row.get("code") or row.get("symbol") or row.get("stock_code"))
                        if reported != code:
                            errors.append(f"HK_STAGE8_RTDATA_CODE_MISMATCH:{code}")
                            continue
                        key = (code, str(row.get("time") or row.get("update_time") or ""))
                        if key not in rows:
                            rows[key] = row
                        elif rows[key] == row:
                            duplicates += 1
                        else:
                            conflicts.add(code)
                            errors.append(f"HK_STAGE8_RTDATA_CONFLICTING_DUPLICATE:{code}")
                observed_codes = {key[0] for key in rows}
                diagnostics.append({**scope, "operation": "batch_finished",
                                    "missing_codes": [code for code in pending if code not in observed_codes
                                                      or code in conflicts]})
                if not subscribed:
                    break
    finally:
        captured = result()
        try:
            if on_acquired is not None:
                on_acquired(captured)
        finally:
            try:
                cleanup = _retire_stage8_leases(context, leases, subtype, ret_ok, connection, initial, clock, sleep)
            except Exception as error:
                cleanup = {"status": "CANNOT_CONFIRM", "owned_codes": sorted({c for batch, _ in leases for c in batch}),
                           "verified_released_codes": [], "global_capacity_restored": False,
                           "error": f"{type(error).__name__}:{error}"}
            if ambiguous:
                cleanup.update(status="CANNOT_CONFIRM", possibly_owned_codes=sorted(ambiguous),
                               global_capacity_restored=False)
            try:
                context.close()
                cleanup["context_closed"] = True
            except Exception as error:
                cleanup.update(context_closed=False, status="CANNOT_CONFIRM",
                               close_error=f"{type(error).__name__}:{error}")
            cleanup["pending_reconciliation"] = sorted(
                (set(cleanup["owned_codes"]) | set(ambiguous)) - set(cleanup["verified_released_codes"]))
            cleanup["acquisition_complete"] = bool(captured["completed_code_count"] == len(requested)
                                                   and not captured["errors"])
            cleanup["cleanup_complete"] = cleanup["status"] == "VERIFIED"
    return {**captured, "lease_cleanup": cleanup}


def _persist_stage8_lease_cleanup(owned, scope, claim_sha, capture, cleanup):
    """Append independently of acquisition. Bind cleanup to immutable source bytes."""
    capture_sha = next((entry.split("=", 1)[1] for entry in capture
                        if entry.startswith("stage8_rtdata_capture_sha256=")), None)
    payload = {"schema_version": "stage_center.hk_stage8_lease_cleanup.v1", "claim_sha256": claim_sha,
               "capture_sha256": capture_sha, "market": "HK_CONNECT",
               "trade_date": scope["trade_date"], "stage_id": scope["stage_id"],
               "finished_at": datetime.now(_SHANGHAI).isoformat(),
               "status": cleanup.get("status", "CANNOT_CONFIRM") if capture_sha else "CANNOT_CONFIRM",
               "cleanup": cleanup, "RESEARCH_ONLY": True, "production_allowed": False,
               "buy_gate_updated": False, "orders_sent": False}
    encoded = (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False) + "\n").encode()
    relative = f'{scope["relative"]}/{claim_sha}.cleanup.json'
    try:
        owned.write_bytes(relative, encoded, require_absent=True)
    except FileExistsError:
        existing = json.loads(owned.read_bytes(relative, max_bytes=512 * 1024))
        if not isinstance(existing, dict) or {k: v for k, v in existing.items() if k != "finished_at"} != {
            k: v for k, v in payload.items() if k != "finished_at"
        }:
            raise ValueError("Stage8 cleanup receipt immutable claim conflict")


def _quota_observer():
    import futu
    context = _stage8_quote_context_class(futu)(host="127.0.0.1", port=11111)
    try:
        context.set_sync_query_connect_timeout(_FUTU_CONNECT_WAIT_SECONDS)
        if not context.wait_for_lease_transport(_FUTU_CONNECT_WAIT_SECONDS):
            raise TimeoutError("Stage8 observer unavailable")
        return context
    except Exception:
        context.close()
        raise


def _reconcile_abandoned_claim(owned, scope):
    """Only after acquiring the same kernel lock. A new connection never owns old leases."""
    import logging
    relative = scope["relative"]
    raw = owned.read_bytes(f"{relative}/claim.json", max_bytes=65536)
    digest = hashlib.sha256(raw).hexdigest()
    try:
        prior = json.loads(owned.read_bytes(f"{relative}/{digest}.cleanup.json", max_bytes=524288))
        if (isinstance(prior, dict) and prior.get("claim_sha256") == digest
                and prior.get("status") == "VERIFIED" and prior.get("capture_sha256")):
            return
    except (FileNotFoundError, ValueError):
        pass
    alert = dict(claim_sha256=digest, status="PENDING_RECONCILIATION",
                 observed_at=datetime.now(_SHANGHAI).isoformat(), read_only=True,
                 trade_date=scope["trade_date"], stage_id=scope["stage_id"])
    try:
        context = _quota_observer()
        try:
            rc, result = context.query_subscription(is_all_conn=False)
            if rc != 0 or any(type(result[k]) is not int or result[k] < 0 for k in ("remain", "total_used")):
                raise ValueError("unverified quota")
            alert.update(remain=result["remain"], total_used=result["total_used"])
        finally:
            context.close()
    except Exception as error:
        alert["observation_error"] = type(error).__name__
    logging.getLogger(__name__).error("STAGE8_ORPHAN_CLAIM %s", alert)
    owned.write_bytes(f"{relative}/{digest}.{time.time_ns()}.alert.json",
                      json.dumps(alert, sort_keys=True).encode(), require_absent=True)


def _start_stage8_lease_capture(snapshot_root, *, trade_date, stage_id, codes, acquisition_end):
    """Keep one non-daemon owner alive after publishing the bounded acquisition."""
    from infrastructure.owned_io import SafeRoot
    from queue import Empty, Queue
    from threading import Thread

    provider_start = datetime.now(_SHANGHAI)
    deadline = time.monotonic() + (acquisition_end - provider_start).total_seconds()
    if not re.fullmatch(r"\d{8}", trade_date) or stage_id != "STAGE_1545_1555":
        raise ValueError("invalid Stage8 lease scope")
    ready = Queue(maxsize=1)
    root = Path(snapshot_root).expanduser().resolve()
    owned = SafeRoot(root)
    relative = f".hk_stage8_rtdata_leases/{trade_date}/{stage_id}"
    scope = {"trade_date": trade_date, "stage_id": stage_id, "relative": relative}
    if deadline <= time.monotonic():
        # A late restart may audit the abandoned lease but must never recollect.
        if (root / relative / "claim.json").is_file():
            try:
                with owned.kernel_lock(f"{relative}/.owner.lock", timeout=0):
                    _reconcile_abandoned_claim(owned, scope)
            except Exception:
                import logging
                logging.getLogger(__name__).exception("STAGE8_LATE_RECONCILIATION_UNAVAILABLE")
        return None, (), "HK_STAGE8_RTDATA_ACQUISITION_DEADLINE"
    claim = {"schema_version": "stage_center.hk_stage8_lease_claim.v1", "trade_date": trade_date,
             "stage_id": stage_id, "market": "HK_CONNECT", "started_at": provider_start.isoformat(),
             "codes_sha256": _snapshot_codes_sha(codes), "code_count": len(codes),
             "RESEARCH_ONLY": True, "production_allowed": False,
             "buy_gate_updated": False, "orders_sent": False}
    raw_claim = (json.dumps(claim, sort_keys=True, separators=(",", ":")) + "\n").encode()
    claim_sha = hashlib.sha256(raw_claim).hexdigest()

    def run_owner():
        capture = ()
        delivered = False
        claimed = False

        def freeze(fetched):
            nonlocal capture, delivered
            try:
                capture = _persist_stage8_rtdata_capture(
                    root, trade_date=trade_date, stage_id=stage_id, codes=codes, fetched=fetched,
                    provider_started_at=provider_start.isoformat(),
                    provider_finished_at=datetime.now(_SHANGHAI).isoformat(),
                )
            except (OSError, ValueError, TypeError) as error:
                ready.put((None, (), f"HK_STAGE8_RTDATA_CAPTURE_PERSIST_FAILED:{type(error).__name__}"))
            else:
                if time.monotonic() >= deadline:
                    ready.put((None, capture, "HK_STAGE8_RTDATA_ACQUISITION_DEADLINE"))
                else:
                    evidence = (*capture, f"stage8_rtdata_lease_cleanup_receipt_path={root / relative / f'{claim_sha}.cleanup.json'}")
                    ready.put((fetched, evidence, None))
            delivered = True

        try:
            with owned.kernel_lock(f"{relative}/.owner.lock", timeout=0):
                try:
                    owned.write_bytes(f"{relative}/claim.json", raw_claim, require_absent=True)
                except FileExistsError:
                    _reconcile_abandoned_claim(owned, scope)
                    ready.put((None, (), "HK_STAGE8_RTDATA_LEASE_ALREADY_CLAIMED"))
                    return
                claimed = True
                fetched = _fetch_hk_stage8_rtdata(codes, deadline=deadline, on_acquired=freeze)
                if not delivered:
                    freeze(fetched)
                if fetched.get("lease_cleanup", {}).get("status") == "CANNOT_CONFIRM":
                    import logging
                    logging.getLogger(__name__).error("STAGE8_PENDING_RECONCILIATION claim=%s", claim_sha)
                _persist_stage8_lease_cleanup(owned, scope, claim_sha, capture, fetched.get("lease_cleanup", {
                    "status": "NOOP_NO_CONTEXT", "owned_codes": [], "verified_released_codes": [],
                    "global_capacity_restored": False, "context_closed": False,
                }))
        except Exception as error:
            if not delivered:
                ready.put((None, (), f"HK_STAGE8_RTDATA_LEASE_OWNER_FAILED:{type(error).__name__}"))
            if claimed:
                # Background errors have no path to the returned Stage result.
                # Preserve the original failure in the existing owner stderr.
                import logging
                logging.getLogger(__name__).exception("Stage8 lease cleanup receipt unavailable")
                try:
                    with owned.kernel_lock(f"{relative}/.owner.lock", timeout=0):
                        _reconcile_abandoned_claim(owned, scope)
                except Exception:
                    logging.getLogger(__name__).exception("STAGE8_RECONCILIATION_UNAVAILABLE")

    Thread(target=run_owner, name="stage8-rtdata-lease-owner", daemon=False).start()
    try:
        return ready.get(timeout=max(0.0, deadline - time.monotonic()))
    except Empty:
        return None, (), "HK_STAGE8_RTDATA_ACQUISITION_DEADLINE"


def _stage8_active_snapshot_codes(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Select the frozen LIVE HK gainer lane from the full-scan snapshot."""
    active: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        code = _canonical_hk_code(row.get("code"))
        previous = _safe_number(row.get("prev_close_price") or row.get("prev_close"))
        last = _safe_number(row.get("last_price") or row.get("last"))
        turnover = _safe_number(row.get("turnover"))
        volume_ratio = _safe_number(row.get("volume_ratio"))
        pct = ((last - previous) / previous * 100.0) if last is not None and previous not in (None, 0) else None
        if (
            code
            and pct is not None
            and pct > 0
            and turnover is not None
            and turnover >= 20_000_000
            and volume_ratio is not None
            and volume_ratio >= 1
        ):
            active[code] = row
    return active


def _stage8_aggregate_rtdata_rows(
    series: Sequence[tuple[datetime, Mapping[str, Any]]],
    *,
    code: str,
    active_snapshot_row: Mapping[str, Any],
    trade_date: str,
    batch_index: int,
) -> dict[str, Any]:
    """Aggregate every exact-window RT_DATA row into one replay-equivalent row."""
    ordered = sorted(series, key=lambda item: item[0])
    first_time, first = ordered[0]
    last_time, last = ordered[-1]
    prices = [
        value
        for value in (
            _safe_number(row.get("cur_price") or row.get("last_price") or row.get("last"))
            for _when, row in ordered
        )
        if value is not None
    ]
    first_price = prices[0] if prices else None
    last_price = prices[-1] if prices else None
    previous = _safe_number(
        active_snapshot_row.get("prev_close_price")
        or first.get("last_close")
        or first.get("prev_close_price")
        or first.get("prev_close")
    )
    turnover = sum(_safe_number(row.get("turnover") or row.get("turnover_hkd")) or 0.0 for _when, row in ordered)
    volume = sum(_safe_number(row.get("volume")) or 0.0 for _when, row in ordered)
    high_values = [
        value
        for value in (
            _safe_number(row.get("high") or row.get("high_price"))
            for _when, row in ordered
        )
        if value is not None
    ]
    low_values = [
        value
        for value in (
            _safe_number(row.get("low") or row.get("low_price"))
            for _when, row in ordered
        )
        if value is not None
    ]
    last_time_text = last_time.strftime("%Y-%m-%d %H:%M:%S")
    first_time_text = first_time.strftime("%Y-%m-%d %H:%M:%S")
    pct = ((last_price - previous) / previous * 100.0) if last_price is not None and previous not in (None, 0) else None
    window_change = ((last_price - first_price) / first_price * 100.0) if last_price is not None and first_price not in (None, 0) else None
    volume_ratio = _safe_number(active_snapshot_row.get("volume_ratio"))
    return {
        "batch_index": batch_index,
        "code": code,
        "name": last.get("name") or last.get("stock_name") or first.get("name") or code,
        "update_time": last_time_text,
        "last_price": last_price,
        "open_price": _safe_number(first.get("open") or first.get("open_price")) or first_price,
        "high_price": max(high_values or prices or [last_price or 0.0]),
        "low_price": min(low_values or prices or [last_price or 0.0]),
        "prev_close_price": previous,
        "turnover": turnover,
        "volume": volume,
        "bid_price": _safe_number(last.get("bid_price")) or "",
        "ask_price": _safe_number(last.get("ask_price")) or "",
        "bid_vol": _safe_number(last.get("bid_vol")) or "",
        "ask_vol": _safe_number(last.get("ask_vol")) or "",
        "window_start": f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]} {_STAGE8_START_AT}",
        "window_end": last_time_text,
        "bar_count": len(ordered),
        "temporal_cutoff_safe": True,
        "pct_chg": pct,
        "volume_ratio": volume_ratio,
        "turnover_hkd": turnover,
        "turnover_hkd_yi": turnover / 100_000_000,
        "stage_turnover_hkd": turnover,
        "stage_turnover_hkd_yi": turnover / 100_000_000,
        "stage_volume": volume,
        "stage_first_price": first_price,
        "stage_last_price": last_price,
        "stage_high_price": max(high_values or prices or [last_price or 0.0]),
        "stage_low_price": min(low_values or prices or [last_price or 0.0]),
        "stage_window_change_pct": window_change,
        "stage_cumulative_pct_chg": pct,
        "stage_replay_latest_time": last_time_text,
        "stage_replay_bar_count": len(ordered),
        "candidate_lanes": ["LIVE_HKCONNECT_GAINER"] if _stage8_active_snapshot_codes((active_snapshot_row,)) else [],
        "source_universe": "HK_CONNECT_D1_TOP100",
        "active_gainer_pass": True,
        "stage_id": "STAGE_1545_1555",
        "trade_date": trade_date,
        "rtdata_first_time": first_time_text,
        "rtdata_latest_time": last_time_text,
    }


def _collect_hk_stage8_natural(
    plan: AcquisitionPlan,
    *,
    codes: Sequence[str],
    snapshot_root: Path | str,
    rtdata_provider: Callable[..., Mapping[str, Any]] | None = None,
    natural_now: datetime | None = None,
) -> SourceResult:
    """Consume due-time RT_DATA using only the pre-captured full-scan lane."""
    now = natural_now or datetime.now(_SHANGHAI)
    now = now.astimezone(_SHANGHAI) if now.tzinfo is not None else now.replace(tzinfo=_SHANGHAI)
    requested = _canonical_snapshot_codes(codes)
    evidence = (
        "route=hk_connect_stage8_natural_rtd_data",
        f"stage8_source={_STAGE8_NATURAL_SOURCE}",
        "stage8_exact_date=true",
        "stage8_exact_window=15:45:00-15:55:00",
        "stage8_precapture_source=FUTU_HKCONNECT_FULL_SCAN",
    )
    if now.strftime("%Y%m%d") != plan.trade_date:
        return SourceResult("futu_hkconnect_stage8_natural_rtdata", "CANNOT_CONFIRM", requested_rows=len(requested), cannot_confirm=("HK_STAGE8_NATURAL_TRADE_DATE_REQUIRED",), source_evidence=evidence)
    cutoff = _exact_market_timestamp(
        f"{plan.trade_date[:4]}-{plan.trade_date[4:6]}-{plan.trade_date[6:]}T{_STAGE8_CUTOFF_AT}",
        plan.trade_date,
    )
    if cutoff is None or now.replace(tzinfo=None) < cutoff:
        return SourceResult("futu_hkconnect_stage8_natural_rtdata", "CANNOT_CONFIRM", requested_rows=len(requested), cannot_confirm=("HK_STAGE8_CUTOFF_NOT_REACHED",), source_evidence=evidence)
    hk_binding = plan.universe_bindings.get("HK_CONNECT")
    pool_artifact_sha256 = getattr(hk_binding, "sha256", None)
    loaded = load_hk_active_snapshot(
        snapshot_root,
        trade_date=plan.trade_date,
        stage_id=plan.stage_id,
        codes=requested,
        cutoff_at=_STAGE8_CUTOFF_AT,
        pool_artifact_sha256=pool_artifact_sha256,
    )
    # The strict reader validates source_role and chooses the v1/v2 namespace.
    # Reopening the old v1 path here incorrectly rejected valid sealed v2 data.
    if loaded["status"] not in {"READY", "PARTIAL_WITH_ROWS"}:
        return SourceResult("futu_hkconnect_stage8_natural_rtdata", "CANNOT_CONFIRM", requested_rows=len(requested), cannot_confirm=tuple(dict.fromkeys((*loaded.get("cannot_confirm", ()), "HK_STAGE8_ACTIVE_SNAPSHOT_UNAVAILABLE"))), source_evidence=tuple(dict.fromkeys((*evidence, *loaded.get("source_evidence", ())))))
    eligible_snapshot_rows = loaded.get("eligible_rows", loaded.get("rows", ()))
    all_snapshot_rows = {_canonical_hk_code(row.get("code")): row for row in eligible_snapshot_rows
                         if row.get("active_snapshot_eligible") is not False}
    # Keep the original frozen pool identity/count; provider sees only rows
    # validated by the snapshot reader. Quarantined rows never re-enter fetch.
    eligible_codes = tuple(code for code in requested if code in all_snapshot_rows)
    excluded_codes = tuple(code for code in requested if code not in all_snapshot_rows)
    if not eligible_codes:
        return SourceResult("futu_hkconnect_stage8_natural_rtdata", "CANNOT_CONFIRM",
            requested_rows=len(requested), missing_symbols=requested,
            cannot_confirm=("HK_STAGE8_ACTIVE_SNAPSHOT_ALL_QUARANTINED",),
            source_evidence=tuple(dict.fromkeys((*evidence, *loaded.get("source_evidence", ())))))
    active_snapshot_rows = _stage8_active_snapshot_codes(tuple(all_snapshot_rows.values()))
    active_codes = tuple(sorted(active_snapshot_rows))
    active_codes_sha = _snapshot_codes_sha(active_codes)
    active_evidence = (
        f"stage8_active_snapshot_sha256={loaded.get('active_snapshot_sha256', '')}",
        f"stage8_active_snapshot_pool_artifact_sha256={loaded.get('active_snapshot_pool_artifact_sha256', '')}",
        f"stage8_active_codes_sha256={active_codes_sha}",
        f"stage8_active_code_count={len(active_codes)}",
        f"stage8_frozen_pool_code_count={len(requested)}",
        f"stage8_eligible_snapshot_code_count={len(eligible_codes)}",
        *(f"stage8_snapshot_quarantined_code={code}" for code in excluded_codes),
        *loaded.get("source_evidence", ()),
    )
    if rtdata_provider is None:
        acquisition_end = cutoff.replace(tzinfo=_SHANGHAI) + timedelta(minutes=1)
        fetched, capture_evidence, failure = _start_stage8_lease_capture(
            snapshot_root, trade_date=plan.trade_date, stage_id=plan.stage_id,
            codes=eligible_codes, acquisition_end=acquisition_end,
        )
        if failure is not None:
            return SourceResult("futu_hkconnect_stage8_natural_rtdata", "CANNOT_CONFIRM",
                requested_rows=len(requested), missing_symbols=requested, cannot_confirm=(failure,),
                source_evidence=tuple(dict.fromkeys((*evidence, *active_evidence, *capture_evidence))))
    else:
        provider_started_at = datetime.now(_SHANGHAI).isoformat()
        try:
            fetched = dict(rtdata_provider(eligible_codes, batch_size=_STAGE8_RT_DATA_BATCH_SIZE))
        except Exception as error:
            # Zero returned rows still have an immutable request/failure receipt.
            fetched = {"rows": (), "errors": (f"HK_STAGE8_RTDATA_PROVIDER_ERROR:{type(error).__name__}:{error}",),
                       "missing_codes": eligible_codes}
        provider_finished_at = datetime.now(_SHANGHAI).isoformat()
        try:
            capture_evidence = _persist_stage8_rtdata_capture(
                snapshot_root, trade_date=plan.trade_date, stage_id=plan.stage_id,
                codes=eligible_codes, fetched=fetched, provider_started_at=provider_started_at,
                provider_finished_at=provider_finished_at,
            )
        except (OSError, ValueError, TypeError) as error:
            return SourceResult("futu_hkconnect_stage8_natural_rtdata", "CANNOT_CONFIRM", requested_rows=len(requested),
                cannot_confirm=(f"HK_STAGE8_RTDATA_CAPTURE_PERSIST_FAILED:{type(error).__name__}",),
                source_evidence=tuple(dict.fromkeys((*evidence, *active_evidence))))
    stage_start = _exact_market_timestamp(f"{plan.trade_date[:4]}-{plan.trade_date[4:6]}-{plan.trade_date[6:]}T{_STAGE8_START_AT}", plan.trade_date)
    raw_by_code: dict[str, list[tuple[datetime, Mapping[str, Any]]]] = {}
    temporal_error = False
    outside_window_count = 0
    before_window_count = 0
    after_window_count = 0
    invalid_timestamp_count = 0
    cross_day_count = 0
    for raw in (fetched.get("rows") or ()):
        if not isinstance(raw, Mapping):
            continue
        code = _canonical_hk_code(raw.get("code") or raw.get("symbol") or raw.get("stock_code"))
        if code not in all_snapshot_rows:
            continue
        when = _stage8_market_timestamp(raw.get("time") or raw.get("update_time"), plan.trade_date)
        if when is None:
            temporal_error = True
            invalid_timestamp_count += 1
            continue
        if when.strftime("%Y%m%d") != plan.trade_date:
            temporal_error = True
            cross_day_count += 1
            continue
        if stage_start is None or cutoff is None:
            temporal_error = True
            invalid_timestamp_count += 1
            continue
        if when < stage_start:
            outside_window_count += 1
            before_window_count += 1
            continue
        if when > cutoff:
            outside_window_count += 1
            after_window_count += 1
            continue
        if raw.get("is_blank") is True or str(raw.get("is_blank") or "").strip().lower() == "true":
            temporal_error = True
            invalid_timestamp_count += 1
            continue
        raw_by_code.setdefault(code, []).append((when, dict(raw)))
    missing = tuple(sorted(set(requested) - set(raw_by_code)))
    cleanup_warnings = tuple(str(item) for item in (fetched.get("cleanup_warnings") or ()) if str(item))
    provider_errors = tuple(
        str(item)
        for item in (fetched.get("errors") or ())
        if str(item) and str(item) not in cleanup_warnings
    )
    cannot = list(provider_errors)
    if temporal_error:
        cannot.append("HK_STAGE8_RTDATA_TEMPORAL_CUTOFF_UNSAFE")
    if missing:
        cannot.append("HK_STAGE8_RTDATA_ROWS_MISSING")
    row_evidence = tuple(
        f"stage8_rtdata_raw_row_sha256={code}:{_snapshot_rows_sha([dict(row) for _when, row in series])}"
        for code, series in sorted(raw_by_code.items())
    )
    source_evidence = tuple(
        dict.fromkeys(
            (
                *evidence,
                *active_evidence,
                *capture_evidence,
                f"stage8_rtdata_requested_code_count={len(requested)}",
                f"stage8_rtdata_completed_code_count={len(raw_by_code)}",
                f"stage8_rtdata_missing_code_count={len(missing)}",
                f"stage8_rtdata_outside_window_count={outside_window_count}",
                f"stage8_rtdata_before_window_count={before_window_count}",
                f"stage8_rtdata_after_window_count={after_window_count}",
                f"stage8_rtdata_invalid_timestamp_count={invalid_timestamp_count}",
                f"stage8_rtdata_cross_day_count={cross_day_count}",
                "stage8_rtdata_future_rows=0",
                *cleanup_warnings,
                *tuple(fetched.get("batch_evidence") or ()),
                *row_evidence,
            )
        )
    )
    if temporal_error:
        return SourceResult("futu_hkconnect_stage8_natural_rtdata", "CANNOT_CONFIRM", requested_rows=len(requested), missing_symbols=missing, cannot_confirm=tuple(dict.fromkeys(cannot)), source_evidence=source_evidence)
    rows = tuple(
        _stage8_aggregate_rtdata_rows(raw_by_code[code], code=code, active_snapshot_row=all_snapshot_rows[code], trade_date=plan.trade_date, batch_index=index)
        for index, code in enumerate(sorted(raw_by_code), start=1)
    )
    status = "READY" if not missing and not provider_errors else ("PARTIAL_WITH_ROWS" if rows else "CANNOT_CONFIRM")
    return SourceResult("futu_hkconnect_stage8_natural_rtdata", status, rows=rows, requested_rows=len(requested), missing_symbols=missing, cannot_confirm=tuple(dict.fromkeys(cannot)), source_evidence=source_evidence)
