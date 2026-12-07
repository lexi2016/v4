"""Prepare V127 morning data on the manifest-pinned V4 scheduler, off live."""
from __future__ import annotations

import ast
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent
BASE = Path.home() / "Library/Application Support/com.lexi.v4.local/candidates/v4-a-daily-symbol-isolation-20261207-4a3f65d50"
HK_CODE = Path.home() / "Library/Application Support/com.lexi.v4.local/candidates/v4-r2-rollup-20261124-main-r1/app/components/hk_rollup_shared"
PIN = OUT.parent / "source"
ASSET = Path.home() / "Desktop/待删除文件夹/V5_126_BUGFIX_20261207/verified_morning_identity/assets/a_share_security_master"
WORK = OUT / "candidate-r3"
CODE = WORK / "app"
CHILD = CODE / "v5_morning_shared"
AUTHORITY = CHILD / "identity/assets/a_share_security_master"
APP_EDITS = {
    "contracts/runtime_workloads.json",
    "domains/research_source_validation.py",
    "infrastructure/scheduling/executor_registry_research.py",
    "infrastructure/shared_morning_news_reader.py",
    "ops/collect_hourly_research_input.py",
    "ops/run_hourly_research.py",
    "ops/run_scheduled_slot.py",
    "ops/run_v4_macos_scheduler_due.py",
}
SHARED_EDITS = {
    "scripts/run_scheduled_morning_news.py",
    "shared_data/morning_news.py",
    "shared_data/public_morning_news.py",
}
PROTECTED_DATES = {"20261123", "20261124", "20261125", "20261126", "20261127"}

def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

def write(path: Path, data: bytes) -> None:
    temp = path.with_name(path.name + ".v128-new")
    path.parent.mkdir(parents=True, exist_ok=True)
    with temp.open("xb") as handle:
        handle.write(data)
    temp.replace(path)

def text(path: Path, body: str) -> None:
    write(path, body.encode())

def replace(body: str, old: str, new: str, *, count: int = 1) -> str:
    if body.count(old) != count:
        raise ValueError(f"stale patch input ({body.count(old)} != {count}): {old[:85]!r}")
    return body.replace(old, new)

def item(source: str, function: str) -> str:
    nodes = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == function]
    if len(nodes) != 1:
        raise ValueError(f"function identity missing: {function}")
    return ast.get_source_segment(source, nodes[0]) or ""

def active(rel: str) -> str:
    return (BASE / "app" / rel).read_text()

def pinned(rel: str) -> str:
    return (PIN / rel).read_text()

def make_contract() -> str:
    rel = "contracts/runtime_workloads.json"
    body = active(rel)
    index = body.index('"workload_id": "zsxq_0830"')
    # The installed JSON gives the unique physical node and exact owner a single object.
    objects = json.loads(body)["workloads"]
    target = next(row for row in objects if row["workload_id"] == "zsxq_0830")
    from re import finditer
    entries = list(finditer(r"(?m)^    \{\n", body[:index]))
    start = entries[-1].start()
    segment = body[start:index]
    keys = [key for key, value in target.items() if value == ["0830"]]
    if sorted(keys) != ["non_trading_day_slots", "slots"]:
        raise ValueError(f"wrong slot keys {keys}")
    for key in keys:
        before = f'      "{key}": [\n        "0830"\n      ]'
        after = f'      "{key}": [\n        "0830",\n        "0833"\n      ]'
        segment = replace(segment, before, after)
    return body[:start] + segment + body[index:]

