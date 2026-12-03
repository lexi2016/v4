"""ACT-121 V1.2 forward radar. No market loader, installed trust, or live T0.

The historical and synthetic evaluators retain the exact ACT-117 kernel. A
trusted ACT-122 release is needed before the real-domain bytes adapter admits
a payload. Bundled fixtures use only ephemeral keys and fabricated rows.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import NamedTuple
from weakref import WeakKeyDictionary

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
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
SCHEMA_VERSION = "QGQM_V1_2_D2A_FORWARD_RADAR_1"
SIGNED_DATA_DOMAIN = v1.SIGNED_DATA_DOMAIN
SYNTHETIC = "SYNTHETIC"
SYNTHETIC_PREVIEW_OF = "AUTHORIZED_BOOTSTRAP_AND_FORWARD_V1_1"
AUTHORIZED_FORWARD = "AUTHORIZED_BOOTSTRAP_AND_FORWARD_V1_2"
DATA_DOMAINS = (*v1.DATA_DOMAINS, AUTHORIZED_FORWARD)
BOOTSTRAP_HISTORY = "BOOTSTRAP_HISTORY"
FORWARD_OBSERVATION = "FORWARD_OBSERVATION"
WARMUP_INSUFFICIENT = "WARMUP_INSUFFICIENT"
BOOTSTRAP_SESSIONS = 272
COOLDOWN_INITIALIZATION_SESSIONS = 10
FIRST_POSSIBLE_REAL_T0 = date(2026, 12, 4)
PLANNED_ENTRY_TIME = time(9, 30)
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
    if type(scope) is _Scope:
        if scope.domain == SYNTHETIC and _ISSUED_SCOPES.get(scope) == _scope_identity(scope):
            return
    elif type(scope) is _RealScope:
        if _ISSUED_REAL_SCOPES.get(scope) == _real_scope_identity(scope):
            return
    raise PermissionError("ISSUED_FORWARD_SCOPE_REQUIRED")


def _synthetic_scope_required(scope):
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


def map_row(row, *, as_of_close, source_hash_verified, price_basis="VERIFIED_HFQ"):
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
    if price_basis == "RAW_WITH_ADJ_FACTOR_MULTIPLY":
        opening, high, low, close = _multiply_hfq(factor, opening, high, low, close)
    elif price_basis != "VERIFIED_HFQ":
        raise ValueError("EXPLICIT_VERIFIED_PRICE_BASIS_REQUIRED")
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
    issued_at: str | None = None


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


def _label_identity(scope, status, as_of, planned, projection_sha, issued_at):
    base = status, as_of, planned, projection_sha
    return (*base, issued_at) if scope.domain == AUTHORIZED_FORWARD else base


def _issue_label(scope, preview):
    daily, entries, projection_sha = _require_projection(scope, preview.cache)
    if scope.domain == AUTHORIZED_FORWARD:
        verify_label_issue_time(scope, preview.as_of_close, preview.planned_entry_date, preview.issued_at, entries)
    if preview.rows and (not daily or daily[-1][0] != preview.as_of_close):
        raise ValueError("LABEL_PROJECTION_MUST_END_AT_AS_OF_CLOSE")
    rows_raw = v1.frozen_json(preview.rows)
    ledger_raw = v1.frozen_json(preview.byte_ledger)
    identity = _label_identity(scope, preview.status, preview.as_of_close, preview.planned_entry_date,
                               projection_sha, preview.issued_at)
    provenance = v1.content_hash((SOURCE_SHA256, scope.authenticated_manifest_sha256, identity,
                                  sha256(rows_raw).hexdigest(), sha256(ledger_raw).hexdigest()))
    _ISSUED_LABELS[preview] = (scope, preview.cache, identity, rows_raw, ledger_raw, provenance)
    return preview


def _verified_label(scope, preview):
    record = _ISSUED_LABELS.get(preview) if type(preview) is ForwardPreview else None
    if record is None or record[0] is not scope or record[1] is not preview.cache:
        raise ValueError("ISSUED_LABEL_INTEGRITY_REQUIRED")
    daily, entries, projection_sha = _require_projection(scope, preview.cache)
    if scope.domain == AUTHORIZED_FORWARD:
        verify_label_issue_time(scope, preview.as_of_close, preview.planned_entry_date, preview.issued_at, entries)
    identity = _label_identity(scope, preview.status, preview.as_of_close, preview.planned_entry_date,
                               projection_sha, preview.issued_at)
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


def _decode_session(scope, day, raw, cutoff, roster, consumed, digests, price_basis="VERIFIED_HFQ"):
    _authenticated_bytes(raw, digests.get(day), "SIGNED_DAILY_PAYLOAD_SHA_MISMATCH")
    rows = _json(raw, tokens=True)
    if not isinstance(rows, list) or len(rows) != len(roster):
        raise ValueError("COMPLETE_DAILY_ROSTER_ACK_REQUIRED")
    for row in rows:
        _row_metadata(row, day, roster)
    present = {row["security_id"]: row for row in rows}
    if set(present) != roster:
        raise ValueError("DAILY_ROSTER_IDENTITY_MISMATCH")
    consumed[session_domain(scope, day)] += len(raw)
    return tuple(map_row(present[code], as_of_close=cutoff, source_hash_verified=True, price_basis=price_basis)
                 for code in scope.ids)


def admit_synthetic_sessions(scope, as_of_close, payloads, *, cache=None):
    """Admit a contiguous synthetic prefix, including maturity-only sessions after freeze."""
    _synthetic_scope_required(scope)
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
    _synthetic_scope_required(scope)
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
    rows = tuple(row | {"preview_of_domain": SYNTHETIC_PREVIEW_OF, "evidence_status": "SYNTHETIC_ONLY",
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


@dataclass(frozen=True, slots=True)
class ReleaseAuthorization:
    payload: bytes
    sha256: str
    signature: bytes


@dataclass(frozen=True, slots=True)
class SignedSession:
    payload: bytes
    sha256: str
    available_at: str
    signature: bytes


@dataclass(frozen=True, slots=True, weakref_slot=True, eq=False)
class _RealScope:
    domain: str
    authorization_id: str
    authenticated_manifest_sha256: str
    calendar: tuple
    ids: tuple
    first: int
    t0: int
    last: int
    effective_at: datetime
    price_basis: str
    data_source_sha256: str
    source_public_key: bytes
    release: ReleaseAuthorization


_ISSUED_REAL_SCOPES = WeakKeyDictionary()
_PRICE_BASES = {"VERIFIED_HFQ", "RAW_WITH_ADJ_FACTOR_MULTIPLY"}
_RELEASE_FIELDS = {
    "domain", "release_authorization_id", "approved_act_id", "signer_id", "source_module_sha256",
    "T0", "effective_at", "column_whitelist_sha256", "volume_unit", "trading_calendar_sha256",
    "security_roster_sha256", "data_source_sha256", "date_lower", "date_upper", "price_basis",
}


def _real_scope_identity(scope):
    return (scope.domain, scope.authorization_id, scope.authenticated_manifest_sha256, scope.calendar,
            scope.ids, scope.first, scope.t0, scope.last, scope.effective_at, scope.price_basis,
            scope.data_source_sha256, scope.source_public_key, scope.release.payload, scope.release.sha256, scope.release.signature)


def _verify_signature(public, signature, message):
    if type(public) is not bytes or len(public) != 32 or type(signature) is not bytes or len(signature) != 64:
        raise PermissionError("ED25519_PUBLIC_KEY_AND_SIGNATURE_REQUIRED")
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
    except InvalidSignature as exc:
        raise PermissionError("BAD_ED25519_SIGNATURE") from exc


def _timepoint(value):
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("TIMEZONE_AWARE_OBSERVATION_CLOCK_REQUIRED")
    return value


def _at_close(day):
    return datetime.combine(v1._session_date(day), time(15), v1.CHINA)


def _entry_open(day):
    return datetime.combine(v1._session_date(day), PLANNED_ENTRY_TIME, v1.CHINA)


def verify_label_issue_time(scope, as_of, planned, issued_at, entries, *, admitted_at=None):
    """Reject post-entry labels and source evidence unavailable at original issuance.

    Recovery uses the stored admission clock; source maturity can be observed
    later without changing the original label proof or counting a late label.
    """
    if type(issued_at) is not str:
        raise ValueError("REAL_LABEL_ISSUE_TIMESTAMP_REQUIRED")
    clock = v1._timestamp(issued_at)
    if as_of not in scope.calendar or planned not in scope.calendar:
        raise PermissionError("LABEL_SESSION_OUTSIDE_AUTHORIZED_CALENDAR")
    a = scope.calendar.index(as_of)
    if (a < scope.t0 or a + 1 > scope.last or scope.calendar[a + 1] != planned
            or not max(_at_close(as_of), scope.effective_at) <= clock < _entry_open(planned)):
        raise PermissionError("REAL_LABEL_MUST_BE_ISSUED_BEFORE_PLANNED_ENTRY")
    if admitted_at is not None and not clock <= _timepoint(admitted_at) < _entry_open(planned):
        raise PermissionError("REAL_LABEL_MUST_BE_ADMITTED_BEFORE_PLANNED_ENTRY")
    if any(v1._timestamp(entry[2]) > clock for entry in entries):
        raise PermissionError("SOURCE_NOT_AVAILABLE_AT_ORIGINAL_LABEL_ISSUANCE")
    return clock


def authorize_real_forward(release, calendar, ids, *, trusted_release_keys, source_public_key, now):
    """Verify a canonical ACT-122 authorization against operator-supplied public trust.

    Keys and observation clock are execution-side inputs, separate from the
    credential. This adapter stores no keys and opens no data source.
    """
    if type(release) is not ReleaseAuthorization:
        raise PermissionError("SIGNED_RELEASE_AUTHORIZATION_REQUIRED")
    _authenticated_bytes(release.payload, release.sha256, "RELEASE_AUTHORIZATION_SHA_MISMATCH")
    spec = _json(release.payload)
    if not isinstance(spec, dict) or set(spec) != _RELEASE_FIELDS or v1.frozen_json(spec) != release.payload:
        raise ValueError("EXACT_CANONICAL_RELEASE_FIELDS_REQUIRED")
    for name in ("release_authorization_id", "signer_id"):
        if type(spec[name]) is not str or not IDENTIFIER.fullmatch(spec[name]):
            raise ValueError("CANONICAL_RELEASE_IDENTITY_REQUIRED")
    # A key embedded in a credential or selected from the market payload is never trusted.
    _verify_signature(trusted_release_keys.get(spec["signer_id"]), release.signature, release.payload)
    if spec["domain"] != AUTHORIZED_FORWARD or spec["approved_act_id"] != "ACT-122":
        raise PermissionError("ACT122_V12_APPROVAL_REQUIRED")
    if spec["source_module_sha256"] != implementation_digest():
        raise PermissionError("RELEASE_SOURCE_MODULE_SHA_MISMATCH")
    if spec["column_whitelist_sha256"] != COLUMN_WHITELIST_SHA256 or spec["volume_unit"] != VOLUME_UNIT:
        raise PermissionError("RELEASE_COLUMN_OR_VOLUME_CONTRACT_MISMATCH")
    if type(spec["price_basis"]) is not str or spec["price_basis"] not in _PRICE_BASES:
        raise PermissionError("EXPLICIT_VERIFIED_PRICE_BASIS_REQUIRED")
    cal, roster = _session_list(calendar), _security_list(ids)
    if spec["trading_calendar_sha256"] != v1.content_hash(cal):
        raise PermissionError("SIGNED_CALENDAR_SHA_MISMATCH")
    if spec["security_roster_sha256"] != v1.content_hash(roster):
        raise PermissionError("SIGNED_ROSTER_SHA_MISMATCH")
    if (type(source_public_key) is not bytes or len(source_public_key) != 32
            or spec["data_source_sha256"] != sha256(source_public_key).hexdigest()):
        raise PermissionError("RELEASE_DATA_SOURCE_SHA_MISMATCH")
    if v1._session_date(spec["T0"]) < FIRST_POSSIBLE_REAL_T0:
        raise PermissionError("FORWARD_T0_PRECEDES_APPROVED_EARLIEST_DATE")
    if spec["T0"] not in cal or spec["date_upper"] not in cal:
        raise ValueError("FORWARD_DATE_BOUNDS_MUST_BE_EXCHANGE_SESSIONS")
    t0, last = cal.index(spec["T0"]), cal.index(spec["date_upper"])
    first = t0 - BOOTSTRAP_SESSIONS
    if first < 0 or last <= t0 or spec["date_lower"] != cal[first]:
        raise PermissionError("RELEASE_EXACT_BOOTSTRAP_AND_FORWARD_RANGE_REQUIRED")
    effective = v1._timestamp(spec["effective_at"])
    if not effective <= _timepoint(now) or effective > _at_close(cal[t0]):
        raise PermissionError("RELEASE_NOT_EFFECTIVE_AT_APPROVED_CLOSE")
    scope = _RealScope(AUTHORIZED_FORWARD, spec["release_authorization_id"], release.sha256, cal, roster,
                       first, t0, last, effective, spec["price_basis"], spec["data_source_sha256"],
                       source_public_key, release)
    _ISSUED_REAL_SCOPES[scope] = _real_scope_identity(scope)
    return scope


def _multiply_hfq(factor, *values):
    if not factor > 0:
        return (v1.NAN,) * len(values)
    converted = tuple(value * factor for value in values)
    return tuple(value if isfinite(value) else v1.NAN for value in converted)


def session_signature_payload(scope, day, digest, available_at, byte_count):
    """Canonical, domain-separated message signed by the approved data provider."""
    return v1.frozen_json(("QGQM_V12_SIGNED_SESSION", scope.authenticated_manifest_sha256,
                           scope.data_source_sha256, day, digest, available_at, byte_count))


def verify_source_entry(scope, entry, *, now):
    """Verify one persisted source digest proof without reading any market payload."""
    _scope_required(scope)
    if scope.domain != AUTHORIZED_FORWARD or len(entry) != 5:
        raise PermissionError("REAL_SIGNED_SOURCE_ENTRY_REQUIRED")
    day, digest, available_at, signature_hex, byte_count = entry
    session_domain(scope, day)
    v1._digest(digest)
    if type(byte_count) is not int or byte_count < 1:
        raise ValueError("SIGNED_PAYLOAD_BYTE_COUNT_REQUIRED")
    try:
        signature = bytes.fromhex(signature_hex)
    except (TypeError, ValueError) as exc:
        raise ValueError("CANONICAL_SOURCE_SIGNATURE_REQUIRED") from exc
    if signature.hex() != signature_hex:
        raise ValueError("CANONICAL_SOURCE_SIGNATURE_REQUIRED")
    timestamp = v1._timestamp(available_at)
    if not scope.effective_at <= _timepoint(now) or not _at_close(day) <= timestamp <= now:
        raise PermissionError("SIGNED_SESSION_OUTSIDE_CLOSED_OBSERVATION_CLOCK")
    _verify_signature(scope.source_public_key, signature,
                      session_signature_payload(scope, day, digest, available_at, byte_count))
    return tuple(entry)


def _real_ledger(consumed, cached_bootstrap):
    return {**dict.fromkeys(LEDGER_FORBIDDEN, 0),
            "bootstrap_warmup_bytes": consumed[BOOTSTRAP_HISTORY],
            "forward_observation_bytes": consumed[FORWARD_OBSERVATION],
            "bootstrap_read_reason": ("AUTHORIZED_BOOTSTRAP_DECODED" if consumed[BOOTSTRAP_HISTORY] else
                                      "EXACT_BOOTSTRAP_CACHE_REUSED" if cached_bootstrap else "BOOTSTRAP_NOT_READ"),
            "counting_boundary": "Admitted signature-verified payload bytes passed to numerical decoding, once per invocation."}


def admit_real_sessions(scope, as_of_close, payloads, *, now, cache=None):
    """Admit only signed, runtime-supplied bytes for requested closed sessions."""
    _scope_required(scope)
    if scope.domain != AUTHORIZED_FORWARD or not scope.effective_at <= _timepoint(now):
        raise PermissionError("EFFECTIVE_REAL_FORWARD_SCOPE_REQUIRED")
    session_domain(scope, as_of_close)
    if as_of_close < scope.calendar[scope.t0] or _at_close(as_of_close) > now:
        raise PermissionError("AS_OF_CLOSE_OUTSIDE_RELEASE_OR_FUTURE")
    if cache is None:
        cache = _issue_projection(scope, (), ())
    prior, entries, _ = _require_projection(scope, cache)
    required = scope.calendar[scope.first:scope.calendar.index(as_of_close) + 1]
    cached = tuple(day for day, _ in prior)
    if required[:len(cached)] != cached:
        raise ValueError("CACHE_MUST_BE_CAUSAL_CONTIGUOUS_PREFIX")
    needed = required[len(cached):]
    if not set(payloads) <= set(needed):
        raise ValueError("DUPLICATE_OR_FUTURE_SESSION_PAYLOAD")
    meter = Counter()
    if set(payloads) != set(needed):
        return SyntheticProjectionResult(False, cache, _real_ledger(meter, len(cached) >= BOOTSTRAP_SESSIONS))
    signed = []
    for day in needed:
        packet = payloads[day]
        if type(packet) is not SignedSession or type(packet.payload) is not bytes or type(packet.signature) is not bytes:
            raise PermissionError("SIGNED_SESSION_BYTES_REQUIRED")
        entry = (day, packet.sha256, packet.available_at, packet.signature.hex(), len(packet.payload))
        verify_source_entry(scope, entry, now=now)
        _authenticated_bytes(packet.payload, packet.sha256, "SIGNED_DAILY_PAYLOAD_SHA_MISMATCH")
        signed.append(entry)
    roster = set(scope.ids)
    daily = (*prior, *((entry[0], _decode_session(scope, entry[0], payloads[entry[0]].payload, as_of_close, roster,
                                                  meter, {entry[0]: entry[1]}, scope.price_basis))
                       for entry in signed))
    new_cache = _issue_projection(scope, daily, (*entries, *signed)) if needed else cache
    return SyntheticProjectionResult(True, new_cache, _real_ledger(meter, len(cached) >= BOOTSTRAP_SESSIONS))


def preview_authorized_forward(scope, planned_entry_index, payloads, *, now, cache=None):
    """Issue a real-domain, research-only label against the exact approved prefix."""
    _scope_required(scope)
    d = planned_entry_index
    if scope.domain != AUTHORIZED_FORWARD or type(d) is not int or not scope.t0 < d <= scope.last:
        raise PermissionError("REAL_PLANNED_ENTRY_OUTSIDE_AUTHORIZATION")
    as_of, planned = scope.calendar[d - 1:d + 1]
    issued_at = _timepoint(now).isoformat()
    verify_label_issue_time(scope, as_of, planned, issued_at, ())
    if cache is not None:
        _, cached_entries, _ = _require_projection(scope, cache)
        verify_label_issue_time(scope, as_of, planned, issued_at, cached_entries)
    projection = admit_real_sessions(scope, as_of, payloads, now=now, cache=cache)
    committed, ledger = projection.cache, projection.byte_ledger
    if not projection.complete:
        return _issue_label(scope, ForwardPreview(WARMUP_INSUFFICIENT, as_of, planned, (), ledger, committed,
                                                      issued_at=issued_at))
    local_calendar = scope.calendar[scope.first:d + 1]
    local_day = len(committed.daily)
    histories = tuple(v1.History((bars[i].as_act117_bar() for _, bars in committed.daily), 0, local_day - 1)
                      for i in range(len(scope.ids)))
    result = v1.evaluate_index(local_calendar, local_day, scope.ids, histories, include_all_scores=True)
    if not result.scores:
        return _issue_label(scope, ForwardPreview(WARMUP_INSUFFICIENT, as_of, planned, (), ledger, committed, result,
                                                      issued_at))
    rows = _authorized_rows(scope, local_calendar, local_day, result, ledger, now)
    return _issue_label(scope, ForwardPreview("AUTHORIZED_FORWARD_LABEL", as_of, planned, rows, ledger, committed, result,
                                                  issued_at))


def label_payload(scope, preview):
    """Export original canonical rows and their exact as-of source-prefix identity."""
    rows, provenance, projection = _verified_label(scope, preview)
    _, entries, _ = _require_projection(scope, preview.cache)
    return {"status": preview.status, "as_of_close": preview.as_of_close, "planned_entry": preview.planned_entry_date,
            "rows": rows, "ledger": dict(preview.byte_ledger), "source_count": len(entries), "issued_at": preview.issued_at,
            "projection_sha256": projection, "label_provenance_sha256": provenance}


def _authorized_rows(scope, calendar, day, result, ledger, now):
    """Encode the frozen ACT117 row shape without misclassifying the new domain."""
    ids = scope.ids
    as_of, planned = calendar[day - 1:day + 1]
    created_at = now.isoformat()
    run_id = scope.authorization_id
    implementation_hash = implementation_digest()
    implementation_commit = None
    rows = []
    rank_meta = {}
    for event, cohort in result.cohorts.items():
        machine_id = f"{planned}/{event}/LOW_AMOUNT"
        members = tuple(ids[i] for i in cohort.members)
        order = tuple(ids[i] for i in cohort.known)
        rank_meta[event] = (
            machine_id, v1.content_hash((machine_id, members, order)), len(order),
            {i: n for n, i in enumerate(cohort.known, 1)}, set(cohort.top), set(cohort.bottom), cohort.ties,
        )
    for i, security_id in enumerate(ids):
        low_tier = result.amount_tiers.get(i)
        score = result.scores.get(i)
        event = result.events[i]
        key, digest, n, ranks, top, bottom, ties = rank_meta.get(event, (None, None, None, {}, (), (), {}))
        rank = ranks.get(i)
        candidate = low_tier == 1 and event in v1.EVENTS
        if not candidate:
            key, digest, n = None, None, None
        tier, missing = None, []
        if low_tier is None:
            missing.append("DOMAIN_REFERENCE_MISSING")
        if score is None:
            missing.append("D2A_PROFILE_OR_PEERS_MISSING")
        if event is None:
            missing.append("EVENT_INPUT_MISSING")
        if candidate and n < 5:
            missing.append("INSUFFICIENT_COHORT_N")
        if candidate and score is not None and n >= 5:
            tier = "Q5" if i in top else "Q1" if i in bottom else "Q2_Q4_NEUTRAL"
        group, fallback, peer_n, regression_n = result.peer_support.get(i, (None, None, 0, 0))
        _, blocks, days, _ = result.profiles[i]
        rows.append({
            "schema_version": SCHEMA_VERSION, "method_version": v1.METHOD_VERSION, "method_hash": v1.METHOD_HASH,
            "implementation_commit": implementation_commit, "implementation_hash": implementation_hash,
            "implementation_commit_status": ("UNCOMMITTED_CANDIDATE" if implementation_commit is None
                                             else "HASH_VERIFIED_COMMIT_DECLARED"),
            "security_id": security_id, "as_of_close": as_of, "planned_entry_date": planned,
            "created_at": created_at, "score_available_at": created_at, "run_id": run_id,
            "core_window_start": calendar[day - 271] if day >= 272 else None,
            "core_window_end": calendar[day - 20] if day >= 272 else None,
            "valid_block_count": blocks, "valid_day_count": days,
            "regime_group": result.regimes[i], "peer_group": group, "fallback_level": fallback,
            "peer_count": peer_n, "ols_peer_count": regression_n, "original_amount_tier": low_tier,
            "rank_universe_id": key, "rank_universe_hash": digest, "rank_N": n, "N": n,
            "rank": rank, "tie_count": ties.get(score) if rank is not None else None,
            "score_kind": v1.SCORE_KIND, "raw_score": score,
            "low_amount_membership": None if low_tier is None else low_tier == 1, "dna_available": score is not None,
            "domain_valid": low_tier is not None, "dna_valid": score is not None,
            "domain_status": v1.domain_status(low_tier, score is not None), "dna_tier": tier,
            "dna_tier_display": v1.TIER_TEXT.get(tier), "event_context": event,
            "event_status": "UNKNOWN" if event is None else "NONE" if event == v1.NONE else "CONFIRMED",
            "as_of_open_tradeability": "UNKNOWN", "missing_reason": missing,
            "evidence_status": "RESEARCH_DEV_SUPPORTED" if tier is not None else "NO_ELIGIBLE_EVENT_RANK_EVIDENCE",
            "input_manifest_hash": scope.authenticated_manifest_sha256, "source_revision": 1,
            "data_domain": AUTHORIZED_FORWARD, "actual_decode_byte_ledger": dict(ledger),
            "observation_partition": FORWARD_OBSERVATION, "T0": scope.calendar[scope.t0],
            "release_authorization_id": scope.authorization_id,
            "frozen_act117_implementation_hash": ACT117_SHA256,
            "decode_ledger_scope": "CURRENT_AUTHORIZED_PAYLOAD_DECODE",
            "governance_watermark": tuple(mark if mark != "runtime_allowed=false" else "runtime_allowed=true" for mark in v1.WATERMARKS), "RESEARCH_ONLY": True,
            "production_allowed": False, "buy_gate_updated": False, "orders_sent": False, "runtime_allowed": True,
        })
    return tuple(rows)

