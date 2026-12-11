"""Bind the existing R21 owner to the exact-date research display intake."""
from datetime import datetime
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import sys


_MODULES = {
    "v4_core.runner.native_capture",
    "v4_core.runner.workflow_owner",
    "v4_core.runner.plan_native_owner",
}
_MANAGER_MODULES = {
    "v4_core.runner.plan", "v4_core.runner.plan_dispatch", "v4_core.runner.plan_ledger",
}
_HOURLY_MODULE = "v4_core.runner.formal_hourly_archive"
_STAGE_MODULE = "v4_core.runner.stage_a_shared_handoff"
_FORMAL_MAIN_ROLE = "main_formal_hourly_to_native"
_MODES = (["--native-plan", "--inspect"], ["--native-plan", "--owner-mode", "natural", "daemon"],
          ["--recover-display-revision"])
_INVENTORY_SCOPE = {
    "native_owner_addon_runtime": {
        "schema", "base_release_sha256", "formal_hourly_archive", "stage_a_handoff",
        "manager_open_observation", "v49_entry_sha256", "v49_manifest_sha256", "modules",
    },
    "previous_r21_addon_runtime": {
        "schema", "original_release_sha256", "a_early_entry_sha256", "a_early_manifest_sha256",
        "r03_entry_sha256", "r03_manifest_sha256", "calendar_sha256", "profile", "modules",
        "RESEARCH_ONLY", "production_allowed", "buy_gate_updated", "orders_sent",
    },
}
_PRODUCER_SCOPE = {
    _FORMAL_MAIN_ROLE: {
        "infrastructure/manager_input_attestation.py", "ops/r21_formal_hourly_delivery.py",
        "ops/formal_hourly_archive.py", "ops/run_hourly_research.py", "contracts/runtime_workloads.json",
    },
    "stage_center_current_runtime": {
        "infrastructure/manager_input_attestation.py", "ops/r21_stage_a_delivery.py",
        "ops/stage_a_shared_handoff.py", "ops/run_stage_center_nodes.py", "stage_center_tick_config.json",
    },
}


def _owned_bytes(path, limit, *, allow_empty=False):
    info = path.lstat()
    if (not path.is_absolute() or path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022
            or not int(not allow_empty) <= info.st_size <= limit):
        raise ValueError("R21_DYNAMIC_D1_ADDON_PATH_UNBOUND")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        identity = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_ctime_ns, row.st_mtime_ns)
        if identity(os.fstat(stream.fileno())) != identity(info):
            raise ValueError("R21_DYNAMIC_D1_ADDON_MEMBER_CHANGED")
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size or identity(os.fstat(stream.fileno())) != identity(info):
            raise ValueError("R21_DYNAMIC_D1_ADDON_MEMBER_CHANGED")
    return raw


def _valid_sha(digest):
    return isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) is not None


def _read(path, pin, limit):
    if not _valid_sha(pin):
        raise ValueError("R21_DYNAMIC_D1_ADDON_SHA_INVALID")
    raw = _owned_bytes(path, limit)
    if sha256(raw).hexdigest() != pin:
        raise ValueError("R21_DYNAMIC_D1_ADDON_SHA_MISMATCH")
    return raw


def _read_role(registration, role_name):
    token = json.loads(registration)
    if (not isinstance(token, dict) or set(token) != {"path", "role_sha256"}
            or not isinstance(token["path"], str) or not _valid_sha(token["role_sha256"])):
        raise ValueError("R21_ADDON_ROLE_PIN_INVALID")
    index = json.loads(_owned_bytes(Path(token["path"]), 1024 * 1024))
    if (not isinstance(index, dict) or set(index) != {"schema", "roles"}
            or index["schema"] != "v4.deployment_role_index.v1" or not isinstance(index["roles"], dict)):
        raise ValueError("R21_ADDON_ROLE_INDEX_INVALID")
    role = index["roles"].get(role_name)
    if not isinstance(role, dict) or role.get("role") != role_name or type(role.get("version")) is not int or role["version"] != 1:
        raise ValueError("R21_ADDON_ROLE_SCOPE_INVALID")
    canonical = (json.dumps(role, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                            allow_nan=False) + "\n").encode()
    if sha256(canonical).hexdigest() != token["role_sha256"]:
        raise ValueError("R21_ADDON_ROLE_PIN_MISMATCH")
    return role, token["role_sha256"]


