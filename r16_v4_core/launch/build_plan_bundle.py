"""Compose an exact, reproducible 032P candidate from Git and verified 032O assets."""
from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


BASELINE_COMMIT = "8aa9aa9966a133b3ac201c0992727afc4f8c13c4"
BASELINE_SHA256 = "8283598e0f7b37a2e65e3e508239c18d63e6e0e9eaab6e8a2bb629ea5f06f190"
BASELINE_COUNT = 50
SCHEMA = "v4.plan_candidate_bundle.v1"
PROFILE = "v4.plan_candidate_operations.v1"
PREOPEN_SCRIPT = "v4_core/runner/preopen_board_gate.cjs"
FUTU_SCOPE = "pins/futu-stage-worker.json"
CAPTURE_SCOPE = "pins/native-capture-roles.json"
FUTU_WORKER = "v4_core/runner/futu_stage_worker.py"
FUTU_SDK_ROOTS = frozenset({"futu", "pandas", "numpy", "numpy.libs", "pandas.libs", "simplejson",
                           "google", "Crypto", "dateutil", "six.py"})
FUTU_SDK_ANCHORS = frozenset({"futu/__init__.py", "pandas/__init__.py", "numpy/__init__.py",
                             "simplejson/__init__.py", "google/protobuf/__init__.py", "Crypto/__init__.py",
                             "dateutil/__init__.py", "six.py"})
RESEARCH_MOUNT = "rollout/research-panel/"
REPLACEMENTS = {
    RESEARCH_MOUNT + key: "apps/web/public/research-panel/" + key for key in (
        "workbench-host/bootstrap.mjs",
        "workbench-host/kb-single-stock.mjs",
        "workbench-host/dot/shell/workbench.local.mjs",
        "workbench-host/dot/shell/formula-daily-chart.mjs",
        "workbench-host/dot/shell/perfect-pattern-left.mjs",
    )
}
SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
_SHA = re.compile(r"[a-f0-9]{64}")
_COMMIT = re.compile(r"[a-f0-9]{40}")
_MAX_MEMBER = 9_000_000
_MAX_SELECTED_BYTES = 32 * 1024 * 1024
_BUILT_ENTRIES = frozenset({"index.html", "daily-research-command/index.html", "manager-selection/index.html"})


def json_bytes(value) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def sha(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def member(path: Path) -> bytes:
    if path.resolve() != path or not path.is_file():
        raise ValueError("CANDIDATE_INPUT_PATH_UNBOUND")
    with path.open("rb") as handle:
        raw = handle.read(_MAX_MEMBER + 1)
    if len(raw) > _MAX_MEMBER:
        raise ValueError("CANDIDATE_MEMBER_LIMIT_EXCEEDED")
    return raw


def pinned(path: Path, digest: str) -> bytes:
    raw = member(path)
    if not _SHA.fullmatch(digest) or sha(raw) != digest:
        raise ValueError("CANDIDATE_INPUT_SHA_MISMATCH")
    return raw


def _scope_member(manifest, manifest_sha, schema):
    if (manifest is None) != (manifest_sha is None):
        raise ValueError("CANDIDATE_CAPTURE_POLICY_PIN_PAIR_REQUIRED")
    if manifest is None:
        return None, None
    raw = pinned(manifest, manifest_sha)
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get("schema") != schema or value.get("production_switch") != "NO_GO"
            or not isinstance(value.get("home"), str) or not Path(value["home"]).is_absolute()
            or Path(value["home"]).resolve() != Path(value["home"])):
        raise ValueError("CANDIDATE_CAPTURE_POLICY_UNBOUND")
    return raw, value


