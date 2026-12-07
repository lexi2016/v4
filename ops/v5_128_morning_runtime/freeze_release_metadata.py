"""Seal scheduler-only release metadata in staging; never install or start it."""
from __future__ import annotations

import copy
from datetime import datetime
import difflib
import hashlib
import json
import os
from pathlib import Path
import plistlib
from zoneinfo import ZoneInfo

from ops.api_release_integration import inventory_digest, inventory_tree
from ops.prepare_main_root_binding_candidate import _launcher_argument, _set_env_value

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "candidate-r3"
APP = SRC / "app"
STAGE = ROOT / "A_STAGE_RECEIPT.json"
BASE = Path.home() / "Library/Application Support/com.lexi.v4.local/candidates/v4-a-daily-symbol-isolation-20261207-4a3f65d50"
FINAL_ID = "v4-v5-128-morning-data-20261208-43438c39"
FINAL = BASE.parent / FINAL_ID
BASE_APP = BASE / "app"
TARGET_APP = FINAL / "app"
PLIST = Path.home() / "Library/LaunchAgents/com.lexi.v4.scheduler.plist"
HK = BASE.parent / "v4-r2-rollup-20261124-main-r1/app/components/hk_rollup_shared"
LABEL = "com.lexi.v4.scheduler"

def sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()

def sha_file(p: Path) -> str:
    return sha(p.read_bytes())

def encode(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)+"\n").encode()

