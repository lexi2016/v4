"""ACT-119 design-only D2A forward interface.

Use research.qgqm_act119.* from the repository. For standalone use place the
exact ACT-117 qgqm_v1_d2a_radar.py beside this file. No market-file loader or
real forward activation is provided. On-disk source reads verify identities.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import NamedTuple
from weakref import WeakKeyDictionary
import json
import re

try:
    from research.qgqm_act117 import qgqm_v1_d2a_radar as v1
except ModuleNotFoundError as exc:
    if exc.name not in {"research", "research.qgqm_act117"}:
        raise
    import qgqm_v1_d2a_radar as v1


ACT117_SHA256 = "a07126f5c98a4f7046f1b66fbbdef8020b5290819a9e123901356f1b693571dd"
if v1.implementation_digest() != ACT117_SHA256:
    raise ValueError("ACT117_FROZEN_SOURCE_MISMATCH")

SOURCE = Path(__file__).resolve(strict=True)
SOURCE_SHA256 = sha256(SOURCE.read_bytes()).hexdigest()
SCHEMA_VERSION = "QGQM_V1_1_D2A_FORWARD_RADAR_1"
SIGNED_DATA_DOMAIN = v1.SIGNED_DATA_DOMAIN
SYNTHETIC = "SYNTHETIC"
AUTHORIZED_FORWARD = "AUTHORIZED_BOOTSTRAP_AND_FORWARD_V1_1"
DATA_DOMAINS = (*v1.DATA_DOMAINS, AUTHORIZED_FORWARD)
BOOTSTRAP_HISTORY = "BOOTSTRAP_HISTORY"
FORWARD_OBSERVATION = "FORWARD_OBSERVATION"
WARMUP_INSUFFICIENT = "WARMUP_INSUFFICIENT"
BOOTSTRAP_SESSIONS = 272
COOLDOWN_INITIALIZATION_SESSIONS = 10
FIRST_POSSIBLE_REAL_T0 = date(2026, 12, 4)
T0 = None
GOVERNANCE = {
    "RESEARCH_ONLY": True,
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
    "runtime_allowed": False,
    "bootstrap_allowed": False,
    "forward_observation_allowed": False,
    "T0": T0,
}
COLUMN_WHITELIST = ("security_id", "trade_date", "open", "high", "low", "close", "volume", "amount", "adj_factor")
COLUMN_WHITELIST_SHA256 = v1.content_hash(COLUMN_WHITELIST)
VOLUME_UNIT = "股"
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")
LEDGER_FORBIDDEN = (
    "sealed_historical_eval_bytes", "minute_read", "post_2023_unapproved_dynamic_attachment_bytes"
)


def implementation_digest():
    """Verify the bytes of this source file only."""
    if sha256(SOURCE.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise ValueError("IMPLEMENTATION_SOURCE_CHANGED_AFTER_LOAD")
    return SOURCE_SHA256


def _object(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("DUPLICATE_JSON_KEY")
    return result


class _NumberToken(str):
    """Retain numeric lexemes until all input rows pass their metadata fence."""


def _json(raw, *, tokens=False):
    kwargs = {"object_pairs_hook": _object}
    if tokens:
        kwargs.update(parse_int=_NumberToken, parse_float=_NumberToken, parse_constant=_NumberToken)
    return json.loads(raw, **kwargs)


def _authenticated_bytes(raw, digest, message):
    if not isinstance(raw, bytes) or sha256(raw).hexdigest() != v1._digest(digest):
        raise ValueError(message)


def _session_list(calendar):
    sessions = tuple(calendar)
    parsed = tuple(map(v1._session_date, sessions))
    if not parsed or any(a >= b for a, b in zip(parsed, parsed[1:])):
        raise ValueError("STRICTLY_INCREASING_EXCHANGE_SESSIONS_REQUIRED")
    return sessions


def _security_list(ids):
    roster = tuple(ids)
    if (not roster or not all(isinstance(s, str) and IDENTIFIER.fullmatch(s) for s in roster)
            or tuple(sorted(set(roster))) != roster):
        raise ValueError("SORTED_UNIQUE_SECURITY_UNIVERSE_REQUIRED")
    return roster


@dataclass(frozen=True, slots=True, weakref_slot=True, eq=False)
class _Scope:
    domain: str
    authorization_id: str
    authenticated_manifest_sha256: str
    calendar: tuple
    ids: tuple
    first: int
    t0: int
    last: int
    synthetic_session_digests: tuple


_ISSUED_SCOPES = WeakKeyDictionary()


def _scope_identity(scope):
    return (scope.domain, scope.authorization_id, scope.authenticated_manifest_sha256,
            scope.calendar, scope.ids, scope.first, scope.t0, scope.last, scope.synthetic_session_digests)


def _validate_authorization(raw, digest, calendar, ids):
    """Validate contract metadata only. A transport digest is not an activation signature."""
    _authenticated_bytes(raw, digest, "AUTHORIZATION_MANIFEST_SHA_MISMATCH")
    spec = _json(raw)
    keys = {"domain", "authorization_id", "trading_calendar_sha256", "security_roster_sha256",
            "column_whitelist_sha256", "volume_unit", "t0", "date_upper"}
    if not isinstance(spec, dict) or not keys <= spec.keys():
        raise ValueError("AUTHORIZATION_FIELDS_REQUIRED")
    domain, identifier = spec["domain"], spec["authorization_id"]
    if domain not in (AUTHORIZED_FORWARD, SYNTHETIC):
        raise ValueError("FORWARD_AUTHORIZATION_DOMAIN_REQUIRED")
    expected = keys | ({"synthetic_session_digests"} if domain == SYNTHETIC else set())
    if set(spec) != expected:
        raise ValueError("UNEXPECTED_AUTHORIZATION_FIELDS")
    if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
        raise ValueError("AUTHORIZATION_ID_REQUIRED")
    calendar, ids = _session_list(calendar), _security_list(ids)
    if spec["trading_calendar_sha256"] != v1.content_hash(calendar):
        raise ValueError("SIGNED_CALENDAR_SHA_MISMATCH")
    if spec["security_roster_sha256"] != v1.content_hash(ids):
        raise ValueError("SIGNED_ROSTER_SHA_MISMATCH")
    if spec["column_whitelist_sha256"] != COLUMN_WHITELIST_SHA256:
        raise ValueError("COLUMN_WHITELIST_SHA_MISMATCH")
    if spec["volume_unit"] != VOLUME_UNIT:
        raise ValueError("VOLUME_MUST_BE_SHARES")
    t0_day, upper_day = map(v1._session_date, (spec["t0"], spec["date_upper"]))
    if domain == AUTHORIZED_FORWARD and t0_day < FIRST_POSSIBLE_REAL_T0:
        raise ValueError("FORWARD_T0_PRECEDES_APPROVED_EARLIEST_DATE")
    if spec["t0"] not in calendar or spec["date_upper"] not in calendar or upper_day <= t0_day:
        raise ValueError("FORWARD_DATE_BOUNDS_MUST_BE_EXCHANGE_SESSIONS")
    t0, last = calendar.index(spec["t0"]), calendar.index(spec["date_upper"])
    if t0 < BOOTSTRAP_SESSIONS:
        raise ValueError(WARMUP_INSUFFICIENT)
    first = t0 - BOOTSTRAP_SESSIONS
    return spec, calendar, ids, first, t0, last


def authorize_forward(raw, expected_sha, calendar, ids):
    """Bind a synthetic preview; fail closed for all real authorizations in ACT-119.

    The real contract may be validated, but lacks a trusted released signer and
    ACT-120 activation. This entry point accepts no caller-provided unlock.
    """
    spec, cal, roster, first, t0, last = _validate_authorization(raw, expected_sha, calendar, ids)
    if spec["domain"] == AUTHORIZED_FORWARD:
        raise PermissionError("P0_03_OPEN_REAL_FORWARD_HELD_T0_NULL")
    declared = spec["synthetic_session_digests"]
    if not isinstance(declared, dict) or not set(declared) <= set(cal[first:last + 1]):
        raise ValueError("SYNTHETIC_SESSION_SCOPE_MISMATCH")
    scope = _Scope(SYNTHETIC, spec["authorization_id"], expected_sha, cal, roster, first, t0, last,
                   tuple(sorted((day, v1._digest(sha)) for day, sha in declared.items())))
    _ISSUED_SCOPES[scope] = _scope_identity(scope)
    return scope


def _scope_required(scope):
    if (type(scope) is not _Scope or scope.domain != SYNTHETIC
            or _ISSUED_SCOPES.get(scope) != _scope_identity(scope)):
        raise PermissionError("SYNTHETIC_PREVIEW_SCOPE_REQUIRED")


def session_domain(scope, trade_date):
    """Partition a signed session once, with T0 belonging only to observation."""
    _scope_required(scope)
    if trade_date not in scope.calendar[scope.first:scope.last + 1]:
        raise ValueError("SESSION_OUTSIDE_AUTHORIZED_BOUNDS")
    return BOOTSTRAP_HISTORY if trade_date < scope.calendar[scope.t0] else FORWARD_OBSERVATION


class MappedBar(NamedTuple):
    security_id: str
    trade_date: str
    opening: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    adj_factor: float
    trusted_hfq: bool
    verified_open: bool
    source_hash_verified: bool

    def as_act117_bar(self):
        return v1.Bar(self.opening, self.high, self.low, self.close, self.volume, self.amount,
                      self.trusted_hfq, self.opening if self.verified_open else v1.NAN)


def _row_metadata(row, day, roster):
    if not isinstance(row, dict) or tuple(sorted(row)) != tuple(sorted(COLUMN_WHITELIST)):
        raise ValueError("EXACT_NINE_COLUMN_WHITELIST_REQUIRED")
    _row_identity(row, day, roster)


def _row_identity(row, day, roster):
    if type(row["trade_date"]) is not str or row["trade_date"] != day:
        raise ValueError("PAYLOAD_TRADE_DATE_MISMATCH")
    if type(row["security_id"]) is not str or row["security_id"] not in roster:
        raise ValueError("PAYLOAD_SECURITY_OUTSIDE_AUTHORIZATION")


def _number(value):
    if value is None:
        return v1.NAN
    if type(value) not in (int, float, _NumberToken):
        raise ValueError("NUMERIC_COLUMN_TYPE_REQUIRED")
    if type(value) is _NumberToken and value in ("NaN", "Infinity", "-Infinity"):
        raise ValueError("NONSTANDARD_JSON_NUMERIC")
    value = float(value)
    return value if isfinite(value) else v1.NAN


def map_row(row, *, as_of_close, source_hash_verified):
    """Map the nine columns without default-true integrity or opening flags."""
    if type(source_hash_verified) is not bool:
        raise ValueError("EXPLICIT_SOURCE_VERIFICATION_REQUIRED")
    if not isinstance(row, dict) or set(row) != set(COLUMN_WHITELIST):
        raise ValueError("EXACT_NINE_COLUMN_WHITELIST_REQUIRED")
    day = v1._session_date(row["trade_date"])
    cutoff = v1._session_date(as_of_close)
    if type(row["security_id"]) is not str or not IDENTIFIER.fullmatch(row["security_id"]):
        raise ValueError("CANONICAL_SECURITY_ID_REQUIRED")
    opening, high, low, close, volume, amount, factor = map(_number, (row[k] for k in COLUMN_WHITELIST[2:]))
    verified_open = source_hash_verified and day <= cutoff and opening > 0
    trusted_hfq = (source_hash_verified and day <= cutoff and factor > 0 and opening > 0
                   and high >= low > 0 and close > 0 and volume >= 0 and amount >= 0)
    return MappedBar(row["security_id"], row["trade_date"], opening, high, low, close, volume, amount,
                     factor, trusted_hfq, verified_open, source_hash_verified)


@dataclass(frozen=True, slots=True, weakref_slot=True, eq=False)
class _Projection:
    scope_sha256: str
    daily: tuple
    provenance_sha256: str


@dataclass(frozen=True, slots=True, weakref_slot=True, eq=False)
class ForwardPreview:
    status: str
    as_of_close: str
    planned_entry_date: str
    rows: tuple
    byte_ledger: dict
    cache: _Projection
    day: object = None


_ISSUED_PROJECTIONS = WeakKeyDictionary()
_ISSUED_LABELS = WeakKeyDictionary()


def _issue_projection(scope, daily, entries):
    provenance = v1.content_hash((SOURCE_SHA256, scope.authenticated_manifest_sha256, entries))
    cache = _Projection(scope.authenticated_manifest_sha256, daily, provenance)
    _ISSUED_PROJECTIONS[cache] = (scope, daily, entries, provenance)
    return cache


def _require_projection(scope, cache):
    _scope_required(scope)
    record = _ISSUED_PROJECTIONS.get(cache) if type(cache) is _Projection else None
    if (record is None or record[0] is not scope or cache.scope_sha256 != scope.authenticated_manifest_sha256
            or cache.daily is not record[1] or cache.provenance_sha256 != record[3]):
        raise ValueError("ISSUED_PROJECTION_INTEGRITY_REQUIRED")
    return record[1:]


def _issue_label(scope, preview):
    daily, _entries, projection_sha = _require_projection(scope, preview.cache)
    if preview.rows and (not daily or daily[-1][0] != preview.as_of_close):
        raise ValueError("LABEL_PROJECTION_MUST_END_AT_AS_OF_CLOSE")
    rows_raw = v1.frozen_json(preview.rows)
    ledger_raw = v1.frozen_json(preview.byte_ledger)
    identity = (preview.status, preview.as_of_close, preview.planned_entry_date, projection_sha)
    provenance = v1.content_hash((SOURCE_SHA256, scope.authenticated_manifest_sha256, identity,
                                  sha256(rows_raw).hexdigest(), sha256(ledger_raw).hexdigest()))
    _ISSUED_LABELS[preview] = (scope, preview.cache, identity, rows_raw, ledger_raw, provenance)
    return preview


def _verified_label(scope, preview):
    record = _ISSUED_LABELS.get(preview) if type(preview) is ForwardPreview else None
    if record is None or record[0] is not scope or record[1] is not preview.cache:
        raise ValueError("ISSUED_LABEL_INTEGRITY_REQUIRED")
    daily, _entries, projection_sha = _require_projection(scope, preview.cache)
    identity = (preview.status, preview.as_of_close, preview.planned_entry_date, projection_sha)
    if (record[2] != identity or v1.frozen_json(preview.rows) != record[3]
            or v1.frozen_json(preview.byte_ledger) != record[4]):
        raise ValueError("ISSUED_LABEL_INTEGRITY_REQUIRED")
    if (preview.rows and (not daily or daily[-1][0] != preview.as_of_close)
            or daily and daily[-1][0] > preview.as_of_close):
        raise ValueError("LABEL_PROJECTION_MUST_END_AT_AS_OF_CLOSE")
    return _json(record[3]), record[5], projection_sha


@dataclass(frozen=True, slots=True)
class SyntheticProjectionResult:
    complete: bool
    cache: _Projection
    byte_ledger: dict


def _preview_ledger(consumed, cached_bootstrap):
    reason = ("SYNTHETIC_FIRST_OR_ADDITIONAL_BOOTSTRAP_READ" if consumed[BOOTSTRAP_HISTORY] else
              "EXACT_BOOTSTRAP_CACHE_REUSED" if cached_bootstrap else "BOOTSTRAP_NOT_READ")
    return {
        **dict.fromkeys(LEDGER_FORBIDDEN, 0),
        "bootstrap_warmup_bytes": 0,
        "forward_observation_bytes": 0,
        "bootstrap_read_reason": reason,
        "synthetic_bootstrap_decoded_bytes": consumed[BOOTSTRAP_HISTORY],
        "synthetic_forward_decoded_bytes": consumed[FORWARD_OBSERVATION],
        "counting_boundary": "Each admitted canonical payload byte once per simulated decode; synthetic bytes separate.",
    }


def _decode_session(scope, day, raw, cutoff, roster, consumed, digests):
    _authenticated_bytes(raw, digests.get(day), "SIGNED_DAILY_PAYLOAD_SHA_MISMATCH")
    consumed[session_domain(scope, day)] += len(raw)
    rows = _json(raw, tokens=True)
    if not isinstance(rows, list) or len(rows) != len(roster):
        raise ValueError("COMPLETE_DAILY_ROSTER_ACK_REQUIRED")
    for row in rows:
        _row_metadata(row, day, roster)
    present = {row["security_id"]: row for row in rows}
    if set(present) != roster:
        raise ValueError("DAILY_ROSTER_IDENTITY_MISMATCH")
    return tuple(map_row(present[code], as_of_close=cutoff, source_hash_verified=True)
                 for code in scope.ids)


def admit_synthetic_sessions(scope, as_of_close, payloads, *, cache=None):
    """Admit a contiguous synthetic prefix, including maturity-only sessions after freeze."""
    _scope_required(scope)
    session_domain(scope, as_of_close)
    if as_of_close < scope.calendar[scope.t0]:
        raise ValueError("AS_OF_PRECEDES_SYNTHETIC_T0")
    if cache is None:
        cache = _issue_projection(scope, (), ())
    prior_daily, prior_entries, _prior_sha = _require_projection(scope, cache)
    cal = scope.calendar
    required = cal[scope.first:cal.index(as_of_close) + 1]
    cached = tuple(date for date, _bars in prior_daily)
    if required[:len(cached)] != cached:
        raise ValueError("CACHE_MUST_BE_CAUSAL_CONTIGUOUS_PREFIX")
    payload_days = tuple(payloads)
    needed = required[len(cached):]
    if not set(payload_days) <= set(needed):
        raise ValueError("DUPLICATE_OR_FUTURE_SESSION_PAYLOAD")
    meter = Counter()
    if set(payload_days) != set(needed):
        return SyntheticProjectionResult(False, cache, _preview_ledger(meter, len(cached) >= BOOTSTRAP_SESSIONS))
    roster = set(scope.ids)
    digests = dict(scope.synthetic_session_digests)
    daily = (*prior_daily, *((day, _decode_session(scope, day, payloads[day], as_of_close, roster, meter, digests))
                             for day in needed))
    entries = (*prior_entries, *((day, digests[day]) for day in needed))
    committed = _issue_projection(scope, daily, entries) if needed else cache
    byte_ledger = _preview_ledger(meter, len(cached) >= BOOTSTRAP_SESSIONS)
    return SyntheticProjectionResult(True, committed, byte_ledger)


def preview_forward(scope, planned_entry_index, payloads, *, cache=None):
    """Preview only synthetic events through d-1; consume signed payloads once.

    A missing contiguous prefix leaves no daily rows. No prior label is reused.
    Explicit null values may represent suspended or otherwise missing securities
    in a signed day; an absent session never becomes a filled synthetic bar.
    """
    _scope_required(scope)
    d = planned_entry_index
    if type(d) is not int or not scope.t0 < d <= scope.last:
        raise ValueError("FORWARD_PLANNED_ENTRY_OUTSIDE_AUTHORIZATION")
    cal = scope.calendar
    as_of, planned = cal[d - 1], cal[d]
    projection = admit_synthetic_sessions(scope, as_of, payloads, cache=cache)
    committed, byte_ledger = projection.cache, projection.byte_ledger
    if not projection.complete:
        return _issue_label(scope, ForwardPreview(WARMUP_INSUFFICIENT, as_of, planned, (), byte_ledger, committed))
    daily = committed.daily
    local_calendar = cal[scope.first:d + 1]
    local_day = len(daily)
    # Replay only the bounded admitted window from pre-window empty state.
    # The final ten accepted-clock sessions initialize T0 without resetting
    # suppression within the admitted window or consulting earlier inputs.
    histories = tuple(v1.History((bars[i].as_act117_bar() for _day, bars in daily),
                                 0, local_day - 1)
                      for i in range(len(scope.ids)))
    result = v1.evaluate_index(local_calendar, local_day, scope.ids, histories, include_all_scores=True)
    if not result.scores:
        return _issue_label(scope, ForwardPreview(WARMUP_INSUFFICIENT, as_of, planned, (), byte_ledger,
                                                   committed, result))

    # Reuse ACT-117 row materialization while retaining explicit synthetic provenance.
    manifest = v1.frozen_json({"data_domain": SYNTHETIC, "market_values_available_through":
                               datetime.combine(date.fromisoformat(as_of), time(15), v1.CHINA).isoformat(),
                               "signed_parent_sha256": scope.authenticated_manifest_sha256, "source_revision": 1})
    rows = rows_at(local_calendar, local_day, scope.ids, histories, manifest_raw=manifest,
                   manifest_sha=sha256(manifest).hexdigest(), implementation_hash=implementation_digest(),
                   implementation_commit=None, run_id=scope.authorization_id,
                   created_at=datetime.combine(date.fromisoformat(as_of), time(15), v1.CHINA).isoformat(),
                   actual_decode_byte_ledger={"trusted_daily_numeric_bytes": 0,
                                             "historic_hfq_factor_json_bytes": 0,
                                             "post_2023_dynamic_feature_decoded_bytes": 0, "minute_read": 0})
    rows = tuple(row | {"preview_of_domain": AUTHORIZED_FORWARD, "evidence_status": "SYNTHETIC_ONLY",
                        "observation_partition": FORWARD_OBSERVATION, "T0": None,
                        "synthetic_T0": cal[scope.t0], "as_of_open_tradeability": "UNKNOWN",
                        "forward_byte_ledger": dict(byte_ledger)} for row in rows)
    return _issue_label(scope, ForwardPreview("SYNTHETIC_FORWARD_PREVIEW", as_of, planned, rows, byte_ledger,
                                               committed, result))


def rows_at(calendar, day, ids, histories, *, manifest_raw, manifest_sha, implementation_hash,
            implementation_commit, run_id, created_at, actual_decode_byte_ledger):
    """无市场文件读取；源码身份自验读取单列计数。"""
    if implementation_hash != implementation_digest():
        raise ValueError("IMPLEMENTATION_SOURCE_SHA_MISMATCH")
    rows = v1.rows_at(calendar, day, ids, histories, manifest_raw=manifest_raw, manifest_sha=manifest_sha,
                      implementation_hash=ACT117_SHA256, implementation_commit=implementation_commit,
                      run_id=run_id, created_at=created_at, actual_decode_byte_ledger=actual_decode_byte_ledger)
    return tuple(row | {"schema_version": SCHEMA_VERSION, "implementation_hash": implementation_hash,
                        "frozen_act117_implementation_hash": ACT117_SHA256} for row in rows)


def evaluate_index(calendar, day, ids, histories, *, include_all_scores=False):
    """Frozen in-memory evaluator for baseline and its signed historical regression."""
    return v1.evaluate_index(calendar, day, ids, histories, include_all_scores=include_all_scores)


def _deny(*_args, **_kwargs):
    raise PermissionError("RESEARCH_ONLY_RADAR_WRITE_DISABLED")


submit_order = update_buy_gate = write_production = _deny
