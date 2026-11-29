"""Read-only D30 observation. No dispatcher, producer, or publication is invoked."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import stat
import sys
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
if ROOT.name != "v4-r21-dualtrack-20261127" or HERE.name != "p0-3":
    raise RuntimeError("STAGED_OBSERVER_ROOT_MISMATCH")
sys.path[:0] = [str(ROOT), str(ROOT / "act027_20261129/rollout/staged/runtime_source")]
from observe_d30 import atomic_new_json, api_plan, observe_owner, owner_plan, production_guard, safe_fields
from run_readonly_trial import IDENTITY_HEADER, SAFE_FLAGS, SHA256
from content_projection.formal_admission_reads import formal_stage7, stage_evidence
from v4_core.runner import main_windows
from v4_core.runner.cache_lanes import read_hk_cache
from v4_core.runner.schedule import MAIN_STAGES

ZONE = ZoneInfo("Asia/Shanghai")
DAY = "2026-11-30"
STAMP = "20261130"
NEXT_DAY = "2026-12-01"
NEXT = "20261201"
LABEL = "com.lexi.v4core.r21-d30-admission-observer"
DATA = ROOT / "home/data"
JOURNAL = ROOT / "home/logs/daily_windows"
V4 = Path.home() / "Library/Application Support/com.lexi.v4.local/state"
V35 = Path.home() / "Library/Application Support/com.lexi.v35.local/state"
STAGE_OWNER = V4 / "stage"
REVIEW_OWNER = V4.parent.parent / "com.lexi.review-core.local/state"
CALENDAR = V4.parent / "candidates/v4-r2-20261125-main-daily-physical-r2/app/contracts/market_calendar_2026.json"
CALENDAR_SHA = "9e2638b69e25495478cecb6ed551713178fcb989a63ebb4ecfd59689615f0acb"
DEPLOYMENT_PATH = HERE / "DEPLOYMENT_BINDING.json"
LIMIT = 4 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{64}")
TOKEN = re.compile(r"[A-Za-z0-9_.:/-]{1,160}")
SLOTS = (
    "slot_1_preopen_research", "slot_2_preopen_pool_freeze", "slot_3_intraday_stage",
    "slot_4_a_share_daily", "slot_5_hk_and_evening", "slot_6_review_and_maint",
)
WINDOWS = {
    "07:00": (0, "preopen_research"),
    "09:25": (1, "main_preopen"),
    "09:35": (2, "main_stage"), "09:40": (2, "main_stage"), "09:45": (2, "main_stage"),
    "10:30": (2, "main_stage"), "13:15": (2, "main_stage"), "15:00": (2, "main_stage7"),
    "15:40": (3, "source_check"), "15:55": (2, "main_stage"),
    "16:10": (3, "a_daily"), "17:20": (4, "hk_ingest"), "17:30": (4, "hk_cache_write"),
    "18:00": (4, "hk_cache_read"), "19:00": (4, "evening"), "21:15": (5, "review"),
}
CHECKPOINT = "21:22"
SEALS = ("23:52", "23:54", "23:56")
API_BUILD = "/api/v4/runtime-graph/frontend-build"
RESTRICTIONS = ("production_allowed", "buy_gate_updated", "orders_sent")
TERMINAL = {"source_check": "READY", "hk_cache_write": "READY", "hk_cache_read": "READY"}


def now():
    return datetime.now(ZONE)


def moment(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}:00").replace(tzinfo=ZONE)


def parse_time(value):
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(ZONE) if at.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def compact(value):
    return value.replace("-", "") if isinstance(value, str) else ""


def as_obj(value):
    return value if isinstance(value, dict) else {}


def digest(raw):
    return sha256(raw).hexdigest()


def get_source(path, root, limit=LIMIT):
    """Read stable bounded bytes. The caller also verifies the source's formal role."""
    resolved = path.resolve(strict=True)
    if resolved != path or not resolved.is_relative_to(root):
        raise ValueError("SOURCE_PATH_ALIAS_OR_ESCAPE")
    with os.fdopen(os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        start = os.fstat(stream.fileno())
        if not stat.S_ISREG(start.st_mode) or start.st_size > limit:
            raise ValueError("SOURCE_UNBOUNDED_OR_SPECIAL")
        data = stream.read(limit + 1)
        end = os.fstat(stream.fileno())
    current = path.stat()
    stamps = {(x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns) for x in (start, end, current)}
    if len(stamps) != 1 or len(data) != start.st_size:
        raise ValueError("SOURCE_CHANGED_DURING_READ")
    return data


def bound_cal():
    try:
        raw = get_source(CALENDAR, CALENDAR.parent)
        value = json.loads(raw)
        assert digest(raw) == CALENDAR_SHA
        assert value["year"] == 2026 and value["timezone"] == "Asia/Shanghai"
        first, second = date.fromisoformat(DAY), date.fromisoformat(NEXT_DAY)
        assert second - first == timedelta(days=1)
        for market in ("a_share", "hk_securities", "hk_connect_southbound"):
            holiday_periods = value["markets"][market]["holiday_periods"]
            assert all(day.weekday() < 5 and all(
                not date.fromisoformat(item["start"]) <= day <= date.fromisoformat(item["end"])
                for item in holiday_periods
            ) for day in (first, second))
    except (OSError, ValueError, TypeError, KeyError, AssertionError):
        return {"status": "CANNOT_CONFIRM", "reason": "OWNER_CALENDAR_BYTES_OR_SESSION_UNVERIFIED"}
    return {"status": "READY", "source": str(CALENDAR), "sha256": CALENDAR_SHA,
            "trade_date": DAY, "next_session": NEXT_DAY, "markets": ["A", "HK"]}


def bound_deploy():
    binding = json.loads(get_source(DEPLOYMENT_PATH, HERE))
    for key in ("outer_candidate_manifest_sha256", "release_manifest_sha256", "isolated_core_archive_sha256"):
        if not SHA.fullmatch(binding[key]):
            raise ValueError(f"BAD_BINDING:{key}")
    manifest = ROOT / "act028_20261129/rollout_final/CANDIDATE_BINDING.json"
    outer = get_source(manifest, ROOT)
    inner = get_source(ROOT / "content_projection/formal_admission_manifest.json", ROOT)
    requirements = (
        digest(outer) == binding["outer_candidate_manifest_sha256"],
        digest(inner) == binding["release_manifest_sha256"],
        json.loads(outer).get("source_commit") == binding["source_commit"],
        json.loads(inner).get("candidate_commit_sha") == binding["source_commit"],
        binding["isolated_core_archive_sha256"] == SHA256,
        binding["production_switch"] == "NO_GO",
        binding["observation_day"] == DAY,
        binding["next_session"] == NEXT_DAY,
    )
    if not all(requirements):
        raise ValueError("DEPLOYMENT_SCOPE_MISMATCH")
    return binding


def host_action(at):
    if at.date().isoformat() != DAY:
        return None
    for clock in (*WINDOWS, CHECKPOINT, *SEALS):
        if timedelta(0) <= at - moment(clock) < timedelta(minutes=2):
            return clock
    return None


def probe(route, dates=()):
    note = {"route": route, "observed_at": now().isoformat(), "method": "GET"}
    conn = HTTPConnection("127.0.0.1", 18874, timeout=5)
    try:
        conn.request("GET", route, headers={"Accept": "application/json"})
        response = conn.getresponse()
        body = response.read(LIMIT + 1)
        note["http_status"] = response.status
        if len(body) <= LIMIT:
            note.update(sha256=digest(body), bytes=len(body))
        if response.getheader(IDENTITY_HEADER.decode()) != SHA256:
            return {**note, "status": "CORE_SOURCE_IDENTITY_MISMATCH"}, {}
        if response.status != 200 or len(body) > LIMIT:
            return {**note, "status": "NON_200_OR_UNBOUNDED"}, {}
        value = json.loads(body)
        if not isinstance(value, dict) or any(value.get(k) is True for k in RESTRICTIONS):
            return {**note, "status": "API_SCHEMA_OR_SAFETY_VIOLATION"}, {}
    except (OSError, ValueError, HTTPException):
        return {**note, "status": "API_READBACK_UNAVAILABLE"}, {}
    finally:
        conn.close()
    fields = safe_fields(value, dates)
    status = "DATE_BOUND_READBACK" if not dates or fields["date_status"] == "DATE_MATCH" else "DATE_UNVERIFIED"
    return {**note, "status": status, **fields}, value


def identity(binding):
    note, value = probe(API_BUILD)
    expected = (value.get("status") == "VERIFIED" and value.get("port", 18874) == 18874
                and value.get("production_switch") == "NO_GO"
                and value.get("release_manifest_sha256") == binding["release_manifest_sha256"]
                and value.get("candidate_commit_sha") == binding["source_commit"]
                and value.get("track") == "r21_isolated_readonly_18874"
                and value.get("source_archive_sha256") == binding["isolated_core_archive_sha256"]
                and type(value.get("pid")) is int and value.get("RESEARCH_ONLY") is True
                and all(value.get(k) is False for k in RESTRICTIONS))
    return {**note, "status": "VERIFIED" if expected else "CANDIDATE_IDENTITY_UNVERIFIED",
            **{k: value.get(k) for k in ("release_manifest_sha256", "source_archive_sha256", "candidate_commit_sha", "pid", "process_status")}}


def route_plan(clock):
    routes = dict(api_plan(clock))
    routes.pop("health", None)
    routes["tasks"] = (f"/api/v4/tasks/status?date={STAMP}", (STAMP,))
    if clock == "07:00":
        routes["preopen_slot"] = (f"/api/v4/research/preopen-slot?date={DAY}", (STAMP,))
        routes["preopen_lane"] = (f"/api/v4/research/lane?date={STAMP}", (STAMP,))
    if clock == "17:20":
        routes["review"] = (f"/api/v4/review?date={STAMP}", (STAMP,))
    if clock == "19:00":
        routes["next_preselection"] = (f"/api/v4/preselection-pools?date={NEXT}&limit=5", (NEXT,))
    if clock == "21:15":
        routes["review"] = (f"/api/v4/review?date={STAMP}", (STAMP,))
        routes["top200"] = (f"/api/v4/research/workbench/days/{DAY}/top200", (STAMP,))
        routes["stage7"] = (f"/api/v4/workbench/stage?date={STAMP}&stage=STAGE_1445_1500&market=A&limit=20", (STAMP,))
    return routes


def owner_reads(clock):
    plan = owner_plan(clock)
    if clock == "07:00":
        plan["slot1_owner_observation"] = (V35, f"data/receipts/research/hourly/live/{STAMP}/0700.json", (STAMP,))
    result = {name: observe_owner(*entry) for name, entry in plan.items()}
    hhmm = clock.replace(":", "")
    for name, root in (("v4", V4), ("v35", V35)):
        folder = f"dispatcher/receipts/live/{STAMP}/{hhmm}"
        directory = root / folder
        if not directory.is_dir():
            result[name + "_owner_dispatch"] = {"status": "SOURCE_MISSING", "path": str(directory)}
            continue
        entries = []
        allowed = re.compile(r"[A-Za-z0-9_-]{1,100}\.dispatch-receipt\.json")
        for path in sorted(directory.glob("*.dispatch-receipt.json"))[:24]:
            if allowed.fullmatch(path.name):
                entries.append(observe_owner(root, f"{folder}/{path.name}", (STAMP,)))
        result[name + "_owner_dispatch"] = {"status": "OWNER_REFERENCE_ONLY", "entries": entries}
    if clock in ("07:00", "09:25", "21:15"):
        result["bound_calendar"] = bound_cal()
    return result


def journal(clock):
    filename = f"{DAY}_{clock.replace(':', '')}.jsonl"
    path = JOURNAL / filename
    receipt = {"path": str(path), "observed_at": now().isoformat()}
    try:
        raw = get_source(path, JOURNAL)
        lines = raw.splitlines(keepends=True)
        if not lines or not raw.endswith(b"\n"):
            raise ValueError("JOURNAL_TORN_OR_EMPTY")
        rows = [json.loads(line) for line in lines]
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError("JOURNAL_ROW_SCHEMA")
    except FileNotFoundError:
        return {**receipt, "status": "SOURCE_MISSING"}, []
    except (OSError, ValueError):
        return {**receipt, "status": "SOURCE_INVALID"}, []
    final = rows[-1]
    fields = ("attempt_id", "run_id", "phase", "slot_id", "window", "trade_date", "delay_seconds",
              "timing_status", "scheduled_for", "observed_at", "schedule_status", "evidence_observed_through",
              "dated_inputs_sha256", "release_manifest_sha256", "candidate_commit_sha", "execution_mode")
    return {**receipt, "status": "READ_BACK", "sha256": digest(raw), "bytes": len(raw),
            "source_line_count": len(rows), "terminal_sha256": digest(lines[-1]),
            "terminal": {k: final.get(k) for k in fields if k in final}}, rows


def latest_terminal(clock, rows, binding, asof):
    """Success requires an original in-window RUNNING entry for the same natural attempt."""
    if not rows:
        return {}, ["CANDIDATE_DISPATCHER_JOURNAL_UNAVAILABLE"]
    final = rows[-1]
    slot, phase = WINDOWS[clock]
    key = final.get("attempt_id")
    bound_release = binding["release_manifest_sha256"]
    same = [row for row in rows if row.get("attempt_id") == key]
    first = next((row for row in same[:-1] if row.get("schedule_status") == "RUNNING"), {})
    start = moment(clock)
    scheduled = parse_time(final.get("scheduled_for"))
    triggered = parse_time(first.get("observed_at"))
    finished = parse_time(final.get("evidence_observed_through"))
    inferred_delay = (triggered - start).total_seconds() if triggered is not None else -1
    workload = as_obj(final.get("workload"))
    run_id = final.get("run_id") or workload.get("run_id") or workload.get("execution_ref")
    inputs_sha = final.get("dated_inputs_sha256")
    gaps = []
    if final.get("schedule_status") != TERMINAL.get(phase, "DONE"):
        gaps.append("DISPATCHER_TERMINAL_NOT_SUCCESS")
    for item in (first, final):
        if (item.get("phase") != phase or item.get("slot_id") != SLOTS[slot]
                or item.get("window") != clock or compact(item.get("trade_date")) != STAMP
                or item.get("release_manifest_sha256") != bound_release
                or item.get("candidate_commit_sha") != binding["source_commit"]
                or (item.get("execution_mode") or item.get("dispatch_mode")) != "NATURAL"
                or any(item.get(k) is True for k in RESTRICTIONS)):
            gaps.append("DISPATCHER_VERSION_PHASE_DATE_OR_MODE_UNBOUND")
    if (not isinstance(key, str) or not TOKEN.fullmatch(key) or not isinstance(run_id, str)
            or not TOKEN.fullmatch(run_id)):
        gaps.append("DISPATCHER_ATTEMPT_OR_RUN_UNBOUND")
    if (scheduled != start or not 0 <= inferred_delay <= 120
            or first.get("delay_seconds") != inferred_delay
            or first.get("timing_status") != ("ON_TIME" if inferred_delay < 60 else "LATE_DISPATCH")
            or finished is None or triggered is None or not triggered <= finished <= asof
            or finished.date().isoformat() != DAY):
        gaps.append("DISPATCHER_NATURAL_TIME_UNVERIFIED")
    if not isinstance(inputs_sha, str) or not SHA.fullmatch(inputs_sha):
        gaps.append("DISPATCHER_DATED_INPUT_SHA_UNBOUND")
    return final, list(dict.fromkeys(gaps))


def stage_read(clock):
    point = tuple(map(int, clock.split(":")))
    main = MAIN_STAGES.get(point)
    if main is None:
        return {}
    stage = main.stage_id
    facts = {}
    if clock != "15:55":
        facts["A"] = stage_evidence(STAGE_OWNER, date.fromisoformat(DAY), stage)[0]
    if clock in ("09:25", "15:55"):
        try:
            receipt, owner = main_windows.observe_stage_receipt(
                STAGE_OWNER, moment(clock), stage, moment(clock) + timedelta(minutes=3))
            rows, selection = main_windows._read_selection(
                STAGE_OWNER, DAY, stage, "HK", owner["selection_artifacts"]["HK_CONNECT"])
            raw, source = main_windows._read_raw(STAGE_OWNER, DAY, stage, "HK", selection["raw_artifact_sha256"])
            ready = (selection["status"] == selection["source_status"] == source["status"] == "READY"
                     and bool(rows) and source["requested_rows"] == selection["source_rows"] == len(raw)
                     and main_windows._raw_cutoff_verified(raw, source, DAY, stage, "HK"))
            facts["HK"] = {"status": "READY" if ready else "CANNOT_CONFIRM", "owner_sha256": receipt.sha256,
                           "selection": {key: selection[key] for key in ("artifact", "manifest", "receipt")},
                           "row_count": len(rows), "run_id": selection["run_id"]}
        except (OSError, ValueError, KeyError, TypeError):
            facts["HK"] = {"status": "CANNOT_CONFIRM", "reason": "HK_FORMAL_OWNER_SELECTION_UNAVAILABLE"}
    if clock == "15:00":
        facts["formal_stage7"] = formal_stage7(DATA, date.fromisoformat(DAY))
    return facts


def positive(value):
    return type(value) is int and value > 0


def ref(root, path, sha):
    """Reopen a previously bound artifact. Do not infer authority from a filename."""
    if not isinstance(path, str) or not path or not isinstance(sha, str) or not SHA.fullmatch(sha):
        return {}
    candidate = root / path
    if not candidate.is_relative_to(root) or ".." in candidate.parts:
        return {}
    try:
        raw = get_source(candidate, root)
    except (OSError, ValueError):
        return {}
    return {"path": str(candidate), "sha256": sha, "bytes": len(raw)} if digest(raw) == sha else {}


def publication(value):
    return ref(DATA, value.get("publication_path"), value.get("publication_sha256"))


def a_daily_refs(value):
    history = DATA / "history"
    refs = {key: ref(history, value.get(f"history_{key}_path"), value.get(f"history_{key}_sha256"))
            for key in ("delta", "checkpoint")}
    if not all(refs.values()):
        return {}
    records = {key: json.loads(get_source(Path(item["path"]), history)) for key, item in refs.items()}
    checkpoint, delta = records["checkpoint"], records["delta"]
    if (checkpoint.get("schema") != "v4_core.a_daily_checkpoint.v1"
            or delta.get("schema") != "v4_core.a_daily_delta.v1"
            or checkpoint.get("trade_date") != delta.get("trade_date") or delta.get("trade_date") != DAY
            or checkpoint.get("delta") != {"path": value["history_delta_path"], "sha256": refs["delta"]["sha256"]}
            or delta.get("source_identity") != value.get("source_identity")
            or not positive(checkpoint.get("accepted_count"))):
        return {}
    return refs


def inspect_review(api, terminal, calendar):
    value = api.get("review", {})
    detail = as_obj(value.get("data"))
    run_id = detail.get("run_id")
    sha = detail.get("publication_sha256")
    refs = {"review_core": ref(DATA, f"review_core/{DAY}.json", sha)}
    inputs = as_obj(detail.get("inputs"))
    for name in ("fupan", "hk_close"):
        refs[name] = publication(as_obj(inputs.get(name)))
    source = as_obj(inputs.get("a_share_daily"))
    refs["a_share_daily"] = a_daily_refs(source)
    refs["stage7"] = formal_stage7(DATA, date.fromisoformat(DAY))
    selector = as_obj(source.get("selector_metadata"))
    refs["selector_metadata"] = ref(DATA, selector.get("path"), selector.get("sha256"))
    owner_report = as_obj(value.get("native_2115"))
    own_path = as_obj(owner_report.get("receipt"))
    refs["native_owner_receipt"] = ref(REVIEW_OWNER, own_path.get("path"), own_path.get("sha256"))
    matching_bundle = False
    if refs["review_core"]:
        raw = json.loads(get_source(Path(refs["review_core"]["path"]), DATA))
        matching_bundle = raw == {k: v for k, v in detail.items() if k != "publication_sha256"}
    counts = as_obj(detail.get("a_share_counts"))
    a_review = as_obj(as_obj(value.get("market_reviews")).get("A"))
    a_count = a_review.get("row_count") or len(a_review.get("core_stocks") or ())
    formal = value.get("status") == "GENERATED" and detail.get("status") == "READY"
    sources_ready = (all(as_obj(inputs.get(key)).get("status") == "READY"
                         for key in ("fupan", "hk_close", "a_share_daily", "stage7"))
                     and all(refs[key] for key in ("review_core", "selector_metadata", "fupan", "hk_close", "a_share_daily"))
                     and refs["stage7"]["status"] == "READY"
                     and as_obj(inputs.get("stage7")).get("registry_sha256") == refs["stage7"].get("registry_sha256"))
    ready = (formal and compact(value.get("trade_date")) == STAMP and bool(run_id)
             and run_id == value.get("plan_run_id") == as_obj(terminal.get("workload")).get("run_id")
             and matching_bundle and sources_ready and calendar["status"] == "READY"
             and positive(a_count) and positive(counts.get("top200")) and positive(counts.get("workbench")))
    return {"status": "READY" if ready else "CANNOT_CONFIRM", "published_bundle_reopened": matching_bundle,
            "record_status": value.get("status"), "formal_bundle_status": detail.get("status"),
            "a_review_row_count": a_count, "source_statuses": {k: as_obj(v).get("status") for k, v in inputs.items()},
            "resolved_bindings": refs}


def folded_proof(clock, paired, dated_inputs):
    point = tuple(map(int, clock.split(":")))
    if point not in MAIN_STAGES:
        return {}
    result = {}
    for task in MAIN_STAGES[point].tasks:
        item = as_obj(as_obj(paired.get("folded_tasks")).get(task.verify_at))
        observed = parse_time(item.get("observed_at"))
        entries = {key: as_obj(item.get(key)) for key in ("artifact", "receipt")}
        identity = {key: ref(dated_inputs, entry.get("path"), entry.get("sha256")) for key, entry in entries.items()}
        ready = (item.get("status") == "READY" and item.get("task") == task.name
                 and observed is not None and moment(task.starts) <= observed <= moment(task.expires)
                 and all(identity.values()))
        result[task.verify_at] = {"status": "READY" if ready else "CANNOT_CONFIRM", **identity}
    return result


def declared_inputs(terminal):
    root = DATA / "inputs" / DAY
    path = terminal.get("dated_inputs_path")
    if isinstance(path, str) and (DATA / path).name == "inputs.json" and ".." not in Path(path).parts:
        observed = ref(DATA, path, terminal.get("dated_inputs_sha256"))
        if observed:
            return Path(observed["path"]).parent, observed
    return root, ref(root, "inputs.json", terminal.get("dated_inputs_sha256"))


def business(clock, api, api_facts, owners, selection, terminal, asof):
    work, paired = (as_obj(terminal.get(key)) for key in ("workload", "paired_workloads"))
    dated_inputs, inputs_fact = declared_inputs(terminal)
    proof = {"same_day_dated_inputs": inputs_fact}
    gaps = []
    if not inputs_fact:
        gaps.append("DATED_INPUT_ARTIFACT_NOT_REOPENED")
    if api_facts.get("tasks", {}).get("status") != "DATE_BOUND_READBACK":
        gaps.append("CANDIDATE_TASK_STATUS_DATE_UNVERIFIED")
    if selection:
        proof["formal_selection"] = selection
        proof["folded_tasks"] = folded_proof(clock, paired, dated_inputs)
        if (work.get("status") != "DONE" or not all(x["status"] == "READY" for x in selection.values())
                or not all(x["status"] == "READY" for x in proof["folded_tasks"].values())
                or api_facts.get("stage", {}).get("status") != "DATE_BOUND_READBACK"):
            gaps.append("FORMAL_STAGE_OR_FOLDED_OWNER_EVIDENCE_UNVERIFIED")
        return gaps, proof
    if clock == "07:00":
        status_api = api.get("tasks", {})
        task = next((row for row in status_api.get("timeline_nodes", [])
                     if row.get("slot_id") == SLOTS[0]), {})
        execution_ref = work.get("execution_ref")
        native_matches = (
            compact(status_api.get("business_date")) == STAMP
            and bool(task.get("run_id"))
            and task.get("run_id") == work.get("run_id")
            and bool(execution_ref) and task.get("execution_ref") == execution_ref
            and task.get("status") == work.get("status")
            and terminal.get("execution_mode") == "NATURAL"
            and bool(terminal.get("candidate_commit_sha"))
        )
        proof["native_slot_receipt_readback"] = {
            "status": "DATE_AND_EXECUTION_REF_MATCH" if native_matches else "CANNOT_CONFIRM",
            "run_id": task.get("run_id"), "execution_ref": task.get("execution_ref"),
            "database_status": task.get("status"),
            "candidate_commit_sha": terminal.get("candidate_commit_sha"),
            "execution_mode": terminal.get("execution_mode"),
        }
        if not native_matches:
            gaps.append("NATIVE_SLOT_RECEIPT_READBACK_UNVERIFIED")
        readback = api.get("preopen_slot", {})
        execution = as_obj(readback.get("execution"))
        counts = as_obj(readback.get("counts"))
        states = as_obj(readback.get("source_states"))
        source_status = {
            name: (as_obj(value).get("status") if isinstance(value, dict) else value)
            for name, value in states.items()
        }
        proof["preopen_evidence"] = {"source_states": source_status, "count_fields": counts,
                                     "execution_mode": execution.get("execution_mode")}
        matching = execution.get("run_id") == work.get("run_id")
        source_refs = as_obj(readback.get("source_identities"))
        source_read = {}
        for key in ("announcements", "morning_news", "us_market"):
            item = as_obj(source_refs.get(key))
            source_read[key] = ref(dated_inputs, item.get("path"), item.get("sha256"))
        cutoff = parse_time(execution.get("cutoff_at"))
        market_session = compact(as_obj(source_refs.get("us_market")).get("market_session_date"))
        availability = parse_time(as_obj(source_refs.get("us_market")).get("available_at"))
        ready = (native_matches and api_facts.get("preopen_slot", {}).get("status") == "DATE_BOUND_READBACK"
                 and api_facts.get("preopen_lane", {}).get("status") == "DATE_BOUND_READBACK"
                 and source_status.get("announcements") in ("READY", "COMPLETE_EMPTY")
                 and source_status.get("morning_news") == source_status.get("us_market") == "READY"
                 and all(source_read.values()) and cutoff == moment(clock)
                 and availability is not None and availability <= cutoff and len(market_session) == 8
                 and market_session < STAMP and execution.get("execution_mode") == "NATURAL"
                 and execution.get("status") == work.get("status") == "DONE" and matching)
        proof["preopen_source_readbacks"] = source_read
        if not ready:
            gaps.append("PREOPEN_NATURAL_RUN_OR_0700_SOURCE_CUTOFF_UNVERIFIED")
    elif clock == "15:40":
        formal = formal_stage7(DATA, date.fromisoformat(DAY))
        proof["formal_stage7"] = formal
        if (formal["status"] != "READY" or work.get("status") != "READY"
                or work.get("registry_sha256") != formal.get("registry_sha256")):
            gaps.append("SAME_DAY_STAGE7_SOURCE_NOT_READY")
    elif clock == "16:10":
        downstream = as_obj(work.get("downstream"))
        close = as_obj(paired.get("hk_connect_close_review"))
        proof["a_daily"] = a_daily_refs(work)
        proof["hk_close"] = publication(close)
        if (work.get("status") != close.get("status") or close.get("status") != "READY"
                or downstream.get("status") != "DONE" or downstream.get("top200_reference_status") != "READY"
                or not positive(downstream.get("top200_count"))
                or not all(api_facts.get(key, {}).get("status") == "DATE_BOUND_READBACK"
                           for key in ("workbench_day", "top200"))
                or not proof["a_daily"] or not proof["hk_close"]):
            gaps.append("A_DAILY_OR_HK_CLOSE_OR_TOP200_NOT_READY")
    elif clock == "17:20":
        detail = as_obj(work.get("detail"))
        owner = owners.get("hk_daily_producer", {})
        bits = detail.get("numeric_bits") or detail.get("volume_bits")
        proof["hk_bars_receipt"] = owner
        if (work.get("status") != "DONE" or bits != 64 or not positive(detail.get("hk_ingested_accepted"))
                or owner.get("status") != "DATE_BOUND_READBACK"
                or detail.get("bars_receipt_sha256") != owner.get("sha256")):
            gaps.append("HK_64_BIT_BARS_RECEIPT_UNVERIFIED")
    elif clock in ("17:30", "18:00"):
        try:
            cache, rows = read_hk_cache(DATA, DAY, NEXT_DAY, asof=asof)
            pairs = ("cache_sha256", "source_binding_sha256", "source_identity")
            same = all(cache[key] == work.get(key) for key in pairs)
            proof["hk_cache"] = {key: cache[key] for key in pairs} | {"row_count": len(rows)}
        except (OSError, ValueError, KeyError, TypeError):
            same = False
        if work.get("status") != "READY" or not same or not rows:
            gaps.append("SAME_MARKET_DATE_HK_CACHE_HASH_UNVERIFIED")
    elif clock == "19:00":
        next_observation = as_obj(paired.get("next_day_observation"))
        proof["announcement_publication"] = publication(work)
        proof["next_day_observation"] = publication(next_observation)
        if (work.get("status") != "READY" or next_observation.get("status") != "READY"
                or not proof["announcement_publication"] or not proof["next_day_observation"]
                or not all(api_facts.get(key, {}).get("status") == "DATE_BOUND_READBACK"
                           for key in ("research_cards", "next_preselection"))):
            gaps.append("HOURLY_ANNOUNCEMENT_OR_NEXT_DAY_OBSERVATION_UNVERIFIED")
    else:
        proof["formal_close_review"] = inspect_review(api, terminal, owners["bound_calendar"])
        if proof["formal_close_review"]["status"] != "READY":
            gaps.append("FORMAL_REVIEW_NOT_REOPENED")
    return gaps, proof


def sample(clock, binding):
    at = now()
    initial = identity(binding)
    owner = owner_reads(clock)
    journal_fact, records = journal(clock)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(probe, route, dates) for key, (route, dates) in route_plan(clock).items()}
        facts, api = {}, {}
        for key, future in futures.items():
            facts[key], api[key] = future.result()
    final = identity(binding)
    terminal, gaps = latest_terminal(clock, records, binding, at)
    if (initial["status"] != "VERIFIED" or final["status"] != "VERIFIED"
            or initial.get("pid") != final.get("pid")):
        gaps.append("CANDIDATE_IDENTITY_DRIFT_OR_RESTART_DURING_READ")
    try:
        selection = stage_read(clock)
        followup, proof = business(clock, api, facts, owner, selection, terminal, at)
    except (OSError, ValueError, KeyError, TypeError):
        followup, proof = ["MALFORMED_OR_CHANGED_BUSINESS_EVIDENCE"], {}
    full_gaps = [*gaps, *followup]
    return {"window": clock, "snapshot_at": at.isoformat(), "runtime_start": initial, "runtime_final": final,
            "dispatcher": journal_fact, "owner_sources": owner, "business_api": facts,
            "proof": proof, "gaps": full_gaps, "natural_evidence_eligible": not full_gaps}


