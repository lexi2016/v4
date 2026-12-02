"""Signed daily input, strict as-of geometry and isolated D+ event tape."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
import hashlib
from math import isfinite
from statistics import mean

import pyarrow as pa
import pyarrow.parquet as pq

FIRST = "2018-06-01"
DIAGNOSTIC = "2019-01-02"
LAST = "2023-12-29"
SALT = "ACT101_V22_CTRL_100_V1|"
ENDPOINTS = ("daily", "adj_factor", "suspend_d", "trade_cal")
COLUMNS = {
    "daily": ("open", "high", "low", "close", "vol", "amount"),
    "adj_factor": ("adj_factor",),
    "suspend_d": ("suspend_type",),
}
K = ("BREAKOUT_FIRST", "INVALIDATION_FIRST", "HORIZON_20_COMPLETE_NO_EVENT")
ELIGIBILITY = ("ELIGIBLE_AT_D", "TARGET_PRECEDED_ELIGIBILITY", "INELIGIBLE_GEOMETRY", "ELIGIBILITY_UNKNOWN")
AXES = ("retrace_depth", "vol_ratio_trans", "leg1_peak_vol_share")
ROLE_NAMES = ("pivot_low_0", "pivot_high_1", "pivot_low_1")


def valid(value):
    return type(value) in (int, float) and isfinite(value)


def positive(value):
    return valid(value) and value > 0


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical_ids(ids):
    return "\n".join(ids).encode("utf-8")


def signed_sources(ingress, master, receipt, gate):
    require(tuple(gate) == tuple(f"C{x}" for x in range(1, 9)), "C1–C8 audit sequence")
    require(all(row["status"] == "PASS" for row in gate.values()), "C1–C8 hard gate")
    source = master["unified_source"]
    calendar = tuple(source["calendar_common"])
    require(calendar == tuple(sorted(set(calendar))), "signed calendar unique and ordered")
    require((len(calendar), calendar[0], calendar[-1]) == (1358, FIRST, LAST), "signed calendar bounds")
    require(sum(x < DIAGNOSTIC for x in calendar) == 144, "signed warmup count")
    days = [x.replace("-", "") for x in calendar]
    payloads, audit = {}, {}
    for endpoint in ENDPOINTS:
        record, raw = ingress.verify_endpoint(endpoint, ingress.ENDS[endpoint],
                                              source["source_manifests"][endpoint], days)
        expected = receipt["verified"][endpoint]
        require(all(record[k] == expected[k] for k in (
            "batch", "verified_inner_members", "verified_inner_bytes", "selected_member_SHA_projection"
        )), "changed admitted source after opaque authentication")
        audit[endpoint] = record
        if endpoint != "trade_cal":
            payloads[endpoint] = raw
    return calendar, payloads, audit


def _first_ids(raw):
    table = pq.ParquetFile(pa.BufferReader(raw)).read(columns=["ts_code"], use_threads=False)
    return {v.strip().upper() for v in table["ts_code"].to_pylist() if type(v) is str}


def sample(payloads, allowed, allowed_sha, write):
    """The lock is written before rank computation and before any price projection."""
    date_key = FIRST.replace("-", "")
    daily = _first_ids(payloads["daily"][date_key])
    halts = _first_ids(payloads["suspend_d"][date_key])
    eligible = sorted((daily | halts).intersection(allowed))
    evidence = {
        "allowed_pool_sha256": allowed_sha,
        "eligible_ids": eligible,
        "eligible_pool_manifest_sha256": sha(canonical_ids(eligible)),
        "eligible_count": len(eligible),
        "qualification_date": FIRST,
        "qualification_sources": ["daily.ts_code", "suspend_d.ts_code"],
        "qualification_source_members": [
            "daily/data/daily__trade_date=20180601.parquet",
            "suspend_d/data/suspend_d__trade_date=20180601.parquet",
        ],
        "daily_identity_count": len(daily),
        "suspend_identity_count": len(halts),
        "rule": "2018-06-01 signed daily/suspend_d identity union intersect authenticated allowed_ids",
        "serialization": "UTF8 LF separators, no BOM or trailing LF",
        "salt": SALT,
    }
    write("eligible_pool_lock.json", evidence)
    ranked = sorted((sha((SALT + item).encode("utf-8")), item) for item in eligible)
    selected = [item for _, item in ranked[:100]] if len(eligible) >= 80 else []
    evidence.update(
        status="POOL_FROZEN" if selected else "POOL_INSUFFICIENT",
        selected_ids=selected, selected_count=len(selected),
        selected_pool_sha256=sha(canonical_ids(selected)),
        selected_serialization="UTF8 LF separators in frozen rank order, no BOM or trailing LF",
        rank_evidence=ranked,
    )
    write("pool_freeze.json", evidence)
    return evidence


def _projection(buffer, endpoint, day, selected, counters):
    require("20180601" <= day <= "20231229", "member outside authorized date range")
    reader = pq.ParquetFile(pa.BufferReader(buffer))
    columns = ["ts_code", "trade_date", *COLUMNS[endpoint]]
    schema = set(reader.schema_arrow.names)
    require(set(columns) <= schema, "signed projection column absent")
    if endpoint == "suspend_d" and "suspend_timing" in schema:
        columns.append("suspend_timing")
    table = pq.read_table(pa.BufferReader(buffer), columns=columns,
                          filters=[("ts_code", "in", selected)], use_threads=False)
    counters[endpoint] += table.num_rows
    grouped = defaultdict(list)
    for row in table.to_pylist():
        require(row["ts_code"] in selected, "projection escaped the selected universe")
        require(str(row["trade_date"]) == day, "intra-member date mismatch")
        grouped[row["ts_code"]].append(row)
    return grouped


def read_observations(parser, calendar, payloads, selected, counters):
    require(80 <= len(selected) <= 100, "invalid frozen control count")
    require(len(selected) == len(set(selected)), "invalid frozen control uniqueness")
    require("002865.SZ" not in selected and "600220.SH" not in selected, "excluded exposed identity")
    bars = {s: [] for s in selected}
    amounts = {s: [] for s in selected}
    for day in calendar:
        key = day.replace("-", "")
        daily, factor, halt = (_projection(payloads[end].pop(key), end, key, selected, counters)
                               for end in ENDPOINTS[:3])
        for s in selected:
            d, a = daily.get(s, ()), factor.get(s, ())
            require(len(d) <= 1 and len(a) <= 1, "duplicate daily/factor security-day")
            row = d[0] if d else None
            b = parser.Bar.from_source(day, row, a[0]["adj_factor"] if a else None, halt.get(s, ()))
            bars[s].append(b)
            amounts[s].append(row["amount"] if row is not None else None)
    require(all(not group for group in payloads.values()), "signed buffer accounting mismatch")
    return bars, amounts


def levels(parser, carrier, symbol, bars, amounts):
    """Return only causal fields. Finite rolling windows can recover past a gap."""
    require(len(bars) == len(amounts), "proxy amount/calendar shape")
    spans = []
    prefix = []
    for idx, bar in enumerate(bars):
        if bar.status == parser.LEGAL_HALT:
            continue
        if not bar.has_price or not positive(bar.vol):
            if prefix:
                spans.append(prefix)
                prefix = []
            continue
        prefix.append((idx, bar))
    if prefix:
        spans.append(prefix)
    initial_valid = next((b.has_price and positive(b.vol) for b in bars if b.status != parser.LEGAL_HALT), False)
    wire = {}
    if carrier:
        for i, span in enumerate(spans):
            if i > 0 or not initial_valid:
                if len(span) < 114:
                    continue
            carrier_bars = [
                carrier.Bar(symbol, b.day, k, b.o, b.h, b.l, b.c, b.vol,
                            *(b.raw_ohlc or (None, None, None, None)), b.vol)
                for k, (_, b) in enumerate(span)
            ]
            try:
                outputs = carrier.indicators(carrier_bars)
            except (ArithmeticError, ValueError, IndexError):
                continue
            permit_white = i == 0 and initial_valid
            for (idx, _), output in zip(span, outputs, strict=True):
                wire[idx] = (
                    output["W"] if permit_white and positive(output["W"]) else None,
                    output["Y"] if positive(output["Y"]) else None,
                )

    out = []
    close_window, amount_window, kdj = deque(maxlen=60), deque(maxlen=20), deque(maxlen=9)
    k = d = 50.0
    ema_12 = ema_26 = dea = None
    recursive_gap = False
    for i, (bar, amount) in enumerate(zip(bars, amounts, strict=True)):
        j = macd = above = amount20 = None
        momentum = "LEGAL_HALT_NO_UPDATE"
        usable = bar.has_price and positive(bar.vol)
        if bar.status != parser.LEGAL_HALT:
            if usable:
                close_window.append(bar.c)
                if len(close_window) == 60:
                    above = bar.c > mean(close_window)
            else:
                close_window.clear()
                recursive_gap = True
            # The liquidity proxy needs a valid traded raw bar and amount, independent of an HFQ-factor gap.
            traded_raw = positive(bar.vol) and (bar.has_price or bar.raw_ohlc is not None)
            if traded_raw and positive(amount):
                amount_window.append(amount)
                if len(amount_window) == 20:
                    amount20 = mean(amount_window) * 1_000
            else:
                amount_window.clear()
            momentum = "REQUIRED_INPUT_GAP_NO_RESEED"
            if not recursive_gap:
                kdj.append(bar)
                if ema_12 is None:
                    ema_12 = ema_26 = bar.c
                    dea = 0.0
                else:
                    ema_12 += 2 / 13 * (bar.c - ema_12)
                    ema_26 += 2 / 27 * (bar.c - ema_26)
                dif = ema_12 - ema_26
                dea += 2 / 10 * (dif - dea)
                macd = {"DIF": dif, "DEA": dea, "HIST": 2 * (dif - dea)}
                momentum = "KDJ_WARMUP"
                if len(kdj) == 9:
                    low, high = min(b.l for b in kdj), max(b.h for b in kdj)
                    rsv = 50 if high == low else 100 * (bar.c - low) / (high - low)
                    k = (2 * k + rsv) / 3
                    d = (2 * d + k) / 3
                    j = 3 * k - 2 * d
                    momentum = "ZERO_RANGE_NEUTRAL_ENGINEERING" if high == low else "OBSERVED"
        white, yellow = wire.get(i, (None, None))
        state = (
            "FROZEN_FORMULA_CARRIER_UNAVAILABLE" if not carrier else
            "LEGAL_HALT_NO_UPDATE" if bar.status == parser.LEGAL_HALT else
            "OBSERVED" if white is not None and yellow is not None else
            "YELLOW_WINDOW_ONLY" if yellow is not None else
            "YELLOW_WARMUP" if white is not None else
            "CARRIER_DEPENDENCY_UNKNOWN"
        )
        out.append({"W": white, "Y": yellow, "J": j, "MACD": macd, "momentum": momentum,
                    "white_yellow_state": state, "above_ma60": above, "amount20_cny": amount20})
    return out


def amount_tier(value):
    if not positive(value):
        return "UNKNOWN"
    if value < 50_000_000:
        return "AMT_LT_50M"
    if value <= 200_000_000:
        return "AMT_50M_200M"
    if value <= 500_000_000:
        return "AMT_200M_500M"
    return "AMT_GT_500M"


def breadth_at(levels_by_security, at):
    known = [rows[at]["above_ma60"] for rows in levels_by_security.values()
             if rows[at]["above_ma60"] is not None]
    if len(known) < 50:
        return {"numerator": sum(known), "denominator": len(known), "ratio": None,
                "bucket": "UNKNOWN", "state": "BREADTH_INSUFFICIENT_DENOM"}
    ratio = sum(known) / len(known)
    bucket = "BREADTH_LOW" if ratio < 0.30 else "BREADTH_MID" if ratio < 0.60 else "BREADTH_HIGH"
    return {"numerator": sum(known), "denominator": len(known), "ratio": ratio, "bucket": bucket, "state": "OBSERVED"}


def strata(level, breadth):
    white, yellow = level["W"], level["Y"]
    trend = "UNKNOWN" if white is None or yellow is None else "W_GT_Y" if white > yellow else "W_LE_Y"
    amount = level["amount20_cny"]
    return {"CTRL_POOL_MA60_BREADTH_PROXY_AT_D": breadth,
            "AMOUNT20_TIER_AT_D": amount_tier(amount), "amount20_cny_D": amount,
            "WY_TREND_REGIME_AT_D": trend}


def leg(parser, bars):
    active = [bar for bar in bars if bar.status != parser.LEGAL_HALT]
    vol = [bar.vol for bar in active]
    known = bool(vol) and all(positive(v) for v in vol)
    total = sum(vol) if known else None
    return {"leg_bar_cnt": len(active), "leg_suspended_days_cnt": len(bars) - len(active),
            "leg_vol_sum": total, "peak_share": max(vol) / total if known else None,
            "volume_state": "OBSERVED" if known else "UNKNOWN"}


def _ratio(leg1, leg2):
    if leg1["leg_vol_sum"] is None or leg2["leg_vol_sum"] is None:
        return None, "UNKNOWN"
    ratio = (leg2["leg_vol_sum"] / leg2["leg_bar_cnt"]) / (leg1["leg_vol_sum"] / leg1["leg_bar_cnt"])
    return ratio, "LT_0P7" if ratio < 0.7 else "GE_0P7_LE_1P0" if ratio <= 1.0 else "GT_1P0"


@dataclass(frozen=True)
class Episode:
    key: str
    security: str
    day: str
    at: int
    start: int
    anchors: tuple
    eligibility: str
    weekly: str
    vol_bin: str
    vector: tuple
    snapshot: dict
    outcome: dict

    @property
    def eligible(self):
        return self.eligibility == "ELIGIBLE_AT_D"

    @property
    def label(self):
        return self.outcome["primary_outcome"]


def _label_record(parser, state, label, end=None, reason=None):
    return {"observation_status": state, "primary_outcome": label, "censor_reason": reason,
            "end_date": end, "known_at": parser.stamp(end) if end else None,
            "namespace": "POST_D_AUDIT_ONLY"}


def outcomes(parser, bars, at, low, high, key, eligible, source_end):
    """Only close-first decisions on an unbroken known prefix can enter K."""
    if not eligible:
        return _label_record(parser, "NOT_APPLICABLE", None), []
    result = None
    events = []
    prev = bars[at].c
    breakout_at = None
    unknown_at = None
    for ix in range(at + 1, min(at + 21, len(bars))):
        bar = bars[ix]
        if bar.status == parser.LEGAL_HALT:
            continue
        if not bar.has_price:
            if unknown_at is None:
                unknown_at = bar.day
            continue
        for flag in parser.flags_for(bar, low, high):
            events.append({"type": flag, "episode_id": key, "event_date": bar.day, "known_at": parser.stamp(bar.day)})
        if result is None and unknown_at is None:
            if bar.c < low:
                result = _label_record(parser, "TERMINAL_OBSERVED", K[1], bar.day)
            elif bar.c > high and valid(prev) and prev <= high:
                result = _label_record(parser, "TERMINAL_OBSERVED", K[0], bar.day)
                breakout_at = ix
            elif bar.c > high and valid(prev) and prev > high:
                events.append({"type": "ALREADY_ABOVE_REFERENCE", "episode_id": key,
                               "event_date": bar.day, "known_at": parser.stamp(bar.day)})
        if breakout_at is not None and ix > breakout_at and bar.c > high and valid(prev) and prev <= high:
            events.append({"type": "REBREAK_REFERENCE", "episode_id": key,
                           "event_date": bar.day, "known_at": parser.stamp(bar.day)})
        prev = bar.c
    if result is None:
        if unknown_at is not None:
            result = _label_record(parser, "DATA_UNKNOWN", "DATA_UNKNOWN", unknown_at, "MISSING_REQUIRED_PRICE")
        elif at + 20 < len(bars):
            result = _label_record(parser, "TERMINAL_OBSERVED", K[2], bars[at + 20].day)
        elif bars[-1].day == source_end:
            result = _label_record(parser, "CENSORED", "AUTHORIZED_SOURCE_END", source_end, "AUTHORIZED_SOURCE_END")
        else:
            result = _label_record(parser, "ONGOING", None)
    if breakout_at is not None:
        b = bars[breakout_at]
        event_id = f"{key}:{b.day}:B"
        events.append({"type": "B", "episode_id": key, "event_id": event_id, "event_date": b.day,
                       "known_at": parser.stamp(b.day), "B_plus_1_state": "NOT_YET_OBSERVABLE"})
        if breakout_at + 1 < len(bars):
            following = bars[breakout_at + 1]
            next_day = parser.counterevidence(
                {"episode_id": key, "source_version": parser.VERSION}, {"event_id": event_id}, b, following
            )
            events.append({"type": "B_PLUS_1", **next_day})
    events.sort(key=lambda e: (e["event_date"], e["type"]))
    return result, events


def _weekly(parser, weekly, at):
    week_ends, pivots = weekly
    w_d = next((day for day in reversed(week_ends) if day <= at), None)
    known = [p for p in pivots if w_d is not None and p.known <= w_d]
    lows = [p for p in known if p.side == "LOW"][-2:]
    highs = [p for p in known if p.side == "HIGH"][-2:]
    bucket = "UNKNOWN_CONTEXT"
    if len(lows) == len(highs) == 2:
        direction = [parser.sign(side[1].price - side[0].price) for side in (lows, highs)]
        bucket = parser.W_BINS[0] if direction == [1, 1] else parser.W_BINS[1] if direction == [-1, -1] else parser.W_BINS[2]
    return bucket, [p.id for p in (*lows, *highs)], w_d


def build_security(parser, calendar, bars, levels_at, security, *, cut=None):
    cutoff = calendar[-1] if cut is None else calendar[cut]
    days = parser.known_rows(calendar, bars, cutoff)
    ordinals = {bar.day: i for i, bar in enumerate(days)}
    weeks = parser.closed_weeks(calendar, days, cutoff)
    daily, daily_tags = parser.pivot_stream(days, 3, parser.DAILY, cutoff)
    weekly, week_tags = parser.pivot_stream(weeks, 2, parser.WEEKLY, cutoff)
    week_info = ([w.day for w in weeks], weekly)
    pending = defaultdict(list)
    events = []
    for pivots in parser.possibilities(daily):
        l0, h1, l1 = (ordinals[p.center] for p in pivots)
        d = max(p.known for p in pivots)
        at = ordinals[d]
        if d < DIAGNOSTIC:
            continue
        eligibility, reason = parser.eligibility(l0, h1, l1, days, at)
        if eligibility == "ELIGIBLE":
            eligibility = "ELIGIBLE_AT_D"
        key = ":".join((security, *(p.center for p in pivots), d))
        a = leg(parser, days[l0 + 1:h1 + 1])
        b = leg(parser, days[h1 + 1:l1 + 1])
        c = leg(parser, days[l1 + 1:at + 1])
        ratio, vol_bin = _ratio(a, b)
        root, high, second = (p.price for p in pivots)
        depth = (high - second) / (high - root) if high > root else None
        vector = (depth, ratio / (1 + ratio) if ratio is not None else None, a["peak_share"])
        weekly_bin, week_ids, w_d = _weekly(parser, week_info, d)
        lines = levels_at[at]
        w, y = lines["W"], lines["Y"]
        wick = [bar.day for bar in days[h1 + 1:at + 1]
                if "WICK_TOUCH_L0_HOLD" in parser.flags_for(bar, root, high)]
        outcome, event_tape = outcomes(parser, days, at, root, high, key, eligibility == "ELIGIBLE_AT_D", calendar[-1])
        flags = set(parser.flags_for(days[at], root, high))
        flags.add("RISK_CARD_UNKNOWN")
        if eligibility == "ELIGIBLE_AT_D" and abs(second - root) / root <= 0.005:
            flags.add("NEAR_EQUAL_LOW_0P5PCT")
        if any(row["type"] == "B" for row in event_tape):
            breakout = next(row for row in event_tape if row["type"] == "B")
            ix = ordinals[breakout["event_date"]]
            breakout["post_D_leg3"] = leg(parser, days[l1 + 1:ix + 1])
            peak = next((p for p in daily if breakout["event_date"] < p.center and p.side == "HIGH"
                         and p.segment == pivots[2].segment), None)
            if peak is not None:
                event_tape.append({"type": "POSTERIOR_PEAK_2", "episode_id": key,
                                   "event_date": peak.center, "known_at": parser.stamp(peak.known),
                                   "pivot": peak.record()})
        for row in event_tape:
            row["namespace"] = "POST_D_AUDIT_ONLY"
        events.extend(event_tape)
        snapshot = {
            "security": security, "episode_id": key, "D": d, "D_session_idx": at,
            "t_D": parser.stamp(d), "w_D": parser.stamp(w_d) if w_d else None,
            "clock_basis": "FROZEN_BAR_CLOSE_CAUSAL_PROXY", "source_version": parser.VERSION,
            "geometry": {role: {"pivot_type": p.side, "pivot_session_idx": ordinals[p.center],
                                 "pivot_hfq": p.price, "event_date": p.center, "confirm_date": p.confirm,
                                 "known_at": parser.stamp(p.known)}
                         for role, p in zip(ROLE_NAMES, pivots, strict=True)},
            "eligibility_status": eligibility, "eligibility_reason": reason,
            "parallel_flags_at_D": sorted(flags),
            "dimension_1": {"W_POS_AT_D": weekly_bin, "weekly_anchor_ids": week_ids},
            "dimension_2": {"retrace_depth_at_D": depth, "D_prefix_WICK": wick, "L1_hfq": second,
                            "W": w, "Y": y, "W_deviation": (second - w) / w if positive(w) else None,
                            "Y_deviation": (second - y) / y if positive(y) else None,
                            "white_yellow_state": lines["white_yellow_state"]},
            "dimension_3": {"vol_mean_ratio_leg2_to_leg1": ratio, "LEG2_VOL_SHRINK_AT_D": vol_bin,
                            "leg1_peak_vol_share": a["peak_share"], "legs_asof_D": [a, b, c],
                            "J": lines["J"], "MACD": lines["MACD"], "V21_IND_INIT_E1": lines["momentum"]},
            "dimension_4": {"L4_source_state": days[at].status, "semantic_predicates": "UNRESOLVED_PREDICATE",
                            "F0_RAW_ohlc_at_D": days[at].raw_ohlc, "F1_HFQ_ohlc_at_D": [days[at].o, days[at].h, days[at].l, days[at].c],
                            "B_PLUS_1": "NOT_YET_OBSERVABLE"},
        }
        anchors = tuple((p.side, ordinals[p.center]) for p in pivots)
        pending[d].append(Episode(key, security, d, at, l0, anchors, eligibility, weekly_bin, vol_bin,
                                  vector, snapshot, outcome))
    counts = Counter()
    episodes = []
    for d in sorted(pending):
        arrivals = sorted(pending[d], key=lambda episode: episode.key)
        counts.update(e.eligibility for e in arrivals)
        total = sum(counts.values())
        for e in arrivals:
            e.snapshot["dimension_4"].update(
                N_attempt_self_asof_D=total,
                counts={i: counts[i] for i in ELIGIBILITY},
                shares={i: counts[i] / total for i in ELIGIBILITY},
            )
        episodes.extend(arrivals)
    return episodes, events, Counter(t["status"] for t in (*daily_tags, *week_tags))
