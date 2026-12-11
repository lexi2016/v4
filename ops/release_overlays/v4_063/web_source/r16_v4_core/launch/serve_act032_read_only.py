"""Serve the sealed ACT-032 history replay on loopback or a private Unix socket."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import socket
import subprocess
import sys


_SOURCE_FILES = {
    "r16_v4_core/v4_core/api/app.py",
    "r16_v4_core/launch/serve_act032_read_only.py",
}
_SCHEDULER_SOURCE_FILES = {
    "r16_v4_core/v4_core/api/routes_review.py",
    "r16_v4_core/v4_core/read_models/scheduler_registration.py",
}
_MAPPING_SOURCE_FILES = {
    "r16_v4_core/v4_core/api/mapping_catalog.py",
    "r16_v4_core/v4_core/api/routes_research.py",
    "r16_v4_core/v4_core/decoupled/us_mapping_catalog.py",
}
_OWNER_RESEARCH_PERIPHERAL_SOURCE_FILES = {
    "r16_v4_core/v4_core/api/routes_research.py",
    "r16_v4_core/v4_core/read_models/live_owner_view.py",
    "r16_v4_core/v4_core/runner/live_research_owner.py",
}
_WORKBENCH_RELEASE_PROJECTION_SOURCE_FILES = {
    "r16_v4_core/v4_core/api/routes_workbench.py",
    "r16_v4_core/v4_core/read_models/workbench_native.py",
}
_NETWORK_GUARD_INSTALLED = False
_WORKER_MANIFEST = "V4_ACT032_WORKER_MANIFEST"
_WORKER_MANIFEST_SHA = "V4_ACT032_WORKER_MANIFEST_SHA256"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_manifest(path: Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    manifest = json.loads(raw)
    if not isinstance(manifest, dict):
        raise ValueError("ACT032_MANIFEST_INVALID")
    return manifest, raw


def _install_network_guard() -> None:
    global _NETWORK_GUARD_INSTALLED
    if _NETWORK_GUARD_INSTALLED:
        return

    def deny_network(event: str, args: tuple) -> None:
        if event == "socket.connect":
            raise PermissionError("ACT032_OUTBOUND_NETWORK_DISABLED")
        if event == "socket.getaddrinfo":
            host = args[0]
            try:
                if ipaddress.ip_address(host).is_loopback:
                    return
            except (ValueError, TypeError):
                if host == "localhost":
                    return
            raise PermissionError("ACT032_OUTBOUND_NETWORK_DISABLED")

    sys.addaudithook(deny_network)
    _NETWORK_GUARD_INSTALLED = True


def _verified_frontend(manifest: dict) -> tuple[Path, dict]:
    frontend = manifest["frontend"]
    requested_root = Path(frontend["root"])
    root = requested_root.resolve(strict=True)
    if root != Path(os.path.abspath(requested_root)):
        raise ValueError("ACT032_FRONTEND_ROOT_SYMLINK")
    identity_path = root / "identity.json"
    if (identity_path.resolve(strict=True) != identity_path or
            _sha256(identity_path) != frontend["identity_sha256"]):
        raise ValueError("ACT032_FRONTEND_IDENTITY_SHA_MISMATCH")
    identity = json.loads(identity_path.read_bytes())
    if identity.get("commit") != frontend.get("identity_commit"):
        raise ValueError("ACT032_FRONTEND_IDENTITY_COMMIT_MISMATCH")
    files = identity.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("ACT032_FRONTEND_FILE_MAP_MISSING")
    for relative, record in files.items():
        item = PurePosixPath(relative)
        if item.is_absolute() or ".." in item.parts or not isinstance(record, dict):
            raise ValueError("ACT032_FRONTEND_PATH_INVALID")
        target = root.joinpath(*item.parts)
        if (target.resolve(strict=True) != target or not target.is_file()
                or _sha256(target) != record.get("sha256")):
            raise ValueError("ACT032_FRONTEND_FILE_SHA_MISMATCH")
    for required in ("dist/index.html", "panel/workbench-host/dot/shell/workbench-context.mjs"):
        if required not in files:
            raise ValueError("ACT032_FRONTEND_REQUIRED_FILE_MISSING")
    script = identity.get("frontend_script", "")
    if not re.fullmatch(r"/assets/[A-Za-z0-9_.-]+[.]js", script):
        raise ValueError("ACT032_FRONTEND_ENTRY_INVALID")
    script_record = files.get(f"dist{script}")
    if (not isinstance(script_record, dict)
            or script_record.get("sha256") != identity.get("frontend_sha256")):
        raise ValueError("ACT032_FRONTEND_BUNDLE_SHA_MISMATCH")
    return root, identity


def _verify_changed_source_files(source_root: Path, references: object) -> None:
    if not isinstance(references, dict):
        raise ValueError("ACT032_CHANGED_SOURCE_FILE_MAP_INVALID")
    for relative, expected in references.items():
        if not isinstance(relative, str) or not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise ValueError("ACT032_CHANGED_SOURCE_FILE_INVALID")
        parts = PurePosixPath(relative)
        if (parts.is_absolute() or not parts.parts or parts.as_posix() != relative
                or ".." in parts.parts or ".git" in parts.parts or "\x00" in relative):
            raise ValueError("ACT032_CHANGED_SOURCE_FILE_INVALID")
        path = source_root.joinpath(*parts.parts)
        if path.resolve() != path or not path.is_file() or _sha256(path) != expected:
            raise ValueError("ACT032_CHANGED_SOURCE_FILE_SHA_MISMATCH")


def _closure_digest(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(
        files, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()).hexdigest()


def _required_source_paths(inputs: dict) -> set[str]:
    expected_files = set(_SOURCE_FILES)
    if "frontend_navigation_sha256" in inputs:
        expected_files.add("r16_v4_core/v4_core/api/navigation_bundle.py")
    if "scheduler_registration" in inputs:
        expected_files.update(_SCHEDULER_SOURCE_FILES)
    if "mapping_catalog" in inputs:
        expected_files.update(_MAPPING_SOURCE_FILES)
    if "workbench_release_projections" in inputs:
        expected_files.update(_WORKBENCH_RELEASE_PROJECTION_SOURCE_FILES)
    owner_research_peripherals = inputs.get("owner_research_peripherals", False)
    if type(owner_research_peripherals) is not bool:
        raise ValueError("ACT032_OWNER_RESEARCH_PERIPHERALS_FLAG_INVALID")
    if owner_research_peripherals:
        expected_files.update(_OWNER_RESEARCH_PERIPHERAL_SOURCE_FILES)
    return expected_files


def _verified_owner_sources(manifest: dict, source_root: Path) -> None:
    expected = _required_source_paths(manifest["inputs"])
    if "owner_source_closure" in manifest:
        closure = manifest["owner_source_closure"]
        if not isinstance(closure, dict) or closure.get("schema") != "v4.web_owner_source_closure.v1":
            raise ValueError("ACT032_OWNER_SOURCE_CLOSURE_INVALID")
        files = closure.get("files")
        if not isinstance(files, dict) or not expected.issubset(files):
            raise ValueError("ACT032_SOURCE_FILE_MAP_INVALID")
        if _closure_digest(files) != closure.get("sha256"):
            raise ValueError("ACT032_OWNER_SOURCE_CLOSURE_SHA_MISMATCH")
        _verify_changed_source_files(source_root, files)
        return

    source_files = manifest.get("source_files")
    if not isinstance(source_files, dict) or set(source_files) != expected:
        raise ValueError("ACT032_SOURCE_FILE_MAP_INVALID")
    for relative in expected:
        source_path = source_root / relative
        if source_path.resolve(strict=True) != source_path or _sha256(source_path) != source_files[relative]:
            raise ValueError("ACT032_SOURCE_FILE_SHA_MISMATCH")
    if "candidate_changed_file_sha256" in manifest:
        _verify_changed_source_files(source_root, manifest["candidate_changed_file_sha256"])


def refresh_owner_identity(manifest: dict, source_root: Path, commit: str,
                           reviewed_files: tuple[str, ...] = ()) -> dict:
    """Generate the same-release record from reviewed code and existing static assets."""
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("ACT032_CANDIDATE_COMMIT_INVALID")
    source_paths = _required_source_paths(manifest["inputs"])
    previous = manifest.get("owner_source_closure")
    if previous is not None:
        prior_pins = previous["files"]
    else:
        prior_pins = dict(manifest["source_files"])
        for relative, expected in manifest.get("candidate_changed_file_sha256", {}).items():
            if relative in prior_pins and prior_pins[relative] != expected:
                raise ValueError("ACT032_OWNER_LEGACY_SOURCE_CONFLICT")
            prior_pins[relative] = expected
    reviewed = frozenset(reviewed_files)
    source_paths.update(prior_pins)
    source_paths.update(reviewed)
    sources = {}
    for relative in sorted(source_paths):
        item = PurePosixPath(relative)
        if (item.is_absolute() or not item.parts or item.as_posix() != relative
                or ".." in item.parts or ".git" in item.parts or "\x00" in relative):
            raise ValueError("ACT032_CHANGED_SOURCE_FILE_INVALID")
        path = source_root.joinpath(*item.parts)
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("ACT032_CHANGED_SOURCE_PATH_UNBOUND")
        digest = _sha256(path)
        if relative not in reviewed and prior_pins.get(relative) != digest:
            raise ValueError("ACT032_OWNER_UNREVIEWED_SOURCE_CHANGED")
        sources[relative] = digest

    _root, identity = _verified_frontend(manifest)
    static = {relative: record["sha256"] for relative, record in identity["files"].items()}
    record = dict(manifest)
    record["candidate_commit"] = commit
    record["owner_source_closure"] = {
        "schema": "v4.web_owner_source_closure.v1",
        "files": sources,
        "sha256": _closure_digest(sources),
    }
    record["owner_static_closure"] = {"files": static, "sha256": _closure_digest(static)}
    return record


def _verified_release(manifest_path: Path, expected_sha: str | None = None):
    manifest, raw = _read_manifest(manifest_path)
    release_sha = hashlib.sha256(raw).hexdigest()
    if expected_sha is not None and release_sha != expected_sha:
        raise ValueError("ACT032_WORKER_MANIFEST_SHA_MISMATCH")
    commit = manifest.get("candidate_commit", "")
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("ACT032_CANDIDATE_COMMIT_INVALID")
    source_root = Path(__file__).resolve().parents[2]
    actual_commit = subprocess.run(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    if actual_commit != commit:
        raise ValueError("ACT032_RUNNING_SOURCE_COMMIT_MISMATCH")
    inputs = manifest["inputs"]
    _verified_owner_sources(manifest, source_root)
    owner_research_peripherals = inputs.get("owner_research_peripherals", False)

    target = manifest.get("target", {})
    if target != {"host": "127.0.0.1", "port": 18874, "read_only": True}:
        raise ValueError("ACT032_TARGET_MUST_BE_EXPLICIT_READ_ONLY_18874")
    frontend_root, identity = _verified_frontend(manifest)
    if "owner_source_closure" in manifest:
        static = {relative: ref["sha256"] for relative, ref in identity["files"].items()}
        closure = manifest.get("owner_static_closure")
        if (not isinstance(closure, dict) or static != closure.get("files")
                or _closure_digest(static) != closure.get("sha256")):
            raise ValueError("ACT032_OWNER_STATIC_CLOSURE_SHA_MISMATCH")
    owner_path = Path(inputs["owner_root"])
    audit_input = Path(inputs["audit_path"])
    owner_root = owner_path.resolve(strict=True)
    audit_path = audit_input.resolve(strict=True)
    if (owner_root != Path(os.path.abspath(owner_path))
            or audit_path != Path(os.path.abspath(audit_input))):
        raise ValueError("ACT032_OWNER_OR_AUDIT_PATH_SYMLINK")
    from v4_core.api.mapping_catalog import FrozenMappingCatalog
    from v4_core.config import V4Config
    from v4_core.read_models.same_source_replay import SameSourceReplay
    from v4_core.read_models.scheduler_registration import SchedulerRegistration
    from v4_core.read_models.workbench_native import WorkbenchReleaseProjections
    from v4_core.read_models.workbench_owner_evidence import WorkbenchOwnerEvidence

    replay = SameSourceReplay.from_audit(
        audit_path=audit_path,
        audit_sha256=inputs["audit_sha256"],
        owner_root=owner_root,
        publication_id=inputs["publication_id"],
    )

    publication_input = Path(inputs["publication_root"])
    publication_root = publication_input.resolve(strict=True)
    if publication_root != Path(os.path.abspath(publication_input)):
        raise ValueError("ACT032_PUBLICATION_ROOT_SYMLINK")
    manifest_dir = manifest_path.resolve(strict=True).parent
    private_value = Path(manifest["private_state_root"])
    private_root = (private_value if private_value.is_absolute() else manifest_dir / private_value).resolve()
    protected_paths = (
        owner_root,
        publication_root,
        publication_root.parent / "logs",
        frontend_root,
        audit_path.parent,
    )
    mapping_catalog = FrozenMappingCatalog(inputs["mapping_catalog"]) if "mapping_catalog" in inputs else None
    if mapping_catalog is not None:
        protected_paths += (mapping_catalog.root,)
    release_projections = (WorkbenchReleaseProjections(manifest_dir, inputs["workbench_release_projections"])
                           if "workbench_release_projections" in inputs else None)
    if release_projections is not None:
        protected_paths += (manifest_dir / "assets",)
    if any(path == private_root or path in private_root.parents or private_root in path.parents
           for path in protected_paths):
        raise ValueError("ACT032_PRIVATE_STATE_OVERLAPS_READ_ONLY_INPUT")
    config = V4Config.from_env(private_root, api_port=18874, enable_native_workflows=True)
    if config.api_host != "127.0.0.1":
        raise ValueError("ACT032_CONFIG_HOST_MUST_BE_LOOPBACK")
    workbench_owner = (WorkbenchOwnerEvidence(inputs["workbench_owner_evidence"], private_root)
                       if "workbench_owner_evidence" in inputs else None)
    scheduler_registration = (
        SchedulerRegistration(inputs["scheduler_registration"]) if "scheduler_registration" in inputs else None
    )
    navigation_bundle = None
    if "frontend_navigation_sha256" in inputs:
        from v4_core.api.navigation_bundle import build_navigation_bundle

        script = identity["frontend_script"]
        dist = frontend_root / "dist"
        navigation_bundle = build_navigation_bundle(
            (dist / script.lstrip("/")).read_bytes(), (dist / "index.html").read_bytes(),
            script, identity["files"]["dist/index.html"]["sha256"],
        )
        if navigation_bundle.sha256 != inputs["frontend_navigation_sha256"]:
            raise ValueError("ACT032_NAVIGATION_BUNDLE_SHA_MISMATCH")
    return (config, commit, release_sha, publication_root, frontend_root, identity, replay,
            workbench_owner, scheduler_registration, mapping_catalog, owner_research_peripherals, release_projections,
            inputs.get('d1_owner_display'), navigation_bundle)


def build_app(manifest_path: Path, expected_sha: str | None = None):
    _install_network_guard()
    (config, commit, release_sha, publication_root, frontend_root, identity, replay,
     workbench_owner, scheduler_registration, mapping_catalog, owner_research_peripherals, release_projections,
     d1_owner_display_scope, navigation_bundle) = _verified_release(
        manifest_path, expected_sha)

    from v4_core.api.app import create_app
    from v4_core.publication_index import PublicationIndex

    publication_index = PublicationIndex(publication_root, publication_root.parent / "logs")
    runtime = {
        "status": "MANIFEST_EXECUTION_FILES_VERIFIED",
        "pid": os.getpid(),
        "script_path": identity["frontend_script"],
        "bundle_sha256": identity["frontend_sha256"],
        "release_manifest_sha256": release_sha,
        "candidate_commit_sha": commit,
        "serving_role": "ISOLATED_READ_ONLY_ARCHIVE_18874",
        "process_status": "RUNNING",
        "process_started_at": datetime.now().astimezone().isoformat(),
        "production_switch": "NO_GO",
        "content_projection": "READ_ONLY_ARCHIVE_REPLAY",
        "RESEARCH_ONLY": True,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    app = create_app(
        config=config,
        web_dist=frontend_root / "dist",
        research_panel_root=frontend_root / "panel",
        publication_index=publication_index,
        default_ui_compat=True,
        runtime_identity=runtime,
        scheduler_registration=scheduler_registration,
        same_source_replay=replay,
        read_only_replay=True,
        workbench_owner_evidence=workbench_owner,
        workbench_release_projections=release_projections,
        mapping_catalog=mapping_catalog,
        owner_research_peripherals=owner_research_peripherals,
        navigation_bundle=navigation_bundle,
    )
    # Only the verified release manifest can opt this isolated read-only instance in.
    app.state.d1_owner_display_scope = d1_owner_display_scope
    return app


def worker_app():
    # Uvicorn imports this factory in each spawned child. One verified
    # manifest digest pins all children to the supervisor's release.
    from uvicorn.server import STARTUP_FAILURE

    try:
        return build_app(Path(os.environ[_WORKER_MANIFEST]), os.environ[_WORKER_MANIFEST_SHA])
    except Exception as exc:
        logging.getLogger("uvicorn.error").error("ACT032_WORKER_STARTUP_FAILED: %s", exc)
        raise SystemExit(STARTUP_FAILURE) from exc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--uds", help="Relative Unix socket path in the isolated run directory")
    parser.add_argument("--workers", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    import uvicorn

    if args.uds:
        socket_path = Path(args.uds)
        if socket_path.is_absolute() or ".." in socket_path.parts:
            raise ValueError("ACT032_SOCKET_PATH_MUST_BE_RELATIVE")
        listener = {"uds": args.uds}
    else:
        listener = {"host": "127.0.0.1", "port": 18874}
    options = {**listener, "log_level": "warning", "access_log": False, "workers": args.workers}
    if args.workers == 1:
        uvicorn.run(build_app(args.manifest), **options)
        return

    # Fail on a bad release before binding a listener. Initialize private
    # SQLite once so two child startups do not both create the WAL database.
    from v4_core.storage.db import V4Store

    manifest_path = args.manifest.resolve(strict=True)
    config, _, release_sha, *_ = _verified_release(manifest_path)
    config.ensure_dirs()
    V4Store(config.db_path)
    os.environ[_WORKER_MANIFEST] = str(manifest_path)
    os.environ[_WORKER_MANIFEST_SHA] = release_sha
    uvicorn.run("serve_act032_read_only:worker_app", factory=True,
                app_dir=str(Path(__file__).resolve().parent), **options)


if __name__ == "__main__":
    main()