def make_validation() -> str:
    rel = "domains/research_source_validation.py"
    body = active(rel)
    pin = pinned(rel)
    body = replace(body, "from __future__ import annotations\n", "from __future__ import annotations\n\nimport re\n")
    marker = next(line for line in pin.splitlines() if line.startswith("MORNING_AGGREGATE_TIME_BASIS = "))
    partial_helper = '''def _morning_partial_observation_bound(
    manifest: Mapping[str, Any], attested_at: datetime | None,
) -> datetime | None:
    """Keep only the active V4's already-attested partial observation lane."""
    if manifest.get("zsxq_source_completeness") != "PARTIAL" or attested_at is None:
        return None
    completed = strict_source_receipt_time(manifest.get("zsxq_source_completed_at"))
    fetched = strict_source_receipt_time(manifest.get("zsxq_fetched_at"))
    if (
        completed is None or fetched is None or not fetched <= completed <= attested_at
        or completed.strftime("%Y%m%d") != manifest.get("trade_date")
        or manifest.get("capture_origin") != "ORIGINAL_SLOT"
        or any(re.fullmatch(r"[0-9a-f]{64}", str(manifest.get(name) or "")) is None
               for name in ("zsxq_status_sha256", "zsxq_summary_sha256", "zsxq_fetch_result_sha256"))
    ):
        raise ValueError("MORNING_AGGREGATE_PARTIAL_OBSERVATION_PROVENANCE")
    return completed


'''
    body = replace(
        body, "def validate_runner_point_in_time_source(",
        marker + "\n\n\n" + item(pin, "_morning_aggregate_publication") + "\n\n\n"
        + partial_helper + "def validate_runner_point_in_time_source(",
    )
    body = replace(body, "    cutoff = runner_source_cutoff(business_date, slot)\n    manifest_times", "    cutoff = runner_source_cutoff(business_date, slot)\n    morning_publication = _morning_aggregate_publication(source, trade_date=business_date, slot=slot)\n    manifest_times")
    body = replace(body, " > (publication_available_at or cutoff)", " > (publication_available_at or morning_publication or cutoff)")
    body = replace(body, "and field in _LATE_RECOVERY_OBSERVATION_FIELDS else cutoff)", "and (morning_publication is None or partial_observation_bound is not None)\n                         and field in _LATE_RECOVERY_OBSERVATION_FIELDS else cutoff)")
    body = replace(body, "                if (\n                    parsed > bound", "                if partial_observation_bound is not None and field in _LATE_RECOVERY_OBSERVATION_FIELDS:\n                    bound = partial_observation_bound\n                if (\n                    parsed > bound")
    body = replace(body, "    cutoff = runner_source_cutoff(business_date, slot)\n    morning_publication = _morning_aggregate_publication(source, trade_date=business_date, slot=slot)", "    cutoff = runner_source_cutoff(business_date, slot)\n    morning_publication = _morning_aggregate_publication(source, trade_date=business_date, slot=slot)\n    partial_observation_bound = (\n        _morning_partial_observation_bound(manifest, publication_available_at)\n        if morning_publication is not None else None\n    )")
    body = replace(body, "                        allow_late_observation_times\n                        and field", "                        allow_late_observation_times\n                        and morning_publication is None\n                        and field")
    before = "    for name in (\"generated_at\", \"published_at\"):\n"
    body = replace(body, before, "    morning_publication = _morning_aggregate_publication(\n        source, trade_date=trade_date, slot=slot, stage_cutoff=cutoff,\n    )\n    row_cutoff = min(collector_source_cutoff(trade_date, slot), cutoff) if morning_publication else cutoff\n" + before)
    body = replace(body, "    manifest_pit_cutoff: datetime | None = None,\n", "    manifest_pit_cutoff: datetime | None = None,\n    morning_partial_attested_at: datetime | None = None,\n")
    body = replace(body, "    row_cutoff = min(collector_source_cutoff(trade_date, slot), cutoff) if morning_publication else cutoff\n", "    row_cutoff = min(collector_source_cutoff(trade_date, slot), cutoff) if morning_publication else cutoff\n    partial_observation_bound = (\n        _morning_partial_observation_bound(manifest, morning_partial_attested_at)\n        if morning_publication is not None else None\n    )\n")
    body = replace(body, "if legacy_source_time(value[field]) > cutoff and not (\n                        allow_late_observations", "bound = (partial_observation_bound if partial_observation_bound is not None\n                             and field in _HOURLY_OBSERVATION_TIMES else row_cutoff)\n                    if legacy_source_time(value[field]) > bound and not (\n                        allow_late_observations\n                        and morning_publication is None")
    return body

def make_reader() -> str:
    rel = "infrastructure/shared_morning_news_reader.py"
    # This V4 package has no existing caller of the legacy reader API. The
    # pinned reader keeps its compatible read(trade_date) form, and the
    # route below supplies the strictly narrower owner and as_of only on a
    # morning aggregate. The exact byte identity is checked in the receipt.
    return pinned(rel)

