"""Exact A-share final-auction admission shared by existing Stage owners."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
from time import monotonic, time_ns
from zoneinfo import ZoneInfo

from contracts.a_share_code import canonical_a_share_code
from infrastructure.owned_io import SafeRoot


SHANGHAI = ZoneInfo("Asia/Shanghai")
SCHEMA = "v4.a_auction_final.v1"
READY = "AUCTION_FINAL_COMMITTED"
BLIND = "AUCTION_BLIND_FAIL_CLOSED"
FLAGS = dict(RESEARCH_ONLY=True, production_allowed=False, buy_gate_updated=False, orders_sent=False)
ENDPOINTS = ("TDX", "FUTU")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
# Partition the accepted stock/fund families documented in contracts.a_share_code.
_A_EXCHANGE = {
    "00": "SZ", "30": "SZ", "15": "SZ", "16": "SZ", "18": "SZ",
    "60": "SH", "68": "SH", "51": "SH", "52": "SH", "56": "SH", "58": "SH",
    "43": "BJ", "83": "BJ", "87": "BJ", "88": "BJ", "92": "BJ",
}


def _epoch_ns(value):
    elapsed = value - _EPOCH
    return ((elapsed.days * 86400 + elapsed.seconds) * 1_000_000_000
            + elapsed.microseconds * 1_000)


def _datetime_ceil_ns(nanos):
    seconds, remainder = divmod(nanos, 1_000_000_000)
    instant = _EPOCH + timedelta(seconds=seconds, microseconds=(remainder + 999) // 1_000)
    return instant.astimezone(SHANGHAI)


def _wall_now():
    return _datetime_ceil_ns(time_ns())


def _clock(value):
    if isinstance(value, str):
        canonical = re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.(\d+))?(?:Z|[+-]\d{2}:\d{2})", value)
        if canonical is None:
            raise ValueError("AUCTION_CLOCK_FORMAT_INVALID")
        if any(digit != "0" for digit in (canonical[1] or "")[6:]):
            raise ValueError("AUCTION_CLOCK_SUBMICROSECOND_UNSUPPORTED")
    timestamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(timestamp, datetime) or timestamp.utcoffset() is None:
        raise ValueError("AUCTION_CLOCK_OFFSET_REQUIRED")
    return timestamp.astimezone(SHANGHAI)


def auction_clocks(trade_date):
    midnight = datetime.strptime(trade_date, "%Y%m%d").replace(tzinfo=SHANGHAI)
    if midnight.strftime("%Y%m%d") != trade_date:
        raise ValueError("AUCTION_TRADE_DATE_INVALID")
    edge = midnight.replace(hour=9, minute=25)
    return edge, edge.replace(second=18), edge.replace(second=30)


def _canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _write_once_locked(store, relative, data):
    try:
        store.read_bytes(relative, max_bytes=4 * 1024 * 1024)
    except FileNotFoundError:
        store.write_bytes(relative, _canonical(data) + b"\n")
        return True
    return False


def _write_new(store, relative, data):
    with store.kernel_lock(relative + ".lock", timeout=0.1):
        return _write_once_locked(store, relative, data)


def _publish_seal(store, relative, seal, clock, deadline):
    """Serialize the final rename, its observed completion and the sticky reject."""
    with store.kernel_lock(relative + ".lock", timeout=0.1):
        try:
            return _read_seal_locked(store, relative, deadline)[2]
        except FileNotFoundError:
            pass
        except ValueError:
            return None
        finished = _clock(clock())
        if finished <= deadline:
            _write_once_locked(store, relative, seal)
            raw = store.read_bytes(relative, max_bytes=64 * 1024)
            finished = _clock(clock())
        if finished > deadline:
            _write_once_locked(store, relative + ".late.json",
                               dict(status=BLIND, observed_at=finished.isoformat()))
            return None
        _write_once_locked(store, relative + ".observed.json",
                           dict(seal_sha256=sha256(raw).hexdigest(), observed_at=finished.isoformat()))
        checked = _clock(clock())
        if checked > deadline:
            _write_once_locked(store, relative + ".late.json", dict(status=BLIND, observed_at=checked.isoformat()))
            return None
        try:
            return _read_seal_locked(store, relative, deadline)[2]
        except ValueError:
            return None


def _read_stamped_ack(store, relative):
    """Bind the acknowledgement bytes to the kernel's atomic publication time."""
    max_bytes = 64 * 1024
    with store.parent(relative) as (parent, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > max_bytes:
                raise ValueError("AUCTION_ACK_KERNEL_IDENTITY_INVALID")
            raw = stream.read(max_bytes + 1)
            after = os.fstat(stream.fileno())
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mode,
                                     info.st_nlink, info.st_ctime_ns, info.st_mtime_ns)
            if len(raw) != before.st_size or identity(before) != identity(after) or identity(after) != identity(current):
                raise ValueError("AUCTION_ACK_KERNEL_IDENTITY_CHANGED")
    return raw, after.st_ctime_ns


