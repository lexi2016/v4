"""Check an inactive Main ledger namespace. No role activation or natural claim."""
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

from inventory import T, V, en, pl

HERE = Path(__file__).absolute().parent
ROOT = T / "main_dispatcher"
KEY = "V4_NATIVE_FORMAL_MAIN_ROLE_PIN"
ROLE = "main_formal_hourly_to_native"
INSPECT_SHA = "8fc426292e22040e1c44ece25debb047a674849d4a3141c68bc109a3f700fa0d"
POLICY_SHA = "5963791e3b02ba3406f491d72d5d0c2cf44cb6febb0c5f2854dc9f956adbe5aa"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def wire(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                       allow_nan=False) + "\n").encode()


def digest(data):
    return sha256(data).hexdigest()


def approval(path, expected):
    require(path.is_file() and not path.is_symlink() and path.resolve() == path
            and path.stat().st_uid == os.getuid() and path.stat().st_nlink == 1
            and path.read_bytes().splitlines()[:2] == [b"VERDICT: PASS", expected.encode()],
            "LEDGER_APPROVAL_INVALID")


def inspect_result(result, expected):
    if expected == "positive":
        require(result.returncode == 0 and digest(result.stdout) == INSPECT_SHA
                and not result.stderr, "NATIVE_INSPECT_FAILED")
    else:
        require(result.returncode > 0 and expected.encode() in result.stderr
                and not result.stdout, "NATIVE_NEGATIVE_MISMATCH")
    print("inspect", expected, result.returncode, digest(result.stdout), flush=True)


def reserve(root):
    root.mkdir(mode=0o700, exist_ok=False)
    info = root.lstat()
    require(root.is_dir() and root.resolve() == root and not root.samefile(T / "dispatcher")
            and info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o700, "LEDGER_IDENTITY")
    return info


def canary(root, apply):
    require(Path.cwd() == HERE == HERE.resolve() and HERE.joinpath("private").resolve() == HERE / "private",
            "BAD_WORKSPACE")
    require(V == Path.home() / "Library/Application Support/com.lexi.v4.local"
            and T.resolve() == T and (T / "dispatcher").is_dir()
            and (T / "dispatcher").resolve() == T / "dispatcher", "BAD_STATE")
    if apply:
        require(root == ROOT, "BAD_INSTALL_TARGET")
        approval(HERE / "review/ledger-approval.txt", digest(Path(__file__).read_bytes()))
    else:
        require(root.parent.parent == HERE / "box" and root.parent.name.startswith("ledger-test-")
                and root.name == ROOT.name, "BAD_TEST_TARGET")
    require(root.parent.resolve() == root.parent and not root.is_symlink()
            and not root.exists(), "LEDGER_OCCUPIED")
    pin = json.loads(en[KEY])
    registry = V / "config/v4_060_w13_r04_deployment_roles.json"
    require(Path(pin["path"]) == registry == registry.resolve(), "BAD_REGISTRY")
    reg = json.loads(registry.read_bytes())
    old = reg["roles"][ROLE]
    require(digest(wire(old)) == pin["role_sha256"], "BAD_MAIN_PIN")
    new = {**old, "data_root": str(T / "data"), "ledger_root": str(root)}
    require({k for k in old if old[k] != new[k]} == {"data_root", "ledger_root"}, "ROLE_DRIFT")
    app = Path(os.environ["M"])
    require(app == Path(old["producer_app_root"]) == app.resolve() and app.is_relative_to(V / "candidates"),
            "BAD_PRODUCER")
    for rel, ref in old["members"].items():
        p = app / rel
        require(p.is_relative_to(app) and ".." not in p.parts and p.resolve() == p
                and digest(p.read_bytes()) == ref["sha256"], "MEMBER_DRIFT")
    argv = pl[3]["ProgramArguments"][:3]
    entry = Path(argv[2])
    cwd = Path(pl[3]["WorkingDirectory"])
    policy = HERE / "private/read.sb"
    require(argv[:2] == [sys.executable, "-IBS"] and entry.is_relative_to(V / "candidates")
            and cwd.is_relative_to(V / "candidates") and cwd.resolve() == cwd and entry.resolve() == entry
            and digest(entry.read_bytes()) == en["V4_DYNAMIC_D1_ADDON_ENTRY_SHA256"]
            and policy.resolve() == policy and digest(policy.read_bytes()) == POLICY_SHA, "INSPECT_DRIFT")
    with tempfile.TemporaryDirectory(dir=HERE / "private") as temp:
        dest = Path(temp) / "checked-role.json"
        with dest.open("xb") as out:
            out.write(wire({"schema": reg["schema"], "roles": {ROLE: new}}))
        token = {"path": str(dest), "role_sha256": digest(wire(new))}

        def inspect(which, expected):
            result = subprocess.run(
                ["/usr/bin/sandbox-exec", "-f", str(policy), *argv, "--native-plan", "--inspect"],
                env=os.environ | en | {KEY: json.dumps(which)}, cwd=cwd, capture_output=True, timeout=35)
            inspect_result(result, expected)

        inspect(token, "No such file or directory: '" + str(root) + "'")
        ident = reserve(root)
        inspect(token, "positive")
        inspect({**token, "role_sha256": "0" * 64}, "R21_ADDON_ROLE_PIN_MISMATCH")
        sys.path.insert(0, str(app))
        from infrastructure.scheduling.execution_ledger import ExecutionLedger
        dry = ExecutionLedger(root).dry_run_namespace()
        require(dry.root == root / "dry-run" and root.resolve() == root
                and os.path.samestat(root.lstat(), ident), "LEDGER_CHANGED")
        dry.root.mkdir(mode=0o700)
        req = SimpleNamespace(slot="2100", scheduled_date="20990107", business_date="20990107",
                              target_date="20990107", mode=SimpleNamespace(value="DRY_RUN"))
        with tempfile.TemporaryDirectory(dir=dry.root) as sandbox:
            isolated = ExecutionLedger(Path(sandbox))
            first = isolated.try_claim_dispatch(req)
            require(first.acquired and not isolated.try_claim_dispatch(req).acquired, "REENTRY")
        require(not any(dry.root.iterdir()) and dry.root.resolve() == dry.root
                and os.path.samestat(root.lstat(), ident), "DRY_RUN_CHANGED")
        witness = wire(dict(schema="v4.main_ledger_registration_check.v1", active=False, natural=False,
                            checked_at=datetime.now().astimezone().isoformat(), role_sha256=token["role_sha256"],
                            producer_release_id=new["producer_release_id"], verification="NATIVE_INSPECT_ONLY",
                            independently_opened=(ident.st_dev, ident.st_ino),
                            separate_from_default=not (T / "dispatcher").samefile(root)))
        receipt = dry.root / "registration_check.json"
        with receipt.open("xb") as out:
            out.write(witness)
            out.flush()
            os.fsync(out.fileno())
        require(receipt.read_bytes() == witness, "WITNESS_MISMATCH")
        print("dry-run", first.relative_path, "active=false natural=false", token["role_sha256"])


if __name__ == "__main__":
    if sys.argv[1:] == ["offline"]:
        with tempfile.TemporaryDirectory(prefix="ledger-test-", dir=HERE / "box") as tmp:
            canary(Path(tmp) / ROOT.name, False)
    elif sys.argv[1:] == ["install"]:
        canary(ROOT, True)
    else:
        raise ValueError("operation required")
