"""Public shared D-1 evidence must never impersonate native natural carry."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from v4_core.contracts.workflows import SAFE
from v4_core.runner.state import json_bytes

DAY, SIGNAL = "2026-12-10", "2026-12-09"
TARGET, PRIOR = "20261210", "20261209"
ASOF = datetime.fromisoformat("2026-12-10T02:30:00+08:00")
OPENING = datetime.fromisoformat("2026-12-10T09:25:00+08:00")
GROUPS = {
    "a_d1_premarket_pool": ("A", "V192_CANDIDATE_READY", "SHARED_VERIFIED_V192", "000678"),
    "a_d1_fupan_watchlist_pool": ("A", "FUPAN_WATCHLIST_POOL_READY_DATA_PARTIAL", "VERIFIED_D1_FUPAN_REVIEW", "600111"),
    "a_d1_stage7_fenshi_review_pool": ("A", "CANNOT_CONFIRM", "EXPECTED_MISSING", None),
    "a_share_research_recommendation_pool": ("A", "RESEARCH_RECOMMENDATION_POOL_READY", "VERIFIED_HOURLY_RESEARCH", "600111"),
    "a_share_baimao_research_map": ("A", "CANNOT_CONFIRM", "RAW_SOURCE", None),
    "hkconnect_d1_top100": ("HK", "STRICT_0_2_READY", "SHARED_VERIFIED_HK_0_2", "01440"),
    "wechat_public_account_v3_preselect": ("A", "CANNOT_CONFIRM", "EXPECTED_MISSING", None),
}

def dump(root, relative, value):
    import os
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json_bytes(value) if isinstance(value, dict) else value
    path.write_bytes(raw)
    mtime = datetime.fromisoformat("2026-12-09T21:25:00+08:00").timestamp()
    os.utime(path, (mtime, mtime))
    return sha256(raw).hexdigest()

def raw_row(market, code):
    return {"market": market, "symbol": f"{market}.{code}", "code": code, "name": f"{market}.{code}",
            "pool_rank": 1, "pool_score": 7, "signal_date": PRIOR, "target_date": TARGET, **SAFE}

@pytest.fixture
def authority(tmp_path, monkeypatch):
    roots = {key: tmp_path / key for key in ("shared", "stage7", "upstream")}
    for path in roots.values():
        path.mkdir()
    monkeypatch.setenv("V4_NATIVE_D1_SHARED_POOLS_ROOT", str(roots["shared"]))
    monkeypatch.setenv("V4_NATIVE_D1_REVIEW_STAGE7_ROOT", str(roots["stage7"]))
    monkeypatch.setenv("V4_NATIVE_D1_SHARED_RUNS_ROOT", str(roots["upstream"]))
    manifest = {}
    for pool, (market, status, role, code) in GROUPS.items():
        item = {"schema_version": "v3_5.preselection_pool.v1", "pool_id": pool, "market": market,
                "status": status, "source_role": role, "trade_date": TARGET, "cannot_confirm": ["source gap"],
                "source_sha256": "a" * 64 if code else sha256(b"").hexdigest(), "rows": [raw_row(market, code)] if code else [], **SAFE}
        rel = f"preselection_pools/{TARGET}/{pool}.json"
        manifest[pool] = dump(roots["shared"], rel, item)
        receipt = {k: item[k] for k in ("pool_id", "source_role", "trade_date", "source_sha256")}
        receipt.update(schema_version="v3_5.preselection_pool_receipt.v1", artifact_sha256=manifest[pool], artifact_path=rel)
        dump(roots["shared"], f"preselection_pools/{TARGET}/receipts/{pool}.json", receipt)
    dump(roots["shared"], f"preselection_pools/{TARGET}/manifest.json", manifest)
    source_role = "A_SHARE_1MIN_STAGE_1445_1500"
    source_run = f"{PRIOR}-stage7-proof"
    src = f"runs/{PRIOR}/{source_role}/{source_run}"
    source = {"trade_date": PRIOR, "stage_id": "STAGE_1445_1500", "source_id": "owner-stage7", "row_count": 1}
    source_sha = dump(roots["upstream"], f"{src}/artifact.csv", b"symbol,trade_date,bar_count\nA.000678,20261209,14\n")
    facts = {**source, "artifact_sha256": source_sha, "artifact_relative": f"{src}/artifact.csv",
             "schema_version": "v3_shared_data.manifest.v1", "temporal_cutoff_safe": True,
             "market": "A_SHARE", "signal_date": PRIOR, "collector": "file_replay"}
    facts_sha = dump(roots["upstream"], f"{src}/manifest.json", facts)
    source_receipt = {**source,"artifact_sha256":source_sha,"manifest_sha256":facts_sha,"schema_version":"v3_shared_data.receipt.v1",
                      "owner":"v3_shared_data","status":"READY","role":source_role,"run_id":source_run,**SAFE}
    source_receipt_sha = dump(roots["upstream"], f"{src}/receipt.json", source_receipt)
    role = "D1_STAGE7_REPLAY_POOL_V1"
    run = f"{TARGET}-stage7-proof"
    base = f"runs/{TARGET}/{role}/{run}"
    ids = {"role": role, "trade_date": TARGET, "run_id": run, "row_count": 1, "status": "READY", **SAFE}
    stage_row = {**raw_row("A", "000678"), "rank": 1, "trade_date": PRIOR, "source_merge_role": "SOURCE_ONLY",
                 "stage_selection_eligible": False}
    artifact = {"schema_version": role, "role": role, "signal_date": PRIOR, "target_date": TARGET, "row_count": 1,
                "status": "READY", "cannot_confirm": [], "rows": [stage_row],
                "source_role": source_role, "source_run_id": source_run, "source_merge_role": "SOURCE_ONLY",
                "source_artifact_sha256": source_sha, "source_manifest_sha256": facts_sha,
                "source_receipt_sha256": source_receipt_sha, "source_sha256": source_sha,
                "stage_selection_eligible": False, **SAFE}
    ids["artifact_sha256"] = dump(roots["stage7"], f"{base}/artifact.json", artifact)
    manifest = {**ids, "schema_version": "review_core.pool_store.manifest.v1", "artifact_relative": f"{base}/artifact.json"}
    ids["manifest_sha256"] = dump(roots["stage7"], f"{base}/manifest.json", manifest)
    ids["receipt_sha256"] = dump(roots["stage7"], f"{base}/receipt.json",
        {**ids, "schema_version": "review_core.pool_store.receipt.v1"})
    dump(roots["stage7"], f"current/{TARGET}/{role}/current.json",
        {**ids, "schema_version": "review_core.pool_store.current.v1", "artifact_relative": f"{base}/artifact.json"})
    return roots

def _binding():
    from v4_core.runner.native_capture import capture_shared_d1_display
    return capture_shared_d1_display(DAY, SIGNAL, ASOF)

def test_same_d1_prep_display_groups_distinct_from_natural_carry(authority):
    from v4_core.runner.shared_d1_display import build_shared_d1_display
    source = _binding()
    output = build_shared_d1_display(source, DAY, SIGNAL, ASOF, {"a_share_main_pool": {"rows":[{"symbol":"000678.SZ"}]},
                                                                   "hk_connect_pool": {"rows":[{"symbol":"01440.HK"}]}})
    assert output["signal_date"] == SIGNAL and output["target_date"] == DAY
    assert len(output["groups"]) == 7
    replay = output["groups"]["a_d1_stage7_fenshi_review_pool"]
    assert replay["status"] == "PARTIAL_WITH_ROWS"
    assert replay["source_binding"]["role"] == "VERIFIED_D1_STAGE7_REPLAY"
    assert replay["source_binding"]["natural_carry_verified"] is False
    assert replay["rows"][0]["stage_selection_eligible"] is False
    assert output["groups"]["wechat_public_account_v3_preselect"]["status"] == "CANNOT_CONFIRM"
    assert "原始数据" not in json.dumps(source)

def test_self_consistent_but_unbound_legacy_display_must_not_replace_main(authority):
    from v4_core.runner.shared_d1_display import build_shared_d1_display
    source = _binding()
    with pytest.raises(ValueError, match="D1_SHARED_DISPLAY_BASE_POOL_DIVERGES"):
        build_shared_d1_display(source, DAY, SIGNAL, ASOF, {"a_share_main_pool":{"rows":[{"symbol":"000999.SZ"}]},
                                                     "hk_connect_pool": {"rows":[{"symbol":"01440.HK"}]}})

def test_changed_owner_trio_cannot_be_admitted(authority):
    from v4_core.runner.shared_d1_display import build_shared_d1_display
    source = _binding()
    path = authority["shared"] / "preselection_pools" / TARGET / "a_d1_fupan_watchlist_pool.json"
    value = json.loads(path.read_bytes())
    dump(authority["shared"], path.relative_to(authority["shared"]), {**value, "cannot_confirm": ["changed"]})
    with pytest.raises(ValueError, match="D1_SHARED_DISPLAY_OWNER_TRIO_UNBOUND|D1_SHARED_DISPLAY_CAPTURE_CHANGED"):
        build_shared_d1_display(source, DAY, SIGNAL, ASOF, {})

def test_capture_rejects_wrong_observation_date_or_after_cutoff(authority):
    from v4_core.runner.native_capture import capture_shared_d1_display
    with pytest.raises(ValueError, match="D1_SHARED_DISPLAY_AFTER_CUTOFF"):
        capture_shared_d1_display(DAY, SIGNAL, OPENING)
    with pytest.raises((ValueError, OSError)):
        capture_shared_d1_display("2026-12-11", SIGNAL, ASOF)

def test_published_overlay_renders_unique_counts_every_pool_and_tdx_names(authority):
    from v4_core.read_models.workflows import WorkflowReads
    from v4_core.runner.shared_d1_display import build_shared_d1_display
    pools = {"a_share_main_pool":{"market":"A","status":"READY","rows":[{"symbol":"000678.SZ","name":"000678.SZ","signal_date":PRIOR}]},
             "hk_connect_pool":{"market":"HK","status":"READY","rows":[{"symbol":"01440.HK","name":"应星控股","signal_date":PRIOR}]}}
    display = build_shared_d1_display(_binding(), DAY, SIGNAL, ASOF, pools)
    payload = {"pools":pools,"shared_display":display,"cannot_confirm":["a_d1_stage7_fenshi_review_pool:D1_STAGE7_INDEPENDENT_CARRY_UNBOUND"]}
    reads = object.__new__(WorkflowReads)
    reads.day, reads.compact, reads.metadata = DAY, TARGET, {"RESEARCH_ONLY": True}
    reads.publication = SimpleNamespace(owned={"pool":{"d1":{
        "payload":payload, "input_sha256":"a"*64, "publication_id":"b"*64, "trade_date":DAY,
        "execution_mode":"PREPARED_D1"}}})
    reads._workbench_names = lambda signal: {"publication_id":"c"*64,"master_sha256":"d"*64,
                                         "names":{"000678.SZ":"襄阳轴承","600111.SH":"北方稀土"}}
    view = reads.pools(limit=1, offset=0, page=1)
    assert view["market_totals"] == {"A":2,"HK":1}
    assert view["row_count"] == 5 and view["pool_count"] == 7
    assert view["a_all_pool_rows"][0]["stock_name"] == "襄阳轴承"
    assert view["a_all_pool_rows"][0]["name_evidence"]["master_sha256"] == "d"*64
    assert view["shared_d1_display"]["a_name_coverage"] == {"named":2,"total":2}
    assert "a_d1_stage7_fenshi_review_pool:D1_STAGE7_INDEPENDENT_CARRY_UNBOUND" in view["cannot_confirm"]
    rows2 = reads.pools(limit=1, offset=1, page=1)["a_all_pool_rows"]
    assert rows2[0]["display_name"] == "北方稀土"
    assert "a_d1_stage7_fenshi_review_pool" not in payload["pools"]


def test_optional_bad_display_does_not_clear_native_owner_lanes(authority):
    from v4_core.runner.shared_d1_display import attach_shared_d1_display
    source = _binding()
    source["target_date"] = "2026-12-11"
    pools = {"a_share_main_pool": {"rows":[{"symbol":"000678.SZ"}]},
             "hk_connect_pool": {"rows":[{"symbol":"01440.HK"}]}}
    result = attach_shared_d1_display({"pools":pools,"cannot_confirm":[],"rejected_pools":{}},
                                      source, DAY, SIGNAL, ASOF)
    assert result["pools"] == pools and "shared_display" not in result
    assert result["rejected_pools"]["shared_display"] == "D1_SHARED_DISPLAY_CAPTURE_CHANGED"


def test_unknown_name_is_not_promoted_and_native_only_lane_is_preserved(authority):
    from v4_core.read_models.workflows import WorkflowReads
    from v4_core.runner.shared_d1_display import build_shared_d1_display
    def group(code, name, market="A"):
        return {"market":market,"status":"READY","rows":[{"symbol":code,"name":name,"signal_date":PRIOR}]}
    pools = {"a_share_main_pool":group("000678.SZ","原始甲"),
             "hk_connect_pool":group("01440.HK","应星控股","HK"),
             "a_share_video_pool":group("600321.SH","可信独立盘"),
             "a_d1_stage7_fenshi_review_pool":group("600321.SH","真正独立结转")}
    display = build_shared_d1_display(_binding(), DAY, SIGNAL, ASOF, pools)
    reads = object.__new__(WorkflowReads)
    reads.day, reads.compact, reads.metadata = DAY, TARGET, {"RESEARCH_ONLY": True}
    reads.publication = SimpleNamespace(owned={"pool":{"d1":{
        "payload":{"pools":pools,"shared_display":display,"cannot_confirm":[]},
        "input_sha256":"a"*64,"publication_id":"b"*64,"trade_date":DAY,"execution_mode":"PREPARED_D1"}}})
    reads._workbench_names = lambda signal: {"publication_id":"c"*64,"master_sha256":"d"*64,
                                         "names":{"000678.SZ":"襄阳轴承","600321.SH":"正源股份"}}
    body = reads.pools(limit=100, offset=0, page=1)
    assert body["shared_d1_display"]["a_official_name_missing_codes"] == ["600111.SH"]
    assert body["shared_d1_display"]["a_name_coverage"] == {"named":2, "total":3}
    assert body["shared_d1_display"]["stage7_native_product_bound"] is True
    group_view = {x["pool_id"]:x for x in body["pools"]}
    assert group_view["a_d1_stage7_fenshi_review_pool"]["rows"][0]["symbol"] == "600321.SH"
    assert "a_share_video_pool" in group_view
    unbound = group_view["a_share_fupan_observation_pool"]["rows"][0]
    assert unbound["stock_name"] is None and unbound["source_name_evidence"] == "A.600111"
    assert unbound["name_evidence"]["status"] == "OFFICIAL_TDX_UNVERIFIED"
