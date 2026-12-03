"""Frozen QGQM V1 D2A radar for offline daily-history research.

This standard-library module takes in-memory, authenticated HFQ observations.
It has no market-data loader, scheduler, broker, or state-writing dependency.
Dates are exchange sessions. An entry label uses data through d-1 only.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from itertools import islice
import json
from math import isfinite, sqrt
from pathlib import Path
import re


SCHEMA_VERSION = "QGQM_V1_D2A_RADAR_1"
METHOD_VERSION = "ACT117_D2A_ORTHO_ACT115_EVENT_FLOOR"
SCORE_KIND = "D2A_ORTHO_OLS_RESIDUAL_NO_DAILY_EB"
METHOD_CONTRACT = (
    "ACT107A:252=[d-271,d-20],12*21,block>=15,blocks>=8,days>=168 qualified only,"
    "HFQ C/O-1 H>L O>0; equal qualified block means; lag60 amplitude,lag20 amount;"
    "regime/terciles/fallback21; leave-one-out,then intercept OLS PRET=C[d-20]/C[d-272]-1;"
    "ACT111 joint gap/surge d>last+10 and ACT113 first pullback E+2..E+5 then independent cooldown;"
    "ACT115 original-regime LOW tercile, known-only event-date rank, floor(N/5) tails,"
    "descending score/ascending code, no open screen and no daily EB"
)
METHOD_HASH = sha256(METHOD_CONTRACT.encode()).hexdigest()
WATERMARKS = (
    "RESEARCH_ONLY_RADAR",
    "RESEARCH_DEV_SUPPORTED",
    "SAME_POOL_REUSED / MULTIPLICITY_UNADJUSTED",
    "LOW_AMOUNT_DOMAIN_ONLY / DAILY_PROXY_EXECUTION_UNVERIFIED",
    "MICROSTRUCTURE_SLIPPAGE_CAPACITY_UNVERIFIED",
    "NOT_IDENTIFIED_OPERATOR_OR_FUNDS_FLOW",
    "production_allowed=false / buy_gate_updated=false / orders_sent=false",
    "runtime_allowed=false",
)
LOW, OUTSIDE, DNA_MISSING, DOMAIN_UNKNOWN = (
    "LOW_AMOUNT_ELIGIBLE", "NON_LOW_AMOUNT_OUT_OF_DOMAIN", "DNA_MISSING", "DOMAIN_UNKNOWN"
)
SURGE, PULLBACK, NONE = "E_SURGE", "E_PULLBACK", "NONE"
EVENTS = (SURGE, PULLBACK)
TIER_TEXT = {
    "Q5": "历史相对日内收益残差 Q5",
    "Q1": "历史相对日内收益残差 Q1",
    "Q2_Q4_NEUTRAL": "历史相对日内收益残差中间档",
}
SIGNED_DATA_DOMAIN = "SIGNED_RESEARCH_HFQ_2018_2023"
DATA_DOMAINS = (SIGNED_DATA_DOMAIN, "SYNTHETIC")
SIGNED_HISTORY_RANGE = (date(2018, 6, 1), date(2023, 12, 29))
SIGNED_ROSTER_SIZE = 3875
SIGNED_ROSTER_SHA256 = "ef6c5fce6f240983954be44459b9454497a8e24b67595c22236f5998461a098b"
_IMPLEMENTATION_PATH = Path(__file__).resolve(strict=True)
_LOADED_IMPLEMENTATION_SHA256 = sha256(_IMPLEMENTATION_PATH.read_bytes()).hexdigest()
NAN = float("nan")
CHINA = timezone(timedelta(hours=8))
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def frozen_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def content_hash(value):
    return sha256(frozen_json(value)).hexdigest()


def implementation_digest():
    """Check the emitted hash against the file captured at module loading."""
    actual = sha256(_IMPLEMENTATION_PATH.read_bytes()).hexdigest()
    if actual != _LOADED_IMPLEMENTATION_SHA256:
        raise ValueError("IMPLEMENTATION_SOURCE_CHANGED_AFTER_LOAD")
    return actual


def _digest(value):
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError("SHA256_REQUIRED")
    return value


def regime_for(security_id, planned_entry_date):
    if security_id.startswith(("60", "00")):
        return "L10"
    if security_id.startswith("30"):
        return "L10" if planned_entry_date < "2020-08-24" else "L20"
    return "L20" if security_id.startswith("688") else None


def _terciles(members, values, ids):
    ordered = sorted(members, key=lambda i: (values[i], ids[i]))
    base, remainder = divmod(len(ordered), 3)
    result = {}
    lower = 0
    for level in (1, 2, 3):
        upper = lower + base + (level <= remainder)
        result.update((i, level) for i in ordered[lower:upper])
        lower = upper
    return result


def amount_tiers(regimes, amounts, ids):
    """Original ACT-115 domain: finite positive lag amount, before any score fallback."""
    return {i: tier
            for regime in ("L10", "L20")
            for i, tier in _terciles(
                (i for i, value in enumerate(amounts) if regimes[i] == regime and isfinite(value) and value > 0),
                amounts, ids).items()}


def peer_groups(regimes, amplitude, amounts, raw_means, ids):
    result = []
    for regime in ("L10", "L20"):
        members = [i for i, value in enumerate(raw_means)
                   if regimes[i] == regime and isfinite(value) and isfinite(amplitude[i]) and isfinite(amounts[i])]
        if len(members) < 21:
            continue
        a_tiers, v_tiers = _terciles(members, amplitude, ids), _terciles(members, amounts, ids)
        by_amplitude = [[i for i in members if a_tiers[i] == level] for level in (1, 2, 3)]
        if any(len(group) < 21 for group in by_amplitude):
            result.append((regime, 2, members))
            continue
        for a, group in enumerate(by_amplitude, 1):
            cells = [[i for i in group if v_tiers[i] == level] for level in (1, 2, 3)]
            if any(len(cell) < 21 for cell in cells):
                result.append((f"{regime}_A{a}", 1, group))
                continue
            result.extend((f"{regime}_A{a}V{v}", 0, cell) for v, cell in enumerate(cells, 1))
    return result


def _loo(values):
    total = sum(values)
    divisor = len(values) - 1
    return [value - (total - value) / divisor for value in values]


def _dot(xs, ys):
    return sum(x * y for x, y in zip(xs, ys, strict=True))


def _orthogonal(xs, ys):
    """Regression with intercept, including the constant-covariate branch."""
    avg_x, avg_y = sum(xs) / len(xs), sum(ys) / len(ys)
    x = [value - avg_x for value in xs]
    y = [value - avg_y for value in ys]
    norm = sqrt(_dot(x, x))
    if not norm:
        return y
    unit = [value / norm for value in x]
    coefficient = _dot(unit, y)
    result = [value - u * coefficient for value, u in zip(y, unit, strict=True)]
    correction = _dot(unit, result)
    return [value - u * correction for value, u in zip(result, unit, strict=True)]


def daily_scores(regimes, amplitude, amount, profiles, ids):
    scores, peers = {}, {}
    groups = peer_groups(regimes, amplitude, amount, [value[0] for value in profiles], ids)
    for group, fallback, members in groups:
        centered = _loo([profiles[i][0] for i in members])
        evidence = [(i, raw) for i, raw in zip(members, centered, strict=True) if isfinite(profiles[i][3])]
        for i in members:
            peers[i] = (group, fallback, len(members), len(evidence))
        if len(evidence) < 21:
            continue
        x = _loo([profiles[i][3] for i, _ in evidence])
        y = [raw for _, raw in evidence]
        scores.update((i, score) for (i, _), score in zip(evidence, _orthogonal(x, y), strict=True))
    return scores, peers


class Prefix:
    """Append-only sums and counts. Each estimate uses its half-open source interval."""

    def __init__(self, values):
        self.sums, self.counts = [0.0], [0]
        for value in values:
            valid = isfinite(value)
            self.sums.append(self.sums[-1] + (value if valid else 0.0))
            self.counts.append(self.counts[-1] + valid)

    def mean(self, left, right, minimum):
        if left < 0:
            return NAN, 0
        count = self.counts[right] - self.counts[left]
        mean = (self.sums[right] - self.sums[left]) / count if count >= minimum else NAN
        return mean, count


def core_profile(day, intraday, close):
    if day < 272:
        return NAN, 0, 0, NAN
    start = day - 271
    accepted = []
    days = 0
    for left in range(start, day - 19, 21):
        mean, count = intraday.mean(left, left + 21, 15)
        if isfinite(mean):
            accepted.append(mean)
            days += count
    blocks = len(accepted)
    before, end = close[day - 272], close[day - 20]
    pret = end / before - 1 if isfinite(before) and before > 0 and isfinite(end) else NAN
    raw = sum(accepted) / blocks if blocks >= 8 and days >= 168 else NAN
    return raw, blocks, days, pret


@dataclass(frozen=True, slots=True)
class Bar:
    opening: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    trusted_hfq: bool
    verified_open: float


def _raw_surge(bar, prior, typical_volume, trusted):
    if trusted and ((isfinite(bar.opening) and bar.opening > 0 and bar.close <= bar.opening)
                    or (isfinite(prior) and bar.close < 1.02 * prior)):
        return False
    if trusted and isfinite(bar.volume) and isfinite(typical_volume) and bar.volume < 1.5 * typical_volume:
        return False
    if not (trusted and isfinite(bar.opening) and bar.opening > 0 and isfinite(prior)
            and isfinite(typical_volume) and isfinite(bar.volume)):
        return None
    return True


def _pullback_at(t, close, lows, volumes, raw_surge, consumed, prior, origin_start):
    confirmed, uncertain = False, False
    declining = None if not (isfinite(close[t]) and isfinite(prior)) else close[t] < prior
    if declining is False:
        return False
    for e in range(max(origin_start, t - 5), t - 1):
        if e in consumed or raw_surge[e] is False:
            continue
        volume_ok = None if not (isfinite(volumes[t]) and isfinite(volumes[e])) else volumes[t] <= .70 * volumes[e]
        low_ok = None if not (isfinite(close[t]) and isfinite(lows[e])) else close[t] > lows[e]
        requirements = (raw_surge[e], declining, volume_ok, low_ok)
        if False in requirements:
            continue
        if None in requirements:
            uncertain = True
            continue
        # Consume each origin on its first observed qualifying close before cooldown.
        consumed.add(e)
        confirmed = True
    return True if confirmed else None if uncertain else False


class History:
    """A single security read in strict forward order, through the requested close."""

    def __init__(self, bars, first_entry_index, through_close_index):
        if through_close_index < 0:
            raise ValueError("NONNEGATIVE_AS_OF_REQUIRED")
        self.close, self.events = [], []
        lows, volume, amount, amp, intra, raw = [], [], [], [], [], []
        cum_volume, count_volume = [0.0], [0]
        consumed = set()
        last_common, last_pullback = -11, -11
        prior = NAN
        for t, bar in enumerate(islice(bars, through_close_index + 1)):
            trusted = bar.trusted_hfq and isfinite(bar.close) and bar.close > 0
            close = bar.close if trusted else NAN
            self.close.append(close)
            lows.append(bar.low)
            volume.append(bar.volume if trusted else NAN)
            amount.append(bar.amount)
            amp.append((bar.high - bar.low) / prior if isfinite(bar.high) and isfinite(bar.low)
                       and isfinite(prior) and prior > 0 else NAN)
            intra.append(close / bar.opening - 1 if trusted and bar.high > bar.low
                         and isfinite(bar.opening) and bar.opening > 0 else NAN)
            volume_valid = isfinite(volume[-1])
            cum_volume.append(cum_volume[-1] + (volume[-1] if volume_valid else 0.0))
            count_volume.append(count_volume[-1] + volume_valid)
            typical = ((cum_volume[t] - cum_volume[t - 20]) / 20
                       if t >= 20 and count_volume[t] - count_volume[t - 20] == 20 else NAN)
            raw.append(_raw_surge(bar, prior, typical, trusted))

            # The d=t+1 plan uses t close plus joint events through t only.
            # Updating d=t joint cooldown uses its own opening (not next d's open).
            if t >= first_entry_index and t - last_common > 10:
                gap_now = isfinite(bar.verified_open) and isfinite(prior) and bar.verified_open >= 1.015 * prior
                if gap_now or (t > 0 and raw[t - 1] is True):
                    last_common = t
            surge = raw[t] if t + 1 - last_common > 10 else False
            pull = _pullback_at(t, self.close, lows, volume, raw, consumed, prior,
                                max(0, first_entry_index - 6))
            pull = pull if t + 1 - last_pullback > 10 else False
            if t + 1 >= first_entry_index and pull is True:
                last_pullback = t + 1
            if surge is True and pull is True:
                raise ValueError("EVENTS_MUST_BE_MUTUALLY_EXCLUSIVE")
            kind = SURGE if surge is True else PULLBACK if pull is True else NONE
            if kind == NONE and (surge is None or pull is None):
                kind = None
            self.events.append(kind)
            prior = close
        if len(self.close) != through_close_index + 1:
            raise ValueError("INCOMPLETE_EXCHANGE_SESSION_PREFIX")
        self.intraday, self.amount, self.amplitude = Prefix(intra), Prefix(amount), Prefix(amp)

    def group_inputs(self, day):
        return self.amount.mean(day - 20, day, 20)[0], self.amplitude.mean(day - 60, day, 60)[0]


@dataclass(frozen=True)
class Cohort:
    members: tuple
    known: tuple
    top: tuple
    bottom: tuple
    ties: dict


def rank_cohort(members, scores, ids):
    members = tuple(members)
    known = tuple(sorted((i for i in members if i in scores), key=lambda i: (-scores[i], ids[i])))
    quota = len(known) // 5
    bottom = tuple(sorted(known[len(known) - quota:], key=lambda i: (scores[i], ids[i])))
    return Cohort(members, known, known[:quota], bottom, Counter(scores[i] for i in known))


@dataclass(frozen=True)
class RadarDay:
    day: int
    regimes: tuple
    amount_tiers: dict
    profiles: tuple
    scores: dict
    peer_support: dict
    events: tuple
    cohorts: dict


def evaluate_index(calendar, day, ids, histories, *, include_all_scores=False):
    """Evaluate d from historic positions strictly preceding d."""
    if not (0 < day < len(calendar)) or len(ids) != len(histories):
        raise ValueError("PLANNED_SESSION_OUTSIDE_CALENDAR")
    regimes = tuple(regime_for(item, calendar[day]) for item in ids)
    amounts, amps = zip(*(history.group_inputs(day) for history in histories), strict=True)
    tiers = amount_tiers(regimes, amounts, ids)
    events = tuple(history.events[day - 1] for history in histories)
    if include_all_scores or SURGE in events or PULLBACK in events:
        profiles = tuple(core_profile(day, history.intraday, history.close) for history in histories)
        scores, peers = daily_scores(regimes, amps, amounts, profiles, ids)
    else:
        profiles, scores, peers = (), {}, {}
    cohorts = {event: rank_cohort((i for i, actual in enumerate(events) if actual == event and tiers.get(i) == 1),
                                 scores, ids) for event in EVENTS}
    return RadarDay(day, regimes, tiers, profiles, scores, peers, events, cohorts)


def domain_status(tier, has_score):
    if tier is None:
        return DOMAIN_UNKNOWN
    if tier != 1:
        return OUTSIDE
    return LOW if has_score else DNA_MISSING


def _timestamp(value):
    ts = datetime.fromisoformat(value)
    if ts.tzinfo is None:
        raise ValueError("TIMEZONE_REQUIRED")
    return ts


def _session_date(value):
    if not isinstance(value, str):
        raise ValueError("CANONICAL_EXCHANGE_SESSION_REQUIRED")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as cause:
        raise ValueError("CANONICAL_EXCHANGE_SESSION_REQUIRED") from cause
    if parsed.isoformat() != value:
        raise ValueError("CANONICAL_EXCHANGE_SESSION_REQUIRED")
    return parsed


def bind_manifest(raw, expected_sha, as_of_close):
    """Reject mismatched immutable manifest or an effective timestamp beyond the as-of close."""
    _digest(expected_sha)
    if not isinstance(raw, bytes) or sha256(raw).hexdigest() != expected_sha:
        raise ValueError("INPUT_MANIFEST_SHA_MISMATCH")
    obj = json.loads(raw)
    cutoff = datetime.combine(_session_date(as_of_close), time(15), CHINA)
    market_timestamp = _timestamp(obj["market_values_available_through"])
    if market_timestamp > cutoff:
        raise ValueError("FUTURE_MARKET_EVIDENCE")
    if obj["data_domain"] not in DATA_DOMAINS:
        raise ValueError("UNAPPROVED_DATA_DOMAIN")
    if obj["data_domain"] == SIGNED_DATA_DOMAIN:
        first, last = SIGNED_HISTORY_RANGE
        if not first <= market_timestamp.astimezone(CHINA).date() <= last:
            raise ValueError("SIGNED_REAL_MARKET_TIMESTAMP_OUTSIDE_HISTORY")
    _digest(obj["signed_parent_sha256"])
    revision = obj["source_revision"]
    if type(revision) is not int or revision < 1:
        raise ValueError("SOURCE_REVISION_REQUIRED")
    return obj, cutoff


def rows_at(calendar, day, ids, histories, *, manifest_raw, manifest_sha, implementation_hash,
            implementation_commit, run_id, created_at, actual_decode_byte_ledger):
    """Return the full row schema; no file read, persisted write, or next-open evidence."""
    if type(day) is not int or not 0 < day < len(calendar):
        raise ValueError("PLANNED_SESSION_OUTSIDE_CALENDAR")
    sessions = tuple(map(_session_date, calendar))
    if any(left >= right for left, right in zip(sessions, sessions[1:])):
        raise ValueError("STRICTLY_INCREASING_EXCHANGE_SESSIONS_REQUIRED")
    as_of, planned = calendar[day - 1], calendar[day]
    manifest, cutoff = bind_manifest(manifest_raw, manifest_sha, as_of)
    if manifest["data_domain"] == SIGNED_DATA_DOMAIN:
        first, last = SIGNED_HISTORY_RANGE
        if sessions[0] < first or sessions[-1] > last:
            raise ValueError("SIGNED_REAL_SESSION_OUTSIDE_HISTORY")
    if _digest(implementation_hash) != implementation_digest():
        raise ValueError("IMPLEMENTATION_SOURCE_SHA_MISMATCH")
    if implementation_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", implementation_commit):
        raise ValueError("IMPLEMENTATION_COMMIT_REQUIRED")
    if _timestamp(created_at) < cutoff:
        raise ValueError("CREATED_BEFORE_AS_OF_CLOSE")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("RUN_ID_REQUIRED")
    ledger = dict(actual_decode_byte_ledger)
    fields = ("trusted_daily_numeric_bytes", "historic_hfq_factor_json_bytes",
              "post_2023_dynamic_feature_decoded_bytes", "minute_read")
    if any(type(ledger.get(key)) is not int or ledger[key] < 0 for key in fields):
        raise ValueError("ACTUAL_DECODE_EVIDENCE_REQUIRED")
    if ledger["post_2023_dynamic_feature_decoded_bytes"] or ledger["minute_read"]:
        raise PermissionError("FORBIDDEN_DATA_DOMAIN_READ")
    if len(set(ids)) != len(ids) or tuple(ids) != tuple(sorted(ids)):
        raise ValueError("SORTED_UNIQUE_SECURITY_UNIVERSE_REQUIRED")
    if manifest["data_domain"] == SIGNED_DATA_DOMAIN:
        if len(ids) != SIGNED_ROSTER_SIZE or sha256("\n".join(ids).encode()).hexdigest() != SIGNED_ROSTER_SHA256:
            raise ValueError("SIGNED_REAL_SECURITY_UNIVERSE_MISMATCH")
    elif ledger["trusted_daily_numeric_bytes"] or ledger["historic_hfq_factor_json_bytes"]:
        raise ValueError("SYNTHETIC_DOMAIN_REQUIRES_ZERO_REAL_DATA_DECODE")
    result = evaluate_index(calendar, day, ids, histories, include_all_scores=True)
    rows = []
    rank_meta = {}
    for event, cohort in result.cohorts.items():
        machine_id = f"{planned}/{event}/LOW_AMOUNT"
        members = tuple(ids[i] for i in cohort.members)
        order = tuple(ids[i] for i in cohort.known)
        rank_meta[event] = (
            machine_id, content_hash((machine_id, members, order)), len(order),
            {i: n for n, i in enumerate(cohort.known, 1)}, set(cohort.top), set(cohort.bottom), cohort.ties,
        )
    for i, security_id in enumerate(ids):
        low_tier = result.amount_tiers.get(i)
        score = result.scores.get(i)
        event = result.events[i]
        key, digest, n, ranks, top, bottom, ties = rank_meta.get(event, (None, None, None, {}, (), (), {}))
        rank = ranks.get(i)
        candidate = low_tier == 1 and event in EVENTS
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
            "schema_version": SCHEMA_VERSION, "method_version": METHOD_VERSION, "method_hash": METHOD_HASH,
            "implementation_commit": implementation_commit, "implementation_hash": implementation_hash,
            "implementation_commit_status": ("UNCOMMITTED_CANDIDATE" if implementation_commit is None
                                             else "HASH_VERIFIED_COMMIT_DECLARED"),
            "security_id": security_id, "as_of_close": as_of, "planned_entry_date": planned,
            "created_at": created_at, "score_available_at": cutoff.isoformat(), "run_id": run_id,
            "core_window_start": calendar[day - 271] if day >= 272 else None,
            "core_window_end": calendar[day - 20] if day >= 272 else None,
            "valid_block_count": blocks, "valid_day_count": days,
            "regime_group": result.regimes[i], "peer_group": group, "fallback_level": fallback,
            "peer_count": peer_n, "ols_peer_count": regression_n, "original_amount_tier": low_tier,
            "rank_universe_id": key, "rank_universe_hash": digest, "rank_N": n, "N": n,
            "rank": rank, "tie_count": ties.get(score) if rank is not None else None,
            "score_kind": SCORE_KIND, "raw_score": score,
            "low_amount_membership": None if low_tier is None else low_tier == 1, "dna_available": score is not None,
            "domain_valid": low_tier is not None, "dna_valid": score is not None,
            "domain_status": domain_status(low_tier, score is not None), "dna_tier": tier,
            "dna_tier_display": TIER_TEXT.get(tier), "event_context": event,
            "event_status": "UNKNOWN" if event is None else "NONE" if event == NONE else "CONFIRMED",
            "as_of_open_tradeability": "UNKNOWN", "missing_reason": missing,
            "evidence_status": "RESEARCH_DEV_SUPPORTED" if tier is not None else "NO_ELIGIBLE_EVENT_RANK_EVIDENCE",
            "input_manifest_hash": manifest_sha, "source_revision": manifest["source_revision"],
            "data_domain": manifest["data_domain"], "actual_decode_byte_ledger": dict(ledger),
            "decode_ledger_scope": "FULL_FENCED_REPLAY_INPUT_READS",
            "governance_watermark": WATERMARKS, "RESEARCH_ONLY": True,
            "production_allowed": False, "buy_gate_updated": False, "orders_sent": False, "runtime_allowed": False,
        })
    return tuple(rows)


def append_revision(ledger, rows, reason):
    """Pure append-only snapshot value. Original rows are retained as canonical bytes."""
    if not rows or not isinstance(reason, str) or not reason.strip():
        raise ValueError("NONEMPTY_ROWS_AND_REVISION_REASON_REQUIRED")
    identities = {(row["as_of_close"], row["planned_entry_date"], row["source_revision"],
                   row["input_manifest_hash"]) for row in rows}
    if len(identities) != 1 or len({row["security_id"] for row in rows}) != len(rows):
        raise ValueError("SNAPSHOT_IDENTITY_MISMATCH")
    as_of, planned, version, source = identities.pop()
    older = [(record[2], record[3]) for record in ledger if record[:2] == (as_of, planned)]
    if older and (version <= max(old[0] for old in older) or source in {old[1] for old in older}):
        raise ValueError("REVISIONS_MUST_APPEND_NEW_SOURCE")
    return (*ledger, (as_of, planned, version, source, reason, frozen_json(rows)))


def _deny_write(*_args, **_kwargs):
    raise PermissionError("RESEARCH_ONLY_RADAR_WRITE_DISABLED")


submit_order = update_buy_gate = write_production = _deny_write
