"""Frozen V21_CAUSAL_FIXTURES_V1 generator, interventions and assertions."""
from dataclasses import replace
from datetime import date, timedelta

from pipeline import Episode, Graph, LABELS, build_security, freeze, score_ledger, sha, stable

SYMBOLS = ("600001.SH", "600002.SH", "600003.SH")
LABEL_A, LABEL_B, LABEL_C = LABELS
WAVE = (10.0, 9.5, 9.0, 8.6, 8.0, 8.7, 9.1, 9.8, 12.0, 11.0, 10.5, 9.8, 9.0, 9.2, 9.5, 9.7, 10.0, 10.2)
WAVE_END = (12.8, 13.0, 13.5)
WAVE_OFFSETS = (160, 260, 360)
SYNTH_FIRST = "2018-06-01"
SYNTH_LAST = "2020-12-31"

SPECS = (
    ("C1", "FAIL_C1_POST_D_LEAK", "Three fixed 2018–2020 synthetic daily securities, 2019 wave offsets 160/260/360, "
     "11 confirmed legal halts before and after each wave. Current first-security D is 375. Replace every post-D "
     "OHLCV for all securities with positive, deterministic 25+0.019*i+k OHLC and 80000+i+k volume. Compare all five "
     "D dimensions, as-of cluster, reference, membership, delta1, P/B1/B0. Require a defined delta1/P/B1."),
    ("C2", "FAIL_C2_RETROACTIVE_CLUSTER", "Same-security synthetic structures at 160 and 205 remain independent "
     "at D=205. Append late structure at 220 rooted at 159 to join both. Assert changed final component and byte-equal "
     "pre-existing D snapshot, prediction and scored membership at 205."),
    ("C3", "FAIL_C3_SELF_IN_PEER_LEAK", "Three fixed synthetic securities with two mature clusters each. Rotate only "
     "the legal labels of the current security's history through the three classes. Require equal H/J/Y sets, B1/B0 and "
     "d_peer (and a changed P)."),
    ("C4", "FAIL_C4_EARLY_MATURITY_LEAK", "History D=120 has confirmed breakthrough at D+2 but crosses separate "
     "20-session threshold. Current D=140 excludes it in both H sets. D=141 admits it in both; all other constraints hold."),
    ("C5", "FAIL_C5_MISSING_COERCED", "Fixed L0/H1/L1 wave with separate price gap before outcome, invalid B+1 volume "
     "after confirmed breakout, early authorized source end, and unconfirmed missing price before white/yellow. Require "
     "unknown/censor/coverage responses and retention of the confirmed prefix event."),
    ("C6", "FAIL_C6_B1_BACKFLOW", "Fixed first breakout after D. Change only B+1 close/open/high/low and volume, "
     "turn B+1 into falling high-volume day. Before B+1, require NOT_YET_OBSERVABLE; after it, require a real changed "
     "fact ratio/bucket/body sign while all five D dimensions and frozen prediction remain equal."),
)


def weekdays(first, last):
    day = date.fromisoformat(first)
    end = date.fromisoformat(last)
    out = []
    while day <= end:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return tuple(out)


def observed(parser, day, close, volume=1000, opening=None):
    o = close if opening is None else opening
    return parser.Bar(day, "OBSERVED", o, max(o, close) + 0.25, min(o, close) - 0.25, close, volume)


def inspect(condition, checks, description):
    checks.append({"check": description, "pass": bool(condition)})
    if not condition:
        raise AssertionError(description)


def synthetic_series(parser, calendar, symbol_index, offsets, *, breaks=True, separate=False):
    bars = [observed(parser, d, 10.0) for d in calendar]
    for offset in offsets:
        pattern = (*WAVE, *WAVE_END) if breaks else WAVE
        for i, close in enumerate(pattern):
            day = calendar[offset + i]
            vol = 1000 + symbol_index * ((i + 1) % 7) * 40
            if 9 <= i <= 12:
                vol = (85 * (1000 + 90 * symbol_index)) // 100
            bars[offset + i] = observed(parser, day, close, vol)
        if separate:
            for i in (*range(offset-12, offset-1), *range(offset+21, offset+32)):
                bars[i] = parser.Bar(calendar[i], parser.LEGAL_HALT)
    return bars


def find_wave(episodes, calendar, symbol, offset):
    key = ":".join((symbol, *(calendar[offset + i] for i in (4, 8, 12, 15))))
    return next(e for e in episodes if e.key == key)


