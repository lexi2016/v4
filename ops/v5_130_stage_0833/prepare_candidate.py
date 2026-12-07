"""Seal the Stage release and verify both app inventories without changing live state."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess


MAIN_ID = "v4-v5-128-morning-data-20261208-43438c39"
MAIN_SHA = "9b745c4a5bcf53854965f81ab8b83e44fc97b47f228445a752f6a9fb480b32dd"
MORNING_COMMIT = "43438c396615632c7083521af6eaf9717cdd36f0"
OLD_MAIN_ID = "v4-a-daily-symbol-isolation-20261207-4a3f65d50"
OLD_STAGE_ID = "v4-r2-20261125-stage-daily-physical-r2"
NEW_STAGE_ID = "v4-v5-130-stage-0833-provenance-20261208"
MAIN_LABEL = "com.lexi.v4.scheduler"
STAGE_LABEL = "com.lexi.stage-center.scheduler"
STAGE_CHANGES = {
    "infrastructure/manager_input_attestation.py": "a87739b14c4751f648825f038cb4491cc74ecac0ec9156295ded2ba0f575bb6c",
    "domains/research_source_validation.py": None,
    "stage_center/research_context.py": None,
    "stage_center_tick_config.json": "7dcff8414803bde63606226fbb8834e57ffcd8975f82afb872240e3e43af831e",
}
PATCH = Path(__file__).with_name("stage_provenance.patch")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def inventory_sha(entries: list) -> str:
    return sha(json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def verify_inventory(app: Path, inventory: dict) -> None:
    entries = inventory["entries"]
    if inventory["entry_count"] != len(entries) or inventory_sha(entries) != inventory["aggregate_sha256"]:
        raise ValueError("application inventory count or digest mismatch")
    expected = {item["path"]: item for item in entries}
    if len(expected) != len(entries):
        raise ValueError("duplicate application inventory paths")
    actual = {}
    for directory, folders, files in os.walk(app):
        folders[:] = sorted(set(folders) - {".git"})
        for name in files + [name for name in folders if (Path(directory) / name).is_symlink()]:
            path = Path(directory) / name
            rel = path.relative_to(app).as_posix()
            if rel not in expected and (name in {".DS_Store", ".git"} or name.endswith((".pyc", ".pyo"))):
                continue
            actual[rel] = path
    if set(actual) != set(expected):
        raise ValueError(f"application inventory path mismatch ({len(actual.keys() - expected.keys())} extra, {len(expected.keys() - actual.keys())} missing)")
    for rel, item in expected.items():
        path = actual[rel]
        if path.is_symlink() or item["kind"] != "file" or not path.is_file():
            raise ValueError(f"unsupported application inventory path {rel}")
        mode = f"{stat.S_IMODE(path.stat().st_mode):04o}"
        if path.stat().st_size != item["size"] or mode != item["mode"] or sha(path.read_bytes()) != item["sha256"]:
            raise ValueError(f"application inventory bytes or mode mismatch {rel}")


def seal_stage(source: Path, output: Path, final: Path, original: bytes,
               main_binding: dict, previous_main_binding: dict | None = None,
               fixture_roots: tuple[Path, Path] | None = None) -> dict:
    if output.exists():
        raise FileExistsError(output)
    output.mkdir(mode=0o700)
    previous = json.loads((source / "startup-manifest.json").read_bytes())
    inventory_before = previous["application_inventory"]
    verify_inventory(source / "app", inventory_before)
    shutil.copytree(source / "app", output / "app", symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"))
    app = output / "app"
    for rel, pinned in STAGE_CHANGES.items():
        if pinned and sha((app / rel).read_bytes()) != pinned:
            raise ValueError(f"unexpected Stage preimage {rel}")
    subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", PATCH], cwd=app, check=True)

    config_path = app / "stage_center_tick_config.json"
    config = json.loads(config_path.read_bytes())
    history = config["research_historical_owner_bindings"]
    for binding in (config["research_owner_binding"], previous_main_binding):
        if binding is not None and binding != main_binding:
            if binding in history:
                continue
            if any(item["app_root"] == binding["app_root"] for item in history):
                raise ValueError("historical Stage owner root collision")
            history.append(binding)
    config["research_owner_binding"] = main_binding
    config["release_id"] = NEW_STAGE_ID
    if fixture_roots is not None:
        data_root, ledger_root = fixture_roots
        if final != output or data_root.parent != output.parent or ledger_root.parent != output.parent:
            raise ValueError("fixture roots must be local to the isolated stage")
        config.update(v4_research_data_root=str(data_root), v4_morning_news_root=str(data_root),
                      research_scheduler_ledger_root=str(ledger_root), v5_130_fixture_mode=True)
    config_path.write_bytes(encode(config))

    entries = inventory_before["entries"]
    changes = {}
    for item in entries:
        if item["path"] in STAGE_CHANGES:
            content = (app / item["path"]).read_bytes()
            changes[item["path"]] = {"before": item["sha256"], "after": sha(content)}
            item.update(size=len(content), sha256=sha(content))
    if set(changes) != STAGE_CHANGES.keys():
        raise ValueError("application inventory incomplete for Stage patch")
    inventory_before["aggregate_sha256"] = inventory_sha(entries)
    final_app = final / "app"
    previous.update(
        release_id=NEW_STAGE_ID, app_root=str(final_app), candidate_status="STAGED_NOT_ACTIVATED",
        activation_status="NOT_ACTIVATED", deployment_status="STAGED_NOT_ACTIVATED",
        parent_release_root=str(source), parent_manifest_sha256=sha((source / "startup-manifest.json").read_bytes()),
        v5_130_stage_provenance={
            "adapter_patch_sha256": sha(PATCH.read_bytes()), "changed_paths": changes,
            "pinned_main_binding": main_binding, "historical_owner_count": len(history),
            "fit": 0, "production_allowed": False, "orders_sent": False, "buy_gate_updated": False,
        },
    )
    for item in previous["app_files"]:
        if item["path"] in changes:
            item.update(size=(app / item["path"]).stat().st_size, sha256=changes[item["path"]]["after"])
    manifest_bytes = encode(previous)
    (output / "startup-manifest.json").write_bytes(manifest_bytes)
    (output / "startup-manifest.json").chmod(0o600)
    verify_inventory(app, inventory_before)

    plist = plistlib.loads(original)
    if plist["Label"] != STAGE_LABEL or plist["WorkingDirectory"] != str(source / "app"):
        raise ValueError("Stage launch owner drift")
    args = plist["ProgramArguments"]
    if args[1:] != [
        "-B", str(source / "app/ops/run_stage_center_nodes.py"),
        "--config", str(source / "app/stage_center_tick_config.json"),
    ]:
        raise ValueError("Stage entrypoint drift")
    args[2] = str(final_app / "ops/run_stage_center_nodes.py")
    args[4] = str(final_app / "stage_center_tick_config.json")
    plist["WorkingDirectory"] = str(final_app)
    plist["EnvironmentVariables"].update(
        STAGE_CENTER_CONFIG=args[4], V4_APP_ROOT=str(final_app), V4_RELEASE_ID=NEW_STAGE_ID,
        V4_RELEASE_MANIFEST_PATH=str(final / "startup-manifest.json"),
        V4_RELEASE_MANIFEST_SHA256=sha(manifest_bytes),
    )
    forward = plistlib.dumps(plist, sort_keys=False)
    (output / "forward.plist").write_bytes(forward)
    (output / "forward.plist").chmod(0o600)
    return {"stage_release": NEW_STAGE_ID, "stage_manifest_sha256": sha(manifest_bytes),
            "stage_forward_sha256": sha(forward), "stage_inventory_count": len(entries),
            "stage_inventory_sha256": inventory_before["aggregate_sha256"], "stage_changes": changes}


def binding_for(manifest: dict, raw: bytes) -> dict:
    app_root = Path(manifest["app_root"])
    return {"app_root": str(app_root), "release_id": manifest["release_id"],
            "manifest_sha256": sha(raw), "manifest_path": str(app_root.parent / "startup-manifest.json")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--main-candidate", type=Path, required=True)
    args = parser.parse_args()
    root = args.run_dir
    control_dir = root / "receipt"
    backup_facts = json.loads((control_dir / "BACKUP.json").read_bytes())["services"]
    backup = root / "backup"
    stage_before = backup_facts[STAGE_LABEL]
    old_stage = Path(stage_before["app_root"]).parent
    baseline = Path(backup_facts[MAIN_LABEL]["app_root"]).parent
    final_parent = old_stage.parent
    original = (backup / f"{STAGE_LABEL}.plist").read_bytes()
    old_main_raw = (baseline / "startup-manifest.json").read_bytes()
    old_main_binding = binding_for(json.loads(old_main_raw), old_main_raw)
    old_stage_raw = (old_stage / "startup-manifest.json").read_bytes()
    if sha(old_stage_raw) != stage_before["manifest_sha256"]:
        raise ValueError("Stage baseline manifest drift")
    if sha(old_main_raw) != backup_facts[MAIN_LABEL]["manifest_sha256"]:
        raise ValueError("Main baseline manifest drift")
    for role, source in ((STAGE_LABEL, old_stage), (MAIN_LABEL, baseline)):
        old_inventory = json.loads((source / "startup-manifest.json").read_bytes())["application_inventory"]
        verify_inventory(backup / backup_facts[role]["release_id"] / "app", old_inventory)

    main_raw = (args.main_candidate / "startup-manifest.json").read_bytes()
    main_manifest = json.loads(main_raw)
    main_binding = binding_for(main_manifest, main_raw)
    if (main_binding["release_id"] != MAIN_ID or main_binding["manifest_sha256"] != MAIN_SHA
        or main_binding["app_root"] != str(final_parent / MAIN_ID / "app")
        or main_manifest["source_commit"] != MORNING_COMMIT or baseline.name != OLD_MAIN_ID):
        raise ValueError("Main adapter release identity drift")
    verify_inventory(args.main_candidate / "app", main_manifest["application_inventory"])
    if (args.main_candidate / "rollback.plist").read_bytes() != (backup / f"{MAIN_LABEL}.plist").read_bytes():
        raise ValueError("Main rollback receipt differs from original")
    old_main_manifest = json.loads(old_main_raw)
    old_entries = {item["path"]: item for item in old_main_manifest["application_inventory"]["entries"]}
    new_entries = {item["path"]: item for item in main_manifest["application_inventory"]["entries"]}
    expected_app_edits = {
        "contracts/runtime_workloads.json", "domains/research_source_validation.py",
        "infrastructure/scheduling/executor_registry_research.py", "infrastructure/shared_morning_news_reader.py",
        "ops/collect_hourly_research_input.py", "ops/run_hourly_research.py",
        "ops/run_scheduled_slot.py", "ops/run_v4_macos_scheduler_due.py",
    }
    if old_entries.keys() - new_entries.keys() or {
        path for path in old_entries if old_entries[path] != new_entries[path]
    } != expected_app_edits or any(
        not path.startswith("v5_morning_shared/") for path in new_entries.keys() - old_entries.keys()
    ):
        raise ValueError("Main candidate changed files outside the reviewed morning adapter")
    provisional = root / "stage-candidate"
    target = final_parent / NEW_STAGE_ID
    facts = seal_stage(old_stage, provisional, target, original, main_binding, old_main_binding)
    preview = root / "stage-replay"
    stage_current_binding = json.loads((old_stage / "app/stage_center_tick_config.json").read_bytes())["research_owner_binding"]
    seal_stage(old_stage, preview, preview, original, stage_current_binding)
    plan = {**facts, "status": "STAGED_NOT_ACTIVATED", "main_binding": main_binding,
            "main_candidate_path": str(args.main_candidate), "stage_candidate_path": str(provisional),
            "stage_target_path": str(target),
            "main_forward_sha256": sha((args.main_candidate / "forward.plist").read_bytes()),
            "main_allowed_edits": sorted(expected_app_edits),
            "main_morning_support_count": len(new_entries.keys() - old_entries.keys()),
            "RESEARCH_ONLY": True, "FIT": 0, "production_allowed": False, "orders_sent": False, "buy_gate_updated": False}
    with (control_dir / "CANDIDATE.json").open("xb") as handle:
        handle.write(encode(plan))
    print(json.dumps({"status": plan["status"], "main_sha": MAIN_SHA, "stage_sha": facts["stage_manifest_sha256"],
                      "stage_inventory_count": facts["stage_inventory_count"], "main_morning_files": plan["main_morning_support_count"]}))


if __name__ == "__main__":
    main()