def stage(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(value)
    path.chmod(0o600)

def main() -> None:
    stage_facts = json.loads(STAGE.read_bytes())
    manifest_raw = (BASE / "startup-manifest.json").read_bytes()
    manifest = json.loads(manifest_raw)
    if sha(manifest_raw) != stage_facts["baseline"]["manifest_sha256"]:
        raise ValueError("installed manifest drift")
    original_plist = PLIST.read_bytes()
    if original_plist != (BASE/"forward.plist").read_bytes():
        raise ValueError("LaunchAgent no longer matches active baseline exact forward")
    old_plist = plistlib.loads(original_plist)
    env = old_plist["EnvironmentVariables"]
    if (old_plist["Label"] != LABEL or not old_plist["KeepAlive"] or not old_plist["RunAtLoad"]
            or old_plist["WorkingDirectory"] != str(BASE_APP)
            or env["V4_APP_ROOT"] != str(BASE_APP)
            or env["V4_RELEASE_ID"] != manifest["release_id"]
            or env["V4_RELEASE_MANIFEST_SHA256"] != sha(manifest_raw)
            or env["V4_SHARED_PACKAGE_ROOT"] != str(HK)):
        raise ValueError("existing scheduler identity or lifecycle mismatch")
    exact = inventory_tree(APP)
    old = {item["path"]:item for item in manifest["application_inventory"]["entries"]}
    current = {item["path"]:item for item in exact}
    allowed_app = set(stage_facts["app_edits"])
    if set(old)-set(current) or {name for name in old if old[name]!=current[name]} != allowed_app:
        raise ValueError("active application parity not demonstrated")
    added = set(current)-set(old)
    if any(not item.startswith("v5_morning_shared/") for item in added):
        raise ValueError("unexpected candidate addition")
    expected_additions = {f"v5_morning_shared/{name}" for name in stage_facts["shared_edits"]}
    expected_additions |= {f"v5_morning_shared/{name}" for name in stage_facts["inherited_shared"]}
    expected_additions |= {f"v5_morning_shared/identity/assets/a_share_security_master/{name}"
                           for name in list(stage_facts["security_master"]["files"])+["latest.json"]}
    if added != expected_additions:
        raise ValueError("untracked morning support additions or missing files")
    if any(current[name]["sha256"]!=item["after_sha256"] for name,item in stage_facts["app_edits"].items()):
        raise ValueError("candidate source drift after canary")

    managed = manifest["main_storage_binding"]
    policy_path = Path(managed["policy_path"])
    pins_path = Path(managed["managed_pin_inventory_path"])
    if policy_path != BASE/"control/policy.json" or pins_path != BASE/"control/managed-pins.json":
        raise ValueError("unexpected durable policy location")
    policy_raw = policy_path.read_bytes()
    pins_raw = pins_path.read_bytes()
    if (sha(policy_raw)!=managed["policy_sha256"] or sha(pins_raw)!=managed["managed_pin_inventory_sha256"]
            or env["V4_RESEARCH_RETENTION_POLICY"]!=str(policy_path)
            or env["V4_RESEARCH_RETENTION_POLICY_SHA256"]!=sha(policy_raw)):
        raise ValueError("retention policy binding drift")
    policy = json.loads(policy_raw)
    pins = json.loads(pins_raw)
    if pins["expected_main_app_root"] != str(BASE_APP):
        raise ValueError("old managed pins root invalid")
    pins["expected_main_app_root"] = str(TARGET_APP)
    new_pins = encode(pins)
    policy["managed_pin_inventory"] = {"path":str(FINAL/"control/managed-pins.json"),"sha256":sha(new_pins)}
    new_policy = encode(policy)

    updated = copy.deepcopy(manifest)
    updated.update({
        "release_id":FINAL_ID, "app_root":str(TARGET_APP),
        "candidate_id": FINAL_ID,
        "source_base_commit":stage_facts["baseline"]["source_commit"],
        "source_commit":stage_facts["pinned_data_commit"],
        "parent_release_root": str(BASE), "parent_manifest_sha256":sha(manifest_raw),
        "generated_at":datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "deployment_status":"READY_FOR_OWNED_SCHEDULER_ACTIVATION",
        "activation_status":"NOT_ACTIVATED_AT_FREEZE",
        "app_files":[{key:item[key] for key in ("path","sha256","size")} for item in exact],
        "application_inventory":{"entries":exact,"entry_count":len(exact),"aggregate_sha256":inventory_digest(exact)},
        "v5_morning_data_overlay":{
            "pinned_source_commit":stage_facts["pinned_data_commit"],
            "active_runtime_base":stage_facts["baseline"]["source_commit"],
            "adapter_files":stage_facts["app_edits"],
            "pinned_shared_files":stage_facts["shared_edits"],
            "fixed_scope":"EXISTING_MAIN_RESEARCH_MORNING_WORKLOADS",
            "security_master_12_07":stage_facts["security_master"],
            "new_support_count":len(added),
            "unrelated_runtime_files_sha_and_mode_verified":len(old)-len(allowed_app),
        },
    })
    updated["role_release_candidate"].update(app_root=str(TARGET_APP),candidate_root=str(FINAL))
    updated["main_storage_binding"] = {
        **managed, "app_root":str(TARGET_APP),
        "policy_path":str(FINAL/"control/policy.json"),"policy_sha256":sha(new_policy),
        "managed_pin_inventory_path":str(FINAL/"control/managed-pins.json"),
        "managed_pin_inventory_sha256":sha(new_pins),
    }
    manifest_bytes = encode(updated)
    new_plist = copy.deepcopy(old_plist)
    new_bindings = {
        "V4_APP_ROOT":str(TARGET_APP),"V4_RELEASE_ID":FINAL_ID,
        "V4_RELEASE_MANIFEST_PATH":str(FINAL/"startup-manifest.json"),
        "V4_RELEASE_MANIFEST_SHA256":sha(manifest_bytes),
        "V4_RESEARCH_RETENTION_POLICY":str(FINAL/"control/policy.json"),
        "V4_RESEARCH_RETENTION_POLICY_SHA256":sha(new_policy),
    }
    for key,value in new_bindings.items():
        _set_env_value(new_plist,key,value)
    if "PYTHONPATH" in env:
        paths = env["PYTHONPATH"].split(os.pathsep)
        rewritten=[str(TARGET_APP) if p==str(BASE_APP) else p for p in paths]
        if rewritten != paths:
            _set_env_value(new_plist,"PYTHONPATH",os.pathsep.join(rewritten))
    launcher = _launcher_argument(old_plist, BASE_APP)
    new_plist["ProgramArguments"][launcher] = str(TARGET_APP/"ops/launch_v4_macos_scheduler.sh")
    new_plist["WorkingDirectory"] = str(TARGET_APP)
    retained = {k:v for k,v in old_plist.items() if k not in {"EnvironmentVariables","ProgramArguments","WorkingDirectory"}}
    if retained != {k:v for k,v in new_plist.items() if k in retained}:
        raise ValueError("launchd behavior drift")
    touched = sorted(k for k in env if env[k]!=new_plist["EnvironmentVariables"][k])
    if set(touched)-set(new_bindings)-{"PYTHONPATH"} or env.keys()!=new_plist["EnvironmentVariables"].keys():
        raise ValueError("unexpected scheduler environment drift")
    if old_plist["ProgramArguments"][:launcher]+old_plist["ProgramArguments"][launcher+1:] != new_plist["ProgramArguments"][:launcher]+new_plist["ProgramArguments"][launcher+1:]:
        raise ValueError("unexpected launchd argument drift")
    forward = plistlib.dumps(new_plist,sort_keys=True)

    stage(SRC/"startup-manifest.json",manifest_bytes)
    stage(SRC/"forward.plist",forward)
    stage(SRC/"rollback.plist",original_plist)
    stage(SRC/"control/managed-pins.json",new_pins)
    stage(SRC/"control/policy.json",new_policy)
    for leaf in ("qfq-equivalence.json","qfq-convention-acceptance.json"):
        stage(SRC/"control"/leaf,(BASE/"control"/leaf).read_bytes())

    lines = []
    for path in sorted(allowed_app):
        lines.extend(difflib.unified_diff((BASE_APP/path).read_text().splitlines(keepends=True),
            (APP/path).read_text().splitlines(keepends=True),fromfile=f"a/{path}",tofile=f"b/{path}"))
    delta = "".join(lines).encode()
    stage(ROOT/"A_EFFECTIVE_ADAPTER.patch",delta)
    receipt = {"status":"STAGED_NOT_ACTIVATED", "staged_release":str(SRC), "target_release":str(FINAL),
        "target_app_root":str(TARGET_APP), "launcher_path":str(TARGET_APP/"ops/launch_v4_macos_scheduler.sh"),
        "scheduler_label":LABEL, "old_release":str(BASE), "launch_agent":str(PLIST),
        "before_label_plist_sha256":sha(original_plist),"forward_plist_sha256":sha(forward),
        "rollback_plist_sha256":sha(original_plist),"startup_manifest_sha256":sha(manifest_bytes),
        "application_inventory_sha256":inventory_digest(exact),"application_inventory_count":len(exact),
        "application_baseline_unchanged_count":len(old)-len(allowed_app),"application_adaptation_count":len(allowed_app),
        "application_morning_support_count":len(added),"changed_environment_keys":touched,
        "original_hk_package_path": str(HK),"scope_morning_environment_from_date": "20261208",
        "effective_adapter_patch_sha256":sha(delta),
        "tests": {"targeted_active_owner":8, "natural":False},
        "research_only":True, "production_allowed":False,"orders_sent":False,"buy_gate_updated":False,
    }
    stage(ROOT/"A_RELEASE_PLAN_RECEIPT.json",encode(receipt))
    print(json.dumps({k:receipt[k] for k in ("status","target_release","application_inventory_count","startup_manifest_sha256","forward_plist_sha256","rollback_plist_sha256")},ensure_ascii=False))

if __name__ == "__main__":
    main()
