"""Read the exact-session intersections already held by the native owner."""

from collections import defaultdict

from v4_core.contracts.workbench import KIND, SAFETY_FLAGS, SLOT
from v4_core.contracts.workflows import STAGE_CLOCKS
from v4_core.runner.native_d1 import POOL_MARKETS, STAGE7_POOL

_A_STAGES = tuple(STAGE_CLOCKS)[:-1]
_POOL_LABELS = {"a_share_main_pool": "a_d1_premarket_pool", "a_share_fupan_observation_pool": "a_d1_fupan_watchlist_pool"}


def _coverage(codes, truth):
    count = len(codes)
    hits = len(codes & truth)
    return {"selected_count": count, "hit_count": hits,
            "selection_hit_rate_pct": hits / count * 100 if count else None,
            "top200_coverage_pct": hits / len(truth) * 100 if truth else None}


def a_close_intersections(index, day, *, read=None):
    read = read if read is not None else index.native.read
    top_record = read(day, KIND, SLOT)
    if not top_record or top_record["payload"].get("schema") != "v4.native_workbench_day.v1":
        return None
    top = top_record["payload"]["top200"]
    if len(top) != 200 or len({row["symbol"] for row in top}) != 200:
        return None
    truth = {row["symbol"] for row in top}
    pool = read(day, "pool", "d1")
    pool_groups = pool["payload"]["pools"] if pool else {}
    pool_stats, pool_memberships = [], defaultdict(list)
    partial_pools, missing_pools = [], []
    for lane, market in {**POOL_MARKETS, STAGE7_POOL: "A"}.items():
        if market != "A":
            continue
        name = _POOL_LABELS.get(lane, lane)
        group = pool_groups.get(lane)
        if group is None:
            missing_pools.append(name)
            pool_stats.append({"pool_id": name, "materialized": False})
            continue
        codes = {row["symbol"] for row in group["rows"]}
        partial = group.get("status", "READY").startswith("PARTIAL")
        if partial:
            partial_pools.append(name)
        for code in codes:
            pool_memberships[code].append(name)
        pool_stats.append({"pool_id": name, "materialized": True, "partial": partial, **_coverage(codes, truth),
                           "source_binding": group.get("source_binding")})
    stage_stats, stage_memberships = {}, defaultdict(list)
    for stage in _A_STAGES:
        record = read(day, "stage", stage)
        group = record["payload"]["markets"].get("A") if record else None
        if group is None:
            continue
        codes = {row["symbol"] for row in group["rows"]}
        for code in codes:
            stage_memberships[code].append(stage)
        stage_stats[stage] = {**_coverage(codes, truth), "unique_codes": len(codes), "row_count": len(group["rows"]),
                              "status": group["data_completeness"], "errors": group["gaps"],
                              "research_evidence_status": record["execution_mode"], "publication_id": record["publication_id"],
                              "input_sha256": record["input_sha256"]}
    pool_codes, stage_codes = set(pool_memberships), set(stage_memberships)
    rows = [{"rank": row["rank"], "code": row["symbol"], "name": row["name"], "change_pct": row["change_pct"],
             "pool_hit": row["symbol"] in pool_codes, "pool_memberships": pool_memberships.get(row["symbol"], []),
             "stage_memberships": stage_memberships.get(row["symbol"], [])} for row in top]
    return {"date": day.replace("-", ""), "status": "PARTIAL" if missing_pools or partial_pools or len(stage_stats) != len(_A_STAGES) else "READY",
            "a_pool": {**_coverage(pool_codes, truth), "pool_count": len(pool_stats), "pools": pool_stats,
                       "materialized_pool_count": len(pool_stats) - len(missing_pools), "partial_pool_ids": partial_pools,
                       "missing_pool_ids": missing_pools, "publication_id": pool["publication_id"] if pool else None},
            "seven_stage": {**_coverage(stage_codes, truth), "stages": stage_stats},
            "stage_coverage": {"available": len(stage_stats), "total": len(_A_STAGES),
                               "missing_stages": [stage for stage in _A_STAGES if stage not in stage_stats]},
            "top200": {"top_count": len(top), "min_change_pct": min(row["change_pct"] for row in top),
                       "publication_id": top_record["publication_id"], "input_sha256": top_record["input_sha256"]},
            "pool_stage_top200_intersection": {"count": len(pool_codes & stage_codes & truth),
                                                "symbols": sorted(pool_codes & stage_codes & truth)},
            "stocks": rows, "historical_PIT": False, **SAFETY_FLAGS}