def _read_seal_locked(store, relative, deadline):
    try:
        store.read_bytes(relative + ".late.json", max_bytes=64 * 1024)
    except FileNotFoundError:
        pass
    else:
        raise ValueError(f"{BLIND}:AUCTION_DURABLE_SEAL_AFTER_DEADLINE")
    raw = store.read_bytes(relative, max_bytes=64 * 1024)
    ack, committed_ns = _read_stamped_ack(store, relative + ".observed.json")
    observation = json.loads(ack)
    digest = sha256(raw).hexdigest()
    if not isinstance(observation, Mapping) or observation.get("seal_sha256") != digest:
        raise ValueError("AUCTION_SEAL_OBSERVATION_UNBOUND")
    finished = _clock(observation.get("observed_at"))
    if max(_epoch_ns(finished), committed_ns) > _epoch_ns(deadline):
        raise ValueError(f"{BLIND}:AUCTION_DURABLE_SEAL_AFTER_DEADLINE")
    if committed_ns < _epoch_ns(finished):
        raise ValueError("AUCTION_SEAL_KERNEL_CLOCK_BEFORE_OBSERVATION")
    return json.loads(raw), digest, _datetime_ceil_ns(committed_ns)


def _read_seal(store, relative, deadline):
    # Readers cannot observe the provisional positive between rename and the
    # writer's durable-visibility check. An interrupted writer leaves no proof.
    lock = relative + ".lock"
    store.read_bytes(lock, max_bytes=1)
    with store.kernel_lock(lock, timeout=0.1):
        return _read_seal_locked(store, relative, deadline)


def _scope(candidate, trade_date):
    codes = tuple(candidate.codes)
    if (candidate.trade_date != trade_date or not codes or len(codes) > 400 or len(set(codes)) != len(codes)
            or any(re.fullmatch(r"A\.\d{6}", code) is None for code in codes)
            or re.fullmatch(r"[a-f0-9]{64}", candidate.current_sha256) is None
            or not isinstance(candidate.run_id, str) or not candidate.run_id):
        raise ValueError("AUCTION_CANDIDATE_UNBOUND")
    return dict(trade_date=trade_date, market="A_SHARE", stage_id="STAGE_0925",
                candidate_current_sha256=candidate.current_sha256, candidate_run_id=candidate.run_id,
                requested_codes=list(codes))


def _receipt_relative(trade_date):
    auction_clocks(trade_date)
    return f"final_opening/{trade_date}/STAGE_0925/receipt.json"


def _validate_batch(batch, scope, edge, available):
    if (not isinstance(batch, Mapping) or batch.get("trade_date") != scope["trade_date"]
            or batch.get("market") != "A_SHARE" or batch.get("provider") not in ENDPOINTS
            or not isinstance(batch.get("source_authority"), str) or not batch["source_authority"].strip()
            or not isinstance(batch.get("provider_batch_id"), str) or not batch["provider_batch_id"].strip()
            or not isinstance(batch.get("rows"), list)):
        raise ValueError("AUCTION_FINAL_PROVIDER_BINDING_INVALID")
    seen = set()
    for row in batch["rows"]:
        if (not isinstance(row, Mapping) or row.get("code") not in scope["requested_codes"]
                or row["code"] in seen or row.get("trade_date") != scope["trade_date"]
                or row.get("market", "A_SHARE") != "A_SHARE"
                or row.get("is_final_auction_match") is not True
                or _clock(row.get("market_event_time")) != edge
                or not edge <= _clock(row.get("data_available_at")) <= available):
            raise ValueError("AUCTION_FINAL_ROW_IDENTITY_OR_CLOCK_INVALID")
        ts_code = row.get("ts_code")
        code = row["code"][2:]
        exchange = _A_EXCHANGE.get(code[:2])
        if (exchange is None or canonical_a_share_code(code) != row["code"]
                or ts_code != f"{code}.{exchange}"):
            raise ValueError("AUCTION_FINAL_TS_CODE_UNBOUND")
        available_at = _clock(row.get("data_available_at"))
        if not edge <= _clock(row.get("snapshot_ts_bjt")) <= available_at:
            raise ValueError("AUCTION_FINAL_SNAPSHOT_CLOCK_INVALID")
        for field in ("auction_price_0925", "preclose", "auction_volume_shares", "auction_amount_rmb"):
            value = row.get(field)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"AUCTION_FINAL_MATCH_VALUE_INVALID:{field}")
        gap = row.get("auction_open_gap_pct")
        if type(gap) not in (int, float) or not math.isfinite(gap):
            raise ValueError("AUCTION_FINAL_MATCH_GAP_INVALID")
        actual = Decimal(str(row["auction_price_0925"]))
        previous = Decimal(str(row["preclose"]))
        if abs(100 * (actual / previous - 1) - Decimal(str(gap))) > Decimal(".00000001"):
            raise ValueError("AUCTION_FINAL_MATCH_GAP_INVALID")
        seen.add(row["code"])
    if seen != set(scope["requested_codes"]):
        raise ValueError("AUCTION_FINAL_BATCH_INCOMPLETE")


