"""Preserve verified HK diagnostics while exposing human-readable labels."""
import re

from v4_core.contracts.workflows import SAFE, SHA256, STAGE_CLOCKS, timestamp, trade_date
from v4_core.runner.live_research_owner import canonical
from v4_core.runner.native_research import build_hk_close
from v4_core.runner.owner_inputs import read_owner_inputs

FUTU_MINUTE_GAP = re.compile(
    r"futu 只返回 (?P<available>[0-9]+)/(?P<requested>[0-9]+) 只标的分钟线，缺少："
    r"(?P<codes>HK\.[0-9]{5}(?:,HK\.[0-9]{5})*)"
)
_ATTRIBUTION = {
    (True, True): "shared",
    (True, False): "model_only",
    (False, True): "stage_only",
    (False, False): "neither",
}


def display_stage_gaps(evidence):
    displayed = {}
    details = {}
    for stage, item in evidence.items():
        displayed[stage] = item
        gaps = item.get("cannot_confirm", [])
        compact = []
        for gap in gaps:
            match = FUTU_MINUTE_GAP.fullmatch(gap) if isinstance(gap, str) else None
            if match:
                available, requested = int(match["available"]), int(match["requested"])
                codes = match["codes"].split(",")
                if requested - available == len(codes) == len(set(codes)):
                    compact.append(f"分钟线 {available}/{requested}，缺 {len(codes)} 只")
                    details.setdefault(gap.replace(",", ", "), []).append(stage)
                    continue
            if gap == "HK_STAGE_ORDERBOOK_INCOMPLETE":
                compact.append("盘口缺证")
                details.setdefault(gap, []).append(stage)
                continue
            compact.append(gap)
        if compact != gaps:
            displayed[stage] = {**item, "cannot_confirm": compact, "cannot_confirm_raw": gaps}
    return displayed, [f"{', '.join(stages)}：{gap}" for gap, stages in details.items()]


def summarize_hk_review(report: dict) -> dict:
    raw = report.get("stage_input_evidence")
    if not isinstance(raw, dict) or any(not isinstance(row, dict) for row in raw.values()):
        return report
    displayed, details = display_stage_gaps(raw)
    gaps = report.get("cannot_confirm")
    return {**report, "stage_input_evidence": displayed,
            "cannot_confirm": [*(gaps if isinstance(gaps, list) else []), *details]}


