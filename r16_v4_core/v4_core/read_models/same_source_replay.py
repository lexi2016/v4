"""Project only receipt-bound, same-date history on the read-only replay path."""
from dataclasses import dataclass, field
import math
from pathlib import Path
import re
from threading import RLock

from v4_core.composite_manifest import sealed_file_identity
from v4_core.contracts.workflows import SHA256
from v4_core.publications import freeze_json
from v4_core.runner.live_research_owner import SAFETY, canonical, owner_read, read_json, read_morning_news, safe
from v4_core.runner.main_windows import _read_selection, _stage_symbol


_DATE = "20261204"
_MODE = "READ_ONLY_ARCHIVE_REPLAY"
_A_FIELDS = ("market_regime", "risk_tone")
_A_RICH_FIELDS = ("big_picture", "next_day_trigger_tree", "quality_gate", "close_chain")
_A_MARKET_FIELDS = ("regime", "up_count", "down_count", "flat_count", "limit_up_count", "limit_down_count",
                    "amount_yi", "market_width", "external_environment", "boundary", "evidence_refs")
_A_MARKET_METRICS = ("up_count", "down_count", "flat_count", "limit_up_count", "limit_down_count",
                     "amount_yi", "market_width")
_FINANCE_FIELDS = ("id", "title", "title_zh", "summary", "summary_zh", "published_at", "fetched_at",
                   "url", "original_url", "source_url", "source_name", "source_tier",
                   "theme_bucket", "theme_label", "translation_source", "translation_status",
                   "recommendation_status", "cannot_confirm")
_AUCTION_STAGE = "STAGE_0925"
_AUCTION_ROLE = "A_SHARE_SELECTION_STAGE_0925"
_AUCTION_RUN = "run-77e1620d3aad2d9db7af27f7"
_AUCTION_DIR = Path("selection_runs") / _DATE / _AUCTION_ROLE / _AUCTION_RUN
_AUCTION_PATHS = {key: Path("selection") / _AUCTION_DIR / filename for key, filename in (
    ("artifact", "artifact.csv"), ("manifest", "manifest.json"), ("receipt", "receipt.json"))}
_AUCTION_ROW_FIELDS = (
    "name", "stock_name", "last_price", "open_price", "prev_close_price", "high_price", "low_price",
    "current_change_pct", "source_last_bar_time", "source_mode", "scoring_price", "price_basis",
    "qmt_gap_pct", "qmt_amount", "field_readiness", "bar_order", "lane_evidence", "support",
    "support_primary_price", "pressure", "pressure_price", "invalidation", "invalidation_price",
    "next_validation_time",
)
_HK_FORMAL_MODEL = "0.2_prob_active"
_HK_FORMAL_HITS = "model_0_2_close_top20_hits"
_HK_FORMAL_ROWS = "model_0_2"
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
    "external_finance": {
        "artifact": f"data/research/peripherals/{_DATE}/external_finance.json",
        "receipt": f"data/receipts/research/peripherals/{_DATE}/external_finance.json",
    },
    "a_auction": {key: path.as_posix() for key, path in _AUCTION_PATHS.items()},
    "hk_review": {
        "artifact": f"data/close_reviews/{_DATE}.json",
        "receipt": f"data/receipts/close_reviews/{_DATE}.json",
        "source_snapshot": f"data/hkconnect_close_snapshots/{_DATE}.json",
    },
}


def _stage_root(owner_root: Path) -> Path:
    return owner_root.parent.parent / "com.lexi.v4.local/state/stage"


def _missing_mapping(value):
    return value in _PENDING or value == {}


def _has_market_metrics(value):
    return isinstance(value, dict) and any(
        type(metric := value.get(key)) in (int, float) and math.isfinite(metric) for key in _A_MARKET_METRICS)