def read_final_auction(root, candidate):
    """Validate exact scope and payload bytes; the caller supplies its observation clock."""
    trade_date = candidate.trade_date
    scope = _scope(candidate, trade_date)
    edge, deadline, hub_deadline = auction_clocks(trade_date)
    relative = _receipt_relative(trade_date)
    store = SafeRoot(Path(root))
    try:
        relative += ".late.json"
        raw = store.read_bytes(relative, max_bytes=64 * 1024)
    except FileNotFoundError:
        relative = _receipt_relative(trade_date)
        raw = store.read_bytes(relative, max_bytes=4 * 1024 * 1024)
    record = json.loads(raw)
    if (not isinstance(record, Mapping) or record.get("schema") != SCHEMA
            or any(record.get(key) != value for key, value in scope.items())
            or any(record.get(key) is not value for key, value in FLAGS.items())
            or _clock(record.get("market_event_time")) != edge
            or _clock(record.get("v4_deadline_at")) != deadline
            or _clock(record.get("hub_deadline_at")) != hub_deadline):
        raise ValueError("AUCTION_FINAL_RECEIPT_BINDING_INVALID")
    available = _clock(record.get("data_available_at"))
    if record.get("status") == READY:
        if not edge <= available <= deadline:
            raise ValueError("AUCTION_FINAL_DEADLINE_MISSED")
        batch = record.get("batch")
        digest = sha256(_canonical(batch)).hexdigest()
        if record.get("batch_sha256") != digest or record.get("batch_id") != digest:
            raise ValueError("AUCTION_FINAL_BATCH_SHA_MISMATCH")
        received = _clock(record.get("owner_received_at"))
        if not edge <= received <= available:
            raise ValueError("AUCTION_OWNER_RECEIVE_CLOCK_INVALID")
        _validate_batch(batch, scope, edge, received)
        seal, _, finished = _read_seal(store, relative + ".seal.json", deadline)
        if (not isinstance(seal, Mapping) or seal.get("batch_sha256") != digest
                or seal.get("owner_receipt_sha256") != sha256(raw).hexdigest()
                or not available <= finished <= deadline):
            raise ValueError("AUCTION_OWNER_DURABLE_COMMIT_UNBOUND")
    elif (record.get("status") != BLIND or available < edge
          or any(key in record for key in ("batch", "batch_id", "batch_sha256"))):
        raise ValueError("AUCTION_BLIND_RECEIPT_INVALID")
    checked = dict(record, receipt_path=str(Path(root) / relative), receipt_sha256=sha256(raw).hexdigest())
    if record["status"] == READY:
        checked["owner_committed_at"] = finished.isoformat()
    return checked


