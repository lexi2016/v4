"""Join the dated native 07:00 replay and the task-status view."""
import json
from hashlib import sha256
import re

from .formal_admission_reads import exact_date, read_member

SLOT_ID = "slot_1_preopen_research"
SLOT_PATH = "/api/v4/research/preopen-slot"
RECEIPT_SHA = "040fd4d30c1909e2982d337b34350437517e1904b940f73bed0dfee55992e12f"
REGISTRATION = {
    "slot_id": SLOT_ID,
    "window": "07:00",
    "timezone": "Asia/Shanghai",
    "phase": "preopen_research",
    "scheduler_installation": "NOT_RUN",
    "execution_outcome": "RETROSPECTIVE_NATIVE_BACKFILL",
}


class Slot1Reads:
    def __init__(self, root, closure, store=None):
        self.closure = closure
        self.store = store
        self.registration = None
        self.dates = {}
        try:
            raw = read_member(root / "parallel_closure_20261128/B", "B_NATIVE_0700_RECEIPT.json", 16_384)
            if sha256(raw).hexdigest() != RECEIPT_SHA:
                return
            receipt = json.loads(raw)
        except (OSError, ValueError):
            return
        if (
            receipt.get("schema_version") != "v4.r21.native_slot1_writer_receipt.v1"
            or receipt.get("status") != "CANDIDATE_TESTED"
            or receipt.get("registration") != REGISTRATION
            or receipt.get("RESEARCH_ONLY") is not True
            or any(receipt.get(key) is not False for key in (
                "production_allowed", "buy_gate_updated", "orders_sent", "natural_verified", "pit_verified"))
        ):
            return
        self.registration = {
            **REGISTRATION,
            "status": "REGISTERED_IN_NATIVE_CODE",
            "registration_receipt_sha256": RECEIPT_SHA,
        }
        self.dates = receipt["dates"]

    def for_date(self, day):
        date = exact_date(day)
        if date is None:
            return None
        stamp = date.isoformat()
        dated = self.dates.get(stamp)
        if dated is None:
            return self.native_for_date(stamp)
        payload = self.closure.slot1(stamp)
        if payload is None or any(payload[key] != dated[key] for key in ("execution", "counts", "source_states")):
            return None
        return {**payload, "registration": self.registration, "receipt_url": f"{SLOT_PATH}?date={stamp}"}

    def native_for_date(self, stamp):
        if self.store is None:
            return None
        for row in self.store.get_slot_executions(stamp):
            if row.get("slot_id") == SLOT_ID:
                break
        else:
            return None
        detail = row["detail"]
        mode, commit = detail.get("execution_mode"), detail.get("candidate_commit_sha")
        release = detail.get("release_manifest_sha256")
        if (row.get("trade_date") != stamp or mode not in {"NATURAL", "BACKFILL", "RECOVERY"}
                or not re.fullmatch(r"[0-9a-f]{40}", commit or "")
                or not re.fullmatch(r"[0-9a-f]{64}", release or "")
                or row["execution_ref"] != f"v4core://{stamp}/{SLOT_ID}/{row['run_id']}"):
            return None
        counts = {key: {"eligible": detail[count]} for key, count in (
            ("announcements", "announcements_count"), ("morning_news", "morning_news_count"),
            ("us_market", "us_market_count"),
        ) if type(detail.get(count)) is int and detail[count] >= 0}
        stamp_compact = stamp.replace("-", "")
        return {
            "schema_version": "v4.r21.native_preopen_slot.v1", "status": row["status"],
            "trade_date": stamp, "research_date": stamp_compact,
            "execution": {
                "run_id": row["run_id"], "execution_ref": row["execution_ref"], "status": row["status"],
                "execution_mode": mode, "candidate_commit_sha": commit, "release_manifest_sha256": release,
                "cutoff_at": detail.get("cutoff_at"), "started_at": row.get("started_at"),
            },
            "counts": counts, "source_states": detail.get("source_states", {}),
            "source_identities": detail.get("source_identities", {}), "reason": detail.get("reason"),
            "natural_verified": False, "pit_verified": False, "RESEARCH_ONLY": True,
            "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
            "receipt_url": f"{SLOT_PATH}?date={stamp_compact}",
        }

    def tasks(self, payload, requested):
        date = exact_date(payload.get("business_date"))
        if self.registration is None or date is None or (requested and exact_date(requested) != date):
            return payload
        observation = payload.get("scheduler_observation", {})
        if observation.get("native_dispatch_registration") == "REGISTERED_FOR_ISOLATED_DATE":
            return payload
        evidence = observation.get("six_slot_evidence") or []
        timeline = payload.get("timeline_nodes") or []
        if sum(row.get("slot_id") == SLOT_ID for row in evidence) != 1:
            return payload
        replay = self.for_date(date.isoformat())
        fields = {"registration": self.registration}
        gap = "SLOT1_EXACT_DATE_REPLAY_UNAVAILABLE"
        if replay:
            execution = replay["execution"]
            gap = "SLOT1_NATURAL_SCHEDULER_NOT_VERIFIED"
            fields.update({
                "source_receipt_status": execution["status"],
                "execution_mode": execution["execution_mode"],
                "cutoff_at": execution["cutoff_at"],
                "execution_ref": execution["execution_ref"],
                "run_id": execution["run_id"],
                "receipt_url": replay["receipt_url"],
                "source_states": replay["source_states"],
                "isolated_replay_observation": {
                    "scope": "DATED_NATIVE_REPLAY",
                    "research_date": replay["research_date"],
                    "natural_verified": False,
                    "pit_verified": False,
                },
            })
            timeline = [
                {**row, "replay_status": execution["status"], "replay_run_id": execution["run_id"],
                 "replay_execution_ref": execution["execution_ref"],
                 "replay_triggered_at": execution["triggered_at"]}
                if row.get("slot_id") == SLOT_ID else row for row in timeline
            ]
        elif any(row.get("slot_id") == SLOT_ID and row.get("saved_slot_record") for row in evidence):
            # Keep a native dated observation when no B replay covers that date.
            return payload
        message = observation.get("message", "").removesuffix(" · 07:00 正式任务调度入口未绑定")
        message += " · 07:00 已在原生代码登记，调度安装未执行，自然执行待核"
        reasons = [item for item in payload.get("cannot_confirm", []) if item != "SLOT1_FORMAL_DISPATCH_WINDOW_UNBOUND"]
        return {
            **payload,
            "timeline_nodes": timeline,
            "scheduler_observation": {
                **observation, "message": message,
                "six_slot_evidence": [
                    {**row, **fields, "gap": gap} if row.get("slot_id") == SLOT_ID else row for row in evidence
                ],
            },
            "cannot_confirm": list(dict.fromkeys([*reasons, "SLOT1_NATURAL_SCHEDULER_NOT_VERIFIED", gap])),
        }
