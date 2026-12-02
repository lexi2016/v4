"""Frozen regime splice, reusing ACT094 and ACT095 candidate/ordering rules."""
from collections import Counter

import numpy as np

import native_evo as native
import portfolio as act094_book
import rules_evo as old
import rules095 as act095
import signals as act094_signals

APEX, APEX_FB = "V4.3-APEX", "V4.3-APEX-FB"
AW, FT, FT_FIP, K5 = act095.AW, act095.FT, act095.FT_FIP, act095.K5
FAILED = act094_signals.FAILED
CUT = .554590
BASES = AW, FT_FIP, K5
VARIANTS = APEX, APEX_FB
NEW = act094_signals.NEW


def feature(entry, tape, state, calendar, offset, prices, raw, maintained):
    old_facts = act094_signals.additional(entry, tape, state, calendar, offset, prices, raw, maintained)
    close, _, _, slots, _ = maintained
    before = slots >= offset
    facts = {k:old_facts[k] for k in ("stock_R20","white_distance","T10","raw_T03",FAILED)}
    facts["id20"] = np.full(len(state["dates"]), np.nan)
    facts["id20"][slots[before]-offset] = act095.path_id(close,slots)[before]
    return facts


collect = native.act092.shadow(act094_signals.collect, additional=feature)


def regimes(breadth):
    if CUT != old.LEGACY.R2_HIGH_THRESHOLD or not np.isfinite(breadth).all():
        raise ValueError("unavailable or drifting ACT096 breadth threshold")
    high = breadth >= CUT
    brake = np.zeros(len(breadth),dtype=bool)
    brake[5:] = high[5:] & (breadth[5:] < breadth[:-5])
    return high, brake


def routed_plans(candidates, px, facts, breadth, veto, promoted, frozen):
    high, brake = regimes(breadth)
    narrow = high & (breadth < old.HIGH)
    high_plan = frozen[AW]
    if narrow.any():
        alternate = old.shadow(old.prepared,HIGH=CUT)
        plan,_,_ = alternate(candidates,px,facts,breadth,veto,promoted)
        high_plan = plan[AW]
    base = [high_plan[d] if hi else frozen[FT][d] for d,hi in enumerate(high)]
    new = [[] for _ in base]
    for code,f in facts.items():
        for d,shape in f[FAILED]:
            if high[d]:
                raise ValueError("ACT094 non-hot FB candidate would enter high APEX")
            new[d].append((d,code,NEW,shape))
    merged = act094_book.combine(base,new)
    if any(merged[d] != base[d] for d,hi in enumerate(high) if hi):
        raise ValueError("APEX-FB high plan diverged from APEX")
    return base, merged, new, high, brake, narrow


def rank_by_regime(px, breadth, promoted, facts, high):
    high_rank = old.rank_key(AW,px,breadth,promoted)
    low_rank = act095.fip_key(old.rank_key(FT,px,breadth,promoted),facts,FT)
    return lambda order: high_rank(order) if high[order[0]] else low_rank(order)


def simulate(variant, bp, dates, breadth, orders, px, facts, mapping, promoted, high, brake):
    if variant not in VARIANTS:
        raise ValueError("unregistered APEX experiment")
    rank = rank_by_regime(px,breadth,promoted,facts,high)
    decision = lambda _,mp,trace: act095.decorate(rank,mp,trace,K5,AW,facts,brake)
    kernel = old.shadow(act094_book.run_controlled,decision_rule=decision)
    book,audit,src = kernel(AW,orders,bp,dates,breadth,px,mapping,promoted)
    lookup = {d:i for i,d in enumerate(dates)}
    new_carry_during_high = 0
    fill_source = {(d,c):False for d,c,_ in book["fills"]}
    for d,_,planned in audit["decision_trace"]:
        idx = lookup[d]
        for c,mask in planned:
            if (idx,c) in fill_source:
                fill_source[(idx,c)] = bool(mask&NEW)
    news = {c for (d,c),value in fill_source.items() if value}
    # The cumulative last fill mask is updated on D+1. Same ticker may
    # subsequently be reopened as incumbent, so its role cannot be static.
    opened = {}
    for (d,c),value in fill_source.items():
        if c in news:
            opened.setdefault(d+1,{})[c] = value
    last_mask = {}
    trail = {d:(held,planned) for d,held,planned in audit["decision_trace"]}
    for idx,d in enumerate(dates):
        last_mask.update(opened.get(idx,{}))
        held,planned = trail.get(d,([],[]))
        if brake[idx] and len(planned)>max(0,5-len(held)):
            raise ValueError("APEX brake limit violated")
        if high[idx]:
            if any(mask&NEW for _,mask in planned):
                raise ValueError("APEX-FB opened new FB at a high-temperature decision")
            new_carry_during_high += bool(sum(last_mask.get(c,False) for c in held))
    audit.update(engine_sha256=src, high_FB_carried_session_count=new_carry_during_high,
                 high_new_FB_approvals=0,
                 high_signal_dates=[dates[i] for i in np.flatnonzero(high)],
                 brake_signal_dates=[dates[i] for i in np.flatnonzero(brake)],
                 exit_policy="EXIT_1_T10",
                 settlement_offsets={str(k):v for k,v in sorted(Counter(
                     x-d for d,x,_ in book["closed"]).items())})
    return book,audit