def precapture_final_a_opening(config, trade_date, *, sleep, now=None, providers=None):
    """Publish the sole dated admission, using authenticated adapters supplied by the owner.

    Unverified market-snapshot and historical adapters are deliberately absent
    from the provider list. No network acquisition runs with today's unbound
    provider configuration. A future adapter must implement final_auction_batch
    and honor the absolute deadline supplied by this existing owner.
    """
    from stage_center.candidate_input import read_candidate_input

    clock = now or _wall_now
    edge, deadline, hub_deadline = auction_clocks(trade_date)
    entered = _clock(clock())
    if (edge.weekday() >= 5 or entered.date() != edge.date() or entered < edge.replace(minute=24)
            or any(config.get("safety", {}).get(key) is not False
                   for key in ("production_allowed", "buy_gate_updated", "orders_sent"))):
        return dict(status=BLIND, reason="AUCTION_DATE_WINDOW_OR_SAFETY_INVALID", write_performed=False, **FLAGS)
    root = Path(config["a_auction_root"]).expanduser().resolve()
    candidates = Path(config["candidate_acquisition_root"])
    candidate = read_candidate_input(candidates, trade_date)
    scope = _scope(candidate, trade_date)
    relative = _receipt_relative(trade_date)
    store = SafeRoot(root)
    try:
        existing = read_final_auction(root, candidate)
    except FileNotFoundError:
        pass
    else:
        return dict(existing, write_performed=False)
    delay = (edge - _clock(clock())).total_seconds()
    if delay > 0:
        sleep(delay)
    errors = []
    batch = None
    for name, adapter in (providers or ()):
        try:
            if _clock(clock()) >= deadline:
                break
            if name not in ENDPOINTS:
                raise ValueError("AUCTION_FINAL_PROVIDER_NOT_RECOGNIZED")
            proposal = adapter.final_auction_batch(tuple(candidate.codes), trade_date=trade_date,
                                                    market_event_time=edge, deadline=deadline)
            received = _clock(clock())
            if received > deadline or proposal.get("provider") != name:
                raise ValueError("AUCTION_FINAL_PROVIDER_LATE_OR_MISMATCHED")
            _validate_batch(proposal, scope, edge, received)
        except (ArithmeticError, AttributeError, OSError, TypeError, ValueError) as error:
            errors.append(f"{name}:{type(error).__name__}:{error}")
        else:
            batch = proposal
            break
    read_candidate_input(candidates, trade_date, expected_current_sha256=candidate.current_sha256)
    available = _clock(clock())
    record = dict(schema=SCHEMA, market_event_time=edge.isoformat(), v4_deadline_at=deadline.isoformat(),
                  hub_deadline_at=hub_deadline.isoformat(), data_available_at=available.isoformat(),
                  **scope, **FLAGS)
    if batch is not None and edge <= available <= deadline:
        digest = sha256(_canonical(batch)).hexdigest()
        record.update(status=READY, batch_id=digest, batch_sha256=digest, batch=batch,
                      owner_received_at=received.isoformat(), provider_errors=errors)
    else:
        reason = "BLOCKED_AUTHENTIC_PROVIDER" if not providers or any("BLOCKED_AUTHENTIC_PROVIDER" in e for e in errors) else (
            "AUCTION_FINAL_DEADLINE_MISSED" if available > deadline else "AUCTION_FINAL_PROVIDER_EXHAUSTED")
        record.update(status=BLIND, reason=reason, provider_errors=errors)
    if available < edge:
        raise ValueError("AUCTION_REAL_CLOCK_BEFORE_EDGE")
    if not _write_new(store, relative, record):
        return dict(read_final_auction(root, candidate), write_performed=False)
    if record["status"] == READY:
        seal = dict(batch_sha256=record["batch_sha256"],
                    owner_receipt_sha256=sha256(_canonical(record) + b"\n").hexdigest())
        finished = _publish_seal(store, relative + ".seal.json", seal, clock, deadline)
        if finished is None:
            late = dict(schema=SCHEMA, market_event_time=edge.isoformat(), v4_deadline_at=deadline.isoformat(),
                        hub_deadline_at=hub_deadline.isoformat(), data_available_at=_clock(clock()).isoformat(),
                        status=BLIND, reason="AUCTION_FINAL_DURABLE_COMMIT_AFTER_DEADLINE", **scope, **FLAGS)
            _write_new(store, relative + ".late.json", late)
    final = read_final_auction(root, candidate)
    return dict(final, write_performed=True, attempt_evidence=final["receipt_path"])


def _stage_relative(trade_date):
    auction_clocks(trade_date)
    return f"final_opening/{trade_date}/STAGE_0925/stage_observation.json"


