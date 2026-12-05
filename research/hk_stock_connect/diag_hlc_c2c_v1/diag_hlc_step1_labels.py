"""Observed-path arithmetic for the frozen DIAG hard pool and Top5."""
from __future__ import annotations

import re
import statistics
from collections import Counter

from diag_hlc_c2c_v1 import FEE_BPS, HORIZONS, TOP_K, finite, require

CORP_FLAGS = {"CONFIRMED_EX_ENTITLEMENT", "CONFIRMED_EFFECTIVE_ACTION"}
CARRY_IN_VERIFIED = "VERIFIED_NO_PENDING_ACTION"


def average_ranks(values):
    keys = sorted(values, key=values.__getitem__)
    ranks = {}
    start = 0
    while start < len(keys):
        end = start + 1
        while end < len(keys) and values[keys[end]] == values[keys[start]]:
            end += 1
        for key in keys[start:end]:
            ranks[key] = (start+1+end)/2
        start = end
    return ranks


def score_ic(scores, label_net):
    paired = sorted(scores.keys() & label_net.keys())
    if len(paired)<2:
        return {"value":None,"paired_N":len(paired),"status":"CANNOT_CONFIRM_INSUFFICIENT_SUPPORT"}
    r1 = average_ranks({k:scores[k] for k in paired})
    r2 = average_ranks({k:label_net[k] for k in paired})
    if len(set(r1.values()))<2 or len(set(r2.values()))<2:
        return {"value":None,"paired_N":len(paired),"status":"CANNOT_CONFIRM_FLAT_RANK"}
    return {"value":statistics.correlation([r1[k] for k in paired],[r2[k] for k in paired]),
            "paired_N":len(paired),"status":"OBSERVED_PAIRED_SUPPORT"}


def has_verified_carry_in(row):
    digest = row.get("pre_observation_carry_in_evidence_sha256")
    return (
        row.get("pre_observation_carry_in") == CARRY_IN_VERIFIED
        and isinstance(digest, str)
        and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
    )


def label_path(ticker, days, day_marks, closed_days, signal_day=None):
    """Prices run from entry close; dated action eligibility runs from signal through exit."""
    causes = set()
    observed = []
    unresolved = False
    action_days = ([signal_day] if signal_day is not None else [])+list(days)
    for day in action_days:
        row = day_marks.get(day,{}).get(ticker)
        if row is not None and row.get("action_status") in CORP_FLAGS:
            causes.add("CORPORATE_ACTION")
        elif row is None and day != signal_day:
            continue  # The missing path quote below represents this absent mark.
        elif (row is None or row.get("action_status") != "VERIFIED_NO_ACTION"
              or row.get("action_evidence_date") != day.isoformat()
              or not has_verified_carry_in(row)):
            if day in closed_days:
                causes.add("ACTION_COVERAGE_UNKNOWN")
            else:
                unresolved = True
    for day in days:
        row = day_marks.get(day,{}).get(ticker)
        if row is None:
            observed.append(None)
            if day in closed_days:
                causes.add("MISSING_QUOTE")
            else:
                unresolved = True
            continue
        observed.append(row)
        quote = row.get("quote_status")
        if quote == "SUSPENDED":
            causes.add("SUSPENSION")
        elif quote != "TRADED" or row.get("currency") != "HKD" or not (
                finite(row.get("close")) and finite(row.get("high")) and 0<row["close"]<=row["high"]):
            causes.add("MISSING_QUOTE")
    result = {"entry":days[0].isoformat(),"exit":days[-1].isoformat(),
              "status":"EXCLUDED" if causes else "IMMATURE" if unresolved else "MATURE",
              "excluded_union_causes":sorted(causes),"raw_pct":None,"net_pct":None,"MFE_upper_bound_pct":None}
    if causes or unresolved:
        return result | {"observed_price_path_only": [
            {"date":day.isoformat(),
             "quote_status":row.get("quote_status"),
             "currency":row.get("currency"),
             "close":row["close"] if finite(row.get("close")) else None,
             "high":row["high"] if finite(row.get("high")) else None,
             "action_status":row.get("action_status"),
             "pre_observation_carry_in":row.get("pre_observation_carry_in")}
            if row is not None else {"date":day.isoformat(),"quote_status":"MISSING"}
            for day,row in zip(days,observed,strict=True)
        ]}
    entry,exit_ = observed[0]["close"],observed[-1]["close"]
    ret = (exit_/entry-1)*100
    high = max(row["high"] for row in observed[1:])
    return result | {"raw_pct":ret,"net_pct":ret-FEE_BPS/100,
                     "MFE_upper_bound_pct":max(0.0,(high/entry-1)*100)}


