"""Capture bounded research topics for the next registered slot."""

from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess

from v4_core.config import assert_disk_space
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import HOURLY_RESEARCH_SLOTS, SAFE, SHA256, ZONE, aware_timestamp
from v4_core.runner.hourly_transform import stock_aliases
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, ZSXQ_CAPTURE_OWNER, _object, _read_local, validate_capture_member
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.state import json_bytes, publish_bytes, writer_lease
from v4_core.runner.zsxq_broker import provider_boundary

_PROVIDER_BLOCKED = "NATIVE_ZSXQ_PROVIDER_CAPABILITY_UNBOUND"


def _fetch_topics(_executable, _group_id):
    raise PermissionError(_PROVIDER_BLOCKED)


def capture_for_next_research_window(cfg, start, *, config_sha=None, fetch_topics=_fetch_topics):
    day, current = start.date().isoformat(), start.strftime("%H%M")
    config_sha = config_sha or os.environ.get("V4_NATIVE_ZSXQ_CONFIG_SHA256", "")
    following = next((slot for slot in sorted(HOURLY_RESEARCH_SLOTS) if slot > current), None)
    if current not in HOURLY_RESEARCH_SLOTS or not following or not config_sha:
        return None
    role = f"research/{following}"
    next_at = start.replace(hour=int(following[:2]), minute=int(following[2:]))
    injected = fetch_topics is not _fetch_topics
    base = {"role": role, "collector_invoked": False, "capture_performed": False,
            "new_capture_verified": False, "strategy": "NEXT_REGISTERED_RESEARCH_WINDOW", **SAFE}
    base["provider_telemetry"] = provider_boundary(injected=injected)
    if not injected:
        return {**base, "status": "CANNOT_CONFIRM", "reason": _PROVIDER_BLOCKED}
    attempted, completed = 0, 0
    try:
        from v4_core.runner.workflow_owner import WorkflowOwner

        require_capture_config(cfg, day, roles=frozenset({role}))
        input_root = cfg.data_dir / "native_inputs"
        config = _object(_read_local(input_root, "zsxq-collector.json", config_sha))
        if config.get("schema") != "v4.native_zsxq_capture_config.v1":
            raise ValueError("NATIVE_ZSXQ_CONFIG_SCHEMA_INVALID")
        exe = Path(config["executable"])
        if (not exe.is_absolute() or exe.resolve() != exe or not exe.is_file() or not os.access(exe, os.X_OK)
                or not isinstance(config["executable_sha256"], str) or not SHA256.fullmatch(config["executable_sha256"])):
            raise ValueError("NATIVE_ZSXQ_EXECUTABLE_UNBOUND")
        with exe.open("rb") as handle:
            from hashlib import file_digest

            if file_digest(handle, "sha256").hexdigest() != config["executable_sha256"]:
                raise ValueError("NATIVE_ZSXQ_EXECUTABLE_SHA_MISMATCH")
        master = config["stock_master"]
        master_day, master_role = trade_date(master["source_date"]), master["role"]
        if master_day >= day or not re.fullmatch(r"research/\d{4}", master_role):
            raise ValueError("NATIVE_ZSXQ_STOCK_MASTER_SCOPE_INVALID")
        owner = WorkflowOwner(cfg)
        master_source, digest = owner._source(master_day, master_role, owner._manifest(master_day)[master_role], start)
        if digest != master["sha256"] or not isinstance(master_source.get("stock_master"), dict):
            raise ValueError("NATIVE_ZSXQ_STOCK_MASTER_SHA_MISMATCH")
        groups = config["groups"]
        if (not isinstance(groups, list) or not 1 <= len(groups) <= 2
                or any(not re.fullmatch(r"[0-9]{5,30}", group["group_id"]) or not 1 <= len(group["source_name"]) <= 80
                       for group in groups) or len({group["group_id"] for group in groups}) != len(groups)):
            raise ValueError("NATIVE_ZSXQ_CONFIG_GROUPS_INVALID")
        base["collector_invoked"] = True
        rows, receipts, ids = [], [], set()
        for group in groups:
            attempted += 1
            topics, captured, raw_sha = fetch_topics(str(exe), group["group_id"])
            completed += 1
            if not start <= captured <= next_at:
                raise ValueError("NATIVE_ZSXQ_CAPTURE_OUTSIDE_SOURCE_WINDOW")
            receipts.append({"source_name": group["source_name"], "recorded_at": captured.isoformat(),
                             "response_sha256": raw_sha, "topic_count": len(topics)})
            for topic in topics:
                created = aware_timestamp(topic["create_time"])
                if created.date().isoformat() != day or created > captured:
                    continue
                if topic.get("modify_time") and aware_timestamp(topic["modify_time"]) > captured:
                    continue
                topic_id = str(topic["topic_id"])
                body = topic.get("content")
                if topic_id in ids or not re.fullmatch(r"[0-9]{5,30}", topic_id) or not isinstance(body, str) or not body.strip():
                    continue
                ids.add(topic_id)
                rows.append({"source_type": "zsxq", "source_name": group["source_name"], "raw_id": f"zsxq-{topic_id}",
                             "title": str(topic.get("title") or body.splitlines()[0])[:300], "raw_text": body[:5000],
                             "published_at": created.isoformat(), "first_seen_at": captured.isoformat(),
                             "crawl_time": captured.isoformat(), "url": f"https://wx.zsxq.com/dweb2/index/topic_detail/{topic_id}"})
        base["capture_performed"] = True
        base["provider_telemetry"] = provider_boundary(injected=True, attempted=attempted, completed=completed)
        if not rows:
            return {**base, "status": "CANNOT_CONFIRM", "reason": "NATIVE_ZSXQ_NO_DATED_TOPICS", "provider_receipts": receipts}
        corpus = "\n".join(f"{row['title']} {row['raw_text']}" for row in rows)
        stock_master = master_source["stock_master"]
        mentioned_codes = {code for alias, (code, _) in stock_aliases(stock_master).items()
                           if len(alias) > 1 and alias in corpus}
        stocks = {code: value for code, value in stock_master.items()
                  if code in mentioned_codes or code.split(".")[0] in corpus}
        observed_at = max(row["recorded_at"] for row in receipts)
        source = {"role": role, "trade_date": day, "capture_mode": REAL_CAPTURE, "status": "PARTIAL_WITH_ROWS",
                  "observed_at": observed_at, "source_timestamp": observed_at, "source_rows": rows,
                  "stock_master": stocks, "pool_rows": [], "upstream_evidence": {"provider_receipts": receipts,
                     "stock_master_sha256": digest, "source_scope": "BOUNDED_READ_ONLY_CONFIGURED_ZSXQ_GROUPS",
                     "provider_telemetry": base["provider_telemetry"]}, **SAFE}
        validate_capture_member(source, day, role, aware_timestamp(observed_at))
        assert_disk_space(cfg.base_dir, cfg.min_free_gib)
        staged = input_root / day / "staged"
        raw = json_bytes(source)
        source_sha = sha256(raw).hexdigest()
        index_raw = json_bytes({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                                "capture_owner": ZSXQ_CAPTURE_OWNER, "sources": {role: {"path": f"{source_sha}.json",
                                                                                    "sha256": source_sha}}, **SAFE})
        pin = sha256(index_raw).hexdigest()
        with writer_lease(staged, cfg.logs_dir, f"native-zsxq-capture-{day}-{following}"):
            for digest_value, content in ((source_sha, raw), (pin, index_raw)):
                target = staged / f"{digest_value}.json"
                if target.exists():
                    _read_local(staged, target.name, digest_value)
                else:
                    publish_bytes(target, content)
        return {**base, "status": "STAGED", "new_capture_verified": True, "source_count": len(rows),
                "stage_manifest_sha256": pin, "source_sha256": source_sha, "provider_receipts": receipts}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("NATIVE_ZSXQ_") else type(exc).__name__
        return {**base, "status": "CANNOT_CONFIRM", "reason": reason,
                "provider_telemetry": provider_boundary(injected=True, attempted=attempted, completed=completed)}