def make_collect() -> str:
    rel = "ops/collect_hourly_research_input.py"
    body = active(rel)
    pin = pinned(rel)
    body = replace(body, "from domains.research_hourly import build_research_lane_snapshot\n", "from domains.research_hourly import build_research_lane_snapshot\nfrom infrastructure.shared_morning_news_reader import SharedMorningNewsReader\n")
    body = replace(body, "from domains.research_source_validation import (\n", "from domains.research_source_validation import (\n    MORNING_AGGREGATE_TIME_BASIS,\n")
    old = """def build_hourly_research_input(
    *,
    data_root: Path,
    business_date: str,
    slot: str,
    repair_expected_old_input_sha256: str | None = None,
    manual_recovery: bool = False,
) -> dict[str, Any]:"""
    new = old.replace("    manual_recovery: bool = False,", "    manual_recovery: bool = False,\n    morning_news_root: Path | None = None,\n    morning_aggregate: bool = False,")
    body = replace(body, old, "\n\n\n".join(item(pin, function) for function in ("bind_morning_news", "_verify_morning_aggregate_window")) + "\n\n\n" + new)
    match = """    now = datetime.now(_SHANGHAI)
    recovery_observation = late_recovery or repair_requested or manual_empty_proof or now > cutoff"""
    block = """    observed_at = datetime.now(_SHANGHAI)
    aggregate = slot in {"0830", "0900"} and morning_aggregate
    now = observed_at
    if aggregate:
        _verify_morning_aggregate_window(business_date, slot, observed_at)
        try:
            if morning_news_root is None:
                raise ValueError("MORNING_NEWS_ROOT_UNCONFIGURED")
            bind_morning_news(
                snapshot, shared_root=morning_news_root, business_date=business_date,
                slot=slot, observed_at=observed_at,
            )
        except (OSError, ValueError, KeyError, TypeError) as error:
            detail = f"MORNING_NEWS_BIND_FAILED:{error}"
            snapshot["morning_news"].update(
                status="CANNOT_CONFIRM", articles=[], articles_count=0,
                stock_mentions=[], mention_count=0, cannot_confirm_items=[detail],
            )
            gaps.append(detail)
        now = datetime.now(_SHANGHAI)
        _verify_morning_aggregate_window(business_date, slot, now)
    morning_binding = snapshot["morning_news"].get("source_binding")
    recovery_observation = late_recovery or repair_requested or manual_empty_proof or (now > cutoff and not aggregate)"""
    body = replace(body, match, block)
    body = replace(body, '            "publication_clock_contract": "ACTUAL_COMPLETION_V1",', """            "publication_clock_contract": "ACTUAL_COMPLETION_V1",
            **(
                {
                    "publication_time_basis": MORNING_AGGREGATE_TIME_BASIS,
                    "available_at": generated_at.isoformat(timespec="microseconds"),
                    "source_cutoff": cutoff.isoformat(timespec="seconds"),
                    "morning_news_status": snapshot["morning_news"]["status"],
                    **({"morning_news_payload_sha256": morning_binding["payload_sha256"]}
                       if morning_binding else {}),
                }
                if aggregate else {}
            ),""")
    status_block = """        **({
            "morning_news_status": snapshot["morning_news"]["status"],
            "morning_news_cannot_confirm_items": snapshot["morning_news"].get("cannot_confirm_items", []),
        } if aggregate else {}),"""
    body = replace(body, '            "cannot_confirm": reasons,\n            "manager_publication"', '            "cannot_confirm": reasons,\n'+ '\n'.join('    '+line for line in status_block.splitlines())+'\n            "manager_publication"')
    body = replace(body, '        "manager_publication": manager_publication,\n        "source_sha256"', status_block+'\n        "manager_publication": manager_publication,\n        "source_sha256"')
    body = replace(body, '    parser.add_argument("--manual-recovery", action="store_true")', '''    parser.add_argument("--manual-recovery", action="store_true")
    parser.add_argument("--morning-news-root", type=Path)
    parser.add_argument("--morning-aggregate", action="store_true")''')
    body = replace(body, "        manual_recovery=args.manual_recovery,\n", "        manual_recovery=args.manual_recovery,\n        morning_news_root=args.morning_news_root,\n        morning_aggregate=args.morning_aggregate,\n")
    return body