def _read_stage_observation(root, candidate):
    """Check the dated Stage observation and independently verify its owner."""
    scope = _scope(candidate, candidate.trade_date)
    edge, deadline, _ = auction_clocks(candidate.trade_date)
    relative = _stage_relative(candidate.trade_date)
    raw = SafeRoot(Path(root)).read_bytes(relative, max_bytes=64 * 1024)
    observation = json.loads(raw)
    if (not isinstance(observation, Mapping) or observation.get("schema") != SCHEMA
            or any(observation.get(key) != value for key, value in scope.items())
            or any(observation.get(key) is not value for key, value in FLAGS.items())):
        raise ValueError("AUCTION_STAGE_ADMISSION_UNBOUND")
    observed = _clock(observation.get("observed_at"))
    if observed < edge:
        raise ValueError("AUCTION_STAGE_OBSERVATION_BEFORE_EDGE")
    owner = None
    if observation.get("status") == READY:
        owner = read_final_auction(root, candidate)
        if (owner["status"] != READY or not _clock(owner["owner_committed_at"]) <= observed <= deadline
                or observation.get("owner_receipt_sha256") != owner["receipt_sha256"]
                or observation.get("batch_id") != owner["batch_id"]
                or observation.get("batch_sha256") != owner["batch_sha256"]):
            raise ValueError("AUCTION_STAGE_ADMISSION_IDENTITY_OR_CLOCK_INVALID")
    elif observation.get("status") != BLIND:
        raise ValueError("AUCTION_STAGE_ADMISSION_STATUS_INVALID")
    return dict(observation, stage_receipt_sha256=sha256(raw).hexdigest()), owner


def stage_admission(root, candidate):
    """Require a positive Stage observation durably visible before the V4 cutoff."""
    observation, owner = _read_stage_observation(root, candidate)
    if owner is not None:
        relative = _stage_relative(candidate.trade_date) + ".seal.json"
        _, deadline, _ = auction_clocks(candidate.trade_date)
        seal, digest, finished = _read_seal(SafeRoot(Path(root)), relative, deadline)
        if (not isinstance(seal, Mapping) or seal.get("stage_receipt_sha256") != observation["stage_receipt_sha256"]
                or seal.get("batch_sha256") != owner["batch_sha256"]
                or not _clock(observation["observed_at"]) <= finished <= deadline):
            raise ValueError("AUCTION_STAGE_COMMIT_VISIBILITY_UNBOUND")
        observation.update(v4_committed_at=finished.isoformat(), stage_seal_sha256=digest)
    return observation, owner


def collect_stage_final(root, plan, *, now=None, sleep=None):
    """Wait at most through V4's 09:25:18 boundary and persist the first A verdict."""
    from time import sleep as wall_sleep
    from stage_center.acquisition import SourceResult

    candidate = plan.candidate_input
    codes = tuple(plan.codes_for("A_SHARE"))
    clock = now or _wall_now
    pause = sleep or wall_sleep
    edge, deadline, _ = auction_clocks(plan.trade_date)
    root = None if root is None else Path(root).expanduser().resolve()

    def blocked(reason, *evidence):
        return SourceResult("a_share_final_auction", "CANNOT_CONFIRM", requested_rows=len(codes),
                            missing_symbols=codes, cannot_confirm=(BLIND, reason), source_evidence=tuple(evidence))

    if root is None or codes != tuple(candidate.codes):
        return blocked("AUCTION_STAGE_ROOT_OR_SCOPE_UNBOUND")
    entered = observed = _clock(clock())
    if observed.date() != edge.date() or observed < edge:
        return blocked("AUCTION_STAGE_WRONG_DATE_OR_BEFORE_EDGE")
    try:
        try:
            observation, owner = stage_admission(root, candidate)
        except FileNotFoundError:
            owner = None
            reason = "AUCTION_FINAL_STAGE_DEADLINE_MISSED"
            wait_started = monotonic()
            while observed <= deadline and monotonic() - wait_started <= (deadline - edge).total_seconds():
                try:
                    owner = read_final_auction(root, candidate)
                except FileNotFoundError:
                    if observed >= deadline:
                        break
                    delay = min(0.1, (deadline - observed).total_seconds())
                    pause(delay)
                    observed = _clock(clock())
                    continue
                except (OSError, TypeError, ValueError) as error:
                    reason = str(error)
                observed = _clock(clock())
                break
            if owner is not None and owner["status"] == BLIND:
                reason = str(owner["reason"])
            observation = dict(schema=SCHEMA, observed_at=observed.isoformat(),
                               **_scope(candidate, plan.trade_date), **FLAGS)
            if (owner is not None and owner["status"] == READY
                    and _clock(owner["owner_committed_at"]) <= observed <= deadline):
                observation.update(status=READY, owner_receipt_sha256=owner["receipt_sha256"],
                                   batch_id=owner["batch_id"], batch_sha256=owner["batch_sha256"])
            else:
                observation.update(status=BLIND, reason=reason)
            store = SafeRoot(root)
            relative = _stage_relative(plan.trade_date)
            _write_new(store, relative, observation)
            pending, pending_owner = _read_stage_observation(root, candidate)
            if pending_owner is not None:
                seal = dict(stage_receipt_sha256=pending["stage_receipt_sha256"],
                            batch_sha256=pending_owner["batch_sha256"])
                if _publish_seal(store, relative + ".seal.json", seal, clock, deadline) is None:
                    return blocked("AUCTION_STAGE_DURABLE_COMMIT_AFTER_DEADLINE")
            observation, owner = stage_admission(root, candidate)
    except (OSError, TypeError, ValueError) as error:
        return blocked(str(error))
    evidence = (f"a_auction_final_schema={SCHEMA}",
                f"a_auction_stage_receipt_sha256={observation['stage_receipt_sha256']}")
    if owner is None:
        return blocked(str(observation["reason"]), *evidence)
    if entered > deadline:
        return blocked("AUCTION_STAGE_NEW_RUN_AFTER_DEADLINE", *evidence)
    return SourceResult("a_share_final_auction", "READY", rows=_stage_rows(owner, edge), requested_rows=len(codes),
                        source_evidence=(*evidence, f"a_auction_batch_sha256={owner['batch_sha256']}"))