def _empty_lane(value, *business_fields):
    return value is None or (isinstance(value, dict) and value.get("status") in _PENDING
                             and not any(value.get(key) for key in business_fields))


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
    external_finance: dict[str, OwnerRef] = field(default_factory=dict)
    a_auction: dict[str, OwnerRef] = field(default_factory=dict)

    _sources: dict = field(default_factory=dict, init=False, compare=False, repr=False)
    _source_lock: RLock = field(default_factory=RLock, init=False, compare=False, repr=False)

    def _cached(self, key, refs, loader, *, root=None, extra=()):
        root = root or self.root

        def fingerprint():
            return (tuple((name, ref, sealed_file_identity(root, root / ref.path))
                          for name, ref in sorted(refs.items())),
                    tuple(sealed_file_identity(root, root / path) for path in extra))

        with self._source_lock:
            identity = fingerprint()
            cached = self._sources.get(key)
            if cached and cached[0] == identity:
                return cached[1]
            value = loader()
            if fingerprint() != identity:
                raise ValueError("SAME_SOURCE_REPLAY_ARTIFACT_CHANGED_DURING_READ")
            value = freeze_json(value)
            self._sources[key] = (identity, value)
            return value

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
        pin_kinds = {**_PIN_KINDS, **{group: tuple(_EXPECTED_PATHS[group])
                                   for group in ("external_finance", "a_auction") if group in evidence}}
        for group, keys in pin_kinds.items():
            refs = {}
            root = _stage_root(owner_root) if group == "a_auction" else owner_root
            for key in keys:
                original = evidence[group][_DATE][key]
                rel = Path(original["path"]).relative_to(root)
                checksum = original["sha256"]
                if not SHA256.fullmatch(checksum) or ".." in rel.parts:
                    raise ValueError("SAME_SOURCE_REPLAY_AUDIT_REFERENCE_INVALID")
                if group in _EXPECTED_PATHS and rel.as_posix() != _EXPECTED_PATHS[group][key]:
                    raise ValueError("SAME_SOURCE_REPLAY_AUDIT_PATH_INVALID")
                refs[key] = OwnerRef(rel, checksum)
            groups[group] = refs
        return cls(owner_root, publication_id, actual_sha, **groups)

    def _load(self, ref: OwnerRef, *, root: Path | None = None) -> dict:
        value, digest = read_json(root or self.root, ref.path)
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
        return self._cached("a_fields", self.a_review, self._load_a_fields)

    def _load_a_fields(self) -> dict:
        obj = self._review_source(self.a_review, "v3_5.a_share_review.v1", "payload_sha256")
        if obj.get("source_role") != "V3_5_NATIVE_CLOSE_MODEL":
            raise ValueError("SAME_SOURCE_REPLAY_A_SOURCE_ROLE_UNVERIFIED")
        fields = {field: obj.get(field) for field in _A_FIELDS}
        if any(not isinstance(value, str) or not value.strip() or value in _PENDING for value in fields.values()):
            raise ValueError("SAME_SOURCE_REPLAY_A_FIELDS_UNVERIFIED")
        # Each independently useful field can be replayed without promoting empty siblings.
        picture = obj.get("big_picture")
        if isinstance(picture, list) and len(picture) == 1 and picture[0].get("trade_date") == _DATE:
            fields["big_picture"] = [{key: picture[0][key] for key in (*_A_MARKET_FIELDS, "title", "trade_date",
                                                                        "producer_type") if key in picture[0]}]
        triggers = obj.get("next_day_trigger_tree")
        if isinstance(triggers, list) and len(triggers) == 3 and all(
            row.get("trade_date") == _DATE and all(isinstance(row.get(key), str) and row[key].strip()
                                                  for key in ("direction", "upgrade", "invalidation"))
            for row in triggers
        ):
            fields["next_day_trigger_tree"] = [
                {**{key: row[key] for key in ("trade_date", "direction", "upgrade", "invalidation", "producer_type")},
                 "recommendation_status": "WATCH_ONLY"} for row in triggers]
        gates = obj.get("quality_gate")
        if isinstance(gates, list) and gates and all(row.get("trade_date") == _DATE and row.get("status") for row in gates):
            fields["quality_gate"] = [{key: row[key] for key in ("item", "trade_date", "status", "producer_type")}
                                      for row in gates]
        chain = obj.get("close_chain")
        if (isinstance(chain, dict) and chain.get("trade_date") == _DATE
                and chain.get("schema_version") == "v3_5.close_review_chain.v1" and safe(chain)
                and chain.get("status") == "PARTIAL_REVIEW" and isinstance(chain.get("nodes"), list)
                and [node.get("status") for node in chain["nodes"]] == ["READY"] * 3 + ["NOT_MATERIALIZED"] * 7):
            fields["close_chain"] = {**chain, "nodes": [
                {key: node[key] for key in ("task_id", "slot", "label", "status", "reason")} for node in chain["nodes"]]}
        model = obj.get("model_review")
        if isinstance(model, dict) and model.get("review_date") == _DATE:
            market, safety, shadow = (model.get(key, {}) for key in ("market_summary", "safety", "shadow_watch_pool"))
            if (safety.get("SHADOW_ONLY") is True and safety.get("NO_BUY_GATE") is True
                    and shadow.get("abstain") is True and shadow.get("boundary") == "SHADOW_ONLY"):
                fields["model_review"] = {
                    "market_summary": {k: market[k] for k in _A_MARKET_FIELDS if k in market},
                    "safety": {"SHADOW_ONLY": True, "NO_BUY_GATE": True},
                    "shadow_watch_pool": {k: shadow[k] for k in ("abstain", "abstain_reason", "boundary")},
                }
        return fields

    def _hk_source(self) -> dict:
        return self._cached("hk_source", self.hk_review, self._load_hk_source)

    def _load_hk_source(self) -> dict:
        obj = self._review_source(self.hk_review, "v3_5.close_review.v1", "source_sha256")
        snapshot = self._load(self.hk_review["source_snapshot"])
        if (obj.get("RESEARCH_ONLY") is not True or obj.get("reference_snapshot") is not False
                or obj.get("status") != "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE"
                or obj.get("close_source_sha256") != self.hk_review["source_snapshot"].sha256
                or snapshot.get("schema_version") != "v3_5.hkconnect_close_snapshot.v1"
                or snapshot.get("status") != "READY" or not safe(snapshot)):
            raise ValueError("SAME_SOURCE_REPLAY_HK_SNAPSHOT_UNVERIFIED")
        return obj

    @staticmethod
    def _hk_attribution(obj: dict) -> list:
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

    @staticmethod
    def _hk_formal(obj: dict, attribution: list) -> dict:
        metric = obj["models"][_HK_FORMAL_MODEL]
        rows = obj["model_rows"]
        hits = {row["code"] for row in attribution if row["model_0_2_hit"]}
        selected = metric["selected_codes"]
        hit_codes = metric["hit_codes"]
        if (metric["evidence_status"] != "READY" or metric["selected_count"] != 100
                or metric["hit_count"] != obj["kpi"][_HK_FORMAL_HITS] or len(hits) != 10
                or len(hit_codes) != 10 or set(hit_codes) != hits or metric["hit_count"] != len(hits)
                or len(selected) != 100 or len(set(selected)) != 100 or not hits.issubset(selected)
                or [row["code"] for row in rows] != selected or obj["row_counts"][_HK_FORMAL_ROWS] != 100
                or any(row["trade_date"] != _DATE or row["hit_top20"] is not (row["code"] in hits) for row in rows)):
            raise ValueError("SAME_SOURCE_REPLAY_HK_FORMAL_UNVERIFIED")
        return metric

    @staticmethod
    def _hk_formal_additions(model: dict, metric: dict | None, attribution: list) -> dict | None:
        models, kpi, counts = (model.get(key, {}) for key in ("models", "kpi", "row_counts"))
        if not all(isinstance(value, dict) for value in (models, kpi, counts)):
            return None
        native_metric = models.get(_HK_FORMAL_MODEL)
        if metric is None:
            # Legacy attribution-only inputs remain admissible when no native
            # formal facts need reconciliation.
            has_native_formal = (native_metric not in (None, {}) or kpi.get(_HK_FORMAL_HITS) is not None
                                 or counts.get(_HK_FORMAL_ROWS) is not None)
            return None if has_native_formal else {}
        if native_metric not in (None, {}) and (
            not isinstance(native_metric, dict)
            or any(native_metric.get(key) != metric[key] for key in ("evidence_status", "selected_count", "hit_count"))
            or any(key in native_metric and (not isinstance(native_metric[key], list)
                                             or set(native_metric[key]) != set(metric[key]))
                   for key in ("selected_codes", "hit_codes"))
        ):
            return None
        if (kpi.get(_HK_FORMAL_HITS) not in (None, metric["hit_count"])
                or counts.get(_HK_FORMAL_ROWS) not in (None, metric["selected_count"])
                or counts.get("close_top20") not in (None, len(attribution))):
            return None
        for key, fields in (("top20_attribution", ("rank", "code", "model_0_2_hit")),
                            ("close_top20", ("rank", "code"))):
            native_rows = model.get(key)
            if native_rows not in (None, []) and (
                not isinstance(native_rows, list) or len(native_rows) != len(attribution)
                or any(not isinstance(native, dict) or any(native.get(field) != replay[field] for field in fields)
                       for native, replay in zip(native_rows, attribution, strict=True))
            ):
                return None
        if not model.get("top20_attribution") and model.get("status") not in _PENDING:
            # A materialized envelope's empty attribution is not a pending field.
            return None
        additions = {}
        if native_metric in (None, {}):
            additions["models"] = {**models, _HK_FORMAL_MODEL: {
                key: metric[key] for key in ("evidence_status", "selected_count", "hit_count")}}
        if kpi.get(_HK_FORMAL_HITS) is None:
            additions["kpi"] = {**kpi, _HK_FORMAL_HITS: metric["hit_count"]}
        if counts.get(_HK_FORMAL_ROWS) is None:
            additions["row_counts"] = {**counts, _HK_FORMAL_ROWS: metric["selected_count"]}
        return additions

    def _finance(self) -> dict:
        return self._cached("finance", self.external_finance, self._load_finance)

    def _load_finance(self) -> dict:
        refs = self.external_finance
        obj, receipt = self._load(refs["artifact"]), self._load(refs["receipt"])
        if (obj.get("schema_version") != "v3_5.research_peripheral.v1"
                or receipt.get("schema_version") != "v3_5.research_peripheral_receipt.v1"
                or any(record.get("source") != "external_finance" or record.get("write_policy") != "read_only"
                       or record.get("recommendation_status") != "RESEARCH_ONLY" or not safe(record)
                       for record in (obj, receipt))
                or receipt.get("payload_path") != refs["artifact"].path.relative_to("data").as_posix()
                or receipt.get("payload_sha256") != refs["artifact"].sha256
                or obj.get("status") != "READY" or obj.get("item_count") != receipt.get("item_count")
                or obj.get("item_count") != 1 or obj.get("raw_item_count") != 50
                or obj.get("feed_receipts") != receipt.get("feed_receipts")):
            raise ValueError("SAME_SOURCE_REPLAY_FINANCE_RECEIPT_UNVERIFIED")
        overview, details = obj["overview"], obj["details"]
        if (not isinstance(overview, list) or not isinstance(details, list) or len(overview) != 1 or len(details) != 1
                or not overview[0].get("id") or overview[0]["id"] != details[0].get("id")):
            raise ValueError("SAME_SOURCE_REPLAY_FINANCE_ROWS_UNVERIFIED")
        return {**{key: obj[key] for key in ("status", "source", "trade_date", "fetched_at", "item_count",
                                            "raw_item_count", "cannot_confirm", "recommendation_status", "write_policy")},
                **{kind: [{key: row[key] for key in _FINANCE_FIELDS if key in row} for row in obj[kind]]
                   for kind in ("overview", "details")}, **SAFETY}

    def _auction(self) -> tuple[dict, dict]:
        return self._cached("auction", self.a_auction, self._load_auction, root=_stage_root(self.root))

    def _load_auction(self) -> tuple[dict, dict]:
        root, refs = _stage_root(self.root), self.a_auction
        manifest = self._load(refs["manifest"], root=root)
        receipt = self._load(refs["receipt"], root=root)
        envelope = manifest["selection_envelope"]
        relative = refs["artifact"].path.relative_to("selection").as_posix()
        expected = {"owner": "stage_center", "role": _AUCTION_ROLE, "run_id": _AUCTION_RUN,
                    "row_count": 10, "artifact_relative": relative, "selection_status": "PARTIAL_WITH_ROWS"}
        if (manifest.get("schema_version") != "stage_center.selection.manifest.v1"
                or receipt.get("schema_version") != "stage_center.selection.receipt.v1"
                or any(any(record.get(key) != value for key, value in expected.items())
                       for record in (manifest, receipt))
                or envelope.get("schema_version") != "stage_center.selection.v2"
                or envelope.get("source_rows") != 302 or envelope.get("selection_status") != "PARTIAL_WITH_ROWS"
                or envelope.get("source_status") != "PARTIAL_WITH_ROWS"
                or manifest.get("algorithm_id") != "V3_STAGE_SELECTION_V1"
                or receipt.get("algorithm_id") != manifest["algorithm_id"]):
            raise ValueError("SAME_SOURCE_REPLAY_A_AUCTION_OWNER_UNVERIFIED")
        binding = {
            **{f"{key}_relative": ref.path.relative_to("selection").as_posix() for key, ref in refs.items()},
            **{f"{key}_bytes_sha256": ref.sha256 for key, ref in refs.items()},
            "run_id": _AUCTION_RUN, "algorithm_sha256": manifest["algorithm_sha256"],
            "raw_artifact_sha256": manifest["raw_artifact_sha256"], "artifact_id": envelope["artifact_id"],
            "manifest_canonical_sha256": receipt["manifest_sha256"],
            "receipt_canonical_sha256": canonical(receipt), "selected_rows": 10,
        }
        rows, proof = _read_selection(root, "2026-12-04", _AUCTION_STAGE, "A", binding)
        for row, rich in zip(rows, envelope["rows"], strict=True):
            if (_stage_symbol(rich.get("code"), "A") != row["symbol"] or rich.get("rank") != row["rank"]
                    or rich.get("score") != row["stage_score"] or rich.get("status") != row["owner_selection_status"]
                    or rich.get("trade_status") != "WATCH_ONLY" or rich.get("action_level") != "NO_BUY"
                    or rich.get("formal_eligible") is not False):
                raise ValueError("SAME_SOURCE_REPLAY_A_AUCTION_ROW_UNVERIFIED")
            row.update({key: rich[key] for key in _AUCTION_ROW_FIELDS if key in rich},
                       owner_display_status=row["owner_selection_status"], owner_selection_status="WATCH_ONLY")
        return ({"rows": rows, "data_completeness": "PARTIAL", "gaps": proof["cannot_confirm"]},
                {"execution_mode": _MODE, "cutoff_at": None, "source_rows": proof["source_rows"],
                 "role": _AUCTION_ROLE, "run_id": _AUCTION_RUN, "artifact_sha256": refs["artifact"].sha256,
                 "manifest_sha256": proof["manifest_canonical_sha256"],
                 "receipt_sha256": proof["receipt_canonical_sha256"]})

    def a_auction_stage(self, payload: dict) -> tuple[dict, dict] | None:
        if (self.a_auction and self._within_scope(payload, "trade_date")
                and payload.get("stage_id") == _AUCTION_STAGE
                and payload.get("market") in ("ALL", "A")):
            return owner_read(self._auction)
        return None

    def auction_evidence(self) -> dict:
        return self._evidence({"A.STAGE_0925": self.a_auction})

    def _news(self) -> dict:
        return self._cached("news", self.morning_news, self._load_news,
                            extra=(_NEWS_ROOT / "morning_news/latest.json",))

    def _load_news(self) -> dict:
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

    def morning_archive_date(self, publication_id: str) -> str | None:
        if publication_id == self.publication_id and self.morning_news:
            return f"{_DATE[:4]}-{_DATE[4:6]}-{_DATE[6:]}"
        return None

    def morning_archive(self, day: str, publication_id: str) -> dict | None:
        return owner_read(self._news) if day == self.morning_archive_date(publication_id) else None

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
        if a.get("status") not in ("READY_EMPTY", "NON_TRADING_DAY"):
            missing.extend(key for key in _A_RICH_FIELDS if _missing_mapping(a.get(key))
                           or (a.get(key) == [] and a.get("status") in _PENDING))
        native_a_model = a.get("model_review")
        picture = a.get("big_picture")
        native_picture = isinstance(picture, list) and bool(picture) and _has_market_metrics(picture[0])
        native_summary = isinstance(native_a_model, dict) and _has_market_metrics(native_a_model.get("market_summary"))
        # An overview may already come from either native field in the response.
        if native_summary and "big_picture" in missing:
            missing.remove("big_picture")
        model_candidates = ("safety", "shadow_watch_pool") if native_picture else (
            "market_summary", "safety", "shadow_watch_pool")
        can_fill_a_model = a.get("status") not in ("READY_EMPTY", "NON_TRADING_DAY") and (
            native_a_model is None or (isinstance(native_a_model, dict) and native_a_model.get("status") not in
                                       ("READY_EMPTY", "NON_TRADING_DAY")))
        if can_fill_a_model:
            native_a_model = native_a_model or {}
            missing_model = {key for key in model_candidates if _missing_mapping(native_a_model.get(key))}
        else:
            missing_model = set()
        if fields := owner_read(self._a_fields) if missing or missing_model else None:
            additions = {key: fields[key] for key in missing if key in fields}
            model_fields = {key: value for key, value in fields.get("model_review", {}).items()
                            if key in missing_model and value}
            if model_fields:
                additions["model_review"] = {**native_a_model, **model_fields}
            a = {**a, **additions}
            changed.update({f"A.{key}": self.a_review for key in additions})
        model = hk.get("model_selection_review")
        if (model is None or isinstance(model, dict)) and hk.get("status") not in ("READY_EMPTY", "NON_TRADING_DAY"):
            model = model or {}
            can_add_rows = not model.get("top20_attribution") and model.get("status") in _PENDING
            can_add_metric = model.get("status") not in ("READY_EMPTY", "NON_TRADING_DAY")
            source = owner_read(self._hk_source) if can_add_rows or can_add_metric else None
            rows = owner_read(self._cached, "hk_attribution", self.hk_review,
                              lambda: self._hk_attribution(self._hk_source())) if source else None
            metric = owner_read(self._hk_formal, source, rows) if rows and can_add_metric else None
            formal = owner_read(self._hk_formal_additions, model, metric, rows) if rows else None
            if formal:
                model = {**model, **formal}
                changed["HK.model_0_2_close_top20_hits"] = self.hk_review
            if rows and can_add_rows and formal is not None:
                model = {**model, "status": "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE",
                         "attribution_evidence_status": "PARTIAL_RESEARCH_ONLY", "top20_attribution": rows}
                counts = model.get("row_counts")
                counts = counts if isinstance(counts, dict) else {}
                close_count = counts.get("close_top20")
                if type(close_count) is not int or not 0 <= close_count <= 20:
                    model["row_counts"] = {**counts, "close_top20": len(rows)}
                changed["HK.top20_attribution"] = self.hk_review
            if "HK.top20_attribution" in changed or formal:
                hk = {**hk, "model_selection_review": model}
        if not changed:
            return payload
        return {**payload, "market_reviews": {**markets, "A": a, "HK": hk},
                "same_source_replay": self._evidence(changed)}

    def research(self, payload: dict) -> dict:
        if not self._within_scope(payload, "research_date") or payload.get("endpoint_mode") not in ("EXACT", "LATEST"):
            return payload
        updates, changed = {}, {}
        if _empty_lane(payload.get("morning_news"), "articles", "article_count"):
            if source := owner_read(self._news):
                updates["morning_news"] = source
                changed["morning_news.articles"] = self.morning_news
        if self.external_finance and _empty_lane(payload.get("external_finance"), "items", "overview", "details",
                                                 "item_count", "raw_item_count"):
            if source := owner_read(self._finance):
                updates["external_finance"] = source
                changed["external_finance"] = self.external_finance
        return {**payload, **updates, "same_source_replay": self._evidence(changed)} if updates else payload