def _futu_worker_scope(policy, role_policy, members, protected, legacy):
    worker = policy.get("worker")
    sdk_value = policy.get("sdk_root")
    if (not role_policy or role_policy["home"] != policy["home"] or worker != FUTU_WORKER or worker not in members
            or any(not isinstance(policy.get(key), str) or not _SHA.fullmatch(policy[key])
                   for key in ("python_sha256", "sandbox_sha256"))
            or not isinstance(policy.get("python"), str) or not Path(policy["python"]).is_absolute()
            or not isinstance(sdk_value, str)):
        raise ValueError("CANDIDATE_FUTU_WORKER_SCOPE_UNBOUND")
    sdk = Path(sdk_value)
    if (sdk != Path(policy["home"]).parent / "futu-stage-sdk" or not sdk.is_dir() or sdk.resolve() != sdk
            or any(sdk.is_relative_to(Path(p)) or Path(p).is_relative_to(sdk) for p in (*protected, *legacy))):
        raise ValueError("CANDIDATE_FUTU_SDK_ROOT_UNBOUND")
    scope, worker_roles, pins = role_policy.get("roles_by_date"), policy.get("stage_roles_by_date"), policy.get("sdk_files")
    if (not isinstance(scope, dict) or not isinstance(worker_roles, dict) or not worker_roles
            or any(not isinstance(roles, list) or not roles or not isinstance(scope.get(day), list)
                   or any(not isinstance(role, str) or not role.startswith("stage/") or role not in scope[day]
                          for role in roles) for day, roles in worker_roles.items())
            or not isinstance(pins, dict) or not FUTU_SDK_ANCHORS <= pins.keys() or len(pins) > 8192):
        raise ValueError("CANDIDATE_FUTU_WORKER_SCOPE_UNBOUND")
    total_size = 0
    for name, digest in pins.items():
        relative = PurePosixPath(name)
        if (not relative.parts or relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name
                or relative.parts[0] not in FUTU_SDK_ROOTS
                or relative.parts[0] == "google" and (len(relative.parts) < 2 or relative.parts[1] != "protobuf"
                                                       and relative.parts[1] != "_upb")
                or not isinstance(digest, str) or not _SHA.fullmatch(digest)):
            raise ValueError("CANDIDATE_FUTU_SDK_MEMBER_UNBOUND")
        path = sdk / relative
        if path.resolve() != path or not path.is_file():
            raise ValueError("CANDIDATE_FUTU_SDK_MEMBER_UNBOUND")
        total_size += path.stat().st_size
        if total_size > 192 * 1024 * 1024:
            raise ValueError("CANDIDATE_FUTU_SDK_SIZE_LIMIT")
        with path.open("rb") as handle:
            if file_digest(handle, "sha256").hexdigest() != digest:
                raise ValueError("CANDIDATE_FUTU_SDK_SHA_MISMATCH")


def _git(repo: Path, *args, input_bytes=None) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), *args], input=input_bytes, capture_output=True,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}, timeout=30,
    )
    if result.returncode:
        raise ValueError("CANDIDATE_LOCAL_GIT_OBJECT_UNAVAILABLE")
    return result.stdout


def _git_selected(repo: Path, commit: str) -> dict[str, bytes]:
    if not _COMMIT.fullmatch(commit) or _git(repo, "rev-parse", f"{commit}^{{commit}}").decode().strip() != commit:
        raise ValueError("CANDIDATE_EXACT_GIT_COMMIT_REQUIRED")
    listed = _git(repo, "ls-tree", "-rz", commit, "--", "r16_v4_core/v4_core", "r16_v4_core/launch",
                  *REPLACEMENTS.values())
    index = {}
    for line in listed.split(b"\0"):
        if not line:
            continue
        fields, name = line.split(b"\t", 1)
        mode, kind, blob = fields.decode().split()
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("CANDIDATE_GIT_MEMBER_MUST_BE_REGULAR")
        path = name.decode()
        if "__pycache__" in PurePosixPath(path).parts or path.endswith((".pyc", ".pyo")):
            raise ValueError("CANDIDATE_GIT_COMPILED_MEMBER_DENIED")
        index[path] = blob
    request = ("".join(f"{oid}\n" for oid in index.values())).encode()
    metadata = _git(repo, "cat-file", "--batch-check", input_bytes=request).decode().splitlines()
    sizes = [int(entry.split()[2]) for entry in metadata
             if len(entry.split()) == 3 and entry.split()[1] == "blob"]
    if (len(sizes) != len(index) or any(size > _MAX_MEMBER for size in sizes)
            or sum(sizes) > _MAX_SELECTED_BYTES):
        raise ValueError("CANDIDATE_GIT_SCOPE_EXCEEDS_BOUND")
    batch = _git(repo, "cat-file", "--batch", input_bytes=request)
    sources, offset = {}, 0
    for name, oid in index.items():
        stop = batch.index(b"\n", offset)
        declared, kind, size = batch[offset:stop].decode().split()
        offset = stop + 1
        count = int(size)
        if declared != oid or kind != "blob" or count > _MAX_MEMBER or batch[offset + count:offset + count + 1] != b"\n":
            raise ValueError("CANDIDATE_GIT_BLOB_INVALID")
        sources[name] = batch[offset:offset + count]
        offset += count + 1
    if offset != len(batch):
        raise ValueError("CANDIDATE_GIT_BLOB_TRAILING_BYTES")
    return sources


