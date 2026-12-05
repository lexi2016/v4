"""Read the four admitted 033A fields for the isolated 033B replay."""
from dataclasses import dataclass
import math
from pathlib import Path
import re

from v4_core.contracts.workflows import SHA256
from v4_core.runner.live_research_owner import owner_read, read_json, read_morning_news, safe


_DATE = "20261204"
_MODE = "READ_ONLY_ARCHIVE_REPLAY"
_A_FIELDS = ("market_regime", "risk_tone")
_HK_FIELDS = ("rank", "code", "name", "pct_chg_close", "model_0_2_hit", "stage_union_hit", "classification")
_NEWS_ROOT = Path("workspace/v3_shared_data/.runtime/data")
_PENDING = (None, "", "CANNOT_CONFIRM", "NOT_MATERIALIZED", "UNKNOWN")
_PIN_KINDS = {
    "a_review": ("artifact", "receipt"),
    "hk_review": ("artifact", "receipt", "source_snapshot"),
    "morning_news": ("artifact", "manifest", "receipt"),
}
_EXPECTED_PATHS = {
    "a_review": {
        "artifact": f"data/a_share_reviews/{_DATE}.json",
        "receipt": f"data/a_share_reviews/receipts/{_DATE}.json",
    },
    "hk_review": {
        "artifact": f"data/close_reviews/{_DATE}.json",
        "receipt": f"data/receipts/close_reviews/{_DATE}.json",
        "source_snapshot": f"data/hkconnect_close_snapshots/{_DATE}.json",
    },
}


@dataclass(frozen=True)
class OwnerRef:
    path: Path
    sha256: str

    def evidence(self) -> dict:
        return {"path": self.path.as_posix(), "sha256": self.sha256}