def read_hk_owner_close(root, day, asof):
    """Project the bound close rank as observation evidence, outside native publication."""
    inputs = read_owner_inputs(None, day, "a_daily", root)
    if inputs is None:
        return None
    entry = inputs.payload["workloads"].get("hk_close")
    if not entry or not entry.get("close_review") or not entry.get("close_review_receipt"):
        return None
    observed = timestamp(entry["observed_at"], day)
    if observed > asof:
        return None
    stage_root = root.parent.parent / "com.lexi.v4.local/state/stage"
    summary, rows = build_hk_close(inputs, entry, asof, stage_owner_root=stage_root)
    stage = summary["stage_evidence"]
    if not stage.get("identity"):
        # No fallback to a quote snapshot with an unverified close-review receipt.
        return None
    owner = inputs.file(entry["close_review"]).json()
    source = {**summary["source_identity"], **stage["identity"]}
    pit = summary["model_pit_status"] == "READY"
    if pit:
        source["model_pit"] = summary["model_pit"]["source_identity"]
    hits = set(summary["model_hit_codes"]) if pit else set()
    verified_stages = [key for key, evidence in stage["stages"].items() if evidence["status"] == "READY"]
    missing = owner.get("missing_stages")
    missing = set(missing) if isinstance(missing, list) and all(isinstance(key, str) for key in missing) else set()
    expected_stages = [key for key in STAGE_CLOCKS if key != "STAGE_1545_1555"]
    evidence = {
        key: {"status": item["status"], "cannot_confirm": [] if item["status"] == "READY"
              else [item["reason"]]}
        for key, item in stage["stages"].items()
    }
    top = rows["close_top20"]
    owner_gaps = owner.get("cannot_confirm")
    owner_gaps = [gap for gap in owner_gaps if isinstance(gap, str)] if isinstance(owner_gaps, list) else []
    gaps = list(dict.fromkeys(["NATIVE_HK_CLOSE_PUBLICATION_UNAVAILABLE",
                               *summary["cannot_confirm"], *owner_gaps]))
    identity = {
        "trade_date": day, "source_status": owner["status"], "observed_at": observed.isoformat(),
        "source_identity": source, "stage_input_evidence": evidence,
    }
    model = {
        "status": "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE", "trade_date": day.replace("-", ""),
        "primary_kpi": "全港股通收盘涨幅Top20覆盖率", "cannot_confirm": gaps,
        "owner_observation": {
            "scope": "OWNER_CLOSE_READ_ONLY", "generation": canonical(identity), "observed_at": identity["observed_at"],
            "source_status": identity["source_status"], "close_snapshot_rows": summary["close_snapshot_rows"],
            "verified_stage_count": len(verified_stages), "expected_stage_count": len(expected_stages),
            "native_publication_id": None,
        },
        "source_identity": source, "close_top20": top,
        "row_counts": {"close_top20": len(top), "model_0_2": summary["model_rows"] if pit else None, "stage_rows": None},
        "models": {"0.2_prob_active": {"evidence_status": "READY" if pit else "CANNOT_CONFIRM",
                                     "selected_count": summary["model_rows"] if pit else None,
                                     "hit_count": summary["model_hit_count"] if pit else None}},
        "stage_union": {"evidence_status": "CANNOT_CONFIRM", "selected_count": None, "hit_count": None},
        "stage_input_evidence": evidence,
        "missing_stages": [key for key in expected_stages if key in missing],
        "unverified_stages": [key for key in expected_stages if key not in missing and key not in verified_stages],
        "top20_attribution": [{**row, "model_0_2_hit": row["code"] in hits if pit else None,
                               "stage_union_hit": None, "classification": "CANNOT_CONFIRM"} for row in top],
    }
    return {"status": "PARTIAL", "market": "HK", "trade_date": day.replace("-", ""),
            "model_selection_review": summarize_hk_review(model), "cannot_confirm": gaps,
            "RESEARCH_ONLY": True, "write_performed": False, **SAFE}


def hk_close_cache_evidence(day, read):
    """Project the verified HK100 cache as a close product for its next target date."""
    writer = read(day, "hk", "1730")
    reader = read(day, "hk", "1800")
    if not writer or not reader:
        return None
    first, last = writer["payload"], reader["payload"]
    if last.get("writer_publication_id") != writer["publication_id"]:
        return None
    role = "HK_CONNECT_D1_TOP100_0_2"
    keys = ("target_date", "available_at", "cache_sha256", "source_manifest_sha256", "source_receipt_sha256")
    if any(first.get(key) != last.get(key) for key in keys):
        return None
    if any(item.get("market") != "HK_CONNECT" or item.get("status") != "READY"
           or item.get("role") != role or item.get("signal_date") != day or item.get("source_date") != day
           or item.get("row_count") != 100 or item.get("research_only") is not True
           or any(item.get(key) is not False for key in SAFE) for item in (first, last)):
        return None
    if any(not isinstance(last.get(key), str) or not SHA256.fullmatch(last[key]) for key in keys[2:]):
        return None
    try:
        available = timestamp(last["available_at"], day)
        target = trade_date(last["target_date"])
    except (KeyError, TypeError, ValueError):
        return None
    if target <= day:
        return None
    return {"status": "READY", "source_date": day, "signal_date": day, "target_date": target,
            "row_count": 100, "role": role, "available_at": available.isoformat(),
            "cache_sha256": last["cache_sha256"], "publication_id": reader["publication_id"],
            "writer_publication_id": writer["publication_id"], "RESEARCH_ONLY": True, **SAFE}


def _observed_metric(codes, truth):
    hits = sorted(codes & truth)
    return {"evidence_status": "PARTIAL_RESEARCH_ONLY", "selected_codes": sorted(codes), "hit_codes": hits,
            "selected_count": len(codes), "hit_count": len(hits), "coverage_pct": len(hits) / len(truth) * 100,
            "precision_pct": len(hits) / len(codes) * 100 if codes else None}