def finalize(binding, checkpoint):
    path = HERE / "data" / ("CHECKPOINT_2122.json" if checkpoint else "D30_NATURAL_ADMISSION_OBSERVATION.json")
    if path.exists():
        if path.is_symlink():
            raise RuntimeError("OBSERVER_RECEIPT_ALIAS")
        return path
    guard_result = production_guard()
    slots = {slot: {"required": [], "eligible": 0} for slot in SLOTS}
    by_window = {}
    captured = 0
    cache_facts = {}
    for clock, (slot_index, _) in WINDOWS.items():
        frame = HERE / "data/window_receipts" / f"{clock.replace(':', '')}.json"
        slot = slots[SLOTS[slot_index]]
        slot["required"].append(clock)
        try:
            raw = get_source(frame, HERE / "data")
            row = json.loads(raw)
            started = parse_time(row.get("launch_started_at"))
            valid = (started is not None and host_action(started) == clock and row.get("window") == clock
                     and row.get("release_manifest_sha256") == binding["release_manifest_sha256"]
                     and row.get("candidate_commit_sha") == binding["source_commit"])
        except (OSError, ValueError, TypeError):
            valid = False
        observed = sample(clock, binding)
        if valid:
            captured += 1
        else:
            observed["gaps"].append("IN_WINDOW_HOST_LAUNCH_RECEIPT_MISSING_OR_INVALID")
        if guard_result.get("status") != "PASS":
            observed["gaps"].append("REDLINE_GUARD_UNVERIFIED")
        if clock in ("17:30", "18:00"):
            cache_facts[clock] = observed["proof"].get("hk_cache")
        observed["natural_evidence_eligible"] = not observed["gaps"]
        if valid:
            observed["host_window_receipt_sha256"] = digest(raw)
        by_window[clock] = observed
    if not cache_facts.get("18:00") or cache_facts["18:00"] != cache_facts.get("17:30"):
        for clock in ("17:30", "18:00"):
            by_window[clock]["gaps"].append("HK_CACHE_WRITE_READ_PAIR_MISMATCH")
            by_window[clock]["natural_evidence_eligible"] = False
    for clock, row in by_window.items():
        slot_index, _ = WINDOWS[clock]
        slots[SLOTS[slot_index]]["eligible"] += int(row["natural_evidence_eligible"])
    for slot in slots.values():
        slot["natural_evidence_eligible"] = slot["eligible"] == len(slot["required"])
    counts = {"required_windows": len(WINDOWS), "host_windows_observed": captured,
              "windows_evidence_eligible": sum(x["natural_evidence_eligible"] for x in by_window.values()),
              "slots_evidence_eligible": sum(x["natural_evidence_eligible"] for x in slots.values()),
              "required_slots": len(SLOTS)}
    atomic_new_json(path, {"status": "CHECKPOINT_ONLY" if checkpoint else "SEALED_READ_ONLY_OBSERVATION",
                           "observation_day": DAY, "sealed_at": now().isoformat(),
                           "scope": "NATURAL_EVIDENCE_COLLECTION_ONLY", "binding": binding,
                           "windows": by_window, "slots": slots, "counts": counts,
                           "production_guard": guard_result, "formal_close_review": by_window["21:15"]["proof"],
                           "natural_verified": False, "observer_production_switch": "NO_GO", **SAFE_FLAGS})
    return path