def _role_inventory(registration, role_name, addon):
    role, digest = _read_role(registration, role_name)
    keys = {"role", "version", "addon_root", "legacy_manifest_sha256", "binding"}
    if role_name == "native_owner_addon_runtime":
        keys.add("previous_role_sha256")
    elif "r03_runtime_role_sha256" in role:
        keys.add("r03_runtime_role_sha256")
    binding_scope = _INVENTORY_SCOPE[role_name]
    possible_scopes = (binding_scope, binding_scope | {"historical_handoffs"}) if (
        role_name == "native_owner_addon_runtime") else (binding_scope,)
    if (set(role) != keys
            or role["addon_root"] != str(addon) or not _valid_sha(role["legacy_manifest_sha256"])
            or ("previous_role_sha256" in keys and not _valid_sha(role["previous_role_sha256"]))
            or ("r03_runtime_role_sha256" in keys and not _valid_sha(role["r03_runtime_role_sha256"]))
            or not isinstance(role["binding"], dict) or set(role["binding"]) not in possible_scopes):
        raise ValueError("R21_ADDON_ROLE_SCOPE_INVALID")
    return role, digest


def _producer_role(registration, role_name):
    role, role_sha = _read_role(registration, role_name)
    fields = {"role", "version", "producer_app_root", "producer_release_id", "members"}
    if role_name == _FORMAL_MAIN_ROLE:
        fields.update(("data_root", "ledger_root"))
    if (set(role) != fields
            or not isinstance(role["producer_app_root"], str) or not isinstance(role["producer_release_id"], str)
            or not isinstance(role["members"], dict)
            or not _PRODUCER_SCOPE[role_name] <= role["members"].keys()
            or (role_name == _FORMAL_MAIN_ROLE and role["members"].keys() != _PRODUCER_SCOPE[role_name])):
        raise ValueError("R21_HANDOFF_PRODUCER_SCOPE_INVALID")
    app = Path(role["producer_app_root"])
    if (not app.is_absolute() or app.resolve(strict=True) != app or app.name != "app"
            or app.parent.name != role["producer_release_id"]):
        raise ValueError("R21_HANDOFF_PRODUCER_SCOPE_INVALID")
    for relative, member in role["members"].items():
        if (not relative or "\\" in relative or any(part in {"", ".", ".."} for part in relative.split("/"))
                or not isinstance(member, dict) or set(member) != {"sha256", "size"}
                or not _valid_sha(member["sha256"]) or type(member["size"]) is not int
                or not 0 <= member["size"] <= 2 * 1024 * 1024):
            raise ValueError("R21_HANDOFF_PRODUCER_MEMBER_UNBOUND")
        content = _owned_bytes(app / relative, max(1, member["size"]), allow_empty=True)
        if len(content) != member["size"] or sha256(content).hexdigest() != member["sha256"]:
            raise ValueError("R21_HANDOFF_PRODUCER_MEMBER_CHANGED")
    return role, role_sha, app