def make_runner() -> str:
    rel = "ops/run_hourly_research.py"
    body = active(rel)
    pin = pinned(rel)
    if "import os\n" not in body:
        body = replace(body, "import inspect\n", "import inspect\nimport os\n")
    body = replace(body, "from domains.research_source_validation import (\n", "from domains.research_source_validation import (\n    MORNING_AGGREGATE_TIME_BASIS,\n")
    body = replace(body, "    raw = source_path.read_bytes()\n    source_sha", "    with source_path.open(\"rb\") as handle:\n        raw = handle.read()\n        source_mtime = os.fstat(handle.fileno()).st_mtime\n    source_sha")
    subset = pin[pin.index("    stage_cutoff = runner_source_cutoff(request.business_date, request.slot)"):]
    verify = subset[:subset.index("    source_pit_cutoff = (")]
    body = replace(body, '        raise ValueError("hourly research source must be an object")\n    try:\n', '        raise ValueError("hourly research source must be an object")\n'+ verify+'    try:\n')
    # Attestation remains a separately checked required gate. Its physical completion
    # clock may be later than the local file, but cannot extend a morning stage.
    body = replace(body, """        validate_hourly_stage_source(
            source_payload, trade_date=request.business_date, slot=request.slot,
            cutoff=aware(input_publication['available_at']),""", """        attested_at = aware(input_publication['available_at'])
        if morning_ready_at is not None:
            physical_deadline = stage_cutoff.replace(hour=9, minute=15, second=0, microsecond=0)
            if attested_at >= physical_deadline:
                raise ValueError("MORNING_AGGREGATE_ATTESTATION_OUTSIDE_STAGE_WINDOW")
            morning_ready_at = max(morning_ready_at, attested_at)
        validate_hourly_stage_source(
            source_payload, trade_date=request.business_date, slot=request.slot,
            cutoff=attested_at,""")
    body = replace(body, "            manifest_pit_cutoff=collector_source_cutoff(request.business_date, request.slot),\n", "            manifest_pit_cutoff=collector_source_cutoff(request.business_date, request.slot),\n            morning_partial_attested_at=attested_at,\n")
    # Keep the receipt extension adjacent to the original returned evidence only.
    pos = body.index('def main()')
    pre = body[:pos]
    split = pre.rindex('    return {')
    receipt = pre[split:]
    stop = '        "production_allowed": False,'
    if stop not in receipt:
        raise ValueError("last runner receipt lacks safe end marker")
    receipt = replace(receipt, stop, '        **({"morning_aggregate_available_at": morning_ready_at.isoformat(timespec="microseconds")}\n           if morning_ready_at is not None else {}),\n'+stop)
    return pre[:split]+receipt+body[pos:]

