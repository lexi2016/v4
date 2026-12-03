#!/usr/bin/env python3
"""ACT086 V1.3 independent research recorder. V1 strategy functions are immutable dependencies."""
from argparse import ArgumentParser
from contextlib import closing
from datetime import date, datetime, time
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

VERSION = "ACT086_FORWARD_RECORDER_V1_3"
BASE_RELEASE = "efa2c445a71202d9a21f5975446353ceafd1ca35c05d5363aa2f8ae77a24fdba"
BASE_SOURCE = "b5a2fad5d7c21bd231afd9f93827b82076cefab2b827a5a5a84635c073cc663e"
CONTRACT = "901807c86a75f931c89783eaf1fa1bfbdefb6fa40d5873a908fbd12c7479b42c"
GUARDS = {"RESEARCH_ONLY": True, "S_FIT": 0, "B_FIT": 0, "PRODUCTION_ALLOWED": False,
          "buy_gate_updated": False, "orders_sent": False}
ARMS = ("MODE_A_CORE", "MODE_A_STRICT_B2")
LOCAL = ZoneInfo("Asia/Shanghai")
HASH = re.compile(r"[0-9a-f]{64}")
MODE = "LATE_EVIDENCE_RESEARCH_REBUILD"
CLEAN_EPOCH = "CLEAN_RESTART_EPOCH"
BASELINE_EPOCH = "V1_BASELINE_EPOCH"
EARLIEST_CLEAN_START = 20261204
ENGINEERING_SESSIONS = 20
EPOCH_KEYS = ("run_epoch_mode", "run_epoch_start_date", "excluded_pre_epoch_sessions")
RUN_RELEASE_KEYS = set(EPOCH_KEYS) | {"version", "base_release_sha256", "mechanical_contract_sha256", "recorder_sha256",
                    "prev_release_sha256", "signed_at", "sessions", "official_calendar"}
CUSTODY_VERSION = "ACT086_V12_RECOVERY_CUSTODY_V1"
REPO_ROOT = Path(__file__).resolve().parents[2]
TABLES = {"DAILY": ("mechanical", "session", "digest"),
          "RECOVERY": ("recovery_events", "recovery_event_id", "event_hash"),
          "HANDOVER": ("release_chain_handovers", "handover_id", "handover_sha256")}