def _static(matrix: dict, archive_roots: tuple[tuple[str, Path], ...], *, count: int) -> dict[str, bytes]:
    entries = matrix.get("files")
    if (matrix.get("commit") != BASELINE_COMMIT or not isinstance(entries, dict) or len(entries) != count
            or matrix.get("current_static_count") != count or not REPLACEMENTS.keys() <= entries.keys()):
        raise ValueError("CANDIDATE_FROZEN_STATIC_MATRIX_INVALID")
    static = {}
    for name, row in sorted(entries.items()):
        address = PurePosixPath(name)
        if (not name.startswith(("rollout/dist/", RESEARCH_MOUNT)) or ".." in address.parts
                or not isinstance(row, dict) or not _SHA.fullmatch(str(row.get("after_sha256", "")))):
            raise ValueError("CANDIDATE_FROZEN_STATIC_ROW_INVALID")
        for prefix, root in archive_roots:
            if name.startswith(prefix):
                candidate = root / name.removeprefix(prefix)
                if candidate.resolve() != candidate or not candidate.is_file():
                    continue
                raw = member(candidate)
                if sha(raw) == row["after_sha256"]:
                    static[name] = raw
                    break
        if name not in static:
            raise ValueError(f"CANDIDATE_FROZEN_STATIC_UNAVAILABLE:{name}")
    return static


def _live_frontend(dist: Path, spec: dict, commit: str) -> dict[str, bytes]:
    pins = spec.get("frontend_files")
    script = spec.get("frontend_script")
    if (not dist.is_absolute() or dist.resolve() != dist or not dist.is_dir()
            or not isinstance(pins, dict) or not isinstance(script, str)
            or not (_BUILT_ENTRIES | {script.lstrip("/")}) <= pins.keys()
            or spec.get("candidate_commit_sha") != commit or not 4 <= len(pins) <= 100):
        raise ValueError("CANDIDATE_LIVE_WEB_FRONTEND_UNBOUND")
    assets = {}
    size = 0
    for name, digest in sorted(pins.items()):
        if name not in _BUILT_ENTRIES and not re.fullmatch(r"assets/[A-Za-z0-9_.-]+[.](js|css|woff2|png|svg)", name):
            raise ValueError("CANDIDATE_LIVE_WEB_FRONTEND_MEMBER_OUT_OF_SCOPE")
        raw = pinned(dist / name, digest)
        size += len(raw)
        if size > _MAX_SELECTED_BYTES:
            raise ValueError("CANDIDATE_LIVE_WEB_FRONTEND_TOO_LARGE")
        assets["rollout/dist/" + name] = raw
    return assets


def _absolute_paths(values, *, required_count=None) -> tuple[str, ...]:
    if (not isinstance(values, list) or not values or (required_count is not None and len(values) != required_count)
            or len(set(values)) != len(values) or any(os.path.abspath(value) != value for value in values)):
        raise ValueError("CANDIDATE_ORIGINAL_PROTECTION_POLICY_INVALID")
    return tuple(sorted(values))