def c1(parser, carrier, checks):
    cal = weekdays(SYNTH_FIRST, SYNTH_LAST)
    cutoff = WAVE_OFFSETS[-1] + 15
    unchanged, perturbed = [], []
    for k, symbol in enumerate(SYMBOLS):
        bars = synthetic_series(parser, cal, k, WAVE_OFFSETS, separate=True)
        other = [*bars[:cutoff+1], *(observed(parser, cal[i], 25 + 0.019 * i + k, 80000 + i + k,
                                                   opening=24.5 + 0.019 * i + k)
                                     for i in range(cutoff+1, len(cal)))]
        unchanged.extend(build_security(parser, carrier, cal, bars, symbol)[0])
        perturbed.extend(build_security(parser, carrier, cal, other, symbol)[0])
    key = find_wave(unchanged, cal, SYMBOLS[0], WAVE_OFFSETS[-1]).key
    first = freeze(unchanged, SYMBOLS)[0][key]
    second = freeze(perturbed, SYMBOLS)[0][key]
    p = first["prediction_asof_D"]
    inspect(p and p["delta1"]["status"] == p["delta2"]["status"] == "DEFINED"
            and first["reference_set_asof_D"], checks, "nonempty reference and both defined estimates")
    inspect(stable(first) == stable(second), checks, "all five dimensions, representative, references and predictions byte-equal")
    return {"episode_id": key, "reference_count": len(first["reference_set_asof_D"]), "D_freeze_sha256": sha(stable(first)),
            "reference_evidence": p}


def node(parser, cal, s, at, start, label, *, key=None, anchor=None):
    day = cal[at]
    key = key or f"{s}::{day}"
    return Episode(key, s, day, at, start, (anchor or key,), True, parser.stamp(day),
                   (0.20 + 0.0003 * at, 0.34 + 0.0003 * start, 0.15 + int(s[5]) * 0.03),
                   parser.W_BINS[-1], parser.V_BINS[0], label, parser.stamp(cal[at+2]), {"D": day})


def labeled_history(parser, cal, offsets=(50, 98)):
    return [node(parser, cal, s, at, at - 4, LABELS[(k + j) % 3])
            for k, s in enumerate(SYMBOLS) for j, at in enumerate(offsets)]


def c2(parser, carrier, checks):
    cal = weekdays("2019-01-02", "2020-12-31")
    old = node(parser, cal, SYMBOLS[0], 160, 145, LABEL_C)
    target = node(parser, cal, SYMBOLS[0], 205, 182, LABEL_A)
    bridge = node(parser, cal, SYMBOLS[0], 220, 159, LABEL_B)
    prefix = [*labeled_history(parser, cal), old, target]
    first, graph_first = freeze(prefix, SYMBOLS)
    combined = [*prefix, bridge]
    second, graph_second = freeze(combined, SYMBOLS)
    inspect(graph_first[target.security][target.key] == [target.key]
            and set(graph_second[target.security][old.key]) == {old.key, target.key, bridge.key}, checks,
            "post-D node actually joins both formerly independent components")
    previous = next(r for r in score_ledger(prefix, first) if r["episode_id"] == target.key)
    later = next(r for r in score_ledger(combined, second) if r["episode_id"] == target.key)
    inspect(previous["delta2"]["status"] == "SCORED" and stable(previous) == stable(later)
            and stable(first[target.key]) == stable(second[target.key]), checks, "fully scored old row and as-of prediction held fixed")
    return {"episode_id": target.key, "before_cluster": graph_first[target.security][target.key],
            "final_cluster": graph_second[target.security][old.key], "frozen_row_sha256": sha(stable(previous))}


def c3(parser, carrier, checks):
    cal = weekdays("2019-01-02", "2020-12-31")
    target = node(parser, cal, SYMBOLS[0], 155, 147, LABEL_A)
    history = labeled_history(parser, cal)
    altered = [replace(n, label=LABELS[(LABELS.index(n.label) + 1) % len(LABELS)])
               if n.security == target.security else n for n in history]
    a = freeze([*history, target], SYMBOLS)[0][target.key]["prediction_asof_D"]
    b = freeze([*altered, target], SYMBOLS)[0][target.key]["prediction_asof_D"]
    inspect(a["delta1"]["status"] == a["delta2"]["status"] == "DEFINED"
            and a["delta2"]["reference_rules"] == b["delta2"]["reference_rules"], checks, "defined estimates and unchanged H/J/Y")
    inspect(stable(a["delta2"]["B1"]) == stable(b["delta2"]["B1"])
            and stable(a["delta2"]["B0"]) == stable(b["delta2"]["B0"])
            and stable(a["delta1"]["d_peer"]) == stable(b["delta1"]["d_peer"])
            and stable(a["delta2"]["P"]) != stable(b["delta2"]["P"]), checks, "isolation with changed self distribution")
    return {"episode_id": target.key, "before": a, "after": b}


def c4(parser, carrier, checks):
    cal = weekdays("2019-01-02", "2020-12-31")
    # Target is a different security so this test is independent of dependency-graph exclusion.
    target_s = SYMBOLS[0]
    witness = node(parser, cal, SYMBOLS[1], 120, 112, LABEL_A)
    support = [*labeled_history(parser, cal, offsets=(35, 74)), witness]
    traces = {}
    for t in (139, 140, 141):
        target = node(parser, cal, target_s, t, t-2, LABEL_A)
        row = freeze([*support, target], SYMBOLS)[0][target.key]
        evidence = row["prediction_asof_D"]
        traces[t] = {j: evidence[j]["reference_rules"]["H"] for j in ("delta1", "delta2")}
        for j in ("delta1", "delta2"):
            endpoint = evidence[j]
            h = endpoint["reference_rules"]["H"]["2019"][witness.security]
            inspect(endpoint["status"] == "DEFINED" and witness.label_known < target.known_at
                    and (witness.key in h) == (t == 141), checks, f"{j} maturity at session {t}")
    return {"witness": witness.key, "outcome_known": witness.label_known, "H_by_current_session": traces}