def encoded(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return sha256(encoded(obj).encode()).hexdigest()


def checked(path, expected):
    if not isinstance(expected, str) or not HASH.fullmatch(expected):
        raise ValueError("An externally pinned SHA-256 is required")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {path.name}")
    return raw


def load_v1(repo):
    source = repo / "verification/act086_frozen_contract"
    checked(source / "run_act086_forward_paper_recorder.py", BASE_SOURCE)
    sys.path.insert(0, str(source))
    import run_act086_forward_paper_recorder as v1
    if Path(v1.__file__).resolve() != (source / "run_act086_forward_paper_recorder.py").resolve():
        raise ValueError("V1 import shadowed the pinned recorder")
    return v1


def stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("Timestamp needs an explicit offset")
    return t.astimezone(LOCAL)


def day_at(t):
    return int(t.strftime("%Y%m%d"))


def clock(session, hour, minute=0):
    return datetime.combine(date.fromisoformat(str(session)), time(hour, minute), LOCAL).isoformat()


def signed_day_list(days):
    if not isinstance(days, list) or not days or any(type(d) is not int for d in days):
        raise ValueError("Invalid signed sessions")
    if sorted(set(days)) != days or any(date.fromisoformat(str(d)).weekday() >= 5 for d in days):
        raise ValueError("Signed sessions need unique ordered weekdays")
    return days


def validate_base(base, contract):
    if (base["version"] != 1 or base["task"] != "ACT086" or base["status"] != "SIGNED_RECORDING_RELEASE"
            or base["contract_sha256"] != CONTRACT or contract["guards"] != GUARDS
            or contract["forward_arm_exit"] != dict.fromkeys(ARMS, "EXIT_1_T10")):
        raise ValueError("Frozen V1 contract or guards mismatch")
    days = signed_day_list(base["sessions"])
    if base["first_complete_trade_date"] != days[0] or base["engineering_only_first_20_signal_sessions"] != days[:20]:
        raise ValueError("Frozen signal-window bounds mismatch")


def load_base(args, v1):
    base = json.loads(checked(args.v1_release, BASE_RELEASE))
    contract = json.loads(checked(args.contract, CONTRACT))
    validate_base(base, contract)
    v1.verify_digests(Path(v1.__file__).parent, base["recording_source_sha256"])
    for k in ("original_QA_verified_source_sha256", "forward_additional_baseline_source_sha256"):
        v1.verify_digests(args.repo, contract[k])
    if args.command != "verify":
        v1.verify_digests(args.owner, base["canonical_owner_source_sha256"])
        checked(args.interface, base["canonical_interface_sha256"])
    if v1.runtime_versions() != base["runtime_versions"]:
        raise ValueError("V1 runtime versions changed")
    return base


def current_source_sha():
    return sha256(Path(__file__).read_bytes()).hexdigest()


def calendar_material(calendar, days, signed_at):
    if not isinstance(calendar, dict) or set(calendar) != {"dates", "source_documents", "source_explanation"}:
        raise ValueError("Official calendar source evidence missing")
    if calendar["dates"] != days or not isinstance(calendar["source_explanation"], str) or not calendar["source_explanation"].strip():
        raise ValueError("Calendar proof does not bind exact appended dates")
    hosts = []
    for doc in calendar["source_documents"]:
        if set(doc) != {"url", "sha256", "public_available_at"}:
            raise ValueError("Official calendar source document needs URL, SHA and publication clock")
        url = urlparse(doc["url"])
        if (url.scheme != "https" or url.netloc not in {"www.sse.com.cn", "www.szse.cn"}
                or not url.path.startswith("/disclosure/") or not HASH.fullmatch(doc["sha256"])
                or stamp(doc["public_available_at"]) > signed_at):
            raise ValueError("Unverified official calendar source")
        hosts.append(url.netloc)
    if sorted(hosts) != ["www.sse.com.cn", "www.szse.cn"]:
        raise ValueError("Both exchanges must be bound by the signed release")


def epoch_identity(base, clean_start=None):
    official = base["sessions"]
    if clean_start is not None and (type(clean_start) is not int or clean_start < EARLIEST_CLEAN_START
                                    or clean_start // 10000 != 2026 or clean_start not in official):
        raise ValueError("Clean restart T0 must be a signed 2026 session on or after 2026-12-04")
    start = official[0] if clean_start is None else clean_start
    return {"run_epoch_mode": BASELINE_EPOCH if clean_start is None else CLEAN_EPOCH,
            "run_epoch_start_date": start, "excluded_pre_epoch_sessions": official[:official.index(start)]}


def epoch_window(release):
    return {"first_complete_trade_date": release["run_epoch_start_date"],
            "engineering_only_first_20_signal_sessions": release["sessions"][:ENGINEERING_SESSIONS]}


def validate_release(release, base, now, previous=None, prev_sha=None):
    if (set(release) != RUN_RELEASE_KEYS or release["version"] != VERSION
            or release["base_release_sha256"] != BASE_RELEASE
            or release["mechanical_contract_sha256"] != CONTRACT
            or release["recorder_sha256"] != current_source_sha()):
        raise ValueError("V1.3 release identity, recorder pin or mechanical contract mismatch")
    signed = stamp(release["signed_at"])
    if not stamp(base["frozen_at_shanghai"]) <= signed <= now:
        raise ValueError("Invalid release signature clock")
    days = signed_day_list(release["sessions"])
    if previous is None:
        mode = release["run_epoch_mode"]
        start = release["run_epoch_start_date"]
        if mode not in (CLEAN_EPOCH, BASELINE_EPOCH) or type(start) is not int:
            raise ValueError("Invalid independent initial release epoch")
        expected = epoch_identity(base, start if mode == CLEAN_EPOCH else None)
        if (release["prev_release_sha256"] is not None or release["official_calendar"] is not None
                or any(release[k] != value for k, value in expected.items())
                or days != base["sessions"][len(expected["excluded_pre_epoch_sessions"]):]):
            raise ValueError("Independent initial release must bind its exact signed 2026 calendar suffix")
        return
    if any(release[k] != previous[k] for k in EPOCH_KEYS) or type(release["run_epoch_start_date"]) is not int:
        raise ValueError("Cross-year release cannot rewrite the initial epoch")
    old = previous["sessions"]
    extra = days[len(old):]
    if (release["prev_release_sha256"] != prev_sha or days[:len(old)] != old or not extra
            or signed <= stamp(previous["signed_at"]) or extra[0] <= day_at(signed)
            or extra[0] // 10000 != old[-1] // 10000 + 1 or (extra[-1] // 10000 != extra[0] // 10000)):
        raise ValueError("Invalid cross-year release or prior calendar rewrite")
    calendar_material(release["official_calendar"], extra, signed)


def guarded_session(release, session, now):
    if (type(session) is not int or session not in release["sessions"] or session != day_at(now)
            or now.time() < time(15, 30)):
        raise ValueError("Require signed current Shanghai epoch session at or after 15:30; no backfill")
    if session < release["run_epoch_start_date"] or now <= stamp(release["signed_at"]):
        raise ValueError("Session precedes recorder freeze")
    return release["sessions"].index(session)


def require_record_position(dailies, sessions, ordinal):
    day = sessions[ordinal]
    if day in dailies and day == next(reversed(dailies)):
        return
    if ordinal != len(dailies):
        raise ValueError("No backfill or skipped signed sessions")


def sql_schema(conn):
    conn.executescript("""
        CREATE TABLE v13_meta (id INTEGER PRIMARY KEY CHECK(id=1), version TEXT NOT NULL,
                              initial_sha TEXT NOT NULL, release_raw TEXT NOT NULL);
        CREATE TABLE mechanical (session INTEGER PRIMARY KEY, digest TEXT UNIQUE NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE recovery_events (recovery_event_id TEXT PRIMARY KEY, target_session_date INTEGER UNIQUE NOT NULL
                                     REFERENCES mechanical(session), event_hash TEXT UNIQUE NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE release_chain_handovers (handover_id TEXT PRIMARY KEY, handover_sha256 TEXT UNIQUE NOT NULL,
                                              payload TEXT NOT NULL);
        CREATE TABLE journal (seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, ref TEXT NOT NULL, hash TEXT UNIQUE NOT NULL,
                              prev_hash TEXT, UNIQUE(kind, ref));
        CREATE TABLE human (id TEXT PRIMARY KEY, signal_session INTEGER NOT NULL REFERENCES mechanical(session),
                            payload TEXT NOT NULL);
    """)
    unique_by_table = {
        "v13_meta": ("id",), "mechanical": ("session", "digest"),
        "recovery_events": ("recovery_event_id", "target_session_date", "event_hash"),
        "release_chain_handovers": ("handover_id", "handover_sha256"),
        "journal": ("seq", "hash"), "human": ("id",),
    }
    for table, unique_fields in unique_by_table.items():
        duplicate = " OR ".join(f"{name}=NEW.{name}" for name in unique_fields)
        if table == "journal":
            duplicate += " OR (kind=NEW.kind AND ref=NEW.ref)"
        conn.execute(f"CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table} "
                     f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {duplicate}) "
                     "BEGIN SELECT RAISE(ABORT,'Append-only V1.3 ledger'); END")
        for op in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER {table}_no_{op.lower()} BEFORE {op} ON {table} "
                         "BEGIN SELECT RAISE(ABORT,'Append-only V1.3 ledger'); END")


def connection(path):
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def create_ledger(path, release_raw, release_sha):
    # Exclusive creation prevents overwriting another ledger. Init is a separately authorized command.
    with path.open("xb"):
        pass
    try:
        with closing(connection(path)) as conn:
            sql_schema(conn)
            with conn:
                conn.execute("INSERT INTO v13_meta VALUES (1,?,?,?)",
                             (VERSION, release_sha, release_raw.decode("utf-8")))
    except BaseException:
        path.unlink()
        raise


def existing_ledger(path, writable=False):
    uri = path.resolve().as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True, timeout=5)) as probe:
        names = {x[0] for x in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "v13_meta" not in names:
            raise ValueError("V1 or unknown ledger is read-only to V1.3; no in-place adoption")
        if probe.execute("SELECT version FROM v13_meta WHERE id=1").fetchone() != (VERSION,):
            raise ValueError("Expected independent V1.3 ledger")
    conn = sqlite3.connect(uri + ("?mode=rw" if writable else "?mode=ro"), uri=True, timeout=5)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def source_identity(raw, expected):
    if sha256(raw.encode()).hexdigest() != expected:
        raise ValueError("Stored release bytes do not match signed release")
    return json.loads(raw)


def read_by_ref(conn, kind, ref):
    table, key_name, hash_name = TABLES[kind]
    row = conn.execute(f"SELECT {hash_name}, payload FROM {table} WHERE {key_name}=?", (ref,)).fetchone()
    if row is None:
        raise ValueError("Missing append-only payload")
    checksum, payload = row[0], json.loads(row[1])
    if kind != "DAILY":
        actual = {k: v for k, v in payload.items() if k != hash_name}
        if payload.get(hash_name) != checksum:
            raise ValueError("Payload self-hash mismatch")
    else:
        actual = payload
    if digest(actual) != checksum:
        raise ValueError("Ledger payload digest mismatch")
    return checksum, payload


def last_hash(conn):
    val = conn.execute("SELECT hash FROM journal ORDER BY seq DESC LIMIT 1").fetchone()
    return val[0] if val else None


def append_journal(conn, kind, ref, checksum, parent):
    if parent != last_hash(conn):
        raise ValueError("Ledger head changed")
    conn.execute("INSERT INTO journal(kind,ref,hash,prev_hash) VALUES(?,?,?,?)",
                 (kind, str(ref), checksum, parent))


def papers(payload):
    return {a: obj["paper"] for a, obj in payload["arms"].items()}


def latest_state(dailies, effective):
    if not dailies:
        raise ValueError("Rollover requires an existing final daily record")
    anchor = next(reversed(dailies))
    key, payload = dailies[anchor]
    chosen = effective.get(anchor, (key, payload))
    states = {a: p["state"] for a, p in papers(chosen[1]).items()}
    if any(p is None for p in states.values()):
        raise ValueError("Rollover requires both arms' complete effective state")
    return anchor, chosen[0], states


def carryover(states, sessions):
    expiry = 10  # V1's frozen EXIT_1_T10, used only to describe carryover.
    index = len(sessions) - 1
    return {
        "carryover_cash_json": {a: s["cash"] for a, s in states.items()},
        "carryover_positions_json": {
            a: {c: {"position": p, "stable_adjusted_basis_id": s["bases"][c],
                    "signal_session": sessions[p["signal"]], "opened_session": sessions[p["bought"]],
                    "remaining_holding_sessions": max(0, p["signal"] + expiry - index)}
                for c, p in s["holdings"].items()} for a, s in states.items()},
        "carryover_pending_orders_json": {
            a: {"next_open_orders": s["orders"], "position_exit_orders": {c: p["pending"] for c, p in s["holdings"].items()
                                                                         if p["pending"] is not None}}
            for a, s in states.items()},
        "effective_book_sha256": digest(states),
    }


def handover_body(hand, old_sha, old, new_sha, new, dailies, effective, parent):
    day, effective_hash, states = latest_state(dailies, effective)
    if day != old["sessions"][-1]:
        raise ValueError("Rollover can occur only after the final old-calendar record")
    return {
        "handover_id": hand, "prev_release_sha256": old_sha, "new_release_sha256": new_sha,
        "prev_db_last_session_date": day, "prev_db_last_record_hash": dailies[day][0],
        "prev_effective_record_hash": effective_hash, "prev_record_hash": parent,
        **carryover(states, old["sessions"]),
        "appended_official_calendar_dates": new["official_calendar"], "mechanical_contract_sha256": CONTRACT,
        "ledger_mode": "RESEARCH_ONLY_RELEASE_ROLLOVER",
        "last_v1_original_record_hash": dailies[day][1].get("legacy_source", {}).get("original_digest"),
    }



def verify_imported_record(record, dailies):
    legacy = record["legacy_source"]
    original = json.loads(legacy["original_payload"])
    prior = dailies[next(reversed(dailies))][1]["legacy_source"] if dailies else None
    if (legacy["original_release_sha256"] != BASE_RELEASE or digest(original) != legacy["original_digest"]
            or original["release_sha256"] != BASE_RELEASE or original["D"] != record["D"]
            or original["previous_record_sha256"] != (prior["original_digest"] if prior else None)
            or papers(original) != papers(record)
            or (prior and (legacy["snapshot_sha256"], legacy["independently_pinned_tail_sha256"]) !=
                (prior["snapshot_sha256"], prior["independently_pinned_tail_sha256"]))):
        raise ValueError("V1 original payload or carried paper state mismatch")


class ReplayTamper(ValueError):
    """Review-facing deterministic refusal codes for closed-ledger replay."""


def tamper(code, message):
    raise ReplayTamper(f"ACT086_V12_TAMPER_{code}: {message}")


def read_recovery_pins(path, expected, initial_release=None):
    if path is None and expected is None:
        return {}
    if path is None:
        tamper("RECOVERY_AUTHORITY", "Custody map path is required with its external pin")
    try:
        doc = json.loads(checked(path, expected))
        pins = doc["requests"]
        if (set(doc) != {"version", "requests", "initial_release_sha256"}
                or doc["version"] != CUSTODY_VERSION or not isinstance(pins, dict)
                or not HASH.fullmatch(doc["initial_release_sha256"])
                or (initial_release is not None and doc["initial_release_sha256"] != initial_release)
                or any(str(int(day)) != day or not HASH.fullmatch(value) for day, value in pins.items())):
            raise ValueError("Malformed or wrong-run custody map")
    except (TypeError, OSError, KeyError, ValueError) as exc:
        tamper("RECOVERY_AUTHORITY", f"External custody map rejected: {exc}")
    return pins


def evidence_envelope(raw, expected, day, manifest, cutoff):
    """Reopen the exact captured owner source without reopening a market-data path."""
    if raw is None:
        if expected is not None:
            raise ValueError("Attested evidence bytes missing")
        return None
    if not isinstance(expected, str) or not HASH.fullmatch(expected):
        raise ValueError("Missing external evidence digest")
    e = source_identity(raw, expected)
    observed = stamp(e["observed_at"])
    if (type(e["session"]) is not int or not (e["session"] == day == day_at(observed))
            or not time(15, 0) <= observed.time() or observed > cutoff
            or e["canonical_session_manifest_sha256"] != manifest or not HASH.fullmatch(manifest)
            or e["source_kind"] != "V4_OWNER_ATTESTED_EXECUTION_OBSERVATION"
            or not HASH.fullmatch(e["source_manifest_sha256"]) or not e["owner_receipt_id"]
            or any(not isinstance(e[name], dict) for name in ("quotes", "physical_review_evidence"))
            or any(not isinstance(k, str) or k.count("/") != 1 or k.split("/")[0] not in ARMS
                   for k in e["physical_review_evidence"])
            or not isinstance(e.get("timing_review_evidence", {}), dict)
            or "input_sha256" in e):
        raise ValueError("Attested execution scope, chronology or structure mismatch")
    e["input_sha256"] = expected
    return e


def recovery_envelope(request_raw, request_sha, record, original, now, recovery_pins):
    day = original["D"]
    if request_sha != recovery_pins.get(str(day)):
        tamper("RECOVERY_AUTHORITY", f"Independent request SHA is absent or differs for {day}")
    proof = source_identity(request_raw, request_sha)
    keys = {"target_session_date", "original_missing_receipt_id", "evidence_source_sha256",
            "evidence_public_available_ts", "evidence_actual_arrival_ts", "evidence_custody_id"}
    if (set(proof) != keys or any(proof[k] != record[k] for k in keys)
            or type(proof["target_session_date"]) is not int or proof["target_session_date"] != day
            or not isinstance(proof["evidence_custody_id"], str) or not proof["evidence_custody_id"].strip()):
        raise ValueError("Recovery metadata differs from independently pinned original request")
    public, arrival = stamp(proof["evidence_public_available_ts"]), stamp(proof["evidence_actual_arrival_ts"])
    recovered_at = stamp(record["replay_completed_at"])
    if not (day_at(public) >= day and public <= arrival <= recovered_at <= now
            and stamp(original["now_shanghai"]) < arrival):
        raise ValueError("Invalid late-evidence publication or arrival clocks")
    return evidence_envelope(record["evidence_source_json_utf8"], proof["evidence_source_sha256"], day,
                             original["close_source"]["pins"]["manifest"], public)


def replay_arms(v1, functions, sessions, original, previous, execution):
    out = {}
    idx = original["ordinal"]
    now_recorded = stamp(original["now_shanghai"])
    seen_at = now_recorded if execution is None else stamp(execution["observed_at"])
    for arm in ARMS:
        before = None if previous is None else previous["arms"][arm]["paper"]
        candidates = immutable_candidates(v1, original, arm)
        paper = v1.step_book(arm, sessions, idx, original["breadth"]["fraction"], candidates,
                            before, execution, functions)
        old_orders = before["state"]["orders"] if before and before["state"] is not None else []
        physical = v1.physical_evidence((execution or {}).get("physical_review_evidence", {}), original["D"],
                                       old_orders, arm, min(now_recorded, seen_at) if execution is None else seen_at)
        out[arm] = {"paper": paper, "cards": original["arms"][arm]["cards"], "physical_opening_evidence": physical}
    return out


def verify_replayed_arms(record, expected, code):
    for arm in ARMS:
        got, wanted = record["arms"][arm], expected[arm]
        if encoded(got["paper"]) != encoded(wanted["paper"]):
            state_names = {"cash", "holdings", "orders", "bases", "realized"}
            actual, rebuilt = got["paper"]["state"], wanted["paper"]["state"]
            altered = sorted(k for k in state_names if encoded((actual or {}).get(k)) != encoded((rebuilt or {}).get(k)))
            tamper(code, f"{record['D']} {arm} complete paper mismatch; state_fields={','.join(altered)}")
        if encoded(got["physical_opening_evidence"]) != encoded(wanted["physical_opening_evidence"]):
            tamper(code, f"{record['D']} {arm} physical evidence mismatch")


def verify_daily_replay(v1, functions, release, now, record, previous):
    try:
        recorded = stamp(record["now_shanghai"])
        if recorded > now or guarded_session(release, record["D"], recorded) != record["ordinal"]:
            raise ValueError("Invalid daily recording clock")
        evidence = evidence_envelope(record["execution_source_json_utf8"], record["execution_source_sha256"],
                                     record["D"], record["close_source"]["pins"]["manifest"], recorded)
        rebuilt = replay_arms(v1, functions, release["sessions"], record, previous, evidence)
        verify_replayed_arms(record, rebuilt, "DAILY_REPLAY")
        if record["status"] != ("PASS_RECORDING_ONLY" if all(a["paper"]["state"] is not None for a in rebuilt.values())
                                else "HOLD_NEEDS_EVIDENCE"):
            tamper("DAILY_REPLAY", f"{record['D']} daily status differs from replay")
        verify_replayed_evidence(record, rebuilt, previous, release["sessions"], recorded, evidence)
    except ReplayTamper:
        raise
    except (TypeError, KeyError, ValueError, IndexError, AssertionError) as exc:
        tamper("DAILY_REPLAY", f"{record.get('D')} immutable inputs or replay rejected: {exc}")


def verify_recovery_replay(v1, functions, release, now, record, original, previous, recovery_pins):
    try:
        evidence = recovery_envelope(record["recovery_request_json_utf8"], record["recovery_request_sha256"],
                                     record, original, now, recovery_pins)
        derivation = record["recovery_derivation_chain"]
        if (derivation["evidence_owner_receipt_id"] != evidence["owner_receipt_id"]
                or derivation["evidence_manifest_sha256"] != evidence["source_manifest_sha256"]
                or derivation["original_close_source_sha256"] != digest(original["close_source"])
                or derivation["mechanical_contract_sha256"] != CONTRACT
                or derivation["recorder_source_sha256"] != current_source_sha()
                or derivation["frozen_v1_source_sha256"] != BASE_SOURCE
                or record["D"] != original["D"] or type(record["ordinal"]) is not int
                or record["ordinal"] != original["ordinal"]
                or record["now_shanghai"] != original["now_shanghai"]
                or record["recovery_event_id"] != digest([original["D"], record["original_missing_receipt_id"],
                                                         record["evidence_source_sha256"]])):
            raise ValueError("Stored derivation identity mismatch")
        rebuilt = replay_arms(v1, functions, release["sessions"], original, previous, evidence)
        if any(a["paper"]["state"] is None for a in rebuilt.values()):
            tamper("RECOVERY_REPLAY", "Pinned source does not resolve both frozen arms")
        verify_replayed_arms(record, rebuilt, "RECOVERY_REPLAY")
        for arm in ARMS:
            if (encoded(record["arms"][arm]["cards"]) != encoded(original["arms"][arm]["cards"])
                    or derivation[arm]["original_candidates_sha256"] != digest(immutable_candidates(v1, original, arm))
                    or derivation[arm]["recovered_state_sha256"] != digest(rebuilt[arm]["paper"]["state"])):
                tamper("RECOVERY_REPLAY", f"{record['D']} {arm} original rank or computed state digest differs")
        verify_replayed_evidence(record, rebuilt, previous, release["sessions"],
                                stamp(record["evidence_actual_arrival_ts"]), evidence, late=True)
    except ReplayTamper:
        raise
    except (TypeError, KeyError, ValueError, IndexError, AssertionError) as exc:
        tamper("RECOVERY_REPLAY", f"{record.get('D')} source or replay rejected: {exc}")


def audit(conn, base, now, *, v1=None, functions=None, recovery_pins=None):
    """Rebuild each independently evidenced state on every open, from verified raw inputs."""
    if v1 is None:
        v1 = load_v1(REPO_ROOT)
    if functions is None:
        functions = v1.runtime(REPO_ROOT)
    recovery_pins = {} if recovery_pins is None else recovery_pins
    row = conn.execute("SELECT version, initial_sha, release_raw FROM v13_meta WHERE id=1").fetchone()
    if row is None or row[0] != VERSION:
        raise ValueError("V1.3 ledger identity missing")
    active_sha = row[1]
    active = source_identity(row[2], active_sha)
    validate_release(active, base, now)
    parent, dailies, effective, count = None, {}, {}, {key: 0 for key in TABLES}
    journal = conn.execute("SELECT kind,ref,hash,prev_hash FROM journal ORDER BY seq")
    legacy_prefix_open = active["run_epoch_mode"] == BASELINE_EPOCH
    for kind, ref, node, prev in journal:
        if kind != "DAILY":
            legacy_prefix_open = False
        checksum, record = read_by_ref(conn, kind, ref)
        if node != checksum or prev != parent or record["prev_record_hash"] != parent:
            raise ValueError("Broken append-only parent/hash chain")
        count[kind] += 1
        if kind == "DAILY":
            ordinal = len(dailies)
            if (record["release_sha256"] != active_sha or type(record["ordinal"]) is not int
                    or record["ordinal"] != ordinal or ordinal >= len(active["sessions"])
                    or record["D"] != int(ref) or record["D"] != active["sessions"][ordinal]
                    or record["engineering_only"] is not (ordinal < ENGINEERING_SESSIONS)
                    or record["guards"] != GUARDS or set(record["arms"]) != set(ARMS)):
                raise ValueError("Invalid daily chain ordinal, release or governance")
            previous, previous_effective_hash = prior_effective(dailies, effective, active["sessions"], record["ordinal"])
            if record["previous_effective_record_hash"] != previous_effective_hash:
                raise ValueError("Daily record omitted the effective previous book")
            if "legacy_source" in record:
                if not legacy_prefix_open:
                    tamper("DAILY_REPLAY", "Imported V1 data is restricted to the initial independently pinned prefix")
                verify_imported_record(record, dailies)
                legacy = record["legacy_source"]
                if legacy["original_digest"] == legacy["independently_pinned_tail_sha256"]:
                    legacy_prefix_open = False
            else:
                legacy_prefix_open = False
                verify_daily_replay(v1, functions, active, now, record, previous)
            day = record["D"]
            dailies[day] = (node, record)
        elif kind == "RECOVERY":
            day = record["target_session_date"]
            held = dailies.get(day)
            if (held is None or day in effective or record["original_missing_receipt_id"] != held[0]
                    or held[1]["status"] != "HOLD_NEEDS_EVIDENCE" or record["ledger_mode"] != MODE
                    or record["release_sha256"] != active_sha or set(record["arms"]) != set(ARMS)
                    or any(p["state"] is None for p in papers(record).values())):
                raise ValueError("Invalid recovery target or result")
            previous, before_hash = prior_effective(dailies, effective, active["sessions"], held[1]["ordinal"])
            if record["recovery_derivation_chain"]["prior_effective_record_hash"] != before_hash:
                raise ValueError("Recovery prior state hash mismatch")
            verify_recovery_replay(v1, functions, active, now, record, held[1], previous, recovery_pins)
            effective[day] = (node, record)
        else:
            next_sha = record["new_release_sha256"]
            new = source_identity(record["new_release_raw"], next_sha)
            validate_release(new, base, now, active, active_sha)
            expected = handover_body(ref, active_sha, active, next_sha, new, dailies, effective, parent)
            if any(record.get(k) != v for k, v in expected.items()):
                raise ValueError("Release handover no longer closes with exact carryover")
            if digest(expected) != record["externally_pinned_handover_body_sha256"]:
                raise ValueError("Release handover approval identity broken")
            active_sha, active = next_sha, new
        parent = node
    legacy = [r["legacy_source"] for _, r in dailies.values() if "legacy_source" in r]
    if legacy and legacy[-1]["original_digest"] != legacy[-1]["independently_pinned_tail_sha256"]:
        raise ValueError("Imported V1 snapshot is a truncated prefix of its pinned tail")
    for kind, (table, _, _) in TABLES.items():
        if conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != count[kind]:
            raise ValueError("Unlinked ledger data found")
    return active_sha, active, dailies, effective, parent


def prior_effective(dailies, effective, sessions, idx):
    if idx == 0:
        return None, None
    day = sessions[idx-1]
    node, payload = effective.get(day) or dailies[day]
    return payload, node


PHASES = {
    "OPENING_CALL_AUCTION": (time(9, 15), time(9, 25), time(9, 25)),
    "CONTINUOUS_MORNING": (time(9, 30), time(11, 30), None),
    "CONTINUOUS_AFTERNOON": (time(13), time(14, 57), None),
    "CLOSING_CALL_AUCTION": (time(14, 57), time(15), time(15, 0)),
}
OPEN_PHASES = {"OPENING_CALL_AUCTION", "CONTINUOUS_MORNING"}
CLOSE_PHASES = {"CLOSING_CALL_AUCTION"}


def base_evidence(intent):
    return {"signal_intent_ts": intent, "order_submission_window_start_ts": None,
            "first_legal_matching_ts": None, "actual_or_simulated_fill_ts": None,
            "pre_order_ref_price": None, "ordered_qty": None,
            "lot_size_valid": None, "estimated_fee": None, "actual_fill_status": "UNKNOWN",
            "unfilled_reason": "EXECUTION_NOT_ATTESTED", "proxy_ledger_not_real_execution": True}


def evidence_id(value):
    return isinstance(value, str) and bool(value.strip())


def timing_stamp(value):
    try:
        return stamp(value)
    except (TypeError, ValueError) as exc:
        tamper("ORDER_TIMING", f"Evidence timestamp needs an explicit valid offset: {exc}")


def attach_order_times(row, source, physical, session, phases, cutoff):
    """Use exchange phases only to validate evidence. Never fill missing clocks from the schedule."""
    source = {} if source is None else source
    if not isinstance(source, dict) or set(source) - {"submission", "matching", "fill"}:
        tamper("ORDER_TIMING", "Order-timing evidence keys are invalid")
    submission = source.get("submission")
    matching = source.get("matching")
    fill = source.get("fill")
    if physical and physical.get("status") in {"FULL", "PARTIAL", "UNFILLED"}:
        order_price, order_qty = physical["pre_submit_raw_limit_price"], physical["submitted_shares"]
        row.update(pre_order_ref_price=order_price, ordered_qty=order_qty, lot_size_valid=True,
                   estimated_fee=order_price * order_qty * .0005,
                   owner_evidence_id=physical["evidence_id"], match_observed_at=physical["match_observed_at"])
        if submission is None:
            submission = {"phase": "OPENING_CALL_AUCTION", "submitted_at": physical["submit_time"],
                          "evidence_id": physical["evidence_id"]}
        elif (not isinstance(submission, dict) or submission.get("phase") != "OPENING_CALL_AUCTION"
              or timing_stamp(submission.get("submitted_at")) != timing_stamp(physical["submit_time"])):
            tamper("ORDER_TIMING", "Submission disagrees with owner pre-auction evidence")
    if submission is None:
        if matching is not None or fill is not None:
            tamper("ORDER_TIMING", "Matching or fill proof lacks a linked submission")
        return
    if (not isinstance(submission, dict) or set(submission) != {"phase", "submitted_at", "evidence_id"}
            or not evidence_id(submission["evidence_id"]) or submission["phase"] not in phases):
        tamper("ORDER_TIMING", "Submission evidence phase or identity is invalid")
    phase = submission["phase"]
    lower, upper, auction = PHASES[phase]
    submitted = timing_stamp(submission["submitted_at"])
    intent = stamp(row["signal_intent_ts"]) if row["signal_intent_ts"] else None
    if (day_at(submitted) != session or not lower <= submitted.time() < upper or submitted > cutoff
            or (intent is not None and intent > submitted)):
        tamper("ORDER_TIMING", "Submission is outside the attested legal window or inverted")
    row.update(order_submission_window_start_ts=clock(session, lower.hour, lower.minute),
               order_submission_ts=submitted.isoformat(), submission_evidence_id=submission["evidence_id"],
               execution_phase=phase)
    if matching is None:
        if fill is not None:
            tamper("ORDER_TIMING", "Fill proof lacks linked matching proof")
        return
    if (not isinstance(matching, dict) or set(matching) != {"first_legal_matching_ts", "observed_at", "evidence_id"}
            or not evidence_id(matching["evidence_id"])):
        tamper("ORDER_TIMING", "Matching evidence shape or identity is invalid")
    first_match = timing_stamp(matching["first_legal_matching_ts"])
    observed = timing_stamp(matching["observed_at"])
    expected = stamp(clock(session, auction.hour, auction.minute)) if auction else submitted
    if (first_match != expected or not submitted <= first_match <= observed <= cutoff
            or day_at(observed) != session
            or ("match_observed_at" in row and observed > stamp(row["match_observed_at"]))):
        tamper("ORDER_TIMING", "Matching proof uses an illegal phase, mixed clock or inverted evidence")
    row.update(first_legal_matching_ts=first_match.isoformat(), matching_evidence_id=matching["evidence_id"],
               matching_observed_at=observed.isoformat())
    if fill is None:
        return
    if (not isinstance(fill, dict) or set(fill) != {"status", "filled_at", "evidence_id"}
            or not evidence_id(fill["evidence_id"]) or fill["status"] not in {"FILLED", "PARTIAL", "UNFILLED"}):
        tamper("ORDER_TIMING", "Fill evidence shape or identity is invalid")
    if physical and physical.get("status") in {"FULL", "PARTIAL", "UNFILLED"}:
        status_map = {"FULL": "FILLED", "PARTIAL": "PARTIAL", "UNFILLED": "UNFILLED"}
        if fill["status"] != status_map[physical["status"]]:
            tamper("ORDER_TIMING", "Fill status differs from owner matched quantity")
    if fill["status"] == "UNFILLED":
        if fill["filled_at"] is not None:
            tamper("ORDER_TIMING", "Unfilled order cannot claim a fill timestamp")
    else:
        filled_at = timing_stamp(fill["filled_at"])
        if (not first_match <= filled_at <= observed or day_at(filled_at) != session
                or (auction and filled_at != first_match)
                or (auction is None and not lower <= filled_at.time() < upper)):
            tamper("ORDER_TIMING", "Fill timestamp contradicts lawful matching or observation")
        row["actual_or_simulated_fill_ts"] = filled_at.isoformat()
    row.update(actual_fill_status=fill["status"], fill_evidence_id=fill["evidence_id"],
               unfilled_reason=None if fill["status"] == "FILLED" else "OWNER_OBSERVED_QUEUE_SHORTFALL")


def opening_rows(arm, previous, paper, physical, sessions, idx, arrival, timing, claimed, cutoff):
    old = None if previous is None else previous["paper"]["state"]
    prior_intents = {} if previous is None else previous.get("execution_and_exposure", {}).get("candidate_orders", {})
    by_code = {ev["code"]: ev for ev in paper.get("paper_execution_proxy_events", [])
               if ev["op"] in {"BUY", "SKIP_BUY"}}
    rows = {}
    for order in old["orders"] if old else ():
        code = order[1]
        row = base_evidence(prior_intents.get(code, {}).get("signal_intent_ts"))
        k = f"{arm}/BUY/{code}"
        source = timing.get(k)
        if k in timing:
            claimed.add(k)
        attach_order_times(row, source, physical.get(code), sessions[idx], OPEN_PHASES, cutoff)
        if by_code.get(code, {}).get("op") == "BUY":
            row["legacy_proxy_fill_observation"] = "BOOK_PROXY_BUY"
        elif code in by_code and row["actual_fill_status"] == "UNKNOWN":
            row["unfilled_reason"] = by_code[code]["problem"]
        row.update(side="BUY", arm=arm, evidence_arrival_ts=arrival)
        rows[code] = row
    return rows


def exit_exposures(arm, previous, paper, sessions, idx, timing, claimed, cutoff, recorded_intent):
    old = None if previous is None else previous["paper"]["state"]
    current = paper["state"]
    prior_exposure = {} if previous is None else previous.get("execution_and_exposure", {}).get("position_exposures", {})
    positions = current["holdings"] if current else {}
    sold = {ev["code"]: ev for ev in paper.get("paper_execution_proxy_events", ()) if ev["op"] == "SELL"}
    queued = {}
    for ev in paper.get("paper_execution_proxy_events", ()):
        if ev["op"] == "QUEUE":
            queued.setdefault(ev["code"], ev)
    deferred = {ev["code"]: ev for ev in paper.get("paper_execution_proxy_events", ()) if ev["op"] == "DEFER_SELL"}
    old_positions = old["holdings"] if old else {}
    held = positions if current is not None else old_positions
    if current is None and old is None:
        unavailable = {}
        for code, last in prior_exposure.items():
            if last["residual_position"]["shares"] > 0:
                row = dict(last, blocked_today=None, unexited_days=None, actual_fill_status="UNKNOWN",
                           order_submission_window_start_ts=None, first_legal_matching_ts=None,
                           actual_or_simulated_fill_ts=None, unfilled_reason="NO_CURRENT_SESSION_EXECUTION_EVIDENCE")
                for field in ("order_submission_ts", "submission_evidence_id", "matching_evidence_id",
                              "matching_observed_at", "fill_evidence_id", "execution_phase"):
                    row.pop(field, None)
                row["residual_position"] = dict(last["residual_position"], basis="LAST_KNOWN_LEGACY_FRACTIONAL_PROXY")
                row["same_direction_exit_concentration"] = dict(last["same_direction_exit_concentration"],
                                                               basis="LAST_KNOWN_LEGACY_FRACTIONAL_PROXY")
                unavailable[code] = row
        return unavailable
    rows = {}
    for code in sorted(set(held) | sold.keys()):
        p = held[code] if code in held else old_positions[code]
        prior = prior_exposure.get(code, {})
        if prior.get("position_signal_ordinal") != p["signal"] or prior.get("residual_position", {}).get("shares") == 0:
            prior = {}
        sold_ev = sold.get(code)
        pending = p["pending"]
        new = queued.get(code)
        reason = sold_ev["reason"] if sold_ev else pending["reason"] if pending else None
        trigger_session = prior.get("exit_trigger_proxy_session")
        if trigger_session is None:
            trigger = new["day"] if new else sold_ev["observed"] if sold_ev else pending["observed"] if pending else None
            trigger_session = sessions[trigger] if trigger is not None else None
        blocked_today = code in deferred
        count = prior.get("confirmed_blocked_sessions", 0) + int(blocked_today)
        unrealized = (p["mark"] * p["shares"] - p["invested"] - p["buy_fee"]) if current is not None else None
        previous_worst = prior.get("worst_unrealized_loss")
        loss = (min(previous_worst if previous_worst is not None else 0, unrealized, 0)
                if unrealized is not None else previous_worst)
        first = prior.get("first_exit_trigger_ts")
        if first is None and new and new["reason"] == "R2_HIGH_FORCE_EXIT":
            first = recorded_intent
        row = base_evidence(first)
        k = f"{arm}/SELL/{code}"
        source = timing.get(k)
        attempt = sold_ev or deferred.get(code)
        if k in timing:
            if not attempt:
                tamper("ORDER_TIMING", "Exit timing must refer to a frozen same-session attempted exit")
            claimed.add(k)
            attach_order_times(row, source, None, sessions[idx],
                               CLOSE_PHASES if attempt["phase"] == "close" else OPEN_PHASES, cutoff)
        if sold_ev:
            row["legacy_proxy_fill_observation"] = "BOOK_PROXY_SELL"
        elif blocked_today and row["actual_fill_status"] == "UNKNOWN":
            row["unfilled_reason"] = deferred[code]["problem"]
        row.update(side="SELL", arm=arm, position_signal_ordinal=p["signal"], exit_reason=reason,
                   first_exit_trigger_ts=first, exit_trigger_proxy_session=trigger_session,
                   unexited_days=count if current is not None else None,
                   confirmed_blocked_sessions=count, blocked_today=blocked_today,
                   residual_position={"shares": 0 if sold_ev else p["shares"],
                                      "marked_value_cny": 0 if sold_ev else p["shares"] * p["mark"],
                                      "basis": "LEGACY_FRACTIONAL_PROXY" if current is not None
                                      else "LAST_KNOWN_LEGACY_FRACTIONAL_PROXY"},
                   worst_unrealized_loss=loss)
        rows[code] = row
    residual = sum(row["residual_position"]["marked_value_cny"] for row in rows.values()
                   if row["exit_reason"] is not None)
    total = sum(row["residual_position"]["marked_value_cny"] for row in rows.values())
    concentration = {"side": "SELL", "pending_marked_value_cny": residual,
                     "all_residual_marked_value_cny": total,
                     "fraction_of_residual_positions": residual / total if total else None,
                     "basis": "LEGACY_FRACTIONAL_PROXY" if current is not None else "LAST_KNOWN_LEGACY_FRACTIONAL_PROXY"}
    for row in rows.values():
        row["same_direction_exit_concentration"] = concentration
    return rows


def append_evidence(payload, previous, sessions, paper_arrival, execution, late=False):
    idx, arrival = payload["ordinal"], paper_arrival.isoformat()
    timing = (execution or {}).get("timing_review_evidence", {})
    cutoff = paper_arrival if execution is None else stamp(execution["observed_at"])
    used = set()
    for arm in ARMS:
        current = payload["arms"][arm]
        before = None if previous is None else previous["arms"][arm]
        intent = None if late else payload["now_shanghai"]
        candidates = {}
        selected = {o[1] for o in current["paper"].get("next_open_order_intents", [])}
        for card in current["cards"]:
            row = base_evidence(intent)
            row.update(side="BUY", arm=arm, legacy_selected_next_open=card["code"] in selected,
                       unfilled_reason="NEXT_OPEN_NOT_OBSERVED" if card["code"] in selected else "CANDIDATE_ONLY")
            candidates[card["code"]] = row
        current["execution_and_exposure"] = {
            "candidate_orders": candidates,
            "opening_orders": opening_rows(arm, before, current["paper"], current["physical_opening_evidence"],
                                           sessions, idx, arrival, timing, used, cutoff),
            "position_exposures": exit_exposures(arm, before, current["paper"], sessions, idx, timing, used, cutoff, intent),
            "proxy_ledger_not_real_execution": True,
        }
    if timing.keys() != used:
        tamper("ORDER_TIMING", "Evidence must bind to an actual frozen order or attempted exit by arm/side/symbol")


def verify_replayed_evidence(record, rebuilt, previous, sessions, arrival, execution, late=False):
    probe = {**record, "arms": rebuilt}
    append_evidence(probe, previous, sessions, arrival, execution, late=late)
    for arm in ARMS:
        if encoded(rebuilt[arm]["execution_and_exposure"]) != encoded(record["arms"][arm]["execution_and_exposure"]):
            tamper("ORDER_TIMING", f"{record['D']} {arm} stored clocks or exposure differ from attested replay")


def v1_staging(v1, dailies, effective, release_sha, base, release, idx, now, sources, breadth, features, execution, functions):
    """Keep V1 selection, book, tracker and physical validation unchanged; persist only through this recorder."""
    with closing(v1.database(":memory:", release_sha)) as probe:
        for day, (checksum, original) in dailies.items():
            patched = original
            if day in effective:
                patched = json.loads(encoded(original))
                for arm in ARMS:
                    patched["arms"][arm]["paper"] = effective[day][1]["arms"][arm]["paper"]
            probe.execute("INSERT INTO mechanical VALUES(?,?,?)", (day, checksum, encoded(patched)))
        freeze = {**base, **epoch_window(release), "sessions": release["sessions"]}
        v1.record(probe, release_sha, freeze, idx, now, sources, breadth, features, execution, functions)
        day = release["sessions"][idx]
        payload = json.loads(probe.execute("SELECT payload FROM mechanical WHERE session=?", (day,)).fetchone()[0])
    return payload


def record_day(conn, v1, base, release_sha, release, day, now, sources, breadth, features,
               execution_raw, execution_sha, functions, *, recovery_pins=None):
    active_sha, active, dailies, effective, parent = audit(
        conn, base, now, v1=v1, functions=functions, recovery_pins=recovery_pins)
    verify_active(active, active_sha, release, release_sha)
    idx = guarded_session(release, day, now)
    require_record_position(dailies, release["sessions"], idx)
    execution = evidence_envelope(execution_raw, execution_sha, day, sources["pins"]["manifest"], now)
    if day in dailies and day == next(reversed(dailies)):
        original_hash, original = dailies[day]
        execution_hash = None if execution is None else execution["input_sha256"]
        if original["close_source"] != sources or original["execution_source_sha256"] != execution_hash:
            raise ValueError("A different source bundle cannot rewrite a daily receipt")
        return {"status": "REUSED_IDENTICAL_RECORD", "D": day, "sha256": original_hash}
    previous, previous_hash = prior_effective(dailies, effective, release["sessions"], idx)
    payload = v1_staging(v1, dailies, effective, release_sha, base, release, idx, now, sources,
                         breadth, features, execution, functions)
    payload.update(prev_record_hash=parent, previous_effective_record_hash=previous_hash,
                   execution_source_json_utf8=execution_raw,
                   has_late_evidence_rebuild=bool(effective), recorder_version=VERSION)
    append_evidence(payload, previous, release["sessions"], now, execution)
    verify_daily_replay(v1, functions, release, now, payload, previous)
    checksum = digest(payload)
    conn.execute("INSERT INTO mechanical VALUES(?,?,?)", (day, checksum, encoded(payload)))
    append_journal(conn, "DAILY", day, checksum, parent)
    return {"status": payload["status"], "D": day, "sha256": checksum}


def immutable_candidates(v1, original, arm):
    accepted = [r for r in original["arms"][arm]["all_status_rows"] if r["mechanical_status"] == "CANDIDATE"]
    return [
        (original["ordinal"], r["code"], sum(1 << v1.TACTICS.index(t) for t in r["mechanical_hit_tags"]), r["tightness"])
        for r in sorted(accepted, key=lambda r: r["mechanical_rank"])
    ]


def add_recovery(conn, base, v1, release_sha, active_now, request_raw, request_sha, execution_path,
                 functions, *, recovery_pins):
    active_sha, release, dailies, effective, parent = audit(
        conn, base, active_now, v1=v1, functions=functions, recovery_pins=recovery_pins)
    request = source_identity(request_raw, request_sha)
    if request_sha != recovery_pins.get(str(request.get("target_session_date"))):
        tamper("RECOVERY_AUTHORITY", "New recovery request requires independent custody approval")
    if active_sha != release_sha:
        raise ValueError("Recovery release differs from signed active ledger")
    keys = {"target_session_date", "original_missing_receipt_id", "evidence_source_sha256",
            "evidence_public_available_ts", "evidence_actual_arrival_ts", "evidence_custody_id"}
    if set(request) != keys or not isinstance(request["evidence_custody_id"], str) or not request["evidence_custody_id"].strip():
        raise ValueError("Late-source receipt fields or custody identity missing")
    day = request["target_session_date"]
    if (type(day) is not int or day not in dailies or day in effective
            or dailies[day][0] != request["original_missing_receipt_id"]):
        raise ValueError("Recovery requires one immutable original missing receipt")
    original_hash, original = dailies[day]
    if original["status"] != "HOLD_NEEDS_EVIDENCE":
        raise ValueError("Recovery applies only to a held receipt")
    recorded_at = stamp(original["now_shanghai"])
    public, arrival = stamp(request["evidence_public_available_ts"]), stamp(request["evidence_actual_arrival_ts"])
    if not (day_at(public) >= day and public <= arrival <= active_now and recorded_at < arrival):
        raise ValueError("Invalid late-evidence publication or arrival clocks")
    prior, prior_hash = prior_effective(dailies, effective, release["sessions"], original["ordinal"])
    if prior is not None and any(p["state"] is None for p in papers(prior).values()):
        raise ValueError("Recover the preceding incomplete session first")
    evidence_raw = checked(execution_path, request["evidence_source_sha256"]).decode("utf-8")
    execution = evidence_envelope(evidence_raw, request["evidence_source_sha256"], day,
                                  original["close_source"]["pins"]["manifest"], public)
    entry = {"target_session_date": day, "ordinal": original["ordinal"], "D": day, "now_shanghai": original["now_shanghai"],
             "release_sha256": release_sha, "original_missing_receipt_id": original_hash,
             "ledger_mode": MODE, "prev_record_hash": parent, **request,
             "replay_completed_at": active_now.isoformat(), "evidence_source_json_utf8": evidence_raw,
             "recovery_request_json_utf8": request_raw, "recovery_request_sha256": request_sha,
             "recovery_derivation_chain": {"prior_effective_record_hash": prior_hash,
                                           "original_close_source_sha256": digest(original["close_source"]),
                                           "evidence_manifest_sha256": execution["source_manifest_sha256"],
                                           "evidence_owner_receipt_id": execution["owner_receipt_id"],
                                           "recorder_source_sha256": current_source_sha(),
                                           "frozen_v1_source_sha256": BASE_SOURCE,
                                           "mechanical_contract_sha256": CONTRACT,
                                           "used_original_breadth_and_mechanical_rank": True,
                                           "steps": ["verify_original_HOLD", "verify_owner_bundle",
                                                     "replay_frozen_ACT084_book", "append_recovered_state"]}}
    entry["arms"] = replay_arms(v1, functions, release["sessions"], original, prior, execution)
    for arm in ARMS:
        paper = entry["arms"][arm]["paper"]
        if paper["state"] is None:
            raise ValueError("Supplemental evidence does not complete both frozen arms: " + paper["reason"])
        entry["recovery_derivation_chain"][arm] = {
            "original_candidates_sha256": digest(immutable_candidates(v1, original, arm)),
            "recovered_state_sha256": digest(paper["state"]),
        }
    append_evidence(entry, prior, release["sessions"], arrival, execution, late=True)
    entry["recovery_event_id"] = digest([day, original_hash, request["evidence_source_sha256"]])
    verify_recovery_replay(v1, functions, release, active_now, entry, original, prior, recovery_pins)
    checksum = digest(entry)
    entry["event_hash"] = checksum
    conn.execute("INSERT INTO recovery_events VALUES(?,?,?,?)",
                 (entry["recovery_event_id"], day, checksum, encoded(entry)))
    append_journal(conn, "RECOVERY", entry["recovery_event_id"], checksum, parent)
    return {"status": MODE, "target_session_date": day,
            "recovery_event_id": entry["recovery_event_id"], "event_hash": checksum}


def add_handover(conn, base, old_sha, new_release_raw, new_sha, now, request, approved_sha, **audit_options):
    actual, old, dailies, effective, parent = audit(conn, base, now, **audit_options)
    if actual != old_sha:
        raise ValueError("Handover must authorize the current old release")
    raw = new_release_raw.decode("utf-8")
    new = source_identity(raw, new_sha)
    validate_release(new, base, now, old, old_sha)
    if day_at(now) > new["official_calendar"]["dates"][0]:
        raise ValueError("Handover cannot backfill missed new-calendar sessions")
    if not isinstance(request.get("handover_id"), str) or not request["handover_id"].strip():
        raise ValueError("Handover needs an accountable identifier")
    expected = handover_body(request["handover_id"], old_sha, old, new_sha, new, dailies, effective, parent)
    if request != expected or digest(expected) != approved_sha:
        raise ValueError("Handover cash/positions/pending/date/hash differs from independently pinned approval")
    record = {**expected, "new_release_raw": raw, "externally_pinned_handover_body_sha256": approved_sha,
              "adopted_at": now.isoformat()}
    checksum = digest(record)
    record["handover_sha256"] = checksum
    conn.execute("INSERT INTO release_chain_handovers VALUES(?,?,?)", (record["handover_id"], checksum, encoded(record)))
    append_journal(conn, "HANDOVER", record["handover_id"], checksum, parent)
    return {"status": "VERIFIED_CROSS_YEAR_HANDOVER", "handover_sha256": checksum, "active_release_sha256": new_sha}


def legacy_snapshot(path, snapshot_sha, tail_sha, sessions):
    for suffix in ("-journal", "-wal", "-shm"):
        if path.with_name(path.name + suffix).exists():
            raise ValueError("Adoption requires an independently persisted, quiescent V1 snapshot")
    checked(path, snapshot_sha)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        if conn.execute("SELECT sha FROM freeze").fetchall() != [(BASE_RELEASE,)]:
            raise ValueError("Legacy snapshot identity differs from the original frozen release")
        rows = conn.execute("SELECT session,digest,payload FROM mechanical ORDER BY session").fetchall()
    checked(path, snapshot_sha)
    if not rows or rows[-1][1] != tail_sha:
        raise ValueError("Legacy snapshot needs independent final-record hash")
    parent = None
    for idx, (day, node, raw) in enumerate(rows):
        d = json.loads(raw)
        if (idx >= len(sessions) or sessions[idx] != day or d["D"] != day or d["ordinal"] != idx
                or d["release_sha256"] != BASE_RELEASE or d["previous_record_sha256"] != parent
                or d["guards"] != GUARDS or set(d["arms"]) != set(ARMS) or digest(d) != node):
            raise ValueError("V1 legacy snapshot prefix or original digest mismatch")
        parent = node
    return rows


def import_snapshot(conn, release, release_sha, base, now, rows, snapshot_sha, tail_sha, **audit_options):
    active_sha, active, dailies, _, parent = audit(conn, base, now, **audit_options)
    if active["run_epoch_mode"] != BASELINE_EPOCH:
        raise ValueError("Clean restart epoch cannot adopt a V1 snapshot")
    if active_sha != release_sha or active != release or dailies or parent is not None:
        raise ValueError("Snapshot adoption must target a separately initialized empty V1.3 ledger")
    last = None
    for day, origin_hash, raw in rows:
        original = json.loads(raw)
        payload = {**original, "legacy_source": {"snapshot_sha256": snapshot_sha, "original_digest": origin_hash,
                                                 "original_release_sha256": BASE_RELEASE,
                                                 "independently_pinned_tail_sha256": tail_sha,
                                                 "original_payload": raw},
                   "release_sha256": release_sha, "previous_record_sha256": parent, "prev_record_hash": parent,
                   "previous_effective_record_hash": parent, "has_late_evidence_rebuild": False,
                   "recorder_version": VERSION}
        # Avoid treating V1 historical proxy events as newly witnessed V1.3 execution facts.
        payload["arms"] = {a: {**arm, "execution_and_exposure": {
            "candidate_orders": {}, "opening_orders": {}, "position_exposures": {},
            "proxy_ledger_not_real_execution": True, "source": "IMPORTED_V1_NO_MIGRATION_TIME_ATTESTATION"}}
                           for a, arm in original["arms"].items()}
        node = digest(payload)
        conn.execute("INSERT INTO mechanical VALUES(?,?,?)", (day, node, encoded(payload)))
        append_journal(conn, "DAILY", day, node, parent)
        parent, last = node, day
    return {"status": "V1_SNAPSHOT_IMPORTED_INTO_SEPARATE_V1_3_LEDGER", "last_session": last,
            "original_v1_tail_sha256": tail_sha, "v1_3_tail_sha256": parent}


def verify_active(active, active_sha, requested, requested_sha):
    if active_sha != requested_sha or active != requested:
        raise ValueError("Recorder ledger bound to a different signed release")


def parse(argv=None):
    p = ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("prepare-release", "initialize", "record", "recover", "prepare-handover",
                                       "handover", "adopt-v1-snapshot", "verify"))
    p.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    p.add_argument("--owner", type=Path, required=True)
    p.add_argument("--interface", type=Path, required=True)
    p.add_argument("--contract", type=Path, required=True)
    p.add_argument("--v1-release", type=Path, required=True)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--release-sha256")
    p.add_argument("--run-epoch-start-date", type=int,
                   help="Initial clean restart only: approved signed 2026 T0 as YYYYMMDD")
    p.add_argument("--ledger", type=Path)
    p.add_argument("--session", type=int)
    p.add_argument("--execution-json", type=Path)
    p.add_argument("--execution-sha256")
    p.add_argument("--request-json", type=Path)
    p.add_argument("--request-sha256")
    p.add_argument("--recovery-custody-json", type=Path,
                   help="Out-of-ledger approved recovery-request SHA map; mandatory once a recovery exists")
    p.add_argument("--recovery-custody-sha256")
    p.add_argument("--new-release", type=Path)
    p.add_argument("--new-release-sha256")
    p.add_argument("--handover-id")
    p.add_argument("--handover-body-sha256")
    p.add_argument("--official-calendar-json", type=Path)
    p.add_argument("--official-calendar-sha256")
    p.add_argument("--official-calendar-doc", type=Path, action="append",
                   help="Two independently acquired source documents in calendar source_documents order")
    p.add_argument("--legacy-snapshot", type=Path)
    p.add_argument("--legacy-snapshot-sha256")
    p.add_argument("--legacy-tail-sha256")
    return p.parse_args(argv)


