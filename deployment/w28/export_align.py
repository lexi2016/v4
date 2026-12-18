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



def owner_ready(root, now):
    """Do not start a long-lived waiter if the original owner has no handoff."""
    day = now.strftime("%Y%m%d")
    for slot in ("1540","1610","1630","1640","1730","1800"):
        folder = root / day / slot
        if folder.resolve() != folder:
            raise ValueError("WORKBENCH_LEDGER_LINK")
        earliest = now.replace(hour=int(slot[:2]), minute=int(slot[2:]), second=0, microsecond=0)
        for index, file in enumerate(sorted(folder.glob("*.dispatch-receipt.json")),1):
            if index > 16 or file.resolve() != file or not file.is_file() or file.stat().st_size > 32 << 20:
                raise ValueError("WORKBENCH_LEDGER_INVALID")
            event = json.loads(file.read_bytes())
            if (event.get("mode"),event.get("target_date"),event.get("slot")) != ("LIVE",day,slot):
                continue
            stamp = dt.datetime.fromisoformat(event["finished_at"].replace("Z","+00:00"))
            if not earliest <= stamp <= now:
                continue
            for item in event.get("workload_results",[]):
                if (item.get("workload_id") == "research_panel_daily_a" and item.get("status") == "SUCCEEDED"
                        and item.get("daily_derivatives",{}).get("top200",{}).get("status") in {"PUBLISHED_TOP200","REUSED"}
                        and item.get("formula_groups",{}).get("status") in {"COMMITTED","ALREADY_COMMITTED"}
                        and item.get("perfect_pattern",{}).get("status") in {"PUBLISHED","ALREADY_PUBLISHED"}
                        and all(x.get("recommendation_status") in {None,"WATCH_ONLY","CANNOT_CONFIRM","RESEARCH_ONLY"}
                                and all(x.get(key,False) is False for key in
                                        ("orders_sent","production_allowed","buy_gate_updated"))
                                for x in (event,item))):
                    return True
    return False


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
    if "1540" <= now.strftime("%H%M") < "2355":
        ledger = Path(os.environ["V4_WORKBENCH_POOL_SOURCE"]).parent / "dispatcher/receipts/live"
        try:
            available = owner_ready(ledger, now)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
            print(json.dumps(dict(status="NOT_READY",reason="A_WORKBENCH_OWNER_RECEIPT_INVALID",
                                  error_type=type(exc).__name__,task="WORKBENCH_PREFLIGHT",
                                  day=now.date().isoformat())),flush=True)
            return
        if not available:
            print(json.dumps(dict(status="NOT_READY",reason="A_WORKBENCH_OWNER_COMPLETION_NOT_READY",
                                  task="WORKBENCH_PREFLIGHT",day=now.date().isoformat())),flush=True)
            return
    os.execv(sys.executable,[sys.executable,"-IBS",str(entry)])


if __name__ == "__main__":
    main()