def build_bundle(repo: Path, commit: str, output: Path, *, archived_static: tuple[tuple[str, Path], ...],
                 frozen_manifest: Path, calendar_manifest: Path, calendar_sha256: str,
                 dependency_manifest: Path, dependency_sha256: str, protection_manifest: Path,
                 protection_sha256: str, operation_policy: Path, operation_sha256: str,
                 overlay_pins: dict[str, str], frozen_sha256: str = BASELINE_SHA256,
                 frozen_count: int = BASELINE_COUNT, runtime_dependency_manifest: Path | None = None,
                 runtime_dependency_sha256: str | None = None, browser_runtime_manifest: Path | None = None,
                 browser_runtime_sha256: str | None = None, scratch_api_manifest: Path | None = None,
                 scratch_api_sha256: str | None = None, api_runtime_dependency_manifest: Path | None = None,
                 api_runtime_dependency_sha256: str | None = None, live_api_manifest: Path | None = None,
                 live_api_sha256: str | None = None, live_web_dist: Path | None = None,
                 native_capture_roles_manifest: Path | None = None, native_capture_roles_sha256: str | None = None,
                 futu_stage_worker_manifest: Path | None = None, futu_stage_worker_sha256: str | None = None,
                 timed_context_owner_manifest: Path | None = None, timed_context_owner_sha256: str | None = None) -> dict:
    """Verify everything before creating a fresh candidate output directory."""
    if browser_runtime_manifest is not None or browser_runtime_sha256 is not None:
        raise ValueError("PREOPEN_CHROME_CRASHPAD_PROCESS_UNADMITTED")
    if output.exists() or output.is_symlink() or output.parent.resolve() != output.parent:
        raise ValueError("CANDIDATE_OUTPUT_MUST_BE_FRESH")
    policy_raw = pinned(protection_manifest, protection_sha256)
    policy = json.loads(policy_raw)
    legacy = _absolute_paths(policy.get("legacy_paths"), required_count=41)
    protected = _absolute_paths(policy.get("protected_roots"))
    old_home = Path(policy.get("home", ""))
    unavailable = (tuple(Path(scope) for scope in protected) +
                   ((old_home, old_home.parent / "rollout") if old_home.is_absolute() else ()))
    if (policy.get("track") != "r21_isolated_readonly_18874" or policy.get("production_switch") != "NO_GO"
            or any(any(path.is_relative_to(scope) for scope in unavailable)
                   for path in (output, repo, *(root for _, root in archived_static)))):
        raise ValueError("CANDIDATE_ORIGINAL_PROTECTION_SCOPE_INVALID")

    matrix_raw = pinned(frozen_manifest, frozen_sha256)
    matrix = json.loads(matrix_raw)
    static = _static(matrix, archived_static, count=frozen_count)
    source = _git_selected(repo, commit)
    if set(overlay_pins) != set(REPLACEMENTS) or not set(REPLACEMENTS.values()) <= source.keys():
        raise ValueError("CANDIDATE_CANONICAL_OVERLAY_UNBOUND")
    overlays = {}
    for name, git_path in sorted(REPLACEMENTS.items()):
        changed = source[git_path]
        if sha(changed) != overlay_pins[name]:
            raise ValueError(f"CANDIDATE_CANONICAL_OVERLAY_SHA_MISMATCH:{name}")
        overlays[name] = {"git_path": git_path, "baseline_sha256": sha(static[name]), "candidate_sha256": sha(changed)}
        static[name] = changed

    calendar = pinned(calendar_manifest, calendar_sha256)
    deps = pinned(dependency_manifest, dependency_sha256)
    dependency_data = json.loads(deps)
    if (dependency_data.get("production_switch") != "NO_GO" or not any(
            key.startswith("runtime_deps/") for key in dependency_data.get("files", {}))):
        raise ValueError("CANDIDATE_SEALED_DEPENDENCY_PROVENANCE_REQUIRED")
    ops_raw = pinned(operation_policy, operation_sha256)
    ops = json.loads(ops_raw)
    if (set(ops) != {"schema", "worker_capacity", "network", "external_process",
                    "allow_local_admitted_owner", "allow_natural_admitted_owner"}
            or ops["schema"] != PROFILE or ops["network"] != "DENY" or ops["external_process"] != "DENY"
            or type(ops["allow_local_admitted_owner"]) is not bool
            or type(ops["allow_natural_admitted_owner"]) is not bool
            or type(ops["worker_capacity"]) is not int or not 1 <= ops["worker_capacity"] <= 16):
        raise ValueError("CANDIDATE_OPERATION_POLICY_INVALID")
    from v4_core.contracts.session_calendar import CALENDAR_SCHEMA, SessionCalendar

    try:
        native_owner_allowed = ops["allow_natural_admitted_owner"] or ops["allow_local_admitted_owner"]
        verified_calendar = SessionCalendar.from_bytes(calendar, calendar_sha256, require_v2=native_owner_allowed)
        if (verified_calendar.schema_version == CALENDAR_SCHEMA
                and json.loads(calendar).get("schema_version") != CALENDAR_SCHEMA):
            raise ValueError("EXCHANGE_CALENDAR_REPLAY_WRAPPER_REQUIRED")
    except ValueError as exc:
        raise ValueError(f"CANDIDATE_SEALED_MARKET_CALENDAR_REQUIRED:{exc}") from exc
    release_members = {
        name.removeprefix("r16_v4_core/"): raw for name, raw in source.items()
        if name.startswith(("r16_v4_core/launch/", "r16_v4_core/v4_core/"))
    }
    required = {"launch/plan_tick.py", "v4_core/runner/plan_dispatch.py", "v4_core/runner/plan_native_owner.py",
                "v4_core/runner/preopen_board_gate.py", PREOPEN_SCRIPT}
    if not required <= release_members.keys():
        raise ValueError("CANDIDATE_GIT_COMMIT_MISSING_PLAN_RUNTIME")
    preopen_browser = {"status": "BLOCKED", "script": PREOPEN_SCRIPT,
                       "script_sha256": sha(release_members[PREOPEN_SCRIPT])}
    files = {**release_members, **static, "pins/032o-static.json": matrix_raw, "pins/calendar.json": calendar,
             "pins/dependencies.json": deps, "pins/protection.json": policy_raw, "pins/operations.json": ops_raw}
    capture_raw, capture = _scope_member(native_capture_roles_manifest, native_capture_roles_sha256,
                                          "v4.native_capture_roles.v1")
    worker_raw, worker = _scope_member(futu_stage_worker_manifest, futu_stage_worker_sha256,
                                        "v4.futu_stage_worker_policy.v1")
    if capture_raw is not None:
        home = Path(capture["home"])
        if not ops["allow_natural_admitted_owner"] or any(home.is_relative_to(path) for path in unavailable):
            raise ValueError("CANDIDATE_CAPTURE_POLICY_UNBOUND")
        files[CAPTURE_SCOPE] = capture_raw
    if worker_raw is not None:
        _futu_worker_scope(worker, capture, release_members, protected, legacy)
        files[FUTU_SCOPE] = worker_raw
    if timed_context_owner_manifest is not None or timed_context_owner_sha256 is not None:
        from launch.plan_public_source import ENTRY, OPERATIONS, POLICY, SCHEMA as TIMED_SCHEMA, validate_policy

        timed_raw, timed = _scope_member(timed_context_owner_manifest, timed_context_owner_sha256, TIMED_SCHEMA)
        grants = capture.get("roles_by_date") if capture else None
        if (ENTRY not in files or not isinstance(grants, dict)
                or any(not isinstance(roles, list) for roles in grants.values())
                or not {role for role, _ in OPERATIONS.values()} <=
                    {role for roles in grants.values() for role in roles}):
            raise ValueError("CANDIDATE_TIMED_CONTEXT_OWNER_SCOPE_UNBOUND")
        validate_policy(timed, capture["home"])
        files[POLICY] = timed_raw
    if (runtime_dependency_manifest is None) != (runtime_dependency_sha256 is None):
        raise ValueError("CANDIDATE_RUNTIME_DEPENDENCIES_PIN_PAIR_REQUIRED")
    runtime_role = "pins/runtime-dependencies.json"
    if runtime_dependency_manifest is not None:
        runtime = pinned(runtime_dependency_manifest, runtime_dependency_sha256)
        if json.loads(runtime).get("schema") != "v4.plan_runtime_dependencies.v1":
            raise ValueError("CANDIDATE_RUNTIME_DEPENDENCIES_MANIFEST_INVALID")
        files[runtime_role] = runtime
    api_role = "pins/scratch-api.json"
    api_deps_role = "pins/scratch-api-dependencies.json"
    live_api_role = "pins/live-api.json"
    api_policies = (
        (api_role, scratch_api_manifest, scratch_api_sha256, "v4.plan_scratch_api.v1"),
        (live_api_role, live_api_manifest, live_api_sha256, "v4.plan_live_web_api.v1"),
    )
    for name, manifest, digest, schema in api_policies:
        if manifest is None and digest is None:
            continue
        if manifest is None or digest is None:
            raise ValueError("CANDIDATE_SCRATCH_API_PINS_REQUIRED" if name == api_role else "CANDIDATE_LIVE_WEB_API_PINS_REQUIRED")
        api_spec = pinned(manifest, digest)
        if json.loads(api_spec).get("schema") != schema:
            raise ValueError("CANDIDATE_SCRATCH_API_PINS_INVALID" if name == api_role else "CANDIDATE_LIVE_WEB_API_PINS_INVALID")
        files[name] = api_spec
    if (live_api_role in files) != (live_web_dist is not None):
        raise ValueError("CANDIDATE_LIVE_WEB_FRONTEND_UNBOUND")
    if live_web_dist is not None:
        for name in tuple(files):
            relative = name.removeprefix("rollout/dist/")
            if name != relative and (relative in _BUILT_ENTRIES or relative.startswith("assets/")):
                del files[name]
        files.update(_live_frontend(live_web_dist, json.loads(files[live_api_role]), commit))
    if any(name in files for name, *_ in api_policies):
        if api_runtime_dependency_manifest is None or api_runtime_dependency_sha256 is None:
            raise ValueError("CANDIDATE_SCRATCH_API_PINS_REQUIRED")
        api_deps = pinned(api_runtime_dependency_manifest, api_runtime_dependency_sha256)
        if json.loads(api_deps).get("schema") != "v4.plan_runtime_dependencies.v1":
            raise ValueError("CANDIDATE_SCRATCH_API_PINS_INVALID")
        files[api_deps_role] = api_deps
    elif api_runtime_dependency_manifest is not None or api_runtime_dependency_sha256 is not None:
        raise ValueError("CANDIDATE_SCRATCH_API_PINS_REQUIRED")
    runtime_gaps = ["NO_LAUNCHD_REGISTRATION", "NO_LIVE_SDK_OR_EXTERNAL_EGRESS",
                    "ACTUAL_ORIGINAL_OWNER_INPUTS_REQUIRE_SEPARATE_ADMISSION",
                    "DEPENDENCY_PROVENANCE_PIN_NOT_LIVE_RUNTIME_ATTESTATION",
                    "PREOPEN_BROWSER_RUNTIME_AND_DESCENDANT_EGRESS_UNATTESTED"]
    audit = {"schema": "v4.plan_bundle_build_receipt.v1", "candidate_commit_sha": commit,
             "frozen_static": {"baseline_commit": BASELINE_COMMIT, "matrix_sha256": frozen_sha256,
                               "verified": len(static), "overlays": overlays},
             "preopen_browser_capability": preopen_browser,
             "sha256_pins": {"calendar": calendar_sha256, "dependencies": dependency_sha256,
                             "protection": protection_sha256, "operations": operation_sha256,
                             "runtime_dependencies": runtime_dependency_sha256},
             "historical_patch_runtime_members": 0, "runtime_gaps": runtime_gaps, **SAFE}
    files["bundle_receipt.json"] = json_bytes(audit)
    release = {"schema": SCHEMA, "track": "r21_isolated_readonly_18874", "candidate_commit_sha": commit,
               "production_switch": "NO_GO", "legacy_paths": legacy, "protected_roots": protected,
               "session_calendar": "pins/calendar.json", "operation_policy": "pins/operations.json",
               "dependency_manifest": "pins/dependencies.json", "preopen_browser_capability": preopen_browser,
               "worker_capacity": ops["worker_capacity"], "files": {name: sha(raw) for name, raw in files.items()}, **SAFE}
    if runtime_role in files:
        release["runtime_dependency_manifest"] = runtime_role
    if api_role in files:
        release["scratch_api"] = api_role
    if live_api_role in files:
        release["live_api"] = live_api_role
    if api_deps_role in files:
        release["api_runtime_dependency_manifest"] = api_deps_role
    if CAPTURE_SCOPE in files:
        release["native_capture_roles"] = CAPTURE_SCOPE
    if FUTU_SCOPE in files:
        release["futu_stage_worker"] = FUTU_SCOPE
    if "pins/timed-context-owner.json" in files:
        release["timed_context_owner"] = "pins/timed-context-owner.json"
    release_raw = json_bytes(release)
    output.mkdir(mode=0o700)
    for name, raw in sorted(files.items()):
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
    (output / "release_manifest.json").write_bytes(release_raw)
    return {**audit, "release_manifest_sha256": sha(release_raw), "file_count": len(files) + 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archived-static", action="append", required=True, metavar="PREFIX=PATH")
    parser.add_argument("--frozen-manifest", type=Path, required=True)
    for artifact in ("calendar", "dependency", "protection", "operation"):
        parser.add_argument(f"--{artifact}-manifest" if artifact != "operation" else "--operation-policy",
                            type=Path, required=True)
        parser.add_argument(f"--{artifact}-sha256", required=True)
    parser.add_argument("--overlay-pins", type=Path, required=True)
    parser.add_argument("--runtime-dependency-manifest", type=Path)
    parser.add_argument("--runtime-dependency-sha256")
    parser.add_argument("--browser-runtime-manifest", type=Path)
    parser.add_argument("--browser-runtime-sha256")
    parser.add_argument("--scratch-api-manifest", type=Path)
    parser.add_argument("--scratch-api-sha256")
    parser.add_argument("--api-runtime-dependency-manifest", type=Path)
    parser.add_argument("--api-runtime-dependency-sha256")
    parser.add_argument("--live-api-manifest", type=Path)
    parser.add_argument("--live-api-sha256")
    parser.add_argument("--live-web-dist", type=Path)
    parser.add_argument("--native-capture-roles-manifest", type=Path)
    parser.add_argument("--native-capture-roles-sha256")
    parser.add_argument("--futu-stage-worker-manifest", type=Path)
    parser.add_argument("--futu-stage-worker-sha256")
    parser.add_argument("--timed-context-owner-manifest", type=Path)
    parser.add_argument("--timed-context-owner-sha256")
    raw = vars(parser.parse_args())
    overlay = json.loads(member(raw.pop("overlay_pins").absolute()))
    roots = tuple((prefix, Path(root).absolute()) for prefix, root in
                  (value.split("=", 1) for value in raw.pop("archived_static")))
    args = {key: value.absolute() if isinstance(value, Path) else value for key, value in raw.items()}
    print(json.dumps(build_bundle(**args, archived_static=roots, overlay_pins=overlay), sort_keys=True))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