def make_registry() -> str:
    rel = "infrastructure/scheduling/executor_registry_research.py"
    body = active(rel)
    helper = '''def _morning_lane_environment(business_date: str) -> tuple[Path, dict[str, str]]:
    package = Path(__file__).resolve().parents[2] / "v5_morning_shared"
    env = os.environ.copy()
    env["V3_SHARED_DATA_SOURCE_ROOT"] = str(package)
    if business_date == "20261208" and not env.get("V3_SHARED_A_SHARE_SECURITY_MASTER_ROOT"):
        env["V3_SHARED_A_SHARE_SECURITY_MASTER_ROOT"] = str(package / "identity")
    return package, env


def _morning_lane_collect_binding(self, request: DispatchRequest) -> tuple[list[str], dict[str, str] | None]:
    from contracts.runtime_tasks import MarketScope, RunPolicy, SessionRequirement
    from domains.runtime_policy import evaluate_run_policy

    if not evaluate_run_policy(
        RunPolicy.A_SHARE_TRADE_DAY, request.business_date, request.slot,
        market_scope=MarketScope.A_SHARE, session_requirement=SessionRequirement.DAY_ELIGIBILITY_ONLY,
    ).eligible:
        return [], None
    _, env = _morning_lane_environment(request.business_date)
    args = ["--morning-aggregate"]
    if self.shared_data_root is not None:
        args.extend(["--morning-news-root", str(self.shared_data_root)])
    return args, env


'''
    body = replace(body, "def _zsxq_0830(", helper + "def _zsxq_0830(")
    match = item(body, "_zsxq_0830")
    block = match
    old = '    collected = self._run(\n        modules[1],'
    fetch_end = block.index(old)
    fetch = block[block.index("    fetched = "):fetch_end]
    fetch = fetch.replace('            "--slot", request.slot,', '            "--slot", "0830",').replace('    if fetched["status"] != "SUCCEEDED":','    fetched.update(dispatch_phase="FETCH_0830")\n    if fetched["status"] != "SUCCEEDED":')
    fetch += '    fetched.update(workload_id="zsxq_0830", modules=[modules[0]])\n    return fetched\n'
    prefix = block[:block.index("    fetched = ")]
    aggregate = block[fetch_end:]
    aggregate = replace(aggregate, '    collected = self._run(\n        modules[1],', '''    from infrastructure.scheduling.executor_registry_research import _morning_lane_collect_binding
    morning_args, morning_env = _morning_lane_collect_binding(self, request)
    collected = self._run(
        modules[1],''')
    aggregate = replace(aggregate, '            "--slot", request.slot,\n        ],\n    )', '            "--slot", request.slot,\n            *morning_args,\n        ],\n        **({"env": morning_env} if morning_env is not None else {}),\n    )')
    aggregate = replace(aggregate, '    result["modules"] = modules\n', '''    result["modules"] = modules[1:]
    result["dispatch_phase"] = "AGGREGATE_0833"
    result["aggregate_source_slot"] = "0830"
    if "morning_news_status" in collected_payload:
        result["morning_news_status"] = collected_payload["morning_news_status"]
        result["morning_news_cannot_confirm_items"] = collected_payload.get("morning_news_cannot_confirm_items", [])
''')
    block = prefix + '    dispatch_slot = request.slot\n    if dispatch_slot == "0830":\n' + ''.join('    '+line if line.strip() else line for line in fetch.splitlines(keepends=True))
    block += '''    if dispatch_slot != "0833":
        raise ValueError("morning aggregate requires scheduled 08:33 dispatch")
    from dataclasses import replace
    request = replace(request, slot="0830")
''' + aggregate
    body = replace(body, match, block)
    prior = item(body, "_hourly_research")
    hourly = replace(prior, '    collected = self._run(\n        "ops.collect_hourly_research_input",', '''    morning_args, morning_env = [], None
    if request.slot == "0900" and not repair_arguments:
        from infrastructure.scheduling.executor_registry_research import _morning_lane_collect_binding
        morning_args, morning_env = _morning_lane_collect_binding(self, request)
    collected = self._run(
        "ops.collect_hourly_research_input",''')
    hourly = replace(hourly, "        + repair_arguments,\n    )", '        + repair_arguments + morning_args,\n        **({"env": morning_env} if morning_env is not None else {}),\n    )')
    result_pos = hourly.rindex("    return ")
    hourly = hourly[:result_pos] + '''    if "morning_news_status" in collected_payload:
        result["morning_news_status"] = collected_payload["morning_news_status"]
        result["morning_news_cannot_confirm_items"] = collected_payload.get("morning_news_cannot_confirm_items", [])
''' + hourly[result_pos:]
    body = replace(body, prior, hourly)
    prior = item(body, "_morning_news_0830")
    morning = replace(prior, '    if self.shared_data_root is None or self.shared_package_root is None:', '    if self.shared_data_root is None:')
    morning = replace(morning, '    entry = self.shared_package_root / "scripts" / "run_scheduled_morning_news.py"', '    from infrastructure.scheduling.executor_registry_research import _morning_lane_environment\n    package, environment = _morning_lane_environment(request.business_date)\n    entry = package / "scripts" / "run_scheduled_morning_news.py"')
    morning = replace(morning, '    environment = os.environ.copy()\n', '')
    morning = replace(morning, '        cwd=self.shared_package_root,', '        cwd=package,')
    return replace(body, prior, morning)

def compile_changes() -> dict[str, str]:
    out = {
        "contracts/runtime_workloads.json": make_contract(),
        "domains/research_source_validation.py": make_validation(),
        "infrastructure/scheduling/executor_registry_research.py": make_registry(),
        "infrastructure/shared_morning_news_reader.py": make_reader(),
        "ops/collect_hourly_research_input.py": make_collect(),
        "ops/run_hourly_research.py": make_runner(),
        "ops/run_scheduled_slot.py": replace(active("ops/run_scheduled_slot.py"), '"0830", "0840", "0900"', '"0830", "0833", "0840", "0900"'),
        "ops/run_v4_macos_scheduler_due.py": replace(active("ops/run_v4_macos_scheduler_due.py"), '    "0830",\n    "0840",', '    "0830",\n    "0833",\n    "0840",'),
    }
    if set(out) != APP_EDITS:
        raise ValueError("unexpected registered adapter paths")
    for rel, body in out.items():
        if rel.endswith(".py"):
            compile(body, rel, "exec", dont_inherit=True)
        else:
            json.loads(body)
    return out