def c5(parser, carrier, checks):
    cal = weekdays(SYNTH_FIRST, SYNTH_LAST)
    symbol = SYMBOLS[0]
    offset = 150
    base = synthetic_series(parser, cal, 0, (offset,), breaks=True)
    no_break = synthetic_series(parser, cal, 0, (offset,), breaks=False)
    missing_path = list(no_break)
    missing_path[offset+17] = parser.Bar(cal[offset+17], "MISSING_DAILY_OBSERVATION")
    invalid_vol = list(base)
    invalid_vol[offset+19] = replace(invalid_vol[offset+19], vol=None)
    white_gap = list(base)
    white_gap[100] = parser.Bar(cal[100], "MISSING_DAILY_OBSERVATION")
    cases = {}
    for case, bars, calendar in (("valid", base, cal), ("missing_before_outcome", missing_path, cal),
                                 ("invalid_next_volume", invalid_vol, cal),
                                 ("early_source_end", no_break[:offset+19], cal[:offset+19]),
                                 ("white_yellow_gap", white_gap, cal)):
        episodes, events = build_security(parser, carrier, calendar, bars, symbol)
        ep = find_wave(episodes, cal, symbol, offset)
        b1 = next((e for e in events if e["episode_id"] == ep.key and e["type"] == "B_PLUS_1"), None)
        cases[case] = {"label": ep.label, "B_plus_1": b1, "lines": ep.snapshot["dimension_2"],
                       "future": ep.outcome_audit}
    inspect(cases["missing_before_outcome"]["label"] is None, checks, "confirmed missing price does not yield a success or no-event label")
    inspect(cases["invalid_next_volume"]["B_plus_1"]["vol_ratio_bin"] == "UNKNOWN"
            and cases["invalid_next_volume"]["label"] == LABEL_A, checks, "volume unknown while confirmed breakout label survives")
    inspect(cases["early_source_end"]["label"] is None
            and cases["early_source_end"]["future"]["censor_reason"] == "AUTHORIZED_SOURCE_END", checks, "source end remains censored")
    a, b = cases["valid"]["lines"], cases["white_yellow_gap"]["lines"]
    inspect(b["W"] is None and b["Y"] is None and (carrier is None or (a["W"] is not None and a["Y"] is not None)),
            checks, "true white/yellow gap remains unknown; verified available carrier has finite clean control")
    return cases


def c6(parser, carrier, checks):
    cal = weekdays(SYNTH_FIRST, SYNTH_LAST)
    symbol = SYMBOLS[0]
    offset = 230
    original = synthetic_series(parser, cal, 0, (offset,))
    modified = list(original)
    modified[offset+19] = observed(parser, cal[offset+19], 11.0, 250000, opening=13.8)
    # Earlier version gets strictly positive price/volume and a different ratio bucket.
    original[offset+19] = observed(parser, cal[offset+19], 13.0, 200)
    baseline, original_events = build_security(parser, carrier, cal, original, symbol)
    treated, modified_events = build_security(parser, carrier, cal, modified, symbol)
    prefix, prefix_events = build_security(parser, carrier, cal, modified, symbol, as_of=cal[offset+18])
    key = find_wave(baseline, cal, symbol, offset).key
    history = labeled_history(parser, cal, offsets=(150, 200))
    # Test target's real D and event tape. Support can be undefined here because C1 requires a defined comparator.
    base_lock = freeze([*baseline, *history], SYMBOLS)[0][key]
    treated_lock = freeze([*treated, *history], SYMBOLS)[0][key]
    short_lock = freeze([*prefix, *history], SYMBOLS)[0][key]
    inspect(base_lock == treated_lock == short_lock and base_lock["membership"]["primary_E"],
            checks, "all five D dimensions and frozen ledger identical in full and bounded runs")
    relevant = lambda tape: [e for e in tape if e["episode_id"] == key and e["type"] in ("B", "B_PLUS_1")]
    before, a, b = map(relevant, (prefix_events, original_events, modified_events))
    inspect(len(before) == 1 and before[0]["B_plus_1_state"] == "NOT_YET_OBSERVABLE"
            and len(a) == len(b) == 2 and a[0] == b[0] and a[1]["event_date"] == b[1]["event_date"]
            and a[1]["vol_ratio_bin"] == "LT_0P5" and b[1]["vol_ratio_bin"] == "GE_0P75"
            and a[1]["body_sign"] == 0 and b[1]["body_sign"] == -1,
            checks, "only independent B+1 tape accrues changed volume and body facts")
    return {"episode_id": key, "D_freeze_sha256": sha(stable(base_lock)), "before_event": before, "reference": a, "treated": b}


TESTS = (c1, c2, c3, c4, c5, c6)