def audit_options(conn, args, v1, runtime):
    initial = conn.execute("SELECT initial_sha FROM v13_meta WHERE id=1").fetchone()
    return {"v1": v1, "functions": runtime, "recovery_pins": read_recovery_pins(
        args.recovery_custody_json, args.recovery_custody_sha256, initial[0] if initial else None)}


def main(argv=None, *, clock_fn=None):
    args = parse(argv)
    now = datetime.now(LOCAL) if clock_fn is None else clock_fn()
    v1 = load_v1(args.repo)
    base = load_base(args, v1)
    prepare_initial = args.command == "prepare-release" and args.official_calendar_json is None
    if args.run_epoch_start_date is not None and not prepare_initial:
        raise ValueError("--run-epoch-start-date belongs to the independently prepared initial release")
    if prepare_initial:
        epoch = epoch_identity(base, args.run_epoch_start_date)
        sessions = base["sessions"][len(epoch["excluded_pre_epoch_sessions"]):]
        release = {"version": VERSION, "base_release_sha256": BASE_RELEASE, "mechanical_contract_sha256": CONTRACT,
                   "recorder_sha256": current_source_sha(), "prev_release_sha256": None, **epoch,
                   "signed_at": now.isoformat(), "sessions": sessions, "official_calendar": None}
        validate_release(release, base, now)
        with args.release.open("x", encoding="utf-8") as stream:
            stream.write(encoded(release) + "\n")
        print(encoded({"status": "CANDIDATE_RELEASE_NEEDS_EXTERNAL_PIN", "release_sha256": sha256(args.release.read_bytes()).hexdigest()}))
        return

    release_raw = checked(args.release, args.release_sha256)
    release = json.loads(release_raw)
    if args.command == "prepare-release":
        if args.ledger is None:
            raise ValueError("Extension candidate requires active ledger")
        proof = json.loads(checked(args.official_calendar_json, args.official_calendar_sha256))
        calendar_material(proof, proof["dates"], now)
        if args.official_calendar_doc is None or len(args.official_calendar_doc) != 2:
            raise ValueError("Two independently acquired calendar source files are required")
        for path, document in zip(args.official_calendar_doc, proof["source_documents"], strict=True):
            checked(path, document["sha256"])
        with closing(existing_ledger(args.ledger)) as conn, conn:
            conn.execute("BEGIN")
            opts = audit_options(conn, args, v1, v1.runtime(args.repo))
            active_sha, active, *_ = audit(conn, base, now, **opts)
        verify_active(active, active_sha, release, args.release_sha256)
        candidate = {**active, "prev_release_sha256": active_sha, "signed_at": now.isoformat(),
                     "sessions": [*active["sessions"], *proof["dates"]], "official_calendar": proof}
        validate_release(candidate, base, now, active, active_sha)
        with args.new_release.open("x", encoding="utf-8") as stream:
            stream.write(encoded(candidate) + "\n")
        print(encoded({"status": "CANDIDATE_RELEASE_NEEDS_EXTERNAL_PIN",
                       "release_sha256": sha256(args.new_release.read_bytes()).hexdigest()}))
        return
    if args.ledger is None:
        raise ValueError("Independent --ledger path is mandatory")
    if args.command == "initialize":
        validate_release(release, base, now)
        create_ledger(args.ledger, release_raw, args.release_sha256)
        print(encoded({"status": "INDEPENDENT_V1_3_LEDGER_INITIALIZED"}))
        return

    writable = args.command in {"record", "recover", "handover", "adopt-v1-snapshot"}
    with closing(existing_ledger(args.ledger, writable=writable)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
        functions = v1.runtime(args.repo)
        opts = audit_options(conn, args, v1, functions)
        active_sha, active, dailies, effective, parent = audit(conn, base, now, **opts)
        verify_active(active, active_sha, release, args.release_sha256)
        if args.command == "verify":
            initial_sha, = conn.execute("SELECT initial_sha FROM v13_meta WHERE id=1").fetchone()
            result = {"status": "VERIFIED_CHAIN", "active_release_sha256": active_sha,
                      "initial_release_sha256": initial_sha, "head": parent,
                      **{k: active[k] for k in EPOCH_KEYS}, **epoch_window(active),
                      "recorded_dates": list(dailies), "has_late_evidence_rebuild": bool(effective), "guards": GUARDS}
        elif args.command == "prepare-handover":
            new = json.loads(checked(args.new_release, args.new_release_sha256))
            validate_release(new, base, now, active, active_sha)
            request = handover_body(args.handover_id, active_sha, active, args.new_release_sha256, new,
                                    dailies, effective, parent)
            result = {"body": request, "review_pin_sha256": digest(request)}
        elif args.command == "handover":
            raw = checked(args.new_release, args.new_release_sha256)
            if args.request_json is None:
                raise ValueError("Explicit independently pinned handover body required")
            result = add_handover(conn, base, active_sha, raw, args.new_release_sha256, now,
                                  json.loads(args.request_json.read_bytes()), args.handover_body_sha256, **opts)
        elif args.command == "adopt-v1-snapshot":
            if active["run_epoch_mode"] != BASELINE_EPOCH:
                raise ValueError("Clean restart epoch cannot adopt a V1 snapshot")
            rows = legacy_snapshot(args.legacy_snapshot, args.legacy_snapshot_sha256, args.legacy_tail_sha256,
                                   active["sessions"])
            validate_release(active, base, now)
            result = import_snapshot(conn, active, active_sha, base, now, rows, args.legacy_snapshot_sha256,
                                     args.legacy_tail_sha256, **opts)
        elif args.command == "recover":
            req = checked(args.request_json, args.request_sha256).decode("utf-8")
            result = add_recovery(conn, base, v1, active_sha, now, req, args.request_sha256,
                                  args.execution_json, functions, recovery_pins=opts["recovery_pins"])
        else:
            ordinal = guarded_session(active, args.session, now)
            require_record_position(dailies, active["sessions"], ordinal)
            features, breadth, sources = v1.capture(args.repo, args.owner, args.interface, args.session)
            execution_raw = None if args.execution_json is None else checked(
                args.execution_json, args.execution_sha256).decode("utf-8")
            result = record_day(conn, v1, base, active_sha, active, args.session, now, sources, breadth, features,
                                execution_raw, args.execution_sha256, functions, recovery_pins=opts["recovery_pins"])
    print(encoded(result))


def cli(argv=None, *, clock_fn=None):
    try:
        main(argv, clock_fn=clock_fn)
    except ReplayTamper as exc:
        code, _, detail = str(exc).partition(": ")
        print(encoded({"status": "FAIL_CLOSED", "error_code": code, "detail": detail}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
