"""Once-executed, frozen causal interventions. Each check records one boolean."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from market import Episode, K, amount_tier, breadth_at, build_security, leg, levels, outcomes, strata
from study import AGE_BINS, PRIOR, causal_acceptance, freeze, history_window, predictions, score

SYMBOLS = ("600001.SH", "600002.SH", "600003.SH")
WAVE = (10., 9.5, 9., 8.6, 8., 8.7, 9.1, 9.8, 12., 11., 10.5, 9.8, 9., 9.2, 9.5, 9.7, 10., 10.2, 12.8, 13., 13.5)
OFFSETS = (160, 260, 360)
SPEC = (
    ("C1", "POST_D_PERTURB_INVARIANCE", "Three securities, three physical waves with isolated 11-halt margins, D=375. Replace all post-D OHLCV/amount. Assert support, then equality of every named D component."),
    ("C2", "FUTURE_ACCEPTANCE_NON_RETROACTIVITY", "Three securities with valid nodes D155/D201, target D280. Append a D365 isolated eligible target and compare old membership, H references, prediction and score."),
    ("C3", "LEAVE_ONE_SECURITY_OUT_ISOLATION", "Three securities with D155/D201 nodes and target D280. Cycle the current security history labels among K. Check real change of self probabilities and equality of peers."),
    ("C4", "UNIFORM_20D_MATURITY_AND_MAX_AGE_CLOCK", "D1050, eight accepted cross-security witnesses at ages 20,21,250,251,500,501,750,751 plus two own and a same-bin third peer per age band. Check both H and each bin/weight."),
    ("C5", "MISSING_NEVER_COUNTS_AS_SUCCESS", "Nontrade halts, true gaps, one zero-vol, no white/yellow source, early source end, a confirmed breakout preceding gap, and structure-ledger retention. Assert each state atomically."),
    ("C6", "B_PLUS_1_NO_BACKFLOW_TO_D", "Physical D245 and B248. B+1 close/open/volume replace 13/13/200 with 11/13.8/250000. Independent accepted and held-back targets, a D230 blocker in second case. Compare full, treated, and B-bounded cut."),
    ("C7", "CAUSAL_COOLDOWN_ENVELOPE_AND_NON_EXTENSION", "Four hand-specified legal N inputs for containment, shared physical high, rejected non-extension, and ineligible non-blocker."),
    ("C8", "V41_STRATIFICATION_CAUSALITY_AND_UNIT_CHECK", "52 synthetic control series Rising/Falling, D280, isolated halt at 270, price gap or invalid amounts in variants. Perturb post-D series, independently assert breadth, amount and W/Y; re-evaluate same accepted/reference/score membership."),
)


def date_range(n, start=date(2018, 6, 1)):
    cursor = start
    days = []
    while len(days) < n:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    if days[-1] > "2023-12-29":
        raise ValueError("fixture outside authorized calendar identity")
    return tuple(days)


def bar(parser, day, close, vol=1_000, opening=None):
    opening = close if opening is None else opening
    return parser.Bar(day, "OBSERVED", opening, max(opening, close) + 0.25,
                      min(opening, close) - 0.25, close, vol)


def series(parser, cal, index, offsets, *, isolate):
    prices = [bar(parser, d, 10.) for d in cal]
    for offset in offsets:
        for n, value in enumerate(WAVE):
            vol = 1000 + index * ((n + 1) % 7) * 40
            if 9 <= n <= 12:
                vol = (85 * (1000 + 90 * index)) // 100
            prices[offset + n] = bar(parser, cal[offset + n], value, vol)
        if isolate:
            for j in (*range(offset - 12, offset - 1), *range(offset + 21, offset + 32)):
                prices[j] = parser.Bar(cal[j], parser.LEGAL_HALT)
    return prices


def node(parser, cal, symbol, at, left, label=K[0], *, high=None, eligible=True, suffix=""):
    day = cal[at]
    key = f"{symbol}:{day}:{left}{suffix}"
    geometric = "ELIGIBLE_AT_D" if eligible else "INELIGIBLE_GEOMETRY"
    known = parser.stamp(cal[at + 2]) if label in K else None
    pivots = (("LOW", left), ("HIGH", left + 3 if high is None else high), ("LOW", at - 3))
    return Episode(key, symbol, day, at, left, pivots, geometric, "UNKNOWN_CONTEXT", "GE_0P7_LE_1P0",
                   (.62, .45, .24), {"t_D": parser.stamp(day), "D": day},
                   {"primary_outcome": label, "known_at": known})


def assert_equal_refs(check, first, other, prefix):
    for key in ("H", "J", "A_bins"):
        check(f"{prefix}_{key}_equal", first[key] == other[key])


def wave_key(cal, sym, offset):
    return ":".join((sym, *(cal[offset + i] for i in (4, 8, 12, 15))))


def with_levels(parser, carrier, cal, bars, symbol, amounts=None, cut=None):
    aux = levels(parser, carrier, symbol, bars, amounts if amounts is not None else [100_000] * len(cal))
    rows, tape, _ = build_security(parser, cal, bars, aux, symbol, cut=cut)
    return rows, tape, aux


def c1(parser, carrier, check):
    cal = date_range(600)
    d = OFFSETS[-1] + 15
    before, after, a_aux, b_aux = [], [], {}, {}
    for index, sym in enumerate(SYMBOLS):
        base = series(parser, cal, index, OFFSETS, isolate=True)
        changed = [*base[:d + 1], *(bar(parser, cal[i], 25 + .019 * i + index, 80000 + i + index)
                                     for i in range(d + 1, len(cal)))]
        one, _, a_aux[sym] = with_levels(parser, carrier, cal, base, sym)
        two, _, b_aux[sym] = with_levels(parser, carrier, cal, changed, sym,
                                          [100_000] * (d + 1) + [700_000] * (len(cal) - d - 1))
        before.extend(one)
        after.extend(two)
    key = wave_key(cal, SYMBOLS[0], OFFSETS[-1])
    aa = freeze(before, SYMBOLS, a_aux)[key]
    bb = freeze(after, SYMBOLS, b_aux)[key]
    check("target_in_primary_E", aa["acceptance"]["primary_E"])
    check("nonempty_common_bins_1", bool(aa["delta1"]["A_bins"]))
    check("nonempty_common_bins_2", bool(aa["delta2_prediction"]["A_bins"]))
    check("delta1_defined", aa["delta1"].get("delta1") is not None)
    check("P_defined", aa["delta2_prediction"].get("P") is not None)
    check("B1_defined", aa["delta2_prediction"].get("B1") is not None)
    check("D_snapshot_equal", aa["D_card"] == bb["D_card"])
    check("acceptance_equal", aa["acceptance"] == bb["acceptance"])
    assert_equal_refs(check, aa["delta1"], bb["delta1"], "delta1")
    assert_equal_refs(check, aa["delta2_prediction"], bb["delta2_prediction"], "delta2")
    check("delta1_equal", aa["delta1"]["delta1"] == bb["delta1"]["delta1"])
    check("P_equal", aa["delta2_prediction"]["P"] == bb["delta2_prediction"]["P"])
    check("B1_equal", aa["delta2_prediction"]["B1"] == bb["delta2_prediction"]["B1"])
    return {"key": key, "D_session_idx": d, "baseline": aa, "perturbed": bb}


def _tested_nodes(parser, cal):
    history = [node(parser, cal, s, t, t - 12, K[(i + n) % 3])
               for i, s in enumerate(SYMBOLS) for n, t in enumerate((155, 201))]
    return history, node(parser, cal, SYMBOLS[0], 280, 268, K[1])


def c2(parser, carrier, check):
    cal = date_range(410)
    hist, target = _tested_nodes(parser, cal)
    baseline = [*hist, target]
    newcomer = node(parser, cal, SYMBOLS[0], 365, 353, K[2])
    appended = [*baseline, newcomer]
    a, b = freeze(baseline, SYMBOLS), freeze(appended, SYMBOLS)
    check("newcomer_accepted", b[newcomer.key]["acceptance"]["primary_E"])
    check("old_delta1_supported", a[target.key]["A1"])
    check("old_delta2_prediction_defined", a[target.key]["A2_pred"])
    check("existing_membership_equal", all(row["acceptance"] == b[k]["acceptance"] for k, row in a.items()))
    check("existing_D_cards_equal", all(row["D_card"] == b[k]["D_card"] for k, row in a.items()))
    for endpoint in ("delta1", "delta2_prediction"):
        assert_equal_refs(check, a[target.key][endpoint], b[target.key][endpoint], endpoint)
        check(f"{endpoint}_prediction_equal", a[target.key][endpoint] == b[target.key][endpoint])
    score_a = score(baseline, a)
    score_b = [row for row in score(appended, b) if row["episode"] != newcomer.key]
    check("old_scored_delta2_nonempty", any(row["A2"] for row in score_a))
    check("existing_scored_rows_equal", score_a == score_b)
    return {"target": target.key, "newcomer": newcomer.key, "old_score_count": len(score_a)}


def c3(parser, carrier, check):
    cal = date_range(410)
    hist, target = _tested_nodes(parser, cal)
    changed = [replace(h, outcome={**h.outcome, "primary_outcome": K[(K.index(h.label) + 1) % 3]})
               if h.security == target.security else h for h in hist]
    a = freeze([*hist, target], SYMBOLS)[target.key]
    b = freeze([*changed, target], SYMBOLS)[target.key]
    check("first_endpoint_has_peer_distance", a["delta1"].get("d_peer") is not None)
    check("second_endpoint_has_peer_probabilities", a["delta2_prediction"].get("B1") is not None)
    check("self_P_changed", a["delta2_prediction"]["P"] != b["delta2_prediction"]["P"])
    for endpoint in ("delta1", "delta2_prediction"):
        assert_equal_refs(check, a[endpoint], b[endpoint], endpoint)
    check("B1_equal", a["delta2_prediction"]["B1"] == b["delta2_prediction"]["B1"])
    check("d_peer_equal", a["delta1"]["d_peer"] == b["delta1"]["d_peer"])
    return {"before_labels": [h.label for h in hist], "after_labels": [h.label for h in changed]}


def c4(parser, carrier, check):
    cal = date_range(1120)
    at = 1050
    target = node(parser, cal, SYMBOLS[0], at, at - 12)
    ages = (20, 21, 250, 251, 500, 501, 750, 751)
    witnesses = {age: node(parser, cal, f"601{n:03d}.SH", at - age, at - age - 12)
                 for n, age in enumerate(ages)}
    own = [node(parser, cal, target.security, at - age, at - age - 12) for age in (100, 200, 350, 450, 550, 650)]
    peers = [node(parser, cal, "605001.SH", at - age, at - age - 12) for age in (100, 350, 550)]
    nodes = [target, *witnesses.values(), *own, *peers]
    decision = causal_acceptance(nodes)
    for age, h in witnesses.items():
        check(f"age_{age}_history_ACC", decision[h.key]["primary_E"])
    check("current_ACC", decision[target.key]["primary_E"])
    accepted = sorted((h for h in nodes if decision[h.key]["primary_E"]), key=lambda n: (n.at, n.key))
    bounded, over = history_window(target, accepted, [n.at for n in accepted])
    check("excluded_by_max_age_count", over == 1)
    out = predictions(target, bounded)
    buckets = dict(zip(ages, (None, "AGE_SHORT", "AGE_SHORT", "AGE_MID", "AGE_MID", "AGE_LONG", "AGE_LONG", None), strict=True))
    for endpoint, row in enumerate(out, start=1):
        for age, intended_bin in buckets.items():
            h = witnesses[age]
            actual_bins = [a for a, members in row["H"].items() if h.key in members.get(h.security, ())]
            check(f"endpoint_{endpoint}_age_{age}_bin", actual_bins == ([] if intended_bin is None else [intended_bin]))
        check(f"endpoint_{endpoint}_all_bands_supported", tuple(row["A_bins"]) == AGE_BINS)
        for name in AGE_BINS:
            check(f"endpoint_{endpoint}_{name}_normalized_weight", row["weights"][name] == PRIOR[name] / 1.75)
    return {"target_D": at, "age_to_bin": buckets, "weights": out[0]["weights"]}


def c5(parser, carrier, check):
    cal = date_range(410)
    d = 260
    bars = [bar(parser, day, 10.) for day in cal]
    halts = list(bars)
    for i in range(d + 1, d + 13):
        halts[i] = parser.Bar.from_source(cal[i], None, None, [{"suspend_type": "S", "suspend_timing": "全天"}])
    halted_leg = leg(parser, halts[d:d + 13])
    check("leg_bar_count_active_only", halted_leg["leg_bar_cnt"] == 1)
    check("legal_halt_count", halted_leg["leg_suspended_days_cnt"] == 12)
    check("no_halt_fabricated_volume", halted_leg["leg_vol_sum"] == 1000)
    passed, _ = outcomes(parser, halts, d, 8., 12., "halt", True, cal[-1])
    check("legal_halts_preserve_20_session_clock", passed["end_date"] == cal[d + 20])
    check("confirmed_halts_do_not_trigger_DATA_UNKNOWN", passed["primary_outcome"] == K[2])
    halted_levels = levels(parser, carrier, SYMBOLS[0], halts, [100_000.] * len(cal))
    check("legal_halt_no_aux_output", halted_levels[d + 1]["J"] is None)
    check("known_halt_does_not_break_recursive_MACD", halted_levels[d + 13]["MACD"] is not None)
    bad = list(bars)
    bad[d + 2] = parser.Bar(cal[d + 2], "MISSING_DAILY_OBSERVATION")
    check("true_missing_propagates_leg_sum", leg(parser, bad[d:d + 3])["leg_vol_sum"] is None)
    check("zero_volume_propagates_leg_sum", leg(parser, [bar(parser, cal[d], 10., 0)])["leg_vol_sum"] is None)
    first, _ = outcomes(parser, bad, d, 8., 12., "gap", True, cal[-1])
    check("gap_before_source_end_not_default_success", first["primary_outcome"] == "DATA_UNKNOWN")
    short, _ = outcomes(parser, bars[:d + 5], d, 8., 12., "source_end", True, cal[d + 4])
    check("clean_short_source_independent_censor", short["primary_outcome"] == "AUTHORIZED_SOURCE_END")
    gapped, _ = outcomes(parser, bad[:d + 5], d, 8., 12., "source_end_gap", True, cal[d + 4])
    check("gap_takes_priority_over_authorized_end", gapped["primary_outcome"] == "DATA_UNKNOWN")
    bad[d + 1] = bar(parser, cal[d + 1], 14.)
    decided, tape = outcomes(parser, bad, d, 8., 12., "first_event", True, cal[-1])
    check("confirmed_first_event_preserved", decided["primary_outcome"] == K[0])
    check("B_plus_1_volume_unknown_after_gap", next(e for e in tape if e["type"] == "B_PLUS_1")["vol_ratio_bin"] == "UNKNOWN")
    a = levels(parser, carrier, SYMBOLS[0], bad, [100_000.] * len(cal))
    check("recursive_gap_stays_unknown", a[d + 3]["MACD"] is None)
    check("white_gap_stays_unknown", a[d + 3]["W"] is None)
    no_wire = levels(parser, None, SYMBOLS[0], bars, [100_000.] * len(cal))
    check("unavailable_carrier_marks_white_unknown", no_wire[d]["W"] is None)
    check("unavailable_carrier_marks_yellow_unknown", no_wire[d]["Y"] is None)
    check("unavailable_carrier_preserves_momentum", no_wire[d]["MACD"] is not None)
    hist, target = _tested_nodes(parser, cal)
    actual = replace(target, outcome=first)
    ledger = freeze([*hist, actual], SYMBOLS)
    row = next(x for x in score([*hist, actual], ledger) if x["episode"] == actual.key)
    check("unknown_target_keeps_E", ledger[actual.key]["acceptance"]["primary_E"])
    check("unknown_target_keeps_prediction", row["A2_pred"])
    check("unknown_target_exits_A2", not row["A2"])
    check("unknown_target_delta2_null", row["delta2"] is None)
    check("unknown_status_kept_as_independent_key", row["post_D_Y_status"] == "DATA_UNKNOWN")
    return {"missing": first, "source_end": short, "confirmed_event": decided, "outcome_score": row}


def c6(parser, carrier, check):
    cal = date_range(410)
    symbol = SYMBOLS[0]
    offset = 230
    base = series(parser, cal, 0, [offset], isolate=False)
    other = list(base)
    base[offset + 19] = bar(parser, cal[offset + 19], 13.0, 200)
    other[offset + 19] = bar(parser, cal[offset + 19], 11.0, 250000, opening=13.8)
    aa, tape_a, _ = with_levels(parser, carrier, cal, base, symbol)
    bb, tape_b, _ = with_levels(parser, carrier, cal, other, symbol)
    cc, tape_c, _ = with_levels(parser, carrier, cal, other, symbol, cut=offset + 18)
    key = wave_key(cal, symbol, offset)
    blocker = node(parser, cal, symbol, 230, 216)
    evidence = {}
    for scene, additional, expected in (("accepted", [], True), ("cooldown_rejected", [blocker], False)):
        old = freeze([*aa, *additional], SYMBOLS)[key]
        treated = freeze([*bb, *additional], SYMBOLS)[key]
        bounded = freeze([*cc, *additional], SYMBOLS)[key]
        check(f"{scene}_full_ledger_equal", old == treated)
        check(f"{scene}_bounded_ledger_equal", old == bounded)
        check(f"{scene}_target_in_primary_E", old["acceptance"]["primary_E"] is expected)
        if not expected:
            check("cooldown_rejected_actual_blocker", old["acceptance"]["blocking_accepted_episode_id"] == blocker.key)
        evidence[scene] = old["acceptance"]
    def relevant(items, event):
        return [x for x in items if x["episode_id"] == key and x["type"] == event]
    check("B_tape_isolated", relevant(tape_a, "B") == relevant(tape_b, "B"))
    check("B_already_present_before_B_plus_1", len(relevant(tape_c, "B")) == 1)
    check("B_plus_1_not_present_early", not relevant(tape_c, "B_PLUS_1"))
    a, b = (next(iter(relevant(tape, "B_PLUS_1"))) for tape in (tape_a, tape_b))
    check("B_plus_1_same_session", a["event_date"] == b["event_date"])
    check("B_plus_1_baseline_bucket", a["vol_ratio_bin"] == "LT_0P5")
    check("B_plus_1_treated_bucket", b["vol_ratio_bin"] == "GE_0P75")
    check("B_plus_1_treated_negative_body", b["body_sign"] == -1)
    return {"scope": evidence, "B_plus_1_before": a, "B_plus_1_after": b}


def c7(parser, carrier, check):
    cal = date_range(410, date(2019, 1, 2))
    s = SYMBOLS[0]
    a = node(parser, cal, s, 120, 100, high=112)
    b1 = node(parser, cal, s, 130, 90, high=111)
    b2 = node(parser, cal, s, 130, 108, high=112)
    p = node(parser, cal, s, 150, 130)
    q = node(parser, cal, s, 170, 150)
    overlap = causal_acceptance([a, b1])[b1.key]
    check("7A_complete_reverse_containment", overlap["envelope_overlap"])
    check("7A_cooldown_rejection", overlap["state"] == "COOLDOWN_REJECTED")
    shared = causal_acceptance([a, b2])[b2.key]
    check("7B_shared_anchor", shared["shared_anchor"])
    check("7B_envelope_overlap", shared["envelope_overlap"])
    check("7B_reason_BOTH", shared["reason"] == "BOTH")
    check("7B_shared_anchor_rejected", not shared["primary_E"])
    non_extension = causal_acceptance([a, p, q])
    check("7C_B_rejected", non_extension[p.key]["state"] == "COOLDOWN_REJECTED")
    check("7C_C_accepted", non_extension[q.key]["primary_E"])
    barred = replace(a, eligibility="INELIGIBLE_GEOMETRY")
    non_blocking = causal_acceptance([barred, b1])
    check("7D_ineligible_not_admitted", not non_blocking[barred.key]["primary_E"])
    check("7D_overlap_target_admitted", non_blocking[b1.key]["primary_E"])
    return {"7A": overlap, "7B": shared, "7C": non_extension, "7D": non_blocking}


def c8(parser, carrier, check):
    cal = date_range(410)
    d, halt = 280, 270
    identities = [f"602{x:03d}.SH" for x in range(52)]
    one, two = {}, {}
    for j, identity in enumerate(identities):
        direction = 1 if j < 26 else -1
        a = [bar(parser, day, 30 + direction * .025 * n) for n, day in enumerate(cal)]
        a[halt] = parser.Bar(cal[halt], parser.LEGAL_HALT)
        b = [*a[:d + 1], *(bar(parser, cal[i], 45. + .01 * i, 88888) for i in range(d + 1, len(cal)))]
        amounts = [100_000.] * len(cal)
        amounts[halt] = None
        one[identity] = levels(parser, carrier, identity, a, amounts)
        two[identity] = levels(parser, carrier, identity, b, amounts[:d + 1] + [5_000.] * (len(cal) - d - 1))
    aa, ab = (breadth_at(ds, d) for ds in (one, two))
    check("breadth_real_denominator_52", aa["denominator"] == 52)
    check("breadth_real_numerator_26", aa["numerator"] == 26)
    check("breadth_nonvacuous_mid_bucket", aa["bucket"] == "BREADTH_MID")
    check("breadth_post_D_invariant", aa == ab)
    check("breadth_small_denominator", breadth_at(dict(list(one.items())[:49]), d)["state"] == "BREADTH_INSUFFICIENT_DENOM")
    s = identities[0]
    a, b = (strata(rows[s][d], breadth) for rows, breadth in ((one, aa), (two, ab)))
    check("amount_thousand_to_cny_100M", a["amount20_cny_D"] == 100_000_000.)
    check("amount_halt_skips_not_zero_fill", one[s][halt + 1]["amount20_cny"] == 100_000_000.)
    check("amount_post_D_invariant", a["amount20_cny_D"] == b["amount20_cny_D"])
    check("amount_low_endpoint_closed", amount_tier(50_000_000) == "AMT_50M_200M")
    check("amount_high_endpoint_closed", amount_tier(200_000_000) == "AMT_50M_200M")
    check("WY_actual_bucket_or_authorized_degrade", a["WY_TREND_REGIME_AT_D"] == ("W_GT_Y" if carrier else "UNKNOWN"))
    check("WY_post_D_invariant", a["WY_TREND_REGIME_AT_D"] == b["WY_TREND_REGIME_AT_D"])
    if not carrier:
        check("pure_W_GT_Y_classifier_in_degraded_mode",
              strata({"W": 2., "Y": 1., "amount20_cny": None}, aa)["WY_TREND_REGIME_AT_D"] == "W_GT_Y")
    interrupted = [bar(parser, day, 20.) for day in cal]
    interrupted[d - 2] = parser.Bar(cal[d - 2], "MISSING_DAILY_OBSERVATION")
    stream = levels(parser, carrier, s, interrupted, [100_000.] * len(cal))
    check("amount_gap_returns_UNKNOWN", stream[d]["amount20_cny"] is None)
    check("breadth_gap_excludes_current", stream[d]["above_ma60"] is None)
    check("amount_insufficient_19_returns_UNKNOWN", stream[18]["amount20_cny"] is None)
    interrupted[d - 2] = bar(parser, cal[d - 2], 20.)
    amounts = [100_000.] * len(cal)
    amounts[d - 2] = -1.
    check("amount_illegal_input_returns_UNKNOWN", levels(parser, carrier, s, interrupted, amounts)[d]["amount20_cny"] is None)
    history = [node(parser, cal, t, age, age - 8, K[k % 3])
               for t in identities[:3] for k, age in enumerate((180, 235))]
    target = node(parser, cal, s, d, d - 8)
    all_rows = [*history, target]
    core = freeze(all_rows, identities)
    with_a = freeze(all_rows, identities, one)
    with_b = freeze(all_rows, identities, two)
    check("target_has_nonempty_reference", bool(core[target.key]["delta2_prediction"]["A_bins"]))
    check("target_E_retained", core[target.key]["acceptance"]["primary_E"])
    check("no_filtering_E", {k: r["acceptance"] for k, r in core.items()} == {k: r["acceptance"] for k, r in with_a.items()})
    check("D_only_strata_equal", with_a[target.key]["D_card"]["descriptive_strata"] == with_b[target.key]["D_card"]["descriptive_strata"])
    for endpoint in ("delta1", "delta2_prediction"):
        assert_equal_refs(check, core[target.key][endpoint], with_a[target.key][endpoint], endpoint)
    return {"D_session_idx": d, "breadth": aa, "condition": a}
    

TESTS = (c1, c2, c3, c4, c5, c6, c7, c8)
