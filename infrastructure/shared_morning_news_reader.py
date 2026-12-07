"""Fail-closed reader for the shared morning-news JSON contract."""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Callable, Mapping

from infrastructure.data_store import _date, _sha256
from infrastructure.isolated_package_loader import load_isolated_package_module

_RESOLVED_REGISTRY_MARKER = "STOCK_MENTIONS_RESOLVED_BY_EACH_CONSUMER_CANDIDATE_REGISTRY"
_SHARED_IMPORT_LOCK = threading.RLock()
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_REQUIRED_CATEGORIES = {"开盘必读", "盘前纪要", "盘前解读"}
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _capture_clock(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as error:
        raise ValueError("MORNING_NEWS_CAPTURE_CLOCK_UNVERIFIED") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("MORNING_NEWS_CAPTURE_CLOCK_UNVERIFIED")
    return parsed.astimezone(timezone.utc)


def verify_morning_news_availability(
    payload: Mapping[str, Any], receipt: Mapping[str, Any], *,
    evidence_paths: tuple[Path, Path, Path], as_of: datetime,
) -> datetime:
    """Return the strict PIT clock using the owner's payload, manifest and receipt."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("MORNING_NEWS_BOUNDARY_CLOCK_UNVERIFIED")
    articles = payload.get("articles")
    if (
        payload.get("status") != "MORNING_NEWS_READY"
        or not isinstance(articles, list)
        or any(not isinstance(row, Mapping) for row in articles)
        or not _REQUIRED_CATEGORIES.issubset({row.get("category") for row in articles})
    ):
        raise ValueError("MORNING_NEWS_REQUIRED_ARTICLES_NOT_READY")
    hashes = payload.get("source_hashes")
    if not isinstance(hashes, Mapping) or any(
        row.get("body_status") != "ARTICLE_BODY_READ"
        or row.get("capture_time_source") != "SUCCESSFUL_ARTICLE_RESPONSE_BODY_READ"
        or not _SHA256.fullmatch(str(row.get("capture_time_evidence_sha256") or ""))
        or hashes.get(row.get("url")) != row.get("capture_time_evidence_sha256")
        for row in articles
    ):
        raise ValueError("MORNING_NEWS_CAPTURE_CLOCK_UNVERIFIED")

    payload_mtime, manifest_mtime, receipt_mtime = (
        datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) for path in evidence_paths
    )
    publisher_clock = (
        _capture_clock(receipt["published_at"]) if "published_at" in receipt else receipt_mtime
    )
    captures = [_capture_clock(row.get("fetched_at")) for row in articles]
    ready_at = max(publisher_clock, payload_mtime, manifest_mtime, receipt_mtime)
    if any(
        value.astimezone(_SHANGHAI).strftime("%Y%m%d") != payload["trade_date"]
        for value in (ready_at, publisher_clock, *captures)
    ):
        raise ValueError("MORNING_NEWS_CAPTURE_DATE_MISMATCH")
    if max(captures) > min(publisher_clock, payload_mtime):
        raise ValueError("MORNING_NEWS_CAPTURE_AFTER_PUBLICATION")
    if ready_at >= as_of:
        raise ValueError("MORNING_NEWS_NOT_AVAILABLE_AT_BOUNDARY")
    return ready_at


class SharedMorningNewsReader:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def _resolve(self, relative: str) -> Path:
        candidate = (self.root / relative).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise ValueError("shared morning-news path escapes root")
        return candidate

    def link_candidates(
        self, trade_date: str, candidates: list[dict[str, Any]], *, cutoff: str
    ) -> dict[str, Any]:
        """Read-only body links using the existing verified producer/parser.

        Candidate identities come from a verified consumer artifact. Membership
        bonuses are deliberately absent; this is supplemental evidence, never
        a replacement for the immutable stage score or a PIT attestation.
        """
        payload = self.read(trade_date)
        if payload is None:
            raise ValueError("MORNING_NEWS_EXACT_DATE_MISSING")
        contract = self._shared_contract()
        if contract is None:
            raise ValueError("SHARED_MORNING_NEWS_PARSER_UNAVAILABLE")
        boundary = datetime.strptime(trade_date + cutoff, "%Y%m%d%H:%M:%S").replace(
            tzinfo=ZoneInfo("Asia/Shanghai")
        )
        articles = []
        excluded = []
        for article in payload["articles"]:
            try:
                published = datetime.fromisoformat(str(article.get("published_at") or ""))
                if published.tzinfo is None:
                    published = published.replace(tzinfo=boundary.tzinfo)
                if published.astimezone(boundary.tzinfo).strftime("%Y%m%d") != trade_date or published > boundary:
                    excluded.append("ARTICLE_OUTSIDE_STAGE_WINDOW")
                    continue
            except (TypeError, ValueError):
                excluded.append("ARTICLE_PUBLICATION_TIME_MISSING")
                continue
            articles.append(article)
        # No inferred preselect/formal/research intersection flags.
        identities = [{"stock_code": row["stock_code"], "stock_name": row["stock_name"]}
                      for row in candidates]
        mentions = contract[1](articles, identities)
        allowed = {(a.get("url"), a.get("title")): a for a in articles}
        for mention in mentions:
            article = allowed.get((mention.get("source_url"), mention.get("source_title")), {})
            mention["published_at"] = article.get("published_at")
        return {
            "mentions": mentions, "article_count": len(articles),
            "excluded_reasons": sorted(set(excluded)),
            "articles_sha256": _sha256(payload["articles"]),
            "candidate_identity_sha256": _sha256(identities),
            "source_input_sha256": payload.get("source_input_sha256"),
            "trade_date": trade_date, "cutoff": cutoff,
            "mode": "READ_ONLY_SUPPLEMENT_NOT_IN_ORIGINAL_STAGE_SCORE",
            "pit_capture_verified": False,
        }

    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, Mapping):
            raise ValueError("shared morning-news JSON is not an object")
        return dict(value)

    def _shared_contract(
        self,
    ) -> tuple[
        Callable[[Path | str, str], dict[str, Any]],
        Callable[[Any, Any], list[dict[str, Any]]],
    ] | None:
        """Load the shared producer functions without reimplementing them."""

        roots: list[Path] = []
        configured = str(os.environ.get("V3_SHARED_DATA_SOURCE_ROOT") or "").strip()
        if configured:
            roots.append(Path(configured).resolve())
        roots.append(Path(__file__).resolve().parents[1] / "upstreams" / "v3_shared_data")
        anchors = [self.root, *self.root.parents, Path.cwd(), *Path.cwd().parents]
        for anchor in anchors:
            roots.extend((anchor, anchor.parent / "v3_shared_data"))
        seen: set[Path] = set()
        for source_root in roots:
            source_root = source_root.resolve()
            if source_root in seen or not (
                (source_root / "shared_data" / "morning_news.py").is_file()
                and (source_root / "shared_data" / "public_morning_news.py").is_file()
            ):
                continue
            seen.add(source_root)
            with _SHARED_IMPORT_LOCK:
                try:
                    public = load_isolated_package_module(
                        source_root,
                        package_directory="shared_data",
                        module_leaf="public_morning_news",
                        namespace_prefix="v35_shared_public_morning_news",
                    )
                    morning = load_isolated_package_module(
                        source_root,
                        package_directory="shared_data",
                        module_leaf="morning_news",
                        namespace_prefix="v35_shared_morning_news",
                    )
                    loader = getattr(public, "load_shared_candidate_registry", None)
                    materializer = getattr(morning, "materialize_stock_mentions", None)
                    if callable(loader) and callable(materializer):
                        return loader, materializer
                except (ImportError, OSError, ValueError):
                    continue
        return None

    def _cannot_confirm_projection(
        self, payload: Mapping[str, Any], reason: str
    ) -> dict[str, Any]:
        projected = dict(payload)
        raw_items = payload.get("cannot_confirm") or []
        if isinstance(raw_items, str):
            raw_items = [raw_items]
        cannot_confirm = [
            str(item).strip() for item in raw_items if str(item).strip()
        ]
        if reason not in cannot_confirm:
            cannot_confirm.append(reason)
        projected["cannot_confirm"] = sorted(set(cannot_confirm))
        projected["stock_mentions"] = []
        projected["mention_count"] = 0
        projected["stock_mentions_materialization"] = reason
        return projected

    def _resolved_projection(
        self, payload: Mapping[str, Any], derived: list[dict[str, Any]]
    ) -> dict[str, Any]:
        projected = dict(payload)
        raw_items = payload.get("cannot_confirm") or []
        if isinstance(raw_items, str):
            raw_items = [raw_items]
        remaining = sorted(
            {
                str(item).strip()
                for item in raw_items
                if str(item).strip() and str(item).strip() not in {_RESOLVED_REGISTRY_MARKER, "STOCK_MENTIONS_CANDIDATE_REGISTRY_MISSING"}
            }
        )
        if remaining:
            projected["cannot_confirm"] = remaining
        else:
            projected.pop("cannot_confirm", None)
        projected["stock_mentions"] = derived
        projected["mention_count"] = len(derived)
        projected["stock_mentions_materialization"] = "SHARED_CANDIDATE_CONTRACT_BODY_MATCH"
        return projected

    @staticmethod
    def _bind_availability(
        payload: dict[str, Any], receipt: Mapping[str, Any], evidence_paths: tuple[Path, Path, Path],
        payload_sha: str, as_of: datetime,
    ) -> dict[str, Any]:
        available_at = verify_morning_news_availability(
            payload, receipt, evidence_paths=evidence_paths, as_of=as_of,
        )
        return {
            **payload,
            "source_binding": {
                "payload_sha256": payload_sha,
                "manifest_sha256": receipt["manifest_sha256"],
                "available_at": available_at.isoformat(timespec="microseconds"),
                "bound_as_of": as_of.isoformat(timespec="microseconds"),
                "publication_time_basis": "MAX_OWNER_ARTIFACT_MTIMES_AND_PUBLISHER_CLOCK",
            },
        }

    def read(
        self, trade_date: str, *, as_of: datetime | None = None, resolve_mentions: bool = True
    ) -> dict[str, Any] | None:
        trade_date = _date(trade_date)
        latest_path = self._resolve("morning_news/latest.json")
        if not latest_path.is_file():
            return None
        latest = self._read(latest_path)
        if (
            latest.get("schema_version") != "v3_shared_data.morning_news_latest.v1"
            or not isinstance(latest.get("entries"), Mapping)
        ):
            raise ValueError("shared morning-news latest pointer invalid")
        entry = latest["entries"].get(trade_date)
        if entry is None:
            return None
        if not isinstance(entry, Mapping):
            raise ValueError("shared morning-news latest entry invalid")
        payload_path = self._resolve(str(entry.get("payload_relative") or ""))
        manifest_path = self._resolve(str(entry.get("manifest_relative") or ""))
        receipt_path = self._resolve(str(entry.get("receipt_relative") or ""))
        payload = self._read(payload_path)
        manifest = self._read(manifest_path)
        receipt = self._read(receipt_path)
        articles = payload.get("articles")
        mentions = payload.get("stock_mentions")
        payload_sha = _sha256(payload)
        if (
            payload.get("schema_version") != "v3_shared_data.morning_news.v1"
            or payload.get("trade_date") != trade_date
            or payload.get("source_role") != "JIUYANGONGSHE_MORNING_NEWS"
            or not isinstance(articles, list)
            or payload.get("article_count") != len(articles)
            or not isinstance(mentions, list)
            or payload.get("mention_count") != len(mentions)
            or entry.get("payload_sha256") != payload_sha
            or manifest.get("payload_sha256") != payload_sha
            or receipt.get("manifest_sha256") != _sha256(manifest)
            or any(
                payload.get(key) is not False or receipt.get(key) is not False
                for key in ("production_allowed", "buy_gate_updated", "orders_sent")
            )
        ):
            raise ValueError("shared morning-news evidence failed verification")
        if as_of is not None:
            payload = self._bind_availability(
                payload, receipt, (payload_path, manifest_path, receipt_path), payload_sha, as_of,
            )
        if mentions or not resolve_mentions:
            return payload

        contract = self._shared_contract()
        if contract is None:
            return self._cannot_confirm_projection(
                payload, "CANNOT_CONFIRM_SHARED_MORNING_NEWS_PARSER_UNAVAILABLE"
            )
        load_registry, materialize = contract
        try:
            registry_result = load_registry(self.root, trade_date)
            registry = registry_result["rows"]
            public_status = {key: value for key, value in registry_result.items() if key != "rows"}
            payload = {**payload, "candidate_registry_status": public_status}
            if registry_result["status"] != "VERIFIED_PRIOR_SESSION_MASTER_MANIFEST_MATCH":
                reason = "STOCK_MENTIONS_CANDIDATE_REGISTRY_INCOMPLETE"
                if not registry:
                    payload = self._cannot_confirm_projection(payload, reason)
                    return self._cannot_confirm_projection(
                        payload, "STOCK_MENTIONS_CANDIDATE_REGISTRY_MISSING"
                    )
                payload = self._cannot_confirm_projection(payload, reason)
        except (KeyError, OSError, TypeError, ValueError):
            return self._cannot_confirm_projection(
                payload, "CANNOT_CONFIRM_SHARED_CANDIDATE_REGISTRY_INVALID"
            )
        if as_of is not None:
            # The current same-day pool may have arrived after this historic
            # boundary. Only exact prior-session identities are admissible
            # when rebuilding mentions from an immutable original.
            registry = [
                {"stock_code": row["stock_code"], "stock_name": row["stock_name"]}
                for row in registry
                if row.get("identity_signal_date")
                and row["identity_signal_date"] < trade_date
                and row.get("identity_artifact_sha256")
            ]
        if not registry:
            return self._cannot_confirm_projection(
                payload, "STOCK_MENTIONS_CANDIDATE_REGISTRY_MISSING"
            )
        try:
            derived = materialize(articles, registry)
        except (TypeError, ValueError):
            return self._cannot_confirm_projection(
                payload, "CANNOT_CONFIRM_SHARED_MENTION_MATERIALIZATION"
            )
        if not derived:
            return payload
        return self._resolved_projection(payload, derived)


__all__ = ["SharedMorningNewsReader", "verify_morning_news_availability"]
