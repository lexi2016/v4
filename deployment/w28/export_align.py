"""Same-label export preflight. Preserve the original owner's PPID and sealed argv."""
import datetime as dt
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo


def previous(staged, day):
    pins = set()
    for path in staged.glob("*.json"):
        if path.is_symlink() or path.stat().st_size > 65536:
            continue
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != path.stem:
            continue
        obj = json.loads(raw)
        if not isinstance(obj,dict) or obj.get("capture_owner") != "v4_core.a_workbench_owner_completion":
            continue
        ref = obj["sources"]["workbench/daily"]
        member = staged / ref["path"]
        if (member.parent != staged or member.resolve() != member or member.name != ref["sha256"]+".json"
                or obj["trade_date"] != day or member.stat().st_size > 32 << 20):
            raise ValueError("STAGED_REFERENCE")
        content = member.read_bytes()
        data = json.loads(content)
        if (sha256(content).hexdigest() != ref["sha256"] or data["source_date"] != day
                or data["role"] != "workbench/daily"):
            raise ValueError("STAGED_BINDING")
        pins.add(data["source_refs"]["selector_close"]["sha256"])
    if len(pins) > 1:
        raise ValueError("CONFLICTING_STAGED_INPUTS")
    return next(iter(pins), None)


def decision(pointer, staged, day):
    path = Path(pointer.read_text().strip())
    if (path.resolve() != path or pointer.resolve() != pointer or not path.is_file()
            or path.stat().st_size > 16 << 20 or day.replace("-","") not in path.name):
        raise ValueError("SELECTOR_NOT_CURRENT")
    raw = path.read_bytes()
    if not raw.startswith(b"V4_LOGICAL_PANEL_V1\n"):
        raise ValueError("NOT_LOGICAL_SELECTOR")
    digest = sha256(raw).hexdigest()
    return {"selector_sha256":digest, "status":"NOOP" if digest == previous(staged,day) else "ALIGN"}


def main():
    entry = Path(sys.argv[1])
    if (entry.resolve() != entry or sha256(entry.read_bytes()).hexdigest() !=
            os.environ["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"]):
        raise ValueError("ORIGINAL_ENTRY_UNBOUND")
    now = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    if "1720" <= now.strftime("%H%M") < "2355":
        day = now.date().isoformat()
        import runpy
        funnel = Path(os.environ["V4_WORKBENCH_FUNNEL"])
        if (funnel.resolve() != funnel or sha256(funnel.read_bytes()).hexdigest()
                != os.environ["V4_WORKBENCH_FUNNEL_SHA256"]):
            raise ValueError("FUNNEL_UNBOUND")
        reconcile = runpy.run_path(str(funnel))["reconcile"]
        report = reconcile(Path(os.environ["V4_WORKBENCH_STAGE_DATA"]),
                           Path(os.environ["V4_WORKBENCH_POOL_SOURCE"]),now.strftime("%Y%m%d"))
        print(json.dumps(dict(report, task="WORKBENCH_FUNNEL")),flush=True)
        # A missing or stale selector cannot suppress the existing owner retry.
        try:
            result = decision(Path(os.environ["V4_SELECTOR_POINTER"]),
                          Path.cwd()/"home/data/native_inputs"/day/"staged",day)
        except (ValueError, OSError, KeyError, TypeError) as error:
            result = {"status":"DEFER_TO_OWNER","reason":str(error)[:96]}
        print(json.dumps(dict(result, day=day, task="WORKBENCH_ALIGN")),flush=True)
        if result["status"] == "NOOP":
            return
    os.execv(sys.executable,[sys.executable,"-IBS",str(entry)])


if __name__ == "__main__":
    main()