def control():
    current = now()
    clock = host_action(current)
    if clock is None or os.getppid() != 1:
        return {"status": "NOT_RUN", "reason": "OUTSIDE_NATURAL_GATE", "at": current.isoformat()}
    binding = bound_deploy()
    if bound_cal()["status"] != "READY":
        return {"status": "CANNOT_CONFIRM", "reason": "UNVERIFIED_OWNER_CALENDAR", "at": current.isoformat()}
    if clock == CHECKPOINT or clock in SEALS:
        receipt = finalize(binding, checkpoint=clock == CHECKPOINT)
    else:
        receipt = HERE / "data/window_receipts" / f"{clock.replace(':', '')}.json"
        if not receipt.exists():
            initial = sample(clock, binding)
            try:
                atomic_new_json(receipt, {"status": "READ_ONLY_HOST_WINDOW_SAMPLE", "window": clock,
                                          "launch_started_at": current.isoformat(), "initial_readback": initial,
                                          "release_manifest_sha256": binding["release_manifest_sha256"],
                                          "candidate_commit_sha": binding["source_commit"],
                                          "natural_verified": False, **SAFE_FLAGS})
            except FileExistsError:
                pass
    return {"status": "EVIDENCE_WRITTEN_OR_ALREADY_PRESENT", "path": str(receipt),
            "sha256": digest(get_source(receipt, HERE)), "at": now().isoformat()}


