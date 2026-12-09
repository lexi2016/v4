"""Regression & cross-consistency tests for V4-039 P0 scheduler and SHA fixes."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import plistlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

WT_ROOT = Path(__file__).resolve().parents[1]
if str(WT_ROOT) not in sys.path:
    sys.path.insert(0, str(WT_ROOT))

from ops import run_stage_center_nodes

LA_DIR = Path("/Users/lexi/Library/LaunchAgents")
V4_LOCAL = Path("/Users/lexi/Library/Application Support/com.lexi.v4.local")
ACT032_HOME = V4_LOCAL / "candidates" / "v4-core-act032p-09cf224049bf-live-20261203"
ACT032_SRC = ACT032_HOME / "runtime_source"
ADDON_ROOT = V4_LOCAL / "candidates" / "v4-039-hk-stage-addon-20261209" / "addon"
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_addon_native_capture():
    if str(ACT032_SRC) not in sys.path:
        sys.path.insert(0, str(ACT032_SRC))
    addon_nc = ADDON_ROOT / "v4_core" / "runner" / "native_capture.py"
    origin = str(ACT032_SRC / "v4_core" / "runner" / "native_capture.py")
    spec = importlib.util.spec_from_file_location("v4_core.runner.native_capture", origin)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["v4_core.runner.native_capture"] = mod
    exec(compile(addon_nc.read_bytes(), origin, "exec"), mod.__dict__)
    return mod


def test_p01_stage_center_plist_program_arguments_and_cli_check():
    plist_path = LA_DIR / "com.lexi.stage-center.scheduler.plist"
    pl = plistlib.loads(plist_path.read_bytes())
    args = pl["ProgramArguments"]
    assert "--daemon" not in args
    assert "--interval-seconds" not in args
    assert "-B" in args
    assert any(str(a).endswith("ops/run_stage_center_nodes.py") for a in args)
    assert "--config" in args

    env = {**os.environ, **{k: str(v) for k, v in pl["EnvironmentVariables"].items()}}
    proc = subprocess.run([*args, "--check"], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    payload = json.loads(proc.stdout)
    assert payload["status"] == "CHECK_OK"
    assert payload["orders_sent"] is False
    assert payload["production_allowed"] is False


def test_p01_stage_center_rejects_unsupported_daemon_flags():
    cfg_path = LA_DIR / "com.lexi.stage-center.scheduler.plist"
    pl = plistlib.loads(cfg_path.read_bytes())
    cfg = pl["EnvironmentVariables"]["STAGE_CENTER_CONFIG"]
    with pytest.raises(SystemExit) as exc:
        run_stage_center_nodes.main(["--config", cfg, "--daemon", "--interval-seconds", "15"])
    assert exc.value.code == 2


def test_p02_launchd_plist_sha256_cross_consistency():
    plist_checks = {
        "com.lexi.stage-center.scheduler.plist": [
            ("V4_RELEASE_MANIFEST_SHA256", lambda e: Path(e["V4_RELEASE_MANIFEST_PATH"])),
        ],
        "com.lexi.v4core.r21-plan-admitted.plist": [
            ("V4_R03_HK_ENTRY_SHA256", lambda _e, pl: Path(pl["ProgramArguments"][2])),
            ("V4_R03_HK_MANIFEST_SHA256", lambda _e, pl: Path(pl["ProgramArguments"][2]).parents[1] / "addon_manifest.json"),
            ("V4_A_WORKBENCH_EXPORT_ADDON_SHA256", lambda e, _pl: Path(e["V4_R03_PREVIOUS_A_ADDON_ENTRY"])),
            ("V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256", lambda e, _pl: Path(e["V4_R03_PREVIOUS_A_ADDON_ENTRY"]).parents[1] / "addon_manifest.json"),
            ("V4_RELEASE_MANIFEST_SHA256", lambda e, _pl: Path(e["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"]) / "release_manifest.json"),
        ],
        "com.lexi.v4core.r21-plan-hk-export.1720.plist": [
            ("V4_R03_HK_ENTRY_SHA256", lambda _e, pl: Path(pl["ProgramArguments"][2])),
            ("V4_R03_HK_MANIFEST_SHA256", lambda _e, pl: Path(pl["ProgramArguments"][2]).parents[1] / "addon_manifest.json"),
            ("V4_RELEASE_MANIFEST_SHA256", lambda e, _pl: Path(e["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"]) / "release_manifest.json"),
        ],
        "com.lexi.v4.scheduler.plist": [
            ("V4_RELEASE_MANIFEST_SHA256", lambda e: Path(e["V4_RELEASE_MANIFEST_PATH"])),
        ],
        "com.lexi.review-core.daily.plist": [
            ("V4_RELEASE_MANIFEST_SHA256", lambda e: Path(e["V4_RELEASE_MANIFEST_PATH"])),
        ],
        "com.lexi.v4core.r21-isolated-18874.plist": [
            ("V4_RELEASE_MANIFEST_SHA256", lambda _e, pl: Path(pl["ProgramArguments"][pl["ProgramArguments"].index("--manifest") + 1])),
        ],
        "com.lexi.stage-center.a-opening-precapture.plist": [
            ("V4_RELEASE_MANIFEST_SHA256", lambda e: Path(e["V4_RELEASE_MANIFEST_PATH"])),
        ],
        "com.lexi.stage-center.hk-deadline.plist": [
            ("V4_RELEASE_MANIFEST_SHA256", lambda e: Path(e["V4_RELEASE_MANIFEST_PATH"])),
        ],
    }
    for name, rules in plist_checks.items():
        pl = plistlib.loads((LA_DIR / name).read_bytes())
        env = pl["EnvironmentVariables"]
        for key, resolver in rules:
            target = resolver(env, pl) if resolver.__code__.co_argcount == 2 else resolver(env)
            assert target.is_file(), f"{name}: missing target {target} for {key}"
            assert _sha256(target) == env[key], f"{name}: {key} mismatch on {target}"


def test_p02_no_pycache_pollution_in_sealed_v4_core_and_sdk():
    for root in (ACT032_SRC / "v4_core", ACT032_HOME / "futu-stage-sdk", ADDON_ROOT):
        stray = [
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and (p.suffix == ".pyc" or "__pycache__" in p.parts)
        ]
        assert stray == [], f"Stray pycache/pyc under {root}: {stray}"


def test_p02_stage_worker_binding_passes_all_20261209_continuous_stages(monkeypatch):
    pl = plistlib.loads((LA_DIR / "com.lexi.v4core.r21-plan-admitted.plist").read_bytes())
    for key, value in pl["EnvironmentVariables"].items():
        monkeypatch.setenv(key, str(value))

    nc = _load_addon_native_capture()
    from v4_core.config import V4Config

    monkeypatch.setattr(nc, "futu_stage_worker_runtime_ready", lambda: True)
    cfg = V4Config.from_env(ACT032_HOME / "home", api_port=18874, enable_native_workflows=True)
    clocks = {
        "stage/STAGE_0930_0935": "2026-12-09T09:35:00+08:00",
        "stage/STAGE_0935_0940": "2026-12-09T09:40:00+08:00",
        "stage/STAGE_0940_0945": "2026-12-09T09:45:00+08:00",
        "stage/STAGE_0945_1030": "2026-12-09T10:30:00+08:00",
        "stage/STAGE_1300_1315": "2026-12-09T13:15:00+08:00",
        "stage/STAGE_1445_1500": "2026-12-09T15:00:00+08:00",
        "stage/STAGE_1545_1555": "2026-12-09T15:55:00+08:00",
    }
    for role, ts in clocks.items():
        res = nc._stage_worker_binding(cfg, {"day": "2026-12-09", "role": role, "scheduled_for": ts})
        assert res[1].name == "futu_stage_worker.py"
        assert res[4].name == "futu-stage-sdk"


def test_p02_worker_tree_rejects_stray_pyc(tmp_path):
    nc = _load_addon_native_capture()
    tree = tmp_path / "v4_core"
    tree.mkdir()
    mod = tree / "sample.py"
    mod.write_text("VALUE = 1\n", encoding="utf-8")
    pins = {"sample.py": _sha256(mod)}
    nc._worker_tree(tree, pins)

    pycache = tree / "__pycache__"
    pycache.mkdir()
    (pycache / "sample.cpython-314.pyc").write_bytes(b"stray-pyc")
    with pytest.raises(ValueError, match="FUTU_STAGE_WORKER_DEPENDENCY_SHA_MISMATCH"):
        nc._worker_tree(tree, pins)


def test_p03_0925_main_preopen_is_independent_owner_drop_absence(tmp_path, monkeypatch):
    nc = _load_addon_native_capture()
    from v4_core.config import V4Config

    start = datetime(2026, 12, 9, 9, 25, 0, tzinfo=SHANGHAI)
    assert nc.futu_stage_role(start) is None

    home = tmp_path / "home"
    (home / "data" / "native_inputs" / "2026-12-09" / "staged").mkdir(parents=True)
    (home / "logs").mkdir(parents=True)
    cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
    monkeypatch.setattr(nc, "require_capture_config", lambda *_a, **_kw: None)

    out = nc.collect_window_inputs(
        cfg,
        start,
        start,
        requested_roles=frozenset({"stage/STAGE_0925"}),
    )
    assert out["status"] == "CANNOT_CONFIRM"
    assert out["reason"] == "CAPTURE_WINDOW_OWNER_DROP_UNAVAILABLE"
    assert out["production_allowed"] is False
    assert out["buy_gate_updated"] is False
    assert out["orders_sent"] is False


def _prepare_sandbox_worker_fixture(tmp_path: Path):
    """Build an isolated sealed runtime_source fixture copying real unmodified futu_stage_worker.py."""
    import shutil

    base = tmp_path.resolve() / "cand"
    root = base / "runtime_source"
    home = base / "home"
    sdk = base / "futu-stage-sdk"
    scratch = home / "data" / "futu_stage_acquisition" / "stage-test"
    for d in (sdk, scratch / "zoneinfo"):
        d.mkdir(parents=True, exist_ok=True)
    for tz in ("Asia/Shanghai", "Asia/Hong_Kong", "America/New_York", "UTC", "Etc/UTC"):
        dst = scratch / "zoneinfo" / tz
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path("/usr/share/zoneinfo") / tz, dst)
    for item in (ACT032_HOME / "futu-stage-sdk").iterdir():
        os.symlink(item, sdk / item.name)
    shutil.copytree(ACT032_SRC / "v4_core", root / "v4_core")
    shutil.copytree(ACT032_SRC / "pins", root / "pins")

    pol_path = root / "pins" / "futu-stage-worker.json"
    pol = json.loads(pol_path.read_text(encoding="utf-8"))
    pol["home"] = str(home)
    pol["sdk_root"] = str(sdk)
    pol_bytes = json.dumps(pol, separators=(",", ":")).encode("utf-8")
    pol_path.write_bytes(pol_bytes)

    manifest = json.loads((ACT032_SRC / "release_manifest.json").read_text(encoding="utf-8"))
    manifest["files"]["pins/futu-stage-worker.json"] = hashlib.sha256(pol_bytes).hexdigest()
    manifest_path = root / "release_manifest.json"
    manifest_bytes = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)
    seal = hashlib.sha256(manifest_bytes).hexdigest()
    return root, sdk, scratch, seal


def _worker_request_bytes(day: str, role: str, scheduled_for: str) -> tuple[bytes, str]:
    payload = {
        "schema": "v4.futu_stage_worker_wire.v1",
        "role": role,
        "day": day,
        "scheduled_for": scheduled_for,
        "d1_publication_id": "a" * 64,
        "d1_composite_id": "b" * 64,
        "production_switch": "NO_GO",
        "candidates": {"HK": [["HK.00700", {"symbol": "00700.HK", "name": "Tencent"}]]},
        "totals": {"A": 0, "HK": 1},
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return raw, hashlib.sha256(raw).hexdigest()


def _run_worker_in_seatbelt(root: Path, sdk: Path, scratch: Path, entry: Path, raw: bytes, req_sha: str, seal: str):
    exe = Path(sys.executable).resolve()
    py_root = Path(sys.base_prefix).resolve()
    py_cfg = exe.parent.parent / "pyvenv.cfg"
    admitted = " ".join(f'(subpath {json.dumps(str(p))})' for p in (root, sdk, ACT032_HOME / "futu-stage-sdk", scratch, py_root))
    profile = (
        "(version 1)(allow default)(deny network*)(deny process-exec)(deny process-fork)(deny mach-lookup)"
        "(deny file-read* file-write*)"
        f'(allow file-read* (literal "/") (subpath "/System/Library") (subpath "/usr/lib") '
        f'(literal "/dev/null") (literal "/dev/urandom") (literal {json.dumps(str(exe))}) '
        f'(literal {json.dumps(str(py_cfg))}) {admitted})'
        f'(allow process-exec (literal {json.dumps(str(exe))}))'
        f'(allow file-write* (subpath {json.dumps(str(scratch))}))'
    )
    argv = ["/usr/bin/sandbox-exec", "-p", profile, str(exe), "-IBS", str(entry),
            str(root), str(sdk), str(scratch), req_sha, seal]
    env = {"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": "/usr/bin:/bin", "TZ": "Asia/Shanghai"}
    return subprocess.run(argv, input=raw, cwd=scratch, env=env, capture_output=True)


def test_p02_child_worker_unpatched_fails_scope_on_20261209_and_wrapper_passes_to_window_gate(tmp_path):
    nc = _load_addon_native_capture()
    root, sdk, scratch, seal = _prepare_sandbox_worker_fixture(tmp_path)
    worker = root / "v4_core" / "runner" / "futu_stage_worker.py"

    # 1. Negative: unmodified child worker fails on 2026-12-09 with FUTU_STAGE_WORKER_SCOPE_UNBOUND
    raw_1315, sha_1315 = _worker_request_bytes("2026-12-09", "stage/STAGE_1300_1315", "2026-12-09T13:15:00+08:00")
    res_unpatched = _run_worker_in_seatbelt(root, sdk, scratch, worker, raw_1315, sha_1315, seal)
    assert res_unpatched.returncode != 0
    assert "FUTU_STAGE_WORKER_SCOPE_UNBOUND" in res_unpatched.stderr.decode("utf-8", "replace")

    # 2. Positive: wrapper passes ALL SHA + 2026-12-09/2099-12-09 scope checks for STAGE_1300_1315 & STAGE_1545_1555
    for day, role, scheduled in (
        ("2026-12-09", "stage/STAGE_1545_1555", "2026-12-09T15:55:00+08:00"),
        ("2099-12-09", "stage/STAGE_1300_1315", "2099-12-09T13:15:00+08:00"),
        ("2099-12-09", "stage/STAGE_1545_1555", "2099-12-09T15:55:00+08:00"),
    ):
        raw, req_sha = _worker_request_bytes(day, role, scheduled)
        entry = nc._build_stage_worker_entry(scratch, worker, day)
        res = _run_worker_in_seatbelt(root, sdk, scratch, entry, raw, req_sha, seal)
        err = res.stderr.decode("utf-8", "replace")
        assert "FUTU_STAGE_WORKER_SCOPE_UNBOUND" not in err, err
        assert "FUTU_STAGE_WORKER_EXECUTION_SHA_MISMATCH" not in err, err
        assert "FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW" in err, err

    # 3. Negative: invalid role STAGE_0925 on 2026-12-09 still fails closed
    raw_0925, sha_0925 = _worker_request_bytes("2026-12-09", "stage/STAGE_0925", "2026-12-09T09:25:00+08:00")
    entry_0925 = nc._build_stage_worker_entry(scratch, worker, "2026-12-09")
    res_0925 = _run_worker_in_seatbelt(root, sdk, scratch, entry_0925, raw_0925, sha_0925, seal)
    assert res_0925.returncode != 0
    assert "FUTU_STAGE_WORKER_SCOPE_UNBOUND" in res_0925.stderr.decode("utf-8", "replace")

    # 4. Negative: preimage mismatch in worker fails closed with FUTU_STAGE_WORKER_PATCH_PREIMAGE_UNBOUND
    tampered = scratch / "tampered_worker.py"
    tampered.write_text("raise RuntimeError('tampered')\n", encoding="utf-8")
    tampered_entry = nc._build_stage_worker_entry(scratch, tampered, "2026-12-09")
    res_tampered = subprocess.run([sys.executable, "-IBS", str(tampered_entry)], capture_output=True, text=True)
    assert res_tampered.returncode != 0
    assert "FUTU_STAGE_WORKER_PATCH_PREIMAGE_UNBOUND" in res_tampered.stderr
