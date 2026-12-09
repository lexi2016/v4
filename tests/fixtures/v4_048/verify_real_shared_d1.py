"""Isolated native admission -> WorkflowOwner.prepare_d1 -> in-process Web read.

Invoke only in a dedicated fixture process with network disabled and write
access confined to `--scratch`. The real owner artifacts are read-only.
"""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.contracts.workflows import SAFE, ZONE
from v4_core.publications import NativePublications
from v4_core.runner import native_capture_scope as scope
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, capture_shared_d1_display, collect_native_inputs
from v4_core.runner.shared_d1_display import shared_d1_snapshot
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner

def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--owner-home", type=Path, required=True)
    parser.add_argument("--calendar", type=Path, required=True)
    parser.add_argument("--calendar-sha", required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--day", required=True)
    parser.add_argument("--signal", required=True)
    parser.add_argument("--master-publication", required=True)
    return parser.parse_args()

def pinned_bytes(path, digest):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("FIXTURE_ORIGINAL_PIN_MISMATCH")
    return raw

def stage(owner, day, source):
    raw = json_bytes(source)
    digest = sha256(raw).hexdigest()
    staged = owner.inputs / day / "staged"
    staged.mkdir(parents=True)
    (staged / f"{digest}.json").write_bytes(raw)
    register = json_bytes({
        "schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
        "capture_owner": "v4-native-shared-d1-isolated-replay",
        "sources": {"pool/d1": {"path": f"{digest}.json", "sha256": digest}}, **SAFE,
    })
    pin = sha256(register).hexdigest()
    (staged / f"{pin}.json").write_bytes(register)
    return pin, digest

def main():
    args = parse_args()
    day, signal = args.day, args.signal
    workspace = args.scratch.resolve(strict=True)
    authority = args.owner_home.resolve(strict=True)
    if workspace == authority or workspace.is_relative_to(authority) or authority.is_relative_to(workspace):
        raise ValueError("FIXTURE_WORKSPACE_OVERLAPS_ACTUAL_OWNER")
    home = workspace / "capture"
    home.mkdir(mode=0o700)
    marker = home / scope.MARKER_NAME
    marker.write_bytes(json_bytes({"schema": scope.MARKER_SCHEMA, "workspace": str(workspace), "home": str(home),
                                   "purpose": scope.PURPOSE, "production_allowed": False}))
    marker.chmod(0o600)
    # Existing native tests use this narrow fixture seam. All date, role and
    # physical-path checks still execute. No production profile is changed.
    scope._trusted_workspace = lambda: workspace
    cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(cfg)
    current = datetime.now(ZONE)
    day_source = json.loads(pinned_bytes(args.source, args.source_sha))
    if day_source.get("trade_date") != day or day_source.get("role") != "pool/d1":
        raise ValueError("FIXTURE_DATED_SOURCE_UNBOUND")
    pin = capture_shared_d1_display(day, signal, current)
    day_source["native_d1_inputs"]["shared_display"] = pin
    day_source["observed_at"] = current.isoformat()
    staging, expected = stage(owner, day, day_source)
    calendar = SessionCalendar.from_bytes(pinned_bytes(args.calendar,args.calendar_sha), args.calendar_sha, require_v2=True)
    admitted = collect_native_inputs(cfg, day, staged_pin=staging, staged_roles=frozenset({"pool/d1"}),
                                     admit=True, prepare_d1=True)
    assert admitted["admission"]["status"] == "ADMITTED"
    isolated = owner.prepare_d1(day, asof=datetime.now(ZONE), calendar=calendar, expected_source_sha256=expected)
    publication = owner.publications.read(day,"pool","d1")
    assert publication["execution_mode"] == "PREPARED_D1"
    assert set(publication["payload"]["pools"]) == {"a_share_main_pool","hk_connect_pool"}
    assert len(publication["payload"]["shared_display"]["groups"]) == 7
    assert isolated["counts"] == {"a_share_main_pool":9,"hk_connect_pool":100}
    assert owner.publications.read(day, "pool", "d1_stage7") is None

    # Consume a witnessed projection of the exact current TDX master. The
    # production Web reader already binds the original workbench by this
    # publication id; this fixture only needs names of the 655 relevant A codes,
    # not a copied full workbench/market table.
    live = NativePublications(authority/"data",authority/"logs")
    actual_view = live.manifests.active()
    master = live.workbench_names(actual_view,signal)
    assert master["publication_id"] == args.master_publication and master["observation_date"] == day
    candidate_codes = {row["symbol"] for group in publication["payload"]["shared_display"]["groups"].values()
                       if group["market"]=="A" for row in group["rows"]}
    names = {code:master["names"][code] for code in candidate_codes if code in master["names"]}
    master_record = live.read_pinned(actual_view, signal, "workbench", "daily")
    owner.publications.publish(signal,"workbench","daily",{
        "schema":"v4.native_workbench_day.v1","observation_date":day,"security_names":names,
        "source_refs":{"security_master":{"sha256":master["master_sha256"]}},
        "isolated_replay_evidence":master["publication_id"],**SAFE},
        input_sha256=master["publication_id"],observed_at=master_record["observed_at"],
        mode="RECOVERY",run_id="isolated-real-tdx-name-witness")
    # ASGI TestClient never binds a physical socket or requests a live port.
    with TestClient(create_app(config=cfg,default_ui_compat=True)) as client:
        path="/api/v4/preselection-pools"
        status = client.get(path,params={"date":day.replace("-",""), "limit":200})
        assert status.status_code==200
        payload=status.json()
        assert payload["market_totals"]=={"A":655,"HK":100} and payload["row_count"]==866
        assert payload["shared_d1_display"]["a_name_coverage"]=={"named":651,"total":655}
        assert payload["shared_d1_display"]["stage7_native_product_bound"] is False
        assert {group["pool_id"]:group["pool_size"] for group in payload["pools"]}=={
            "a_d1_premarket_pool":9,"a_d1_fupan_watchlist_pool":40,"a_d1_stage7_fenshi_review_pool":502,
            "a_share_research_recommendation_pool":215,"a_share_baimao_research_map":0,
            "hkconnect_d1_top100":100,"wechat_public_account_v3_preselect":0}
        assert all(v is False for k,v in payload.items() if k in SAFE)
    print(json.dumps({"execution_mode":"ISOLATED_READBACK_ONLY", "admission":admitted["admission"]["status"],
                      "state":"OWNER_PREPARED_D1","isolated_publication":isolated["publication_id"],
                      "native_counts":isolated["counts"],"source_refs":len(pin["records"]),
                      "api_status":status.status_code,"row_count":payload["row_count"],
                      "markets":payload["market_totals"],
                      "groups":{group["pool_id"]:group["pool_size"] for group in payload["pools"]},
                      "names":payload["shared_d1_display"],"production_allowed":False,"orders_sent":False},
                       sort_keys=True,ensure_ascii=False))

if __name__ == "__main__":
    main()