def selfcheck():
    binding = bound_deploy()
    assert len(WINDOWS) == 16 and {item[0] for item in WINDOWS.values()} == set(range(6))
    assert bound_cal()["status"] == "READY"
    assert host_action(moment("07:00") - timedelta(seconds=1)) is None
    assert host_action(moment("07:00") + timedelta(seconds=119)) == "07:00"
    assert host_action(moment("07:00") + timedelta(seconds=120)) is None
    assert host_action(moment("21:15") + timedelta(days=1)) is None
    assert host_action(moment("21:22")) == CHECKPOINT
    assert all(host_action(moment(clock)) == clock for clock in SEALS)
    for clock, (slot, phase) in WINDOWS.items():
        start = moment(clock)
        row = {
            "phase": phase, "slot_id": SLOTS[slot], "window": clock, "trade_date": DAY,
            "release_manifest_sha256": binding["release_manifest_sha256"],
            "candidate_commit_sha": binding["source_commit"],
            "execution_mode": "NATURAL", "scheduled_for": start.isoformat(),
            "attempt_id": "sample-attempt-1", "observed_at": start.isoformat(),
            "delay_seconds": 0, "timing_status": "ON_TIME", "run_id": "sample-run-1",
            "dated_inputs_sha256": "a" * 64, **SAFE_FLAGS,
        }
        initial = {**row, "schedule_status": "RUNNING"}
        final = {**row, "schedule_status": TERMINAL.get(phase, "DONE"),
                 "evidence_observed_through": (start + timedelta(seconds=33)).isoformat()}
        sampled = start + timedelta(seconds=90)
        assert not latest_terminal(clock, [initial, final], binding, sampled)[1]
        for invalid in ("PARTIAL", "CANNOT_CONFIRM", "FAILED", "RUNNING", "NO_DUE_WORKLOADS"):
            assert latest_terminal(clock, [initial, {**final, "schedule_status": invalid}], binding, sampled)[1]
        assert latest_terminal(clock, [initial, {**final, "execution_mode": "BACKFILL"}], binding, sampled)[1]
        assert latest_terminal(clock, [initial, {**final, "release_manifest_sha256": "b"*64}], binding, sampled)[1]
        assert latest_terminal(clock, [initial, {**final, "candidate_commit_sha": "c"*40}], binding, sampled)[1]
        assert latest_terminal(clock, [initial, {**final, "attempt_id": "new-attempt"}], binding, sampled)[1]
        assert latest_terminal(clock, [initial, {**final, "trade_date": "2026-11-27"}], binding, sampled)[1]
        assert latest_terminal(clock, [final], binding, sampled)[1]
        assert latest_terminal(clock, [initial, final], binding, start)[1]
    dry = inspect_review({"review": {"status": "GENERATED", "trade_date": STAMP}}, {}, bound_cal())
    assert dry["status"] == "CANNOT_CONFIRM"
    return {"status": "PASS_SYNTHETIC_ONLY", "windows": len(WINDOWS), "slots": len(SLOTS),
            "negative_cases_per_window": 11, "natural_verified": False}


