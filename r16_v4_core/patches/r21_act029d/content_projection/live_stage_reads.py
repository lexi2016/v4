"""Expose bound same-day stage publications without promoting partial rows."""
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path

from v4_core.contracts.publication import SLICE_STAGE
from v4_core.runner.evidence import EvidenceError
from v4_core.runner.main_windows import _read_selection
from v4_core.runner.schedule import MAIN_STAGES
from .live_research_owner import read_json, safe, SAFETY


STAGE_CLOCK = {stage.stage_id: f"{hour:02d}{minute:02d}" for (hour, minute), stage in MAIN_STAGES.items()}
MARKETS = {"A": "A_SHARE", "HK": "HK_CONNECT"}
READBACKS = (
    ("daily_windows", "main_windows", {"NATURAL"}),
    ("daily_windows", "main_windows_recovery", {"RECOVERY"}),
    ("daily_windows_backfill", "main_windows_backfill", {"BACKFILL"}),
)


class LiveStageReads:
    def __init__(self, data, owner=None):
        self.data = Path(data)
        self.owner = Path(owner or os.environ.get("V4_STAGE_OWNER_ROOT") or
                          Path.home() / "Library/Application Support/com.lexi.v4.local/state/stage")

    def _bound(self, day, stage, journal_dir, namespace, modes):
        data = self.data.resolve(strict=True)
        logs = data.parent / "logs"
        f = logs / journal_dir / f"{day}_{STAGE_CLOCK[stage]}.jsonl"
        path = f.resolve(strict=True)
        if path != f or not path.is_relative_to(logs) or not path.is_file():
            return None
        with path.open("rb") as file:
            raw = file.read(2 * 1024**2 + 1)
        if len(raw) > 2 * 1024**2:
            return None
        for line in reversed(raw.splitlines()):
            receipt = json.loads(line)
            detail = receipt.get("workload", {}).get("detail", {})
            if (receipt.get("schedule_status") in {"DONE", "PARTIAL"} and receipt.get("trade_date") == day
                    and receipt.get("window", "").replace(":", "") == STAGE_CLOCK[stage]
                    and receipt.get("execution_mode") in modes and detail.get("stage_id") == stage):
                break
        else:
            return None
        relative = f"{namespace}/{day}/{stage}.json"
        publication, digest = read_json(data, relative)
        ref = publication["owner_receipt"]
        if (detail.get("artifact") != str(data / relative) or detail.get("artifact_sha256") != digest
                or detail.get("owner_receipt") != ref or publication.get("trade_date") != day
                or publication.get("schema") != "v4_core.main_window.v1" or publication.get("stage_id") != stage
                or not safe(publication) or publication.get("status") not in {"READY", "PARTIAL"}):
            return None
        owner = self.owner.resolve(strict=True)
        owner_path = f"receipts/{day.replace('-', '')}/{stage}/receipt.json"
        if publication.get("source_owner_root") != str(owner) or ref.get("path") != owner_path:
            return None
        source, owner_sha = read_json(owner, owner_path)
        if (owner_sha != ref.get("sha256") or date.fromisoformat(source["trade_date"]).isoformat() != day
                or source.get("stage_id") != stage or source.get("schema_version") != "stage_center.runner.receipt.v1"
                or source.get("runner") != "stage_center" or source.get("write_performed") is not True
                or (source.get("dispatch_mode"), source.get("due_status")) not in {
                    ("NATURAL", "DUE"), ("RECOVERY", "LATE_CATCHUP_REPLAY")}
                or (source.get("dispatch_mode") == "RECOVERY" and receipt.get("execution_mode") == "NATURAL")
                or not safe(source)):
            return None
        markets = publication["market_results"]
        result = {}
        gaps = {}
        for market, alias in MARKETS.items():
            facts = markets.get(market, {})
            gaps[market] = facts.get("cannot_confirm", [])
            if facts.get("status") not in {"READY", "PARTIAL"}:
                continue
            try:
                rows, checks = _read_selection(owner, day, stage, market, source["selection_artifacts"][alias])
            except (OSError, ValueError, KeyError, TypeError, EvidenceError):
                gaps[market] = ["OWNER_SELECTION_BINDING_UNVERIFIED"]
                continue
            if (facts.get("owner_rows") != rows or facts.get("owner_row_count") != len(rows)
                    or any(facts["owner_selection"].get(k) != v for k, v in checks.items())):
                continue
            result[market] = rows
        if not any(result.values()):
            return None
        return result, gaps, {
            "artifact_sha256": digest, "owner_receipt_sha256": owner_sha,
            "execution_mode": receipt["execution_mode"], "candidate_commit_sha": receipt.get("candidate_commit_sha"),
            "source_status": publication["status"],
        }

    def stage(self, payload, requested, stage, market=None, limit=50):
        try:
            day = date.fromisoformat(requested).isoformat()
            if stage == SLICE_STAGE or stage not in STAGE_CLOCK or (payload.get("rows") or payload.get("unified_rows")):
                return payload
        except (TypeError, ValueError):
            return payload
        verified = None
        for scope in READBACKS:
            try:
                verified = self._bound(day, stage, *scope)
            except (OSError, ValueError, KeyError, AttributeError, TypeError, EvidenceError):
                continue
            if verified:
                break
        if not verified:
            return payload
        markets, gaps, evidence = verified
        observed = {key: markets.get(key, []) if market in (None, key) else [] for key in MARKETS}
        if not any(observed.values()):
            return payload
        selected = [
            {**row, "market": key, "stage": stage, "stage_id": stage,
             "canonical_symbol": row["symbol"],
             "trade_date": requested, "source_status": evidence["source_status"], "display_mode": "OBSERVATION_UNVERIFIED",
             "execution_mode": evidence["execution_mode"], "selection_manifest_receipt_verified": True,
             "execution_verified": False, "natural_verified": False, "formal_eligible": False}
            for key, rows in observed.items() for row in rows
        ]
        visible = selected[:limit] if limit else selected
        groups, aliases = {}, {}
        for key, alias in MARKETS.items():
            previous = payload["markets"][key]
            count = len(observed[key])
            status = "PARTIAL_WITH_ROWS" if count else "CANNOT_CONFIRM"
            group = {**previous, "status": status, "selection_status": status, "display_status": status,
                     "source_status": evidence["source_status"] if count else "CANNOT_CONFIRM",
                     "candidate_count": count, "selected_rows": count, "observation_count": count,
                     "rows": [row for row in visible if row["market"] == key],
                     "selection_manifest_receipt_verified": bool(count), "cannot_confirm": gaps.get(key, [])}
            groups[key] = group
            aliases[alias] = {**payload["selection_markets"][alias], **group}
        return {
            **payload, "status": "PARTIAL_WITH_ROWS", "stage": {
                **payload["stage"], "status": "PARTIAL_WITH_ROWS", "display_status": "PARTIAL_WITH_ROWS",
            }, "markets": groups, "market_summaries": groups, "selection_markets": aliases,
            "rows": visible, "items": visible, "unified_rows": visible, "count": len(visible),
            "selected_a_rows": len(observed["A"]), "selected_hk_rows": len(observed["HK"]),
            "selected_total_rows": len(selected),
            "execution_evidence": {**payload["execution_evidence"], **evidence,
                                   "cannot_confirm": ["OWNER_STAGE_BUSINESS_OR_NATURAL_PROOF_PENDING"]},
            "cannot_confirm": list(dict.fromkeys(reason for reasons in gaps.values() for reason in reasons)),
            **SAFETY,
        }

    def batch(self, payload, requested):
        items = []
        summaries = dict(payload.get("stages", {}))
        for item in payload.get("items", []):
            stage = item["stage"]
            before = item["payload"]
            after = self.stage(before, requested, stage)
            items.append({**item, "payload": after})
            if after is not before:
                summaries[stage] = {
                    **summaries.get(stage, {}), "stage": after["stage"], "status": after["status"],
                    "selected_a_rows": after["selected_a_rows"], "selected_hk_rows": after["selected_hk_rows"],
                    "markets": {market: {key: value for key, value in summary.items() if key != "rows"}
                                for market, summary in after["markets"].items()},
                }
        status = "PARTIAL" if any(summary.get("status") == "PARTIAL_WITH_ROWS" for summary in summaries.values()) else payload["status"]
        return {**payload, "items": items, "stages": summaries, "status": status}