def _producer_manifest_sha(registration, role_name):
    role, _, app = _producer_role(registration, role_name)
    raw = _owned_bytes(app.parent / "startup-manifest.json", 8 * 1024 * 1024)
    manifest = json.loads(raw)
    safety = {"RESEARCH_ONLY": True, "production_allowed": False, "orders_sent": False, "buy_gate_updated": False}
    if (not isinstance(manifest, dict) or manifest.get("app_root") != str(app)
            or manifest.get("release_id") != role["producer_release_id"]
            or manifest.get("production_switch") not in (None, "NO_GO")
            or any(manifest.get(key) is not expected for key, expected in safety.items())):
        raise ValueError("R21_HANDOFF_PRODUCER_MANIFEST_INVALID")
    inventory = manifest.get("application_inventory")
    entries = inventory.get("entries") if isinstance(inventory, dict) else None
    if not isinstance(entries, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("path"), str) for item in entries):
        raise ValueError("R21_HANDOFF_PRODUCER_INVENTORY_INVALID")
    by_path = {item["path"]: item for item in entries}
    if len(by_path) != len(entries):
        raise ValueError("R21_HANDOFF_PRODUCER_INVENTORY_INVALID")
    for relative, member in role["members"].items():
        row = by_path.get(relative, {})
        if (row.get("kind") != "file" or type(row.get("size")) is not int
                or row.get("size") != member["size"] or row.get("sha256") != member["sha256"]):
            raise ValueError("R21_HANDOFF_PRODUCER_MEMBER_UNBOUND")
    return sha256(raw).hexdigest()


def _producer_registration(profile, env, key, role, historical=None):
    token = env.get(key)
    cutover = env.get("V4_NATIVE_HANDOFF_ROLES_EFFECTIVE_AT")
    if bool(token) != bool(cutover):
        raise ValueError("R21_HANDOFF_PRODUCER_REGISTRATION_INCOMPLETE")
    if token:
        if not isinstance(historical, dict):
            raise ValueError("R21_HANDOFF_HISTORICAL_INVENTORY_UNBOUND")
        if role == _FORMAL_MAIN_ROLE:
            enrolled, digest, _ = _producer_role(token, role)
            roots = {key: enrolled[key] for key in ("data_root", "ledger_root")}
            for raw in roots.values():
                if not isinstance(raw, str):
                    raise ValueError("R21_HANDOFF_PRODUCER_ROOT_INVALID")
                root = Path(raw)
                if (str(root) != raw or not root.is_absolute() or root.resolve(strict=True) != root
                        or not root.is_dir()):
                    raise ValueError("R21_HANDOFF_PRODUCER_ROOT_INVALID")
            members = enrolled["members"]
            contract = {"role": role, "version": enrolled["version"], "role_sha256": digest,
                        "release_id": enrolled["producer_release_id"], **roots,
                        "materializer_sha256": members["ops/run_hourly_research.py"]["sha256"],
                        "publication_writer_sha256": members["infrastructure/manager_input_attestation.py"]["sha256"]}
            return {**profile, "current_owner_effective_at": cutover,
                    "current_owner_contract": contract, "historical_handoff_sha256": historical}
        return {**profile, "current_owner_effective_at": cutover,
                "current_owner_manifest_sha256": _producer_manifest_sha(token, role),
                "historical_handoff_sha256": historical}
    return profile


def _addon_inventories(addon, previous, env):
    owner_role = env.get("V4_NATIVE_OWNER_ADDON_ROLE_PIN", "")
    previous_role = env.get("V4_PREVIOUS_R21_ADDON_ROLE_PIN", "")
    owner_sha = env.get("V4_DYNAMIC_D1_ADDON_MANIFEST_SHA256", "")
    previous_sha = env.get("V4_R21_D1_ADDON_MANIFEST_SHA256", "")
    if owner_role and previous_role and not (owner_sha or previous_sha):
        native, _ = _role_inventory(owner_role, "native_owner_addon_runtime", addon)
        old, old_digest = _role_inventory(previous_role, "previous_r21_addon_runtime", previous)
        if native["previous_role_sha256"] != old_digest:
            raise ValueError("R21_ADDON_PREVIOUS_ROLE_UNBOUND")
        r03_pin = env.get("V4_R03_HK_ROLE_PIN", "")
        if bool(r03_pin) != ("r03_runtime_role_sha256" in old) or (
                r03_pin and env.get("V4_R03_HK_MANIFEST_SHA256")):
            raise ValueError("R21_ADDON_R03_AUTHORITY_UNBOUND")
        if r03_pin:
            _, digest = _read_role(r03_pin, "hk_r03_addon_runtime")
            if digest != old["r03_runtime_role_sha256"]:
                raise ValueError("R21_ADDON_R03_ROLE_UNBOUND")
        return native["binding"], old["binding"], native["legacy_manifest_sha256"], old["legacy_manifest_sha256"]
    if owner_sha and previous_sha and not (owner_role or previous_role):
        native = json.loads(_read(addon / "addon_manifest.json", owner_sha, 64 * 1024))
        return native, None, owner_sha, previous_sha
    raise ValueError("R21_ADDON_INVENTORY_AUTHORITY_AMBIGUOUS")


