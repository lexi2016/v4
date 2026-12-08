"""D-1 projections and the pinned HK043, HK041 and HK046 rank rules."""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
import pandas as pd

NIGHT = "S1_NIGHT_TOP5"
FRESH = "S2A_FRESH_TOP3"
ELITE = "S2B_ELITE_TOP2"
UNION = "S2_COMBINED"
RANK_FIELDS = {
    "r_range20": "range_20d",
    "r_vr20": "vol_ratio_20d",
    "r_ret1d": "d1_ret1d",
    "r_clv": "d1_clv",
}
RADAR_REQUIRED = ("d1_close", "d1_amount_hkd", "d1_tick_bp", *RANK_FIELDS.values())
RANK_EXTRAS = ("max_1d_ret_5d", "ret_20d", "days_since_last_surge20")
PAPER_EXTRAS = ("market_breadth_ma20_d1", "ret_5d")


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def f32(value):
    return np.float32(value) if numeric(value) and abs(value) <= np.finfo(np.float32).max else np.float32(np.nan)


def radar_universe(rows, config):
    hard, coverage = config["radar"]["hard"], config["radar"]["source_coverage"]
    floor = max(hard["d1_close_ge"], coverage["d1_close_min_in_source"])
    return [
        row for row in rows
        if row["eligible"] is True and row["sfc_excluded"] is False
        and f32(row.get("d1_close")) >= f32(floor)
        and f32(row.get("d1_amount_hkd")) >= f32(hard["d1_amount_hkd_ge"])
        and f32(row.get("d1_tick_bp")) <= f32(hard["d1_tick_bp_le"])
    ]


def radar_rank(rows, config, slot, gaps=None):
    if not rows:
        return []
    relevant = set(RADAR_REQUIRED + RANK_EXTRAS)
    frame = pd.DataFrame({
        "code": [row["code"] for row in rows],
        **{field: [f32(row.get(field)) for row in rows] for field in sorted(relevant)},
    }).set_index("code")
    radar = config["radar"]
    rule = radar["slots"][slot]
    ranks = frame[list(RANK_FIELDS.values())].rank(method="average", pct=True).rename(
        columns={source: rank for rank, source in RANK_FIELDS.items()}
    )
    ranks["recent_m20"] = frame.days_since_last_surge20.le(radar["rank"]["recent_m20_le_days"]).astype(int)
    if slot == NIGHT:
        gate = (frame.range_20d.ge(f32(rule["range_20d_ge"]))
                & frame.vol_ratio_20d.ge(f32(rule["vol_ratio_20d_ge"]))
                & frame.d1_ret1d.gt(f32(rule["d1_ret1d_gt"])))
    else:
        gap = pd.Series({code: f32(value) for code, value in gaps.items()}, dtype=np.float32).reindex(frame.index)
        lo, hi = map(f32, rule["gap_closed"])
        gate = gap.between(lo, hi, inclusive="both")
        ranks["r_gap"] = gap.rank(method="average", pct=True)
        if slot == FRESH:
            gate &= frame.max_1d_ret_5d.le(f32(rule["max_1d_ret_5d_le"])) & frame.ret_20d.le(f32(rule["ret20d_le"]))
        else:
            gate &= frame.range_20d.ge(f32(rule["range_20d_ge"])) & frame.vol_ratio_20d.ge(f32(rule["vol_ratio_20d_ge"]))
    score = gap if slot == FRESH else sum(ranks[key] * weight for key, weight in rule["score_weights"].items())
    ordered = sorted(score[gate & score.notna()].items(), key=lambda item: (-item[1], item[0]))
    return [{"code": code, "rank": rank, "score": float(value)}
            for rank, (code, value) in enumerate(ordered[:rule["N"]], start=1)]


def radar_union(fresh, elite):
    by_code = defaultdict(dict)
    for slot, picks in ((FRESH, fresh), (ELITE, elite)):
        for row in picks:
            by_code[row["code"]][slot] = {"rank": row["rank"], "score": row["score"]}
    return [{"code": code, "slots": by_code[code]} for code in sorted(by_code)]


def dna_tags(profile, slots):
    count = profile.get("hist_m20_cnt")
    if type(count) is not int or count < 0:
        return {}
    tags = {}
    if FRESH in slots and count >= 5:
        tags[FRESH] = "老妖唤醒·高性价比"
    if ELITE in slots and count == 0:
        tags[ELITE] = "首妖主升·稀缺高弹"
    if ELITE in slots and count >= 5:
        tags[ELITE] = "老妖连板·42%核按钮红灯"
    return tags


def paper_eligible(row, config, champion):
    if row["eligible"] is not True or row["sfc_excluded"] is not False:
        return False
    rule = config["champion_c"] if champion else config["r106_common"]
    return bool(
        f32(row.get("d1_close")) >= f32(rule["close_min"])
        # Do not round HKD 49,999,999 up to the threshold in float32.
        and numeric(row.get("d1_amount_hkd"))
        and row["d1_amount_hkd"] >= rule["amount_hkd_min"]
        and f32(row.get("d1_tick_bp")) <= f32(rule["tick_max_bp"])
        and f32(row.get("max_1d_ret_5d")) <= f32(rule["m5_ret_max"])
        and f32(row.get("ret_20d")) <= f32(rule["ret20_max"])
    )


def paper_legs(row, gap, config, champion):
    gap = f32(gap)
    common = config["champion_c"] if champion else config["r106_common"]
    if not gap >= f32(common["gap_min"]):
        return []
    breadth, ret5 = f32(row.get("market_breadth_ma20_d1")), f32(row.get("ret_5d"))
    if champion:
        if breadth < f32(common["breadth_max_exclusive"]) and gap <= f32(common["gap_max"]):
            return ["CHAMPION_C"]
        return []
    r106 = config["r106"]
    legs = []
    if breadth < f32(r106["breadth_max_exclusive"]) and gap <= f32(r106["breadth_gap_max"]):
        legs.append("BREADTH")
    if ret5 <= f32(r106["ret5_max"]) and gap <= f32(r106["ret5_gap_max"]):
        legs.append("RET5")
    return legs


def paper_leg_unknown(row, gap, config, book, known_legs):
    champion = book == "LEDGER_CHAMPION_C_FIXED100K"
    common = config["champion_c"] if champion else config["r106_common"]
    breadth = f32(row.get("market_breadth_ma20_d1"))
    gap = f32(gap)
    if not gap >= f32(common["gap_min"]):
        return []
    if champion:
        return ["market_breadth_ma20_d1"] if np.isnan(breadth) and gap <= f32(common["gap_max"]) else []
    if known_legs and not book.endswith("_SHADOW"):
        return []
    r106 = config["r106"]
    missing = []
    if np.isnan(breadth) and gap <= f32(r106["breadth_gap_max"]):
        missing.append("market_breadth_ma20_d1")
    if np.isnan(f32(row.get("ret_5d"))) and gap <= f32(r106["ret5_gap_max"]):
        missing.append("ret_5d")
    return missing