def _stage_rows(owner, edge):
    from stage_center.raw_store import RAW_FIELDS

    when = edge.strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for index, row in enumerate(owner["batch"]["rows"], start=1):
        raw_fields = {field: row.get(field, "") for field in RAW_FIELDS}
        projected = dict(row, **raw_fields, auction_final_batch_id=owner["batch_id"])
        projected.update(batch_index=index, name=row.get("name") or row["code"], update_time=when,
                         window_start=when, window_end=when, temporal_cutoff_safe=True,
                         bar_count=1, is_open_call_auction_match=True,
                         last_price=row["auction_price_0925"], prev_close_price=row["preclose"],
                         turnover=row["auction_amount_rmb"], volume=row["auction_volume_shares"])
        rows.append(projected)
    return tuple(rows)


def evidence_matches_admission(root, candidate, source_evidence, *, raw_rows=None):
    """Recheck the immutable source before allowing Stage same-date raw reuse."""
    if root is None:
        return False
    try:
        observation, owner = stage_admission(root, candidate)
    except (OSError, TypeError, ValueError):
        return False
    if (owner is None or f"a_auction_final_schema={SCHEMA}" not in source_evidence
            or f"a_auction_stage_receipt_sha256={observation['stage_receipt_sha256']}" not in source_evidence
            or f"a_auction_batch_sha256={owner['batch_sha256']}" not in source_evidence):
        return False
    if raw_rows is not None:
        from stage_center.raw_store import RAW_FIELDS

        edge, _, _ = auction_clocks(candidate.trade_date)
        expected = tuple({key: row[key] for key in RAW_FIELDS} for row in _stage_rows(owner, edge))
        return expected == tuple(raw_rows)
    return True


def read_hub_auction_admission(root, candidate, observed_at):
    """Candidate Hub bridge. The caller must supply its actual read-completion clock."""
    try:
        observation, owner = stage_admission(root, candidate)
    except (FileNotFoundError, TimeoutError) as error:
        raise ValueError(BLIND) from error
    _, _, hub_deadline = auction_clocks(candidate.trade_date)
    consumed = _clock(observed_at())
    if (owner is None or not _clock(observation["v4_committed_at"]) <= consumed <= hub_deadline):
        raise ValueError(BLIND)
    return dict(trade_date=candidate.trade_date, market="A_SHARE", status=READY,
                market_event_time=owner["market_event_time"], data_available_at=owner["data_available_at"],
                batch_id=owner["batch_id"], batch_sha256=owner["batch_sha256"],
                owner_receipt_sha256=owner["receipt_sha256"],
                stage_receipt_sha256=observation["stage_receipt_sha256"],
                stage_seal_sha256=observation["stage_seal_sha256"], v4_committed_at=observation["v4_committed_at"],
                hub_observed_at=consumed.isoformat(), rows=owner["batch"]["rows"], **FLAGS)