def _load(name, path, raw):
    mod = module_from_spec(spec_from_file_location(name, path))
    sys.modules[name] = mod
    exec(compile(raw, str(path), "exec"), mod.__dict__)
    return mod


def _configure_base_role(entry, env):
    if "V4_NATIVE_BASE_PROVENANCE_SHA256" in env:
        raise ValueError("R21_ADDON_BASE_INTERNAL_PROVENANCE_UNBOUND")
    if not env.get("V4_NATIVE_BASE_ROLE_PIN"):
        return env["V4_RELEASE_MANIFEST_SHA256"]
    helper = entry.parents[2] / "hk_1735_slot.py"
    resolver = _load("_r21_common_native_base", helper,
                     _read(helper, env["V4_HK1735_ENTRY_SHA256"], 128 * 1024))
    _, observed, provenance, _ = resolver._base_release(env)
    env["V4_RELEASE_MANIFEST_SHA256"] = observed
    env["V4_NATIVE_BASE_PROVENANCE_SHA256"] = provenance
    return provenance


def _recover(old, previous, root, previous_binding):
    env = os.environ
    original, v49_modules, profile, _member, _index = old._approved(previous.parents[1], root, env, *previous_binding)
    files = original["files"]
    r03_path = Path(env["V4_R21_D1_PREVIOUS_R03_ENTRY"])
    r03 = _load("_v50_effective_r03", r03_path, _read(r03_path, env["V4_R03_HK_ENTRY_SHA256"], 512 * 1024))
    early_path = Path(env["V4_R03_PREVIOUS_A_ADDON_ENTRY"])
    early = _load("_v50_effective_a_early", early_path, _read(early_path, env["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"], 512 * 1024))
    approved_early = early._verified_addon(early_path.parents[1], env["V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256"],
        env.get("V4_NATIVE_BASE_PROVENANCE_SHA256", env["V4_RELEASE_MANIFEST_SHA256"]), files, early._NATIVE_PLAN_FILES)
    approved_r03 = r03.approved_files(r03_path.parents[1], files)
    finder = r03.extend_finder(old._extend(early._finder, v49_modules), approved_r03)
    env["V4_R21_D1_DISPLAY_PINS"] = old._canonical(profile).decode()
    sys.path.insert(0, str(root))
    plan_path = root / "launch/plan_tick.py"
    plan = _load("launch.plan_tick", plan_path, _read(plan_path, files["launch/plan_tick.py"], 512 * 1024))
    plan._PinnedFinder = finder(plan._PinnedFinder, plan._PinnedLoader, root, approved_early)
    release = plan.pin_release(root, env["V4_RELEASE_MANIFEST_SHA256"], env["V4_CANDIDATE_COMMIT_SHA"])
    if plan._sealed_operations(root, release).get("allow_natural_admitted_owner") is not True:
        raise ValueError("R21_DYNAMIC_D1_RECOVERY_OWNER_UNBOUND")
    home = plan._admitted_home(root, release, natural=True)
    runtime = plan._runtime_pins(root, release)
    if runtime[0] is None:
        raise ValueError("R21_DYNAMIC_D1_RECOVERY_RUNTIME_UNBOUND")
    plan.install_fence(root, release, writable_state=home, runtime=runtime)
    from v4_core.config import V4Config
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.contracts.workflows import SAFE, ZONE
    from v4_core.runner.workflow_owner import WorkflowOwner

    calendar_path = plan._bound_member(root, release["session_calendar"])
    calendar = SessionCalendar.load(calendar_path, files[release["session_calendar"]], require_v2=True)
    cfg = V4Config(home, home / "data", home / "data/v4_state.sqlite3", home / "data/bars", home / "logs",
                   api_port=18874, enable_native_workflows=True)
    now = datetime.now(ZONE)
    run_id = f"d1-display-recovery-{now.strftime('%Y%m%dT%H%M%S%f')}"
    outcome = WorkflowOwner(cfg).publish_d1_research_display(now.date().isoformat(), cutoff=now, asof=now,
        calendar=calendar, run_id=run_id)
    status = "NO_VERIFIED_CHANGE"
    if outcome is not None:
        newly_published = outcome["run_id"] == run_id and bool(outcome.get("composite_publication_id"))
        status = "PUBLISHED" if newly_published else "ALREADY_PUBLISHED"
    print(json.dumps({"status": status, "origin": "OPERATOR_RECOVERY",
        "publication_id": outcome["publication_id"] if outcome else None,
        "row_count": len(outcome["payload"]["group"]["rows"]) if outcome else 0,
        "addon_manifest_sha256": env["V4_DYNAMIC_D1_ADDON_MANIFEST_SHA256"], **SAFE}, sort_keys=True), flush=True)


