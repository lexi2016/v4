"""Window evidence and deterministic fair recall using the frozen Reader fields."""

from collections import Counter, deque
import re


LIMIT = 200
STREAMS = ("ORIGINAL_EVENTS", "R5_POSITIVE", "VOLUME_RATIO", "AMOUNT_RATIO")
EVENTS = ("B1", "B2", "B3", "BG", "up_gap", "violence_k")
WINDOW_CONTEXT = ("hold_yesterday_keyline", "break_yesterday_keyline")
WINDOW_COLUMNS = (
    "B1", "B2", "B3", "user_v1_B1", "user_v1_B2", "user_v1_B3",
    "BG", "up_gap", "hold_yesterday_keyline", "break_yesterday_keyline",
    "zge_white_line", "zge_yellow_line", "J", "BBI", "lowest_key_price", "vol_ratio_60", "amount_ratio_20",
    "is_limit_up_est", "limit_up_price_est", "price_limit_source",
)
WINDOW_DATES = ("20261123", "20261124", "20261125", "20261126", "20261127")
BASE_DATE = "20261120"
COLUMNS = [
    "symbol", "missing_slots_mask", "six_closes_complete", "r5",
    *EVENTS, *WINDOW_CONTEXT, "max_upday_vol_ratio_60", "max_upday_amount_ratio_20",
    "is_limit_up_est", "limit_up_price_est", "price_limit_source",
]


def any_event(statuses):
    if any(value is True for value in statuses):
        return True
    return False if all(value is False for value in statuses) else None


def tri_bit(value, ready):
    return bool(value) if ready and value in (0, 1) else None


def eligible_name(name):
    return isinstance(name, str) and bool(name.strip()) and not re.search(r"^(?:\*?ST|S\*?ST)|退", name.upper())


def window_row(code, history, calendar, source, formula_gate, ref):
    bars = {str(bar.trade_date): bar for bar in history}
    status = []
    max_vol = []
    max_amount = []
    missing = 0
    for i, date in enumerate(WINDOW_DATES):
        bar = bars.get(date)
        if bar is None:
            missing |= 1 << i
            status.append([None] * (len(EVENTS) + len(WINDOW_CONTEXT)))
            continue
        day = calendar.index(date)
        prefix = [bars.get(d) for d in calendar[:day + 1]]
        recent = prefix[-9:]
        prev = prefix[-2]
        bars_n = ref["history_bars"] - sum(d in bars for d in WINDOW_DATES[i + 1:])
        raw = tuple(source.num(getattr(bar, f"B{j}")) for j in (1, 2, 3))
        if raw != tuple(source.num(getattr(bar, f"user_v1_B{j}")) for j in (1, 2, 3)):
            raise ValueError(f"FORMULA_PARITY:{code}:{date}")
        ohlc = source.all_positive((bar.open, bar.high, bar.low, bar.close))
        valid_recent = all(point is not None and source.all_positive((point.high, point.low, point.close))
                           for point in recent)
        volumes = [p.volume if p is not None else None for p in recent[-6:]]
        event = list(formula_gate(raw, bars_n, source.num(bar.zge_white_line),
                     source.num(bar.zge_yellow_line), source.num(bar.J), volumes, valid_recent))
        # BG uses a V4 carried-state formula and published warmup excludes synthetic zeros.
        event.append(tri_bit(source.num(bar.BG), bars_n >= 114 and valid_recent
                             and source.all_positive((bar.zge_white_line, bar.zge_yellow_line))
                             and source.num(bar.J) is not None and source.all_positive(volumes)))
        comparison = ohlc and prev is not None and source.all_positive((prev.high, prev.low, prev.close))
        event.append(tri_bit(source.num(bar.up_gap), comparison))
        prior = prefix[-25:]
        violence = None
        if len(prior) == 25 and all(p is not None and source.all_positive(
            (p.open, p.high, p.low, p.close, p.volume)) and source.num(p.amount) is not None
                and source.num(p.pct_chg) is not None for p in prior):
            candles = [source.DailyData(p.ts_code, str(p.trade_date), p.open, p.high, p.low, p.close,
                                       p.volume, p.amount, p.pct_chg) for p in prior]
            violence = any(point["is_latest"] for point in source.detect_violence_k(candles))
        event.append(violence)
        keyed = comparison and source.all_positive((prev.lowest_key_price,))
        status.append([*event, *(tri_bit(source.num(getattr(bar, name)), keyed) for name in WINDOW_CONTEXT)])
        change = source.num(bar.pct_chg)
        if ohlc and change is not None and change > 0:
            for target, field in ((max_vol, "vol_ratio_60"), (max_amount, "amount_ratio_20")):
                ratio = source.num(getattr(bar, field))
                if ratio is not None:
                    target.append(ratio)
    closes = [source.num(bars[d].close) if d in bars else None for d in (BASE_DATE, *WINDOW_DATES)]
    r5 = closes[-1] / closes[0] - 1 if source.all_positive((closes[0], closes[-1])) else None
    event = [any_event(series) for series in zip(*status, strict=True)]
    raw_ratios = [max(series, default=None) for series in (max_vol, max_amount)]
    return [code, missing, source.all_positive(closes), r5, *event, *raw_ratios, None, None, None]


