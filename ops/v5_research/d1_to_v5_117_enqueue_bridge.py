"""Post-commit intake for the Dot D1 owner and a separate offline V5-117 preview."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from .v5_xiaoniu_d1 import SAFETY, SEALED_END, SEALED_START, XIAONIU_GROUP, topic_time

OWNER_TASK = "6b0e670f3a788191b9266a1c6e61a3db"
OWNER_PRINCIPAL = f"dot:{OWNER_TASK}"
SIGNATURE_NAMESPACE = "v5-d1-post-commit-v1"
STOP_SHA = "cc40488c3822009d3359565de83c65a69f37b981a48a8de98708c6f5378b722f"
BASE_SHA = "53813708b3df4e92b56511d068969365932b47d6d2a25a3df894907bfe86d2ee"
SHARD_NAME = re.compile(r"V5_FLYWHEEL_CARDS_SHARD_00[12]\.jsonl")
CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
TOPIC_ID = re.compile(r"[1-9][0-9]{5,24}")
HEX = re.compile(r"[0-9a-f]{64}")
IDENTIFIER = re.compile(r"[a-zA-Z0-9._:-]{1,160}")
LEDGER_APP_ID = int.from_bytes(b"V5D1")
LEDGER_SCHEMA = {
    "v5_d1_state": "value TEXT NOT NULL",
    "v5_d1_events": "id TEXT PRIMARY KEY, sha TEXT NOT NULL, outbox TEXT NOT NULL",
    "v5_d1_topics": "id TEXT PRIMARY KEY",
    "v5_d1_staged": "symbol TEXT PRIMARY KEY",
}


class BridgeError(ValueError):
    """Public rejection reason with no source document contents."""


def require(condition, message):
    if not condition:
        raise BridgeError(message)


def digest(payload):
    return sha256(payload).hexdigest()


def encode(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON field")
    return obj


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique_object)


def flags_ok(value):
    return all(type(value.get(key)) is type(expected) and value[key] == expected for key, expected in SAFETY.items())


def allowed_time(value):
    stamp = topic_time(value)
    require(not SEALED_START <= stamp.date() <= SEALED_END, "sealed timestamp")
    return stamp


def topic_key(raw):
    require(isinstance(raw["topic_id"], str) and TOPIC_ID.fullmatch(raw["topic_id"]), "invalid topic ID")
    return allowed_time(raw["create_time"]), int(raw["topic_id"])


def cursor_key(raw):
    return topic_key({"create_time": raw["published_at"], "topic_id": raw["topic_id"]})


def cursor(key):
    return {"published_at": key[0].isoformat(), "topic_id": str(key[1])}


def checked_inputs(window_raw, analysis_raw):
    window, parsed = decode(window_raw), decode(analysis_raw)
    require(flags_ok(window) and flags_ok(parsed) and window["status"] == "COMPLETE"
            and window["source_confirmed_through_watermark"] is True
            and window["group_id"] == parsed["source_group_id"] == XIAONIU_GROUP
            and parsed["input_sha256"] == digest(window_raw), "unbound/incomplete Xiaoniu inputs")
    begin, end = (allowed_time(window[name]) for name in ("lower_inclusive_bjt", "upper_inclusive_bjt"))
    require(begin <= end and not (begin.date() <= SEALED_END and end.date() >= SEALED_START), "invalid or sealed window")
    for name in ("lower_inclusive_bjt", "upper_inclusive_bjt", "candidate_watermark_bjt"):
        require(allowed_time(parsed[name]) == allowed_time(window[name]), "analysis/window clock mismatch")
    source = {}
    for raw_topic in window["topics"]:
        key = topic_key(raw_topic)
        require(begin <= key[0] <= end and key[1] not in source, "unexpected/duplicate source topic")
        source[key[1]] = key
    require(
        len(source) == window["topic_count"] == parsed["input_topic_count"]
        and max((key[0] for key in source.values()), default=begin) == allowed_time(window["candidate_watermark_bjt"]),
        "invalid source count/watermark",
    )
    analysis = parsed["analysis"]
    topics = {}
    for category in ("effective", "noise"):
        for row in analysis[f"{category}_topics"]:
            key = topic_key(row)
            require(source.get(key[1]) == key and key[1] not in topics, "unbound/duplicate analyzed topic")
            companies = {}
            if category == "effective":
                for company in row["companies"]:
                    code = company.get("code")
                    if not code:
                        continue
                    require(CODE.fullmatch(code), "invalid analyzed security code")
                    name = company["name"]
                    require(isinstance(name, str) and 0 < len(name) <= 100, "invalid security name")
                    require(companies.setdefault(code, name) == name, "conflicting topic security name")
            topics[key[1]] = companies
    require(topics.keys() == source.keys(), "analysis does not cover the source topics")
    return begin, end, source, topics


def queue_index(queue):
    require(flags_ok(queue) and queue["schema"] == "v5.flywheel.queue.v1", "invalid V5-117 queue")
    rows = {}
    ranks = set()
    for row in queue["records"]:
        code = row["symbol"]
        rank = row["priority"], row["priority_rank"]
        require(CODE.fullmatch(code) and code not in rows and row["market"] == code[-2:], "invalid/duplicate queue code")
        require(rank[0] in {"P0", "P1", "P2"} and type(rank[1]) is int and rank[1] > 0 and rank not in ranks,
                "invalid/duplicate queue rank")
        require(row["card_state"] in {"DONE", "PENDING", "FAILED_TIMEOUT"} and isinstance(row["risk"]["hard"], list),
                "invalid card state/risk")
        rows[code] = row
        ranks.add(rank)
    return rows


def check_queue(stop_raw, queue_raw, queue_sha, shards):
    require(digest(stop_raw) == STOP_SHA and digest(queue_raw) == queue_sha, "STOP/queue SHA-256 mismatch")
    queue = decode(queue_raw)
    require(type(queue["revision"]) is int and queue["revision"] >= 265, "invalid queue revision")
    require(queue["revision"] != 265 or queue_sha == BASE_SHA, "different rev265")
    rows = queue_index(queue)
    manifest = queue["shards_and_brief"]
    require(shards.keys() == {name for name in manifest if SHARD_NAME.fullmatch(name)}, "missing/unexpected card shard")
    card_refs = {}
    for name, raw in shards.items():
        entry = manifest[name]
        require(entry["sha256"] == digest(raw) and entry["bytes"] == len(raw), "card shard SHA/length mismatch")
        lines = raw.splitlines()
        require(len(lines) == entry["rows"], "card shard row count mismatch")
        for line in lines:
            code = decode(line)["stock"]
            require(code not in card_refs and code in rows, "unbound/duplicate card")
            card_refs[code] = {"filename": name, "row_key": code}
    require(card_refs == {code: row["card_shard_ref"] for code, row in rows.items() if row["card_state"] == "DONE"},
            "existing DONE/card identity mismatch")
    return queue, rows


def classify(keys, topics, rows, staged=frozenset()):
    mentions = {}
    for key in keys:
        for code, name in topics[key[1]].items():
            row = mentions.setdefault(code, {"symbol": code, "name": name, "topic_ids": []})
            row["topic_ids"].append(str(key[1]))
    result = {label: [] for label in ("enqueue", "review", "isolated", "already_queued")}
    for item in sorted(mentions.values(), key=lambda item: (-len(item["topic_ids"]), item["symbol"])):
        code = item["symbol"]
        row = rows.get(code)
        if row and (row["risk"]["hard"] or row["card_state"] == "FAILED_TIMEOUT") and row["card_state"] != "DONE":
            label = "isolated"
        elif row and row["card_state"] == "DONE":
            label = "review"
        elif row or code in staged:
            label = "already_queued"
        else:
            label = "enqueue"
        result[label].append(item)
    return result


def new_queue_row(item, rank):
    return {
        "symbol": item["symbol"], "name": item["name"], "market": item["symbol"][-2:],
        "priority": "P2", "priority_rank": rank, "card_state": "PENDING", "card_shard_ref": None,
        "origins": ["D1_XIAONIU_INCREMENT"], "latest_filing_date": None, "latest_filing_ids_on_cursor_date": [],
        "cninfo_checked_through_date": None, "filings_state": "NOT_SCANNED", "filings_source": "NONE",
        "five_day_title_count": 0, "five_day_titles": [], "five_day_query_proofs": [], "baseline": None,
        "risk": {
            "levels": {}, "hard": [], "soft": [], "new_hard": [], "new_soft": [],
            "ratio_percent_total_equity": {}, "needs_body_or_ratio_verification": [], "incremental_evidence": [],
            "scope": "UNASSESSED_D1_RESEARCH_INTAKE",
        },
        "hard_catalyst_tags": [],
    }


def preview_queue(queue, outbox):
    revision = queue["revision"] + 1
    rank = max((row["priority_rank"] for row in queue["records"] if row["priority"] == "P2"), default=0)
    new = [new_queue_row(item, rank + i) for i, item in enumerate(outbox["enqueue"], start=1)]
    queue["records"].extend(new)
    stats = queue["stats"]
    priorities = Counter(row["priority"] for row in queue["records"])
    states = Counter(row["card_state"] for row in queue["records"])
    stats.update(total_symbols=len(queue["records"]), priority_counts=dict(priorities),
                 done=states["DONE"], pending=states["PENDING"], failed_timeout=states["FAILED_TIMEOUT"],
                 card_state_by_priority={
                     p: dict(Counter(row["card_state"] for row in queue["records"] if row["priority"] == p))
                     for p in ("P0", "P1", "P2")
                 })
    queue.update(revision=revision, previous_queue_sha256=BASE_SHA,
                 last_commit={"kind": "UNCOMMITTED_OFFLINE_PREVIEW", "stop_sha256": STOP_SHA})
    return queue


def verify_owner(raw, signature, allowed_signers):
    # The signer file is provisioned by the operator, never read from the event.
    result = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(allowed_signers), "-I", OWNER_PRINCIPAL,
         "-n", SIGNATURE_NAMESPACE, "-s", str(signature)],
        input=raw, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=10,
    )
    require(result.returncode == 0, "D1 owner signature not verified")


def event_inputs(event, window_raw, analysis_raw):
    require(flags_ok(event) and event["schema"] == "v5.d1.post_commit.v1"
            and event["task_id"] == OWNER_TASK and event["group_id"] == XIAONIU_GROUP
            and event["status"] == "NATIVE_COMMITTED_AND_READ_BACK" and IDENTIFIER.fullmatch(event["event_id"])
            and HEX.fullmatch(event["native_readback_sha256"])
            and event["input_sha256"] == digest(window_raw) and event["analysis_sha256"] == digest(analysis_raw),
            "unbound D1 commit event")
    before, after = (cursor_key(event[name]) for name in ("previous_cursor", "committed_cursor"))
    count_before, count_after = event["previous_total"], event["committed_total"]
    require(type(count_before) is int and type(count_after) is int and 0 <= count_before <= count_after,
            "invalid native committed counts")
    begin, end, source, topics = checked_inputs(window_raw, analysis_raw)
    ids = event["committed_topic_ids"]
    require(isinstance(ids, list) and all(isinstance(i, str) and TOPIC_ID.fullmatch(i) for i in ids),
            "invalid committed topic IDs")
    require(all(int(i) in source for i in ids), "committed native topic missing from source window")
    keys = [source[int(i)] for i in ids]
    require(before[0] >= begin and before[0] <= end and count_after - count_before == len(keys)
            and keys == sorted(key for key in source.values() if before < key <= after)
            and after == (keys[-1] if keys else before)
            and allowed_time(event["committed_at"]) >= after[0], "commit cursor/count/coverage mismatch")
    return before, after, count_before, count_after, keys, topics


def prepare_ledger(path):
    # Initialize away from the target and attach atomically. A failed first run
    # can retry without adopting an empty file or changing an unrelated DB.
    if not path.exists() and not path.is_symlink():
        with TemporaryDirectory(dir=path.parent, prefix=".d1-ledger-") as staging:
            staged = Path(staging) / "ledger.sqlite3"
            with closing(sqlite3.connect(staged)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(f"PRAGMA application_id = {LEDGER_APP_ID}")
                db.execute("PRAGMA user_version = 1")
                for name, fields in LEDGER_SCHEMA.items():
                    db.execute(f"CREATE TABLE {name}({fields})")
            try:
                os.link(staged, path)
            except FileExistsError:
                pass  # A racing writer installed its own ledger first.
    require(not path.is_symlink() and path.is_file(), "ledger is not a regular bridge file")
    with path.open("rb") as file:
        header = file.read(100)
    require(header[:16] == b"SQLite format 3\x00" and int.from_bytes(header[68:72]) == LEDGER_APP_ID,
            "refusing an existing non-bridge ledger")


def _commit_event(db_path, raw, window_raw, analysis_raw, rows, queue_sha, revision, anchor, anchor_total):
    # Called only after verify_owner succeeds. Topic intake, cursor, and outbox commit together.
    event = decode(raw)
    before, after, count_before, count_after, keys, topics = event_inputs(event, window_raw, analysis_raw)
    event_id = event["event_id"]
    prepare_ledger(db_path)
    with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        tables = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
        require(db.execute("PRAGMA user_version").fetchone() == (1,) and tables == LEDGER_SCHEMA.keys(),
                "unsupported bridge ledger schema")
        existing = db.execute("SELECT sha, outbox FROM v5_d1_events WHERE id=?", (event_id,)).fetchone()
        if existing:
            require(existing[0] == digest(raw), "event ID already bound to other content")
            return decode(existing[1]) | {"replayed": True}
        current = db.execute("SELECT value FROM v5_d1_state").fetchone()
        state = decode(current[0]) if current else {
            "cursor": cursor(anchor), "total": anchor_total, "queue_sha256": BASE_SHA, "queue_revision": 265,
        }
        require(cursor(before) == state["cursor"] and count_before == state["total"], "D1 cursor/count is not contiguous")
        require(current or revision == 265, "initial queue must be frozen rev265")
        require(revision > state["queue_revision"] or (
            revision == state["queue_revision"] and queue_sha == state["queue_sha256"]
        ), "queue revision regressed or forked")
        staged = {code for code, in db.execute("SELECT symbol FROM v5_d1_staged")}
        outbox = classify(keys, topics, rows, staged)
        db.executemany("INSERT INTO v5_d1_topics VALUES (?)", [(str(key[1]),) for key in keys])
        db.executemany("INSERT INTO v5_d1_staged VALUES (?)", [(item["symbol"],) for item in outbox["enqueue"]])
        receipt = SAFETY | {
            "status": "LOCAL_OUTBOX_COMMITTED", "event_id": event_id, "owner_task": OWNER_TASK,
            "previous_cursor": cursor(before), "committed_cursor": cursor(after), "committed_total": count_after,
            "queue_revision": revision, "queue_sha256": queue_sha, "stop_sha256": STOP_SHA,
            "native_readback_sha256": event["native_readback_sha256"], "replayed": False,
            "outbox": outbox,
        }
        db.execute("INSERT INTO v5_d1_events VALUES (?, ?, ?)", (event_id, digest(raw), encode(receipt).decode()))
        db.execute("DELETE FROM v5_d1_state")
        db.execute("INSERT INTO v5_d1_state VALUES (?)", (encode({
            "cursor": cursor(after), "total": count_after, "queue_sha256": queue_sha, "queue_revision": revision,
        }).decode(),))
        return receipt


A11_FOLDER = "1MnbcnmryNtVie6vt_mjWJwWaBUs34qcH"
A11_SCHEMA = "v5.d1_incremental_queue_manifest.v1"
A11_DIRECT = "STANDARD_CODE_MENTION_REVIEW"
A11_CONTEXT = "ISSUER_NAME_CONTEXT_REVIEW_ONLY"
A11_ISOLATED = "ISOLATED_NO_AUTO_ENQUEUE"
A11_ROUTES = {A11_DIRECT, A11_CONTEXT, A11_ISOLATED}


def a11_clock(row, time_key, id_key):
    stamp = allowed_time(row[time_key])
    require(allowed_time(row["published_at_bjt"]) == stamp, "A11 timezones disagree")
    return topic_key({"create_time": stamp.isoformat(), "topic_id": row[id_key]})


def canonical_a11(manifest):
    return (json.dumps({k: v for k, v in manifest.items() if k != "sha256"}, ensure_ascii=False,
                       sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def verify_a11(raw, pin, drive):
    """Verify an operator/connector-bound A11 artifact, independently of owner-signature mode."""
    require(isinstance(raw, bytes) and 0 < len(raw) <= 9_000_000, "invalid A11 file size")
    require(drive["id"] == pin["file_id"] and drive["parents"] == [A11_FOLDER]
            and drive["sha256"] == pin["file_sha256"] == digest(raw)
            and int(drive["size"]) == len(raw), "A11 folder, ID, size, or whole-file SHA mismatch")
    manifest = decode(raw)
    require(manifest["schema"] == A11_SCHEMA and flags_ok(manifest)
            and manifest["selection_eligible"] is False, "unsupported A11 contract")
    require(manifest["batch_id"] == pin["batch_id"]
            and manifest["watermark_start"] == pin["watermark_start"]
            and manifest["watermark_end"] == pin["watermark_end"]
            and digest(canonical_a11(manifest)) == manifest["sha256"] == pin["manifest_sha256"],
            "A11 batch, watermark, or canonical SHA mismatch")
    start, end = manifest["watermark_start"], manifest["watermark_end"]
    first = a11_clock(start, "published_at_utc", "topic_id")
    last = a11_clock(end, "published_at_utc", "topic_id")
    batch_ends = f"-D1-{start['topic_id']}-{end['topic_id']}"
    require(start["group_id"] == end["group_id"] == XIAONIU_GROUP
            and manifest["window"] == "(start,end]" and first < last
            and re.fullmatch(r"V5-[0-9]+" + re.escape(batch_ends), manifest["batch_id"]),
            "A11 window or group mismatch")
    posts = {}
    for row in manifest["posts"]:
        key = a11_clock(row, "published_at_utc", "post_id")
        ident = row["post_id"]
        require(row["group_id"] == XIAONIU_GROUP and ident not in posts and first < key <= last,
                "duplicate or out-of-window A11 post")
        posts[ident] = key
    require(len(posts) == manifest["post_count"] and max(posts.values(), default=first) == last
            and sum(manifest["source_batch_counts"].values()) == len(posts),
            "A11 row count or last watermark mismatch")
    symbol_routes = {}
    ids, missing, counts = set(), set(), Counter()
    for row in manifest["stock_mentions"]:
        ident, mentions = row["post_id"], row["mentions"]
        require(ident in posts and ident not in ids, "A11 mentions lost their post binding")
        ids.add(ident)
        symbols = set()
        for mention in mentions:
            symbol, route = mention["symbol"], mention["route"]
            require(CODE.fullmatch(symbol) and route in A11_ROUTES, "invalid A11 symbol or route")
            symbols.add(symbol)
            counts[route] += 1
            route_posts = symbol_routes.setdefault(symbol, {}).setdefault(route, set())
            route_posts.add(ident)
        require(len(row["symbols"]) == len(symbols) and set(row["symbols"]) == symbols,
                "A11 per-post symbol projection mismatch")
        if row["status"] == "SOURCE_POST_NOT_RETRIEVED":
            require(not mentions, "missing A11 body cannot carry mentions")
            missing.add(ident)
    require(ids == posts.keys() and counts == manifest["stock_mention_route_counts"]
            and len(symbol_routes) == manifest["unique_stock_count"]
            and len(posts) == manifest["mapping_coverage"]["native_post_identities_verified"]
            and missing == set(manifest["mapping_coverage"]["source_post_missing_ids"]),
            "A11 projected coverage mismatch")
    return manifest, symbol_routes


def a11_outbox(manifest, routes, queue_rows, directory):
    """Preserve all existing cards, and restrict initial eligibility to direct evidence."""
    sidecar_hard = {x["symbol"] for x in manifest.get("priority_review", [])
                    if x["event_type"] == "HARD_RISK" and x["status"] == "VERIFIED_ISSUER_PDF"}
    groups = {name: [] for name in ("new_direct", "review_direct", "context_only", "isolated",
                                    "blocked_identity", "already_queued")}
    for code, evidence in sorted(routes.items()):
        previous = queue_rows.get(code)
        name = directory.get(code)
        item = {"symbol": code, "name": name, "topic_ids": sorted(set().union(*evidence.values()))}
        if A11_ISOLATED in evidence or code in sidecar_hard or (
            previous and previous["card_state"] != "DONE" and
            (previous["risk"]["hard"] or previous["card_state"] == "FAILED_TIMEOUT")
        ):
            group = "isolated"
        elif A11_DIRECT not in evidence:
            group = "context_only"
        elif not isinstance(name, str) or len(name.strip()) < 2:
            group = "blocked_identity"
        elif previous:
            group = "review_direct" if previous["card_state"] == "DONE" else "already_queued"
        else:
            group = "new_direct"
        groups[group].append(item)
    return groups


def a11_canary_transaction(raw, pin, drive, stop_raw, queue_raw, shards, directory):
    manifest, routes = verify_a11(raw, pin, drive)
    original_sha = digest(queue_raw)
    queue, rows = check_queue(stop_raw, queue_raw, original_sha, shards)
    outbox = a11_outbox(manifest, routes, rows, directory)
    prior_intake = queue.get("a11_intake")
    identity = manifest["batch_id"], digest(raw)
    if prior_intake and prior_intake["batch_id"] == identity[0]:
        require(prior_intake["file_sha256"] == identity[1], "A11 batch replay with changed content")
        return queue_raw, {"status": "REPLAY_NO_NEW", "new_entries": 0,
                           "queue_sha256": original_sha, "outbox": outbox}
    require(queue["revision"] == 265 and original_sha == BASE_SHA, "canary must start at exact STOP predecessor")
    canary = outbox["new_direct"][:5]
    require(len(canary) == 5, "five eligible A11 direct names are required")
    queue = preview_queue(queue, {"enqueue": canary})
    queue["last_commit"] = {"task": "V5-137-A11", "mode": "CONTROLLED_A11_CANARY",
                            "source_file_id": pin["file_id"], "source_payload_sha256": identity[1],
                            "affected_symbols": [x["symbol"] for x in canary]}
    queue["a11_intake"] = {"batch_id": identity[0], "file_sha256": identity[1],
                           "manifest_sha256": manifest["sha256"], "canary_symbols": [x["symbol"] for x in canary],
                           "watermark_end": manifest["watermark_end"], "phase": "CANARY_ONLY"}
    candidate = encode(queue)
    receipt = SAFETY | {"status": "STAGED_NOT_PUBLISHED", "queue_revision": queue["revision"],
                        "queue_sha256": digest(candidate), "previous_queue_sha256": original_sha,
                        "new_entries": len(canary), "canary": queue["a11_intake"]["canary_symbols"],
                        "outbox": outbox}
    return candidate, receipt


def a11_release_transaction(raw, pin, drive, stop_raw, queue_raw, shards, directory, context_proof):
    manifest, routes = verify_a11(raw, pin, drive)
    previous_sha = digest(queue_raw)
    queue, rows = check_queue(stop_raw, queue_raw, previous_sha, shards)
    intake = queue.get("a11_intake")
    require(intake and intake["batch_id"] == manifest["batch_id"] and intake["file_sha256"] == digest(raw),
            "full release requires this exact A11 canary")
    if intake["phase"] == "FULL_RELEASED":
        return queue_raw, {"status": "REPLAY_NO_NEW", "new_entries": 0, "queue_sha256": previous_sha}
    require(intake["phase"] == "CANARY_ONLY" and len(set(intake["canary_symbols"])) == 5,
            "invalid A11 canary phase")
    canary = set(intake["canary_symbols"])
    active_cards = {row["stock"]: row for data in shards.values() for row in map(decode, data.splitlines())
                    if row["stock"] in canary}
    require(set(active_cards) == canary and all(
        any(item.get("source_card_id") == f"264:{code}" and item.get("source_file_id")
            and HEX.fullmatch(item.get("source_payload_sha256", ""))
            for item in card["imported_sources"]) for code, card in active_cards.items()
    ), "all five original V5-117 canary card IDs must be present")
    outbox = a11_outbox(manifest, routes, rows, directory)
    context = {x["symbol"] for x in outbox["context_only"] if x["symbol"] not in rows}
    approved, blocked = context_proof["approved"], context_proof["blocked"]
    approved_keys = {x["symbol"] for x in approved}
    blocked_keys = {x["symbol"] for x in blocked}
    source_context = {code for code, evidence in routes.items() if A11_DIRECT not in evidence
                      and A11_ISOLATED not in evidence and code not in rows}
    require(flags_ok(context_proof) and len(approved_keys) == len(approved) and len(blocked_keys) == len(blocked)
            and not approved_keys & blocked_keys and approved_keys <= context
            and approved_keys | blocked_keys == source_context
            and context_proof["local_original_sha256"] == "413409485cef91e4f688d6b11fcfc7229cda0e8162473de4a84f46066f75ebf0"
            and len(approved) + len(blocked) == context_proof["input_count"],
            "missing or ineligible A11 contextual-route disposition")
    for x in approved:
        require(x["name"] == directory[x["symbol"]] and
                x["identity_basis"] == "EXACT_DELIMITED_UNIQUE_DISPLAY_NAME_AND_NATIVE_TIME"
                and set(x["topic_ids"]) <= routes[x["symbol"]][A11_CONTEXT] and x["topic_ids"],
                "A11 context proof differs from manifest or directory")
    direct = outbox["new_direct"]
    reviews = [x for x in outbox["review_direct"] if x["symbol"] not in canary]
    ordinary = direct + approved
    queue = preview_queue(queue, {"enqueue": ordinary})
    queue["previous_queue_sha256"] = previous_sha
    queue["last_commit"] = {"task": "V5-137-A11", "mode": "AFTER_VERIFIED_CANARY",
                            "source_file_id": pin["file_id"], "source_payload_sha256": digest(raw),
                            "affected_symbols": [x["symbol"] for x in ordinary]}
    queue["a11_intake"] = intake | {"phase": "FULL_RELEASED", "direct_new": [x["symbol"] for x in direct],
                                    "context_approved": sorted(approved_keys), "context_blocked": sorted(blocked_keys)}
    queue["a11_isolated_symbols"] = sorted(set(queue.get("a11_isolated_symbols", ()))
                                            | {x["symbol"] for x in outbox["isolated"]})
    queue["a11_review_work"] = queue.get("a11_review_work", []) + [
        {"batch_id": manifest["batch_id"], "symbol": x["symbol"], "topic_ids": x["topic_ids"],
         "state": "REVIEW_PENDING", "original_card": rows[x["symbol"]]["card_shard_ref"]} for x in reviews]
    data = encode(queue)
    return data, SAFETY | {"status": "STAGED_NOT_PUBLISHED", "queue_revision": queue["revision"],
                           "queue_sha256": digest(data), "previous_queue_sha256": previous_sha,
                           "new_entries": len(ordinary), "direct_new": [x["symbol"] for x in direct],
                           "review_direct": [x["symbol"] for x in reviews],
                           "context_approved_n": len(approved), "context_blocked_n": len(blocked),
                           "isolated_n": len(queue["a11_isolated_symbols"])}


def a11_pending_work(rows, pending, isolated):
    return [x for x in pending if x["state"] == "REVIEW_PENDING" and x["symbol"] not in isolated
            and rows[x["symbol"]]["card_state"] == "DONE"]


def a11_followon_transaction(raw, pin, drive, stop_raw, queue_raw, shards, directory):
    """Stage the next contiguous A11 input against the actual frozen portfolio of research cards."""
    manifest, routes = verify_a11(raw, pin, drive)
    previous_sha = digest(queue_raw)
    queue, rows = check_queue(stop_raw, queue_raw, previous_sha, shards)
    initial = queue["a11_intake"]
    require(initial["phase"] == "FULL_RELEASED", "initial A11 must be released before polling")
    batches = queue.get("a11_followon_batches", [])
    old = {x["batch_id"]: x for x in batches}
    require(len(old) == len(batches), "corrupt A11 batch ledger")
    if manifest["batch_id"] in old or manifest["batch_id"] == initial["batch_id"]:
        matching = old.get(manifest["batch_id"], initial)
        require(matching["file_sha256"] == digest(raw), "A11 batch identity conflict")
        return queue_raw, {"status": "REPLAY_NO_NEW", "new_entries": 0, "queue_sha256": previous_sha}
    preceding = batches[-1] if batches else initial
    require(manifest["watermark_start"] == preceding["watermark_end"], "A11 watermark is not next and contiguous")
    outbox = a11_outbox(manifest, routes, rows, directory)
    blocked = set(queue.get("a11_isolated_symbols", []))
    incoming_isolated = {x["symbol"] for x in outbox["isolated"]}
    blocked |= incoming_isolated
    new = [x for x in outbox["new_direct"] if x["symbol"] not in blocked]
    reviews = [x for x in outbox["review_direct"] if x["symbol"] not in blocked]
    batch = {"batch_id": manifest["batch_id"], "file_sha256": digest(raw), "file_id": pin["file_id"],
             "manifest_sha256": manifest["sha256"], "watermark_end": manifest["watermark_end"],
             "post_count": manifest["post_count"], "new": [x["symbol"] for x in new],
             "review": [x["symbol"] for x in reviews],
             "context_held": [x["symbol"] for x in outbox["context_only"]],
             "isolated": sorted(incoming_isolated)}
    queue = preview_queue(queue, {"enqueue": new})
    queue["previous_queue_sha256"] = previous_sha
    queue["last_commit"] = {"task": "V5-A11-AUTOMATIC", "mode": "CONTROLLED_A11_FOLLOWON",
                            "source_file_id": pin["file_id"], "source_payload_sha256": digest(raw),
                            "affected_symbols": [x["symbol"] for x in new]}
    queue["a11_isolated_symbols"] = sorted(blocked)
    queue["a11_followon_batches"] = batches + [batch]
    pending = queue.get("a11_review_work", [])
    pending_symbols = {x["symbol"] for x in a11_pending_work(rows, pending, blocked)}
    queue["a11_review_work"] = pending + [
        {"batch_id": batch["batch_id"], "symbol": x["symbol"], "topic_ids": x["topic_ids"],
         "state": "REVIEW_PENDING", "original_card": rows[x["symbol"]]["card_shard_ref"]}
        for x in reviews if x["symbol"] not in pending_symbols]
    data = encode(queue)
    return data, SAFETY | {"status": "STAGED_NOT_PUBLISHED", "queue_revision": queue["revision"],
                           "queue_sha256": digest(data), "previous_queue_sha256": previous_sha,
                           "new_entries": len(new), "new_review_entries": len(queue["a11_review_work"]) - len(pending),
                           "batch": batch}


def a11_main(argv, *, full=False, followon=False):
    parser = argparse.ArgumentParser(description="Stage an A11 checksum-bound pilot.")
    for name in ("manifest", "pin", "drive-proof", "queue", "stop", "directory", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--shard", type=Path, action="append", required=True)
    parser.add_argument("--context-proof", type=Path, required=full)
    a = parser.parse_args(argv)
    directory = decode(a.directory.read_bytes())
    inputs = (a.manifest.read_bytes(), decode(a.pin.read_bytes()), decode(a.drive_proof.read_bytes()),
              a.stop.read_bytes(), a.queue.read_bytes(), {p.name: p.read_bytes() for p in a.shard}, directory)
    if full:
        candidate, proof = a11_release_transaction(*inputs, decode(a.context_proof.read_bytes()))
    elif followon:
        candidate, proof = a11_followon_transaction(*inputs)
    else:
        candidate, proof = a11_canary_transaction(*inputs)
    if proof["status"] == "STAGED_NOT_PUBLISHED":
        with a.output.open("xb") as f:
            f.write(candidate)
    print(encode(proof).decode(), end="")


def main():
    if len(sys.argv) > 1 and sys.argv[1] in {"a11-canary", "a11-release", "a11-followon"}:
        return a11_main(sys.argv[2:], full=sys.argv[1] == "a11-release", followon=sys.argv[1] == "a11-followon")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preview", "commit"))
    for name in ("window", "analysis", "queue", "stop"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--shard", type=Path, action="append", required=True)
    parser.add_argument("--queue-sha256", default=BASE_SHA)
    parser.add_argument("--preview-queue", type=Path)
    for name in ("event", "signature", "allowed-signers", "ledger"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--initial-time")
    parser.add_argument("--initial-topic-id")
    parser.add_argument("--initial-total", type=int)
    args = parser.parse_args()
    window_raw, analysis_raw = args.window.read_bytes(), args.analysis.read_bytes()
    shards = {path.name: path.read_bytes() for path in args.shard}
    require(len(shards) == len(args.shard), "duplicate shard path")
    queue, rows = check_queue(args.stop.read_bytes(), args.queue.read_bytes(), args.queue_sha256, shards)
    if args.mode == "preview":
        require(args.preview_queue and queue["revision"] == 265, "preview requires frozen rev265 and a new output path")
        _, _, keys, topics = checked_inputs(window_raw, analysis_raw)
        outbox = classify(sorted(keys.values()), topics, rows)
        queue_bytes = encode(preview_queue(queue, outbox))
        with args.preview_queue.open("xb") as file:
            file.write(queue_bytes)
        receipt = SAFETY | {
            "status": "UNCOMMITTED_OFFLINE_PREVIEW", "topic_count": len(keys),
            "input_sha256": digest(window_raw), "analysis_sha256": digest(analysis_raw),
            "queue_sha256": digest(queue_bytes), "queue_revision": queue["revision"], "stop_sha256": STOP_SHA,
            "outbox": outbox,
        }
    else:
        require(args.event and args.signature and args.allowed_signers and args.ledger
                and args.initial_time and args.initial_topic_id and args.initial_total is not None and args.initial_total >= 0,
                "commit requires a signed event and operator-pinned native cursor/count")
        raw = args.event.read_bytes()
        verify_owner(raw, args.signature, args.allowed_signers)
        anchor = cursor_key({"published_at": args.initial_time, "topic_id": args.initial_topic_id})
        receipt = _commit_event(args.ledger, raw, window_raw, analysis_raw, rows, args.queue_sha256,
                               queue["revision"], anchor, args.initial_total)
    print(encode(receipt).decode(), end="")


if __name__ == "__main__":
    try:
        main()
    except BridgeError as error:
        raise SystemExit(f"D1 bridge rejected: {error}")
    except (KeyError, OSError, ValueError, TypeError, AttributeError, OverflowError,
            sqlite3.Error, subprocess.SubprocessError) as error:
        raise SystemExit(f"D1 bridge rejected: {type(error).__name__}")