def main():
    if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
            or sys.argv[1:] not in _MODES):
        raise ValueError("R21_DYNAMIC_D1_ADDON_INVOCATION_UNBOUND")
    env = os.environ
    entry = Path(__file__).absolute()
    if entry.name != "plan_r21_d1_research_display_addon.py" or entry.parent.name != "launch":
        raise ValueError("R21_DYNAMIC_D1_ADDON_ENTRY_UNBOUND")
    _read(entry, env["V4_DYNAMIC_D1_ADDON_ENTRY_SHA256"], 256 * 1024)
    addon = entry.parents[1]
    base_provenance = _configure_base_role(entry, env)
    previous = Path(env["V4_DYNAMIC_D1_PREVIOUS_ENTRY"])
    pins, previous_inventory, provenance, previous_provenance = _addon_inventories(
        addon, previous.parents[1], env)
    historic = pins.get("historical_handoffs", {})
    if (not isinstance(historic, dict) or historic.keys() - {"formal", "stage"}
            or (historic and previous_inventory is None)):
        raise ValueError("R21_HANDOFF_HISTORICAL_INVENTORY_UNBOUND")
    previous_binding = () if previous_inventory is None else (previous_inventory,)
    scope = _MODULES
    schema = pins.get("schema")
    if schema == "v4.r21_dynamic_d1_research_with_natural_preopen.v1":
        scope = scope | {"v4_core.runner.preopen_board_gate"}
    elif schema != "v4.r21_dynamic_d1_research_display_addon.v1":
        raise ValueError("R21_DYNAMIC_D1_ADDON_SCHEMA_UNBOUND")
    stock_scope = {"v4_core.runner.preopen_board_gate"}
    if pins.get("manager_open_observation") is True:
        scope |= _MANAGER_MODULES
        stock_scope |= _MANAGER_MODULES
    formal = pins.get("formal_hourly_archive")
    if formal is not None:
        if (schema != "v4.r21_dynamic_d1_research_with_natural_preopen.v1"
                or not isinstance(formal, dict)
                or set(formal) != {"module_sha256", "owner_manifest_sha256", "slots", "effective_at"}
                or _HOURLY_MODULE in sys.modules):
            raise ValueError("R21_FORMAL_HOURLY_REGISTRATION_UNBOUND")
        module_path = addon / (_HOURLY_MODULE.replace(".", "/") + ".py")
        enrolled = _load(_HOURLY_MODULE, module_path, _read(module_path, formal["module_sha256"], 128 * 1024))
        formal_profile = _producer_registration(
            {key: value for key, value in formal.items() if key != "module_sha256"}, env,
            "V4_NATIVE_FORMAL_MAIN_ROLE_PIN", _FORMAL_MAIN_ROLE, historic.get("formal"))
        enrolled.validate_registration(formal_profile)
        env["V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE"] = json.dumps(formal_profile, sort_keys=True)
    else:
        env.pop("V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE", None)
    stage = pins.get("stage_a_handoff")
    if (schema != "v4.r21_dynamic_d1_research_with_natural_preopen.v1"
            or not isinstance(stage, dict)
            or set(stage) != {"module_sha256", "owner_manifest_sha256", "stages", "effective_at"}
            or _STAGE_MODULE in sys.modules):
        raise ValueError("R21_STAGE_A_REGISTRATION_UNBOUND")
    module_path = addon / (_STAGE_MODULE.replace(".", "/") + ".py")
    enrolled = _load(_STAGE_MODULE, module_path, _read(module_path, stage["module_sha256"], 128 * 1024))
    stage_profile = _producer_registration(
        {key: value for key, value in stage.items() if key != "module_sha256"}, env,
        "V4_NATIVE_STAGE_HANDOFF_ROLE_PIN", "stage_center_current_runtime", historic.get("stage"))
    enrolled.validate_registration(stage_profile)
    env["V4_R21_STAGE_A_SCOPE"] = json.dumps(stage_profile, sort_keys=True)
    if (pins.get("base_release_sha256") != base_provenance
            or pins.get("v49_manifest_sha256") != previous_provenance
            or pins.get("v49_entry_sha256") != env["V4_R21_D1_ADDON_ENTRY_SHA256"]
            or set(pins.get("modules", {})) != scope):
        raise ValueError("R21_DYNAMIC_D1_ADDON_SCOPE_UNBOUND")
    replacements = {}
    for name, hashes in pins["modules"].items():
        relative = name.replace(".", "/") + ".py"
        if set(hashes) != {"prior_sha256", "sha256"}:
            raise ValueError("R21_DYNAMIC_D1_ADDON_MODULE_UNBOUND")
        replacements[name] = relative, _read(addon / relative, hashes["sha256"], 512 * 1024), hashes["prior_sha256"]
    old = _load("_v50_r21_previous_addon", previous, _read(previous, pins["v49_entry_sha256"], 512 * 1024))
    original = old._extend
    if previous_binding:
        # Preserve the provenance already cited by preopen policy and recovery receipts.
        env["V4_DYNAMIC_D1_ADDON_MANIFEST_SHA256"] = provenance
        env["V4_R21_D1_ADDON_MANIFEST_SHA256"] = previous_provenance

    def extend(finder, approved):
        apply = original(finder, replacements)
        if schema == "v4.r21_dynamic_d1_research_with_natural_preopen.v1":
            def with_verified_original(base, loader, root, inherited):
                missing = stock_scope - inherited.keys()
                if missing:
                    release = json.loads(_read(root / "release_manifest.json", env["V4_RELEASE_MANIFEST_SHA256"],
                                               8 * 1024 * 1024))
                    inherited = dict(inherited)
                    for module in missing:
                        relative, _, prior_sha = replacements[module]
                        if release["files"].get(relative) != prior_sha:
                            raise ValueError("R21_STOCK_PREIMAGE_UNBOUND")
                        inherited[module] = (relative, _read(root / relative, prior_sha, 512 * 1024))
                return apply(base, loader, root, inherited)

            return original(with_verified_original, approved)
        return original(apply, approved)

    old._extend = extend
    if sys.argv[1:] == ["--recover-display-revision"]:
        _recover(old, previous, Path(env["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"]), previous_binding)
    else:
        old.main(*previous_binding)


if __name__ == "__main__":
    main()