class FinalQuoteAdapter:
    """Keep the original quote proof. Ordinary price snapshots cannot certify a match."""

    def __init__(self, name, client, clock):
        self.name, self.client, self.clock = name, client, clock
        self.unavailable = None

    def final_auction_batch(self, codes, *, trade_date, market_event_time, deadline):
        if self.unavailable:
            raise ValueError(self.unavailable)
        edge = market_event_time
        cutoff = min(deadline, edge + timedelta(seconds=5)) if self.name == "TDX" else deadline
        if not 1 <= len(codes) <= 400 or edge.weekday() >= 5:
            raise ValueError("AUCTION_SCOPE_OR_CALENDAR")
        rows, batch_ids = [], set()
        for start in range(0, len(codes), 200):
            chunk = codes[start:start+200]
            if not edge <= self.clock() < cutoff:
                raise ValueError("AUCTION_WINDOW_EXPIRED")
            try:
                response = self.client.snapshot(chunk, trade_date=trade_date, stage_id="STAGE_0925",
                                                cutoff_at=cutoff.isoformat())
            except Exception as exc:
                raise ValueError("QUOTE_UNAVAILABLE:" + type(exc).__name__) from exc
            observed = self.clock()
            authority = {"TDX": "PYTDX_HQ_READ_ONLY_QUOTES", "FUTU": "FUTU_OPEND_READ_ONLY_SNAPSHOT"}[self.name]
            if (observed > cutoff or response.get("source") != authority or response.get("rejected_rows")
                    or len(response.get("raw_rows", ())) != len(chunk)):
                raise ValueError("AUCTION_INCOMPLETE_OR_LATE")
            for raw in response["raw_rows"]:
                if (not isinstance(raw, Mapping) or raw.get("is_final_auction_match") is not True
                        or raw.get("is_virtual") is not False or raw.get("trade_date") != trade_date
                        or _clock(raw.get("market_event_time")) != edge
                        or not isinstance(raw.get("provider_batch_id"), str) or not raw["provider_batch_id"].strip()):
                    raise ValueError("BLOCKED_AUTHENTIC_PROVIDER")
                ts = str(raw.get("ts_code", ""))
                symbol, _, venue = ts.partition(".")
                code = "A." + symbol
                expected = symbol if self.name == "TDX" else venue + "." + symbol
                if code not in chunk or raw.get("code") != expected or venue != _A_EXCHANGE.get(symbol[:2]):
                    raise ValueError("AUCTION_PROVIDER_CODE_MISMATCH")
                batch_ids.add(raw["provider_batch_id"])
                row = {key: raw.get(key) for key in ("ts_code", "market_event_time", "trade_date",
                       "is_final_auction_match", "auction_price_0925", "auction_volume_shares",
                       "auction_amount_rmb", "preclose", "auction_open_gap_pct", "snapshot_ts_bjt")}
                rows.append(dict(row, code=code, data_available_at=observed.isoformat()))
        if len(batch_ids) != 1:
            raise ValueError("AUCTION_BATCH_SPLIT")
        return dict(rows=rows, provider=self.name, provider_batch_id=batch_ids.pop(), market="A_SHARE",
                    source_authority=authority, trade_date=trade_date)


@contextmanager
def opening_providers(trade_date):
    from infrastructure.stage_quote_provider import TdxOpeningQuoteProvider
    from infrastructure.futu_quote_provider import FutuQuoteProvider
    edge, deadline, _ = auction_clocks(trade_date)
    if edge.weekday() >= 5 or not edge - timedelta(minutes=1) <= _wall_now() < deadline:
        yield ()
        return
    adapters = []
    try:
        for name, factory in (("TDX", TdxOpeningQuoteProvider), ("FUTU", FutuQuoteProvider)):
            if _wall_now() >= deadline:
                break
            try:
                adapter = FinalQuoteAdapter(name, factory(), _wall_now)
            except Exception:
                continue
            adapters.append((name, adapter))
            try:
                adapter.client.prepare()
            except Exception as exc:
                adapter.unavailable = "PREPARE_FAILED:" + type(exc).__name__
        yield tuple(adapters)
    finally:
        for _, adapter in reversed(adapters):
            try:
                adapter.client.close()
            except Exception:
                import logging
                logging.getLogger(__name__).exception("FINAL_QUOTE_CLOSE_FAILED")