def ranked_streams(rows):
    index = {key: i for i, key in enumerate(COLUMNS)}
    score = lambda row, key: row[index[key]]
    streams = {key: [] for key in STREAMS}
    for row in rows:
        symbol = row[0]
        event = sum(score(row, field) is True for field in EVENTS)
        if event:
            streams[STREAMS[0]].append((-event, symbol))
        for name, field, minimum in (
            (STREAMS[1], "r5", 0), (STREAMS[2], "max_upday_vol_ratio_60", 1),
            (STREAMS[3], "max_upday_amount_ratio_20", 1),
        ):
            value = score(row, field)
            if value is not None and value > minimum:
                streams[name].append((-value, symbol))
    return {name: [code for _, code in sorted(stream)] for name, stream in streams.items()}


def recall(rows, refs, other, veto):
    streams = ranked_streams(rows)
    candidates = set().union(*streams.values())
    valid = set()
    rejected = {}
    for code in sorted(candidates):
        ref = refs[code]
        confirmed = [name for name in ("structure_break_veto", "distribution_veto") if ref[name] is True]
        if code in veto or confirmed:
            veto.setdefault(code, []).extend(confirmed)
        elif code in other:
            rejected[code] = "OTHER_CHANNEL"
        elif not code.endswith((".SH", ".SZ")) or not eligible_name(ref["name"]):
            rejected[code] = "MARKET_OR_NAME_RISK"
        elif any(ref[name] is not False for name in ("structure_break_veto", "distribution_veto")):
            rejected[code] = "VETO_UNKNOWN"
        elif ref["white_yellow_position"] not in ("A", "D"):
            rejected[code] = "WY_NON_A_D"
        else:
            valid.add(code)
    queues = {name: deque(code for code in stream if code in valid) for name, stream in streams.items()}
    order = []
    seen = set()
    while any(queues.values()):
        for name, queue in queues.items():
            while queue and queue[0] in seen:
                queue.popleft()
            if queue:
                code = queue.popleft()
                seen.add(code)
                order.append([code, name, "OBSERVE_ONLY" if refs[code]["white_yellow_position"] == "D" else "RESEARCH"])
    return {
        "eligible_by_stream": {name: sum(code in valid for code in stream) for name, stream in streams.items()},
        "ranked_by_stream": {name: len(stream) for name, stream in streams.items()},
        "selected": order[:LIMIT], "DEFERRED_CAPACITY": [item[0] for item in order[LIMIT:]],
        "hard_veto_avoid_list": [[code, sorted(set(why))] for code, why in sorted(veto.items())],
        "filter_counts": dict(Counter(rejected.values())),
    }