def readiness():
    binding = bound_deploy()
    candidate = identity(binding)
    def deny_seal_write():
        name = HERE / ".sandbox_denial_probe"
        try:
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except PermissionError:
            return True
        os.close(descriptor)
        name.unlink()
        return False
    calendar, guard = bound_cal(), production_guard()
    sandbox_read_only = deny_seal_write()
    ready = (guard["status"] == "PASS" and candidate["status"] == "VERIFIED"
             and calendar["status"] == "READY" and sandbox_read_only
             and Path("/etc/localtime").resolve().as_posix().endswith("/Asia/Shanghai"))
    return {"status": "READY_TO_ENROLL" if ready else "CANNOT_CONFIRM",
            "configuration_only": True, "candidate": candidate, "session_calendar": calendar,
            "outside_output_write_denied": sandbox_read_only, "guard": guard, "anchors": list(WINDOWS),
            "rollup_slots": len(SLOTS), "checkpoint": CHECKPOINT, "seal_anchors": SEALS,
            "natural_verified": False, **SAFE_FLAGS}


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--selfcheck", action="store_true")
    actions.add_argument("--readiness", action="store_true")
    actions.add_argument("--readback-canary", action="store_true")
    args = parser.parse_args()
    if args.readback_canary:
        binding = bound_deploy()
        samples = [sample(clock, binding) for clock in ("07:00", "15:55", "17:30", "21:15")]
        assert all(x["runtime_start"]["status"] == x["runtime_final"]["status"] == "VERIFIED"
                   and not x["natural_evidence_eligible"] for x in samples)
        output = {"status": "PASS_READ_ONLY_CANARY", "samples": [
            {"window": x["window"], "dispatcher": x["dispatcher"]["status"], "gaps": x["gaps"]}
            for x in samples], "natural_verified": False, **SAFE_FLAGS}
    else:
        output = selfcheck() if args.selfcheck else readiness() if args.readiness else control()
    print(json.dumps(output, ensure_ascii=False, allow_nan=False), flush=True)
    raise SystemExit(output["status"] == "CANNOT_CONFIRM")