def main() -> None:
    if subprocess.check_output(["git", "-C", str(PIN), "rev-parse", "HEAD"], text=True).strip() != "43438c396615632c7083521af6eaf9717cdd36f0":
        raise ValueError("V127 source identity drift")
    changes = compile_changes()
    if WORK.exists():
        raise FileExistsError(WORK)
    CODE.mkdir(parents=True)
    base_manifest = json.loads((BASE/"startup-manifest.json").read_text())
    old_app_records = {row["path"]: row for row in base_manifest["app_files"]}
    for name, record in old_app_records.items():
        if Path(name).is_absolute() or ".." in Path(name).parts or any(day in name for day in PROTECTED_DATES):
            raise ValueError(f"unexpected baseline inventory path {name}")
        origin = BASE / "app" / name
        if origin.is_symlink() or not origin.is_file() or origin.stat().st_size != record["size"] or sha(origin) != record["sha256"]:
            raise ValueError(f"baseline inventory mismatch {name}")
        staged = CODE / name
        staged.parent.mkdir(parents=True, exist_ok=True)
        os.link(origin, staged)
    for name, data in changes.items():
        target = CODE / name
        mode = target.stat().st_mode & 0o777
        text(target, data)
        target.chmod(mode)
    inherited_shared: dict[str,str] = {}
    for dir_name in ("scripts", "shared_data"):
        for origin in sorted((HK_CODE / dir_name).rglob("*.py")):
            name = origin.relative_to(HK_CODE).as_posix()
            if origin.is_symlink() or any(day in name for day in PROTECTED_DATES):
                raise ValueError(f"unexpected shared support path {name}")
            if name in SHARED_EDITS:
                continue
            target = CHILD / name
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(origin, target)
            inherited_shared[name] = sha(origin)
    for name in SHARED_EDITS:
        target = CHILD / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PIN / "upstreams/v3_shared_data" / name, target)
    master = json.loads((ASSET/"latest.json").read_text())
    entry = master["entries"]["20261207"]
    raw_manifest = json.loads((ASSET/entry["manifest_relative"]).read_text())
    identity_paths = {entry["manifest_relative"], entry["receipt_relative"], raw_manifest["artifact_relative"]}
    identity_receipt = {}
    for name in identity_paths:
        if not name.startswith("runs/20261207/"):
            raise ValueError("identity crosses requested session")
        target = AUTHORITY / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ASSET/name, target)
        identity_receipt[name] = sha(target)
    master["entries"] = {"20261207": entry}
    text(AUTHORITY/"latest.json", json.dumps(master, ensure_ascii=False, sort_keys=True) + "\n")
    receipt = {
        "state": "STAGED_NOT_ACTIVATED", "created_cst": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "baseline": {"release": base_manifest["release_id"], "source_commit": base_manifest["source_commit"],
                     "manifest_sha256": sha(BASE/"startup-manifest.json"), "unchanged_app_files": len(old_app_records)-len(APP_EDITS)},
        "pinned_data_commit": "43438c396615632c7083521af6eaf9717cdd36f0",
        "app_edits": {name: {"before_sha256": old_app_records[name]["sha256"], "after_sha256": sha(CODE/name)} for name in sorted(APP_EDITS)},
        "shared_edits": {name: {"before_sha256": sha(HK_CODE/name), "after_sha256": sha(CHILD/name)} for name in sorted(SHARED_EDITS)},
        "inherited_shared": inherited_shared,
        "security_master": {"date":"20261207", "run_id":entry["run_id"], "original_registry_pointer_sha256":sha(ASSET/"latest.json"),
                            "filtered_candidate_pointer_sha256":sha(AUTHORITY/"latest.json"), "files": identity_receipt},
        "research_only": True, "production_allowed": False, "orders_sent": False, "buy_gate_updated": False
    }
    text(OUT / "A_STAGE_RECEIPT.json", json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(f"prepared {len(old_app_records)} app paths, {len(APP_EDITS)} adaptations, {len(SHARED_EDITS)} exact pinned shared files")

if __name__ == "__main__":
    main()