def bind_hk_close_observation(report: dict, index, day: str, *, read=None) -> dict:
    read = read if read is not None else index.native.read
    top = report.get("close_top20") or []
    truth = {row["code"] for row in top}
    if len(top) != 20 or len(truth) != 20:
        return report
    result = dict(report)
    compact = day.replace("-", "")
    pool = read(day, "pool", "d1")
    model_codes = None
    counts = {**report.get("row_counts", {}), "close_top20": len(truth)}
    if pool and (group := pool["payload"]["pools"].get("hk_connect_pool")):
        binding = group.get("source_binding") or {}
        if (group.get("status") == "READY" and not group.get("cannot_confirm")
                and binding.get("role") == "HK_CONNECT_D1_TOP100_0_2"):
            codes = {f"HK.{row['symbol'].split('.')[0]}" for row in group["rows"]
                     if row["symbol"].endswith(".HK") and row.get("target_date") in {day, compact}}
            if len(codes) == 100:
                model_codes = codes
                observed_model = {**_observed_metric(codes, truth), "unique_score_codes": len(codes),
                                  "source_sha256": binding["source_sha256"], "receipt_sha256": binding["receipt_sha256"],
                                  "signal_date": binding["signal_date"], "target_date": day,
                                  "publication_id": pool["publication_id"], "execution_mode": pool["execution_mode"]}
                result["models"] = {**report.get("models", {}), "observed_0.2_prob_active": observed_model}
    stage_ids, run_ids, stage_inputs, stage_rows = [], [], {}, []
    expected = tuple(STAGE_CLOCKS)[:-1]
    for stage in expected:
        record = read(day, "stage", stage)
        group = record["payload"]["markets"].get("HK") if record else None
        cutoff = timestamp(f"{day}T{STAGE_CLOCKS[stage]}:00+08:00", day)
        if (not group or group.get("data_origin") != "NATIVE_RAW_RANKED"
                or timestamp(group["cutoff_at"], day) > cutoff):
            continue
        stage_ids.append(stage)
        if record["execution_mode"] != "NATURAL":
            run_ids.append(record["run_id"])
        stage_inputs[stage] = {"status": group["data_completeness"], "cannot_confirm": group["gaps"],
                               "input_sha256": record["input_sha256"], "publication_id": record["publication_id"],
                               "execution_mode": record["execution_mode"], "row_count": len(group["rows"])}
        stage_rows.extend({"stage_id": stage, "code": f"HK.{row['symbol'].split('.')[0]}", "trade_date": compact,
                           "stage_rank": row["rank"], "stage_score": row.get("stage_rtdata_score")}
                          for row in group["rows"] if row["symbol"].endswith(".HK"))
    union = {row["code"] for row in stage_rows}
    if stage_ids:
        counts["stage_rows"] = len(stage_rows)
        result.update(observed_stage_union={**_observed_metric(union, truth), "stage_ids": stage_ids,
                                           "expected_stage_count": len(expected), "backfill_run_ids": sorted(set(run_ids))},
                      observed_stage_inputs=stage_inputs, observed_stage_rows=stage_rows)
    if not report.get("top20_attribution"):
        attribution = []
        all_stages_verified = len(stage_inputs) == len(expected) and all(
            item["status"] in {"READY", "READY_EMPTY"} and not item["cannot_confirm"]
            for item in stage_inputs.values()
        )
        for row in top:
            code = row["code"]
            model_hit = None if model_codes is None else code in model_codes
            stage_seen = code in union
            stage_hit = stage_seen if stage_seen or all_stages_verified else None
            attribution.append({**{key: row.get(key) for key in ("rank", "code", "name", "pct_chg_close")},
                                "model_0_2_hit": model_hit, "stage_union_hit": stage_hit,
                                "classification": _ATTRIBUTION.get((model_hit, stage_hit))})
        status = "PARTIAL_RESEARCH_ONLY" if model_codes is not None or stage_ids else "CANNOT_CONFIRM"
        result.update(top20_attribution=attribution, attribution_evidence_status=status)
    return {**result, "row_counts": counts}