@dataclass(frozen=True)
class SameSourceReplay:
    root: Path
    publication_id: str
    audit_sha256: str
    a_review: dict[str, OwnerRef]
    hk_review: dict[str, OwnerRef]
    morning_news: dict[str, OwnerRef]

    @classmethod
    def from_audit(cls, *, audit_path: Path, audit_sha256: str, owner_root: Path, publication_id: str):
        audit, actual_sha = read_json(audit_path.parent, audit_path.name)
        if (not SHA256.fullmatch(publication_id)
                or actual_sha != audit_sha256 or audit.get("act") != "V4-ACT-033A"
                or audit.get("status") != "READONLY_INVENTORY_COMPLETE"):
            raise ValueError("SAME_SOURCE_REPLAY_AUDIT_UNVERIFIED")
        owner_root = owner_root.resolve(strict=True)
        evidence = audit["evidence"]
        groups = {}
        for group, keys in _PIN_KINDS.items():
            refs = {}
            for key in keys:
                original = evidence[group][_DATE][key]
                rel = Path(original["path"]).relative_to(owner_root)
                checksum = original["sha256"]
                if not SHA256.fullmatch(checksum) or ".." in rel.parts:
                    raise ValueError("SAME_SOURCE_REPLAY_AUDIT_REFERENCE_INVALID")
                if group in _EXPECTED_PATHS and rel.as_posix() != _EXPECTED_PATHS[group][key]:
                    raise ValueError("SAME_SOURCE_REPLAY_AUDIT_PATH_INVALID")
                refs[key] = OwnerRef(rel, checksum)
            groups[group] = refs
        return cls(owner_root, publication_id, actual_sha, **groups)

    def _load(self, ref: OwnerRef) -> dict:
        value, digest = read_json(self.root, ref.path)
        if digest != ref.sha256 or value.get("trade_date") != _DATE:
            raise ValueError("SAME_SOURCE_REPLAY_ARTIFACT_UNVERIFIED")
        return value

    def _review_source(self, refs: dict[str, OwnerRef], schema: str, digest_field: str) -> dict:
        obj, receipt = self._load(refs["artifact"]), self._load(refs["receipt"])
        if (obj.get("schema_version") != schema or obj.get("write_policy") != "review_only_read_only"
                or not safe(obj) or receipt.get("schema_version") != "v3_import_receipt.v1"
                or receipt.get("payload_path") != refs["artifact"].path.relative_to("data").as_posix()
                or receipt.get(digest_field) != refs["artifact"].sha256):
            raise ValueError("SAME_SOURCE_REPLAY_OWNER_RECEIPT_UNVERIFIED")
        return obj

    def _a_fields(self) -> dict:
        obj = self._review_source(self.a_review, "v3_5.a_share_review.v1", "payload_sha256")
        if obj.get("source_role") != "V3_5_NATIVE_CLOSE_MODEL":
            raise ValueError("SAME_SOURCE_REPLAY_A_SOURCE_ROLE_UNVERIFIED")
        fields = {field: obj.get(field) for field in _A_FIELDS}
        if any(not isinstance(value, str) or not value.strip() or value in _PENDING for value in fields.values()):
            raise ValueError("SAME_SOURCE_REPLAY_A_FIELDS_UNVERIFIED")
        return fields

    def _hk_attribution(self) -> list:
        obj = self._review_source(self.hk_review, "v3_5.close_review.v1", "source_sha256")
        snapshot = self._load(self.hk_review["source_snapshot"])
        if (obj.get("RESEARCH_ONLY") is not True or obj.get("reference_snapshot") is not False
                or obj.get("status") != "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE"
                or obj.get("close_source_sha256") != self.hk_review["source_snapshot"].sha256
                or snapshot.get("schema_version") != "v3_5.hkconnect_close_snapshot.v1"
                or snapshot.get("status") != "READY" or not safe(snapshot)):
            raise ValueError("SAME_SOURCE_REPLAY_HK_SNAPSHOT_UNVERIFIED")
        rows, close = obj.get("top20_attribution"), obj.get("close_top20")
        if not isinstance(rows, list) or not isinstance(close, list) or len(rows) != 20 or len(close) != 20:
            raise ValueError("SAME_SOURCE_REPLAY_HK_TOP20_UNVERIFIED")
        seen, result = set(), []
        for rank, (row, truth) in enumerate(zip(rows, close, strict=True), 1):
            if not isinstance(row, dict) or not isinstance(truth, dict):
                raise ValueError("SAME_SOURCE_REPLAY_HK_ROW_INVALID")
            code, change = row.get("code"), row.get("pct_chg_close")
            if (row.get("trade_date") != _DATE or truth.get("trade_date") != _DATE
                    or type(row.get("rank")) is not int or row["rank"] != rank
                    or not isinstance(code, str) or not re.fullmatch(r"HK\.[0-9]{5}", code) or code in seen
                    or not isinstance(row.get("name"), str) or not row["name"].strip()
                    or type(change) not in (float, int) or not math.isfinite(change)
                    or any(row[key] != truth.get(key) for key in _HK_FIELDS[:4])
                    or type(row.get("model_0_2_hit")) is not bool
                    or any(key not in row or row[key] is not None for key in ("stage_union_hit", "classification"))
                    or row.get("first_stage") is not None or row.get("observed_stage_union_hit") is not None
                    or row.get("all_stages") != []):
                raise ValueError("SAME_SOURCE_REPLAY_HK_ROW_UNVERIFIED")
            seen.add(code)
            result.append({key: row[key] for key in _HK_FIELDS})
        return result

    def _news(self) -> dict:
        obj = read_morning_news(self.root / _NEWS_ROOT, "2026-12-04")
        if (not obj or obj.get("trade_date") != _DATE or obj.get("status") != "MORNING_NEWS_READY"
                or obj.get("write_policy") != "read_only" or obj.get("recommendation_status") != "RESEARCH_ONLY"
                or obj.get("article_count") != 3):
            raise ValueError("SAME_SOURCE_REPLAY_NEWS_UNVERIFIED")
        for key, ref in self.morning_news.items():
            binding = obj["source_binding"][key]
            if (binding["sha256"] != ref.sha256
                    or _NEWS_ROOT / binding["path"] != ref.path):
                raise ValueError("SAME_SOURCE_REPLAY_NEWS_PIN_MISMATCH")
        return obj

    def _within_scope(self, payload: dict, date_field: str) -> bool:
        return payload.get(date_field) == _DATE and payload.get("publication_id") == self.publication_id

    def _evidence(self, sources: dict) -> dict:
        return {"status": "VERIFIED_READ_ONLY_HISTORY", "execution_mode": _MODE, "trade_date": _DATE,
                "publication_id": self.publication_id, "audit_sha256": self.audit_sha256,
                "sources": {name: {key: ref.evidence() for key, ref in refs.items()} for name, refs in sources.items()}}

    def review(self, payload: dict) -> dict:
        if not self._within_scope(payload, "trade_date"):
            return payload
        markets = payload["market_reviews"]
        a, hk = markets["A"], markets["HK"]
        changed = {}
        missing = [key for key in _A_FIELDS if a.get(key) in _PENDING]
        fields = owner_read(self._a_fields) if missing else None
        if fields:
            a = {**a, **{key: fields[key] for key in missing}}
            changed.update({f"A.{key}": self.a_review for key in missing})
        model = hk.get("model_selection_review")
        # An existing completed/empty owner result belongs to the native publication.
        can_add_hk = model is None or (isinstance(model, dict) and not model.get("top20_attribution")
                                      and model.get("status") in _PENDING)
        rows = owner_read(self._hk_attribution) if can_add_hk and hk.get("status") not in (
            "READY_EMPTY", "NON_TRADING_DAY"
        ) else None
        if rows:
            model = {**(model or {}), "status": "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE",
                     "attribution_evidence_status": "PARTIAL_RESEARCH_ONLY", "top20_attribution": rows}
            counts = model.get("row_counts")
            counts = counts if isinstance(counts, dict) else {}
            close_count = counts.get("close_top20")
            if type(close_count) is not int or not 0 <= close_count <= 20:
                model["row_counts"] = {**counts, "close_top20": len(rows)}
            hk = {**hk, "model_selection_review": model}
            changed["HK.top20_attribution"] = self.hk_review
        if not changed:
            return payload
        return {**payload, "market_reviews": {**markets, "A": a, "HK": hk},
                "same_source_replay": self._evidence(changed)}

    def research(self, payload: dict) -> dict:
        if not self._within_scope(payload, "research_date") or payload.get("endpoint_mode") != "EXACT":
            return payload
        news = payload.get("morning_news") or {}
        if not isinstance(news, dict) or news.get("articles") or news.get("status") not in _PENDING:
            return payload
        if source := owner_read(self._news):
            return {**payload, "morning_news": source,
                    "same_source_replay": self._evidence({"morning_news.articles": self.morning_news})}
        return payload