def p_loss(all_n,excluded_n,immature_n):
    require(0<=excluded_n<=all_n and 0<=immature_n<=all_n-excluded_n, "incoherent label support")
    lower = excluded_n/all_n if all_n else None
    # Integer arithmetic keeps the strict 15% boundary exact.
    return {"denominator_frozen_N":all_n,"exclusive_union_N":excluded_n,"unresolved_N":immature_n,
            "confirmed_lower_bound":lower,"p":None if immature_n else lower,
            "strictly_above_15pct_confirmed":all_n>0 and excluded_n*100>all_n*15}


def settle(signal_day, sessions, frozen, day_marks, closed_days):
    index = sessions.index(signal_day)
    scores = {row["ticker"]:row["score"] for row in frozen["cohort"]}
    top5 = frozen["top5"]
    require(len(scores)==len(frozen["cohort"]) and len(top5)==len(set(top5))<=TOP_K and set(top5)<=scores.keys(),
            "duplicate or unfrozen cohort members")
    horizons = {}
    for h in HORIZONS:
        days = sessions[index+1:index+2+h]
        require(len(days)==h+1, "authorized Connect calendar does not cover the horizon")
        paths = {ticker:label_path(ticker,days,day_marks,closed_days,signal_day) for ticker in scores}
        net = {ticker:row["net_pct"] for ticker,row in paths.items() if row["status"]=="MATURE"}
        raw = {ticker:paths[ticker]["raw_pct"] for ticker in net}
        selection_valid = len(top5)==TOP_K and set(top5)<=net.keys()
        baseline_valid = bool(net) and len(net)==len(scores)
        selected,selected_raw = (statistics.fmean(x[name] for name in top5) if selection_valid else None
                                 for x in (net,raw))
        baseline,baseline_raw = (statistics.fmean(x.values()) if baseline_valid else None for x in (net,raw))
        counts = Counter(path["status"] for path in paths.values())
        reasons = Counter(reason for path in paths.values() for reason in path["excluded_union_causes"])
        horizons[str(h)] = {"selection_raw_pct":selected_raw,"equal_weight_fixed_pool_raw_pct":baseline_raw,
                            "fixed_pool_delta_raw_pp":selected_raw-baseline_raw if baseline_valid and selection_valid else None,
                            "selection_net_pct":selected,"equal_weight_fixed_pool_net_pct":baseline,
                            "fixed_pool_delta_net_pp":selected-baseline if selected is not None and baseline is not None else None,
                            "RankIC":score_ic(scores,net),"mature_N":len(net),
                            "exclusion_rate":p_loss(len(paths),counts["EXCLUDED"],counts["IMMATURE"]),
                            "count_by_cause_nonexclusive":dict(sorted(reasons.items())),
                            "MFE_label":"HIGH_AFTER_ENTRY_CLOSE_THROUGH_EXIT_NOT_REALIZED_FILL",
                            "Lee":{"lower":None,"upper":None,"status":"CANNOT_CONFIRM_IDENTIFICATION"},
                            "Manski":{"lower":None,"upper":None,"status":"CANNOT_CONFIRM_OUTCOME_SUPPORT"},
                            "paths":paths}
    return {"signal_date":signal_day.isoformat(),"H":horizons,"fixed_total_fee_bp_each_comparator":FEE_BPS,
            "benchmark_reweighted":False,"hypothesis_test":False}
