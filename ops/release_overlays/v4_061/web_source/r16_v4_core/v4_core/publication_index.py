"""Content-address current-day stage and research facts under a single publication."""
from collections import OrderedDict
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, time
import json
from pathlib import Path
from threading import RLock

from v4_core.contracts.publication import PublicationState, SLICE_STAGE, trade_date
from v4_core.contracts.research_day import bound_daily_archive
from v4_core.composite_manifest import CompositeSnapshot
from v4_core.contracts.workflows import HOURLY_RESEARCH_SLOTS, PRODUCTS, STAGE_CLOCKS, aware_timestamp
from v4_core.publications import NativePublications, freeze_json, verified_record_file_sha256
from v4_core.runner.evidence import EvidenceError
from v4_core.runner.live_research_owner import (
    ZONE, canonical, owner_read, read_daily_archive_binding, read_hourly_publication, read_json, read_morning_news, safe,
)
from v4_core.runner.main_windows import _read_selection

SLICE_WINDOW = "0940"
_MARKETS = {"A": "A_SHARE", "HK": "HK_CONNECT"}
_SCOPES = (
    ("daily_windows", "main_windows", "NATURAL"),
    ("daily_windows", "main_windows_recovery", "RECOVERY"),
    ("daily_windows_backfill", "main_windows_backfill", "BACKFILL"),
)
_ROW_IDENTITY = ("symbol", "rank", "stage_score", "owner_selection_status")
_FAILURE = (OSError, ValueError, KeyError, TypeError, AttributeError)
_WINDOW_LIMIT = 2 * 1024**2


@dataclass(frozen=True)
class Publication:
    publication_id: str
    trade_date: str
    source_index: dict
    stage_markets: dict
    research: tuple | None
    morning_news: dict | None
    names: dict
    state: PublicationState
    gaps: tuple[str, ...]
    owned_stages: dict = field(default_factory=dict)
    owned: dict = field(default_factory=dict)
    composite_snapshot: CompositeSnapshot | None = None

    def provenance(self) -> dict:
        return {
            "publication_id": self.publication_id, "publication_schema": "v4.research_publication.v1",
            "trade_date": self.trade_date,
            "source_index": {key: {**entry, "publication_id": self.publication_id}
                             for key, entry in self.source_index.items()},
            **asdict(self.state), "cannot_confirm": list(self.gaps),
        }


class PublicationIndex:
    """Resolve the unique exact date/market/stage or lane owner from local bindings."""

    def __init__(self, data: Path, logs: Path, *, stage_owner: Path | None = None, research_roots=None, clock=None):
        self.data, self.logs = data.resolve(), logs.resolve()
        self.native = NativePublications(self.data, self.logs)
        self.reference = stage_owner is not None and research_roots is not None
        self.stage_owner = Path(stage_owner or self.data / "stage_owner").resolve()
        self.research_roots = research_roots
        self.clock = clock or (lambda: datetime.now(ZONE))
        self._seen: OrderedDict[str, Publication] = OrderedDict()
        self._research_seen = OrderedDict()
        self._lock = RLock()

    def owns(self, value) -> bool:
        try:
            day = trade_date(value)
        except ValueError:
            return False
        if not self.reference:
            return self.native.manifests.claimed() or self._has_owned(day)
        # Isolated exact partitions control admission; a broken claimed
        # publication must fail closed instead of falling into legacy reads.
        return any(self._journal(day, journal).exists() or (self.data / self._window(day, namespace)).exists()
                   for journal, namespace, _ in _SCOPES)

    def _journal(self, day, journal):
        return self.logs / journal / f"{day}_{SLICE_WINDOW}.jsonl"

    def _window(self, day, namespace):
        return f"{namespace}/{day}/{SLICE_STAGE}.json"

    def _bound_stage(self, day, journal, namespace, mode):
        path = self._journal(day, journal)
        if path.resolve() != path or not path.is_file():
            return None
        with path.open("rb") as handle:
            lines = handle.read(_WINDOW_LIMIT + 1)
        if len(lines) > _WINDOW_LIMIT:
            raise EvidenceError("PUBLICATION_STAGE_JOURNAL_TOO_LARGE")
        relative = self._window(day, namespace)
        window, window_sha = read_json(self.data, relative)
        owner_ref = window["owner_receipt"]
        for line in reversed(lines.splitlines()):
            receipt = json.loads(line)
            detail = receipt.get("workload", {}).get("detail", {})
            if (receipt.get("schedule_status") in {"DONE", "PARTIAL"} and receipt.get("trade_date") == day
                    and str(receipt.get("window", "")).replace(":", "") == SLICE_WINDOW
                    and receipt.get("execution_mode") == mode and detail.get("stage_id") == SLICE_STAGE
                    and detail.get("artifact") == str(self.data / relative)
                    and detail.get("artifact_sha256") == window_sha and detail.get("owner_receipt") == owner_ref):
                break
        else:
            return None
        owner_path = f"receipts/{day.replace('-', '')}/{SLICE_STAGE}/receipt.json"
        if (window.get("trade_date") != day or window.get("stage_id") != SLICE_STAGE
                or window.get("schema") != "v4_core.main_window.v1"
                or window.get("execution_mode", mode) != mode or not safe(window)
                or window.get("source_owner_root") != str(self.stage_owner)
                or owner_ref["path"] != owner_path):
            raise EvidenceError("PUBLICATION_STAGE_WINDOW_BINDING_INVALID")
        source, owner_sha = read_json(self.stage_owner, owner_path)
        dispatch = source.get("dispatch_mode"), source.get("due_status")
        permitted = {("NATURAL", "DUE")} if mode == "NATURAL" else {
            ("NATURAL", "DUE"), ("RECOVERY", "LATE_CATCHUP_REPLAY"),
        }
        if (owner_sha != owner_ref.get("sha256") or trade_date(source["trade_date"]) != day
                or source.get("stage_id") != SLICE_STAGE or source.get("schema_version") != "stage_center.runner.receipt.v1"
                or source.get("runner") != "stage_center" or source.get("write_performed") is not True
                or dispatch not in permitted or not safe(source)):
            raise EvidenceError("PUBLICATION_STAGE_OWNER_BINDING_INVALID")
        return window, window_sha, source, owner_sha, mode

    def _stage(self, day):
        gaps = []
        for scope in _SCOPES:
            try:
                bundle = self._bound_stage(day, *scope)
            except _FAILURE:
                gaps.append(f"STAGE_{scope[2]}_BINDING_UNVERIFIED")
                continue
            if bundle:
                return self._stage_markets(day, bundle)
        return {}, {}, None, tuple(gaps or ["STAGE_PUBLICATION_UNAVAILABLE"])

    def _stage_markets(self, day, bundle):
        window, window_sha, source, owner_sha, mode = bundle
        markets, entries, gaps = {}, {}, []
        for market, owner_market in _MARKETS.items():
            try:
                facts = window["market_results"][market]
                rows, proof = _read_selection(self.stage_owner, day, SLICE_STAGE, market,
                                              source["selection_artifacts"][owner_market])
                recorded = facts["owner_rows"]
                if (not isinstance(recorded, list) or len(recorded) != facts["owner_row_count"]
                        or len(rows) != len(recorded)
                        or any(any(row.get(k) != ref.get(k) for k in (_ROW_IDENTITY if set(ref) <= {
                            *_ROW_IDENTITY, "recommendation_status", "tradable", "research_only", "production_allowed",
                            "buy_gate_updated", "orders_sent",
                        } else ref)) for row, ref in zip(rows, recorded, strict=True))
                        or any(facts["owner_selection"].get(k) != v for k, v in proof.items())):
                    raise EvidenceError("PUBLICATION_STAGE_SELECTION_BINDING_INVALID")
                raw_cutoff = facts.get("source", {}).get("cutoff_at")
                cutoff = _stage_cutoff(day, raw_cutoff)
                completeness = "READY_EMPTY" if not rows and proof["status"] == "READY_EMPTY" else facts["status"]
                market_gaps = list(facts.get("cannot_confirm", []))
                markets[market] = {"rows": rows, "data_completeness": completeness, "gaps": market_gaps}
                entries[f"{market}/{SLICE_STAGE}"] = {
                    "trade_date": day, "market": market, "stage": SLICE_STAGE, "producer": "stage_center",
                    "run_id": proof["run_id"], "input_sha256": proof["raw_artifact_sha256"],
                    "cutoff_at": cutoff, "execution_mode": mode, "manifest_sha256": proof["manifest"]["sha256"],
                    "artifact_sha256": proof["artifact"]["sha256"], "source_rows": proof["source_rows"],
                    "owner_receipt_sha256": owner_sha, "window_sha256": window_sha, "gap_reasons": market_gaps,
                }
            except _FAILURE:
                gaps.append(f"STAGE_MARKET_BINDING_UNVERIFIED:{market}")
        return markets, entries, mode, tuple(gaps)

    def resolve(self, value: str, *, publication_id: str | None = None,
                kinds: frozenset[str] | None = None, include_bindings: bool = True,
                snapshot: CompositeSnapshot | None = None,
                binding_slots: frozenset[tuple[str, str]] = frozenset(),
                project_research_news: bool = False) -> Publication:
        day = trade_date(value)
        if not self.reference:
            try:
                snapshot, records = self.native.snapshot_records(
                    day, publication_id=publication_id, kinds=kinds, include_bindings=include_bindings,
                    snapshot=snapshot, binding_slots=binding_slots, project_research_news=project_research_news,
                )
            except _FAILURE as exc:
                raise KeyError("PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
            return self._resolve_owned(day, records, snapshot)
        with self._lock:
            if publication_id:
                existing = self._seen.get(publication_id)
                if existing is not None and existing.trade_date == day:
                    return existing
            latest = self._resolve(day)
            if publication_id and latest.publication_id != publication_id:
                raise KeyError("PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
            self._seen[latest.publication_id] = latest
            self._seen.move_to_end(latest.publication_id)
            while len(self._seen) > 16:
                self._seen.popitem(last=False)
            return latest

    def _has_owned(self, day: str) -> bool:
        return any(self.native.slots(day, kind) for kind in PRODUCTS)

    def _resolve(self, day):
        markets, entries, mode, stage_gaps = self._stage(day)
        research_root, news_root = self.research_roots
        research = owner_read(read_hourly_publication, research_root, day, self.clock().astimezone(ZONE))
        news = owner_read(read_morning_news, news_root, day)
        daily_archive = owner_read(read_daily_archive_binding, research_root, day)
        if daily_archive:
            entries["ALL/RESEARCH_DAILY_ARCHIVE"] = daily_archive
        names, name_binding = _verified_names(research_root, day) if "A" in markets else ({}, None)
        gaps = list(stage_gaps)
        if research:
            payload, binding, slots, hourly_gaps = research
            entries["ALL/RESEARCH_HOURLY"] = {
                "trade_date": day, "market": "ALL", "lane": "RESEARCH_HOURLY", "producer": "v35_hourly_research",
                "run_id": binding["receipt_sha256"], "input_sha256": payload["source_input_sha256"],
                "cutoff_at": binding["observed_at"], "execution_mode": "OWNER_LIVE_HOURLY",
                "payload_sha256": binding["payload_sha256"],
                "slot_sources": [{k: v[k] for k in ("slot", "payload_sha256", "receipt_sha256")} for v in slots],
                "gap_reasons": hourly_gaps,
            }
            gaps.extend(hourly_gaps)
        else:
            gaps.append("RESEARCH_OWNER_PUBLICATION_UNAVAILABLE")
        if news:
            receipt = news["source_binding"]["receipt"]
            entries["A/MORNING_NEWS"] = {
                "trade_date": day, "market": "A", "lane": "MORNING_NEWS", "producer": news["source_role"],
                "run_id": Path(receipt["path"]).parent.name, "input_sha256": news.get("source_input_sha256"),
                "cutoff_at": None, "execution_mode": "READ_ONLY_SUPPLEMENT",
                "source_binding": news["source_binding"], "gap_reasons": [],
            }
        else:
            gaps.append("MORNING_NEWS_OWNER_PUBLICATION_UNAVAILABLE")
        if name_binding:
            entries["A/SECURITY_NAME"] = name_binding
        elif "A" in markets:
            gaps.append("STAGE_SECURITY_NAME_AUTHORITY_UNAVAILABLE")
        digest = canonical({"schema": "v4.research_publication.v1", "trade_date": day, "index": entries, "gaps": gaps})
        market_complete = len(markets) == len(_MARKETS) and all(
            market["data_completeness"] in {"READY", "READY_EMPTY"} for market in markets.values())
        state = PublicationState("READY" if market_complete and research and news and not gaps else
                                 "PARTIAL" if entries else "CANNOT_CONFIRM",
                                 bool(markets or research), mode, "WATCH_ONLY" if markets else "RESEARCH_ONLY")
        return Publication(digest, day, entries, markets, research, news, names, state, tuple(gaps))


    def _resolve_owned(self, day: str, records: list[dict], snapshot: CompositeSnapshot | None) -> Publication:
        entries, owned, stages = {}, {}, {}
        by_kind = {kind: [] for kind in PRODUCTS}
        for record in records:
            by_kind[record["kind"]].append(record)
        for kind in sorted(PRODUCTS):
            partitions = by_kind[kind]
            owned[kind] = {record["slot"]: record for record in partitions if "payload" in record}
            for record in partitions:
                slot = record["slot"]
                binding = {key: record[key] for key in
                           ("trade_date", "producer", "run_id", "input_sha256", "observed_at", "execution_mode")}
                binding.update(payload_sha256=record["publication_id"], product_publication_id=record["publication_id"])
                entries[f"{kind}/{slot}"] = {**binding, "market": "ALL", "lane": kind}
                if kind != "stage" or slot not in STAGE_CLOCKS or "payload" not in record:
                    continue
                stages[slot] = record["payload"]["markets"]
                for market, group in stages[slot].items():
                    entries[f"{market}/{slot}"] = {
                        **binding, "market": market, "stage": slot, "cutoff_at": group["cutoff_at"],
                        "source_rows": group.get("source_rows", len(group["rows"])), "data_origin": group.get("data_origin"),
                        "manifest_sha256": record["input_sha256"],
                        "artifact_sha256": record["publication_id"], "gap_reasons": group["gaps"],
                    }
        research, news = self._project_native_research(owned["research"], day)
        if news is None and owned["preopen"]:
            preopen = next(reversed(owned["preopen"].values()))
            articles = preopen["payload"].get("morning_news")
            if articles is not None:
                news = {"status": "READY" if articles else "READY_EMPTY", "articles": articles,
                        "source_binding": {"publication_id": preopen["publication_id"]}}
        name_candidates = {}
        pool = owned["pool"].get("d1")
        if pool:
            for group in pool["payload"]["pools"].values():
                if group["market"] == "A":
                    for row in group["rows"]:
                        if name := row.get("name"):
                            name_candidates.setdefault(row["symbol"].split(".")[0], set()).add(name)
        for record in owned["stocks"].values():
            for row in record["payload"]["rows"]:
                f10 = row.get("f10") or {}
                if row["symbol"].endswith((".BJ", ".SH", ".SZ")) and (name := f10.get("name")):
                    if isinstance(name, str) and name.strip() and name.strip() not in {row["symbol"], row["symbol"].split(".")[0]}:
                        name_candidates.setdefault(row["symbol"].split(".")[0], set()).add(name.strip())
        names = {ticker: next(iter(values)) for ticker, values in name_candidates.items() if len(values) == 1}
        gaps = tuple(gap for lane, gap in (
            ("stage", "STAGE_PUBLICATION_UNAVAILABLE"), ("research", "RESEARCH_OWNER_PUBLICATION_UNAVAILABLE"),
            ("pool", "NATIVE_PRESELECTION_UNAVAILABLE"), ("manager", "NATIVE_MANAGER_PUBLICATION_UNAVAILABLE"),
            ("review", "NATIVE_REVIEW_PUBLICATION_UNAVAILABLE"),
        ) if not by_kind[lane])
        digest = snapshot.publication_id if snapshot else canonical(
            {"schema": "v4.research_publication.v1", "trade_date": day, "index": entries, "gaps": gaps})
        selection = stages.get(SLICE_STAGE, {})
        mode = entries.get(f"stage/{SLICE_STAGE}", {}).get("execution_mode")
        state = PublicationState("PARTIAL" if entries else "CANNOT_CONFIRM", bool(entries), mode,
                                 "WATCH_ONLY" if stages else "RESEARCH_ONLY")
        return Publication(digest, day, entries, selection, research, news, names, state, gaps, stages, owned, snapshot)

    def _project_native_research(self, records, day):
        inputs = tuple((slot, verified_record_file_sha256(record)) for slot, record in records.items())
        if not inputs or any(digest is None for _, digest in inputs):
            return _native_research(records, day)
        key = (day, inputs)
        with self._lock:
            if key not in self._research_seen:
                self._research_seen[key] = freeze_json(_native_research(records, day))
                if len(self._research_seen) > 4:
                    self._research_seen.popitem(last=False)
            self._research_seen.move_to_end(key)
            return self._research_seen[key]



def _research_binding(slot, record):
    return {"slot": slot, "payload_sha256": record["publication_id"], "receipt_sha256": record["input_sha256"],
            "observed_at": record["observed_at"], "execution_mode": record["execution_mode"]}


def _native_archive_feed(day, archive, binding, hourly):
    events, topic_events, hourly_slots = {}, {}, set()
    pairs = archive["mention_pairs"]
    paired = {ref.get("source_row_ref") for pair in pairs for ref in pair["source_refs"]}
    paired.update(pair["winner"].get("source_row_ref") for pair in pairs)
    candidates = [(pair["winner"], binding, pair) for pair in pairs]
    candidates.extend((row, binding, None) for row in archive["evidence_rows"] if row["source_row_ref"] not in paired)
    candidates.extend((row, ref, None) for row, ref in hourly if str(row.get("source_type", "")).lower() == "zsxq")
    gaps = []
    for row, ref, pair in candidates:
        identifier = row.get("article_id") or row.get("source_row_ref")
        if not isinstance(identifier, str) or not identifier.strip():
            gaps.append("RESEARCH_FEED_ROW_IDENTITY_UNAVAILABLE")
            continue
        if (published := row.get("published_at")) is not None:
            try:
                moment = aware_timestamp(published)
                if (moment.date().isoformat() != day
                        or ref["slot"] != "day" and moment > aware_timestamp(ref["observed_at"])):
                    raise ValueError
            except (TypeError, ValueError):
                gaps.append("RESEARCH_FEED_ROW_NOT_BOUND_TO_DATE")
                continue
        elif ref["slot"] != "day":
            gaps.append("RESEARCH_FEED_ROW_NOT_BOUND_TO_DATE")
            continue
        if ref["slot"] != "day":
            hourly_slots.add(ref["slot"])
        source = str(row.get("source_type") or "UNKNOWN").lower()
        url = pair["normalized_url"] if pair else row.get("url") or row.get("source_url")
        topic_key = (source, url if isinstance(url, str) and url else identifier)
        stock = pair["stock_code"] if pair else row.get("stock_code") or row.get("code") or ""
        event_key = (*topic_key, str(stock))
        publication = {"publication_id": ref["payload_sha256"], "input_sha256": ref["receipt_sha256"]}
        original_refs = pair["source_refs"] if pair else []
        if not original_refs:
            original_refs = [{"slot": row.get("slot") if ref["slot"] == "day" else ref["slot"],
                              "source_row_ref": row.get("source_row_ref") or row.get("article_id")}]
        if event_key not in events:
            title = row.get("source_title") or row.get("title")
            events[event_key] = {**row, "article_id": identifier, "feed_event_id": canonical(event_key),
                                 "title": title, "source_type": source, "source_publications": []}
            topic_events.setdefault(topic_key, []).append(event_key)
        refs = events[event_key]["source_publications"]
        for original in original_refs:
            lineage = {**original, **publication}
            if lineage not in refs:
                refs.append(lineage)
    topics = []
    for keys in topic_events.values():
        refs = []
        for key in keys:
            for lineage in events[key]["source_publications"]:
                if lineage not in refs:
                    refs.append(lineage)
        topics.append({**events[keys[0]], "source_publications": refs})
    return (list(events.values()), topics, dict(Counter(source for source, _ in topic_events)),
            gaps, sorted(hourly_slots))


def _native_research(records: dict, day: str) -> tuple[tuple | None, dict | None]:
    daily_record = records.get("day")
    archive = bound_daily_archive(daily_record, day)
    records = {slot: records[slot] for slot in sorted(HOURLY_RESEARCH_SLOTS & records.keys())}
    if not records and archive is None:
        return None, None
    articles, stocks, news, cards, gaps, slots, hourly = {}, {}, {}, {}, [], [], []
    for slot, record in records.items():
        product = record["payload"]
        ref = _research_binding(slot, record)
        for article in product.get("articles", []):
            if isinstance(article, dict) and isinstance(article.get("article_id"), str):
                articles[article["article_id"]] = article
                hourly.append((article, ref))
        stocks.update({row["stock_code"]: row for row in product.get("stock_pool", [])
                       if isinstance(row, dict) and "stock_code" in row})
        news.update({item["url"]: item for item in product.get("market_articles", [])
                     if isinstance(item, dict) and item.get("url")})
        cards.update({str(item.get("card_id") or item["document_id"]): {
            **item, "source_publication_id": ref["payload_sha256"], "source_slot": slot,
        } for item in product.get("machine_cards", [])
                      if isinstance(item, dict) and (item.get("card_id") or item.get("document_id"))})
        gaps.extend(product.get("cannot_confirm", []))
        slots.append(ref)
    latest = records[slots[-1]["slot"]] if slots else None
    data = {
        **(latest["payload"] if latest else {}), "articles": list(articles.values()), "stock_pool": list(stocks.values()),
        "machine_cards": list(cards.values()), "source_counts": dict(Counter(
            row.get("source_type", "UNKNOWN") for row in articles.values())),
    }
    daily_binding = _research_binding("day", daily_record) if archive is not None else None
    if archive is not None:
        feed, topics, counts, feed_gaps, zsxq_slots = _native_archive_feed(day, archive, daily_binding, hourly)
        data.update(articles=feed, topics=topics, source_counts=counts, stock_pool=archive["stock_rollups"],
                    status=archive["status"], native_daily_archive=True,
                    zsxq_feed_slots=zsxq_slots,
                    daily_archive_binding={**daily_binding, "archive_date": archive["archive_date"],
                                           "status": archive["status"], "authoritative": archive["authoritative"],
                                           "coverage": archive["coverage"], "counts": archive["counts"]},
                    key_investment_messages=[{**row, "evidence_text": row["reason"],
                                              "source_publication_id": daily_binding["payload_sha256"]}
                                             for row in archive["high_priority"]],
                    high_priority_status=archive["high_priority_status"], jyg_coverage=archive["jyg_coverage"])
        gaps.extend(archive["cannot_confirm"])
        gaps.extend(feed_gaps)
        if not cards:
            gaps.append("LANE_PERIPHERAL_NOT_MATERIALIZED:machine_cards")
    data["cannot_confirm"] = list(dict.fromkeys(str(gap) for gap in gaps))
    binding = daily_binding or slots[-1]
    morning = {"status": "READY", "articles": list(news.values()), "source_binding": slots[-1]} if news else None
    return (data, binding, slots, data["cannot_confirm"]), morning


def _stage_cutoff(day, value) -> str | None:
    try:
        cutoff = time.fromisoformat(value)
        stamp = datetime.combine(datetime.fromisoformat(day).date(), cutoff)
        return stamp.replace(tzinfo=ZONE).isoformat()
    except (ValueError, TypeError):
        return None


def _verified_names(root, day):
    """Exact one-pool display-name supplement, independently sealed by its owner."""
    compact = day.replace("-", "")
    pool = "a_share_research_recommendation_pool"
    relative = f"preselection_pools/{compact}/{pool}.json"
    try:
        artifact, digest = read_json(root, relative)
        receipt, receipt_sha = read_json(root, f"preselection_pools/{compact}/receipts/{pool}.json")
        manifest, manifest_sha = read_json(root, f"preselection_pools/{compact}/manifest.json")
        if (manifest[pool] != digest or receipt.get("artifact_sha256") != digest
                or receipt.get("artifact_path") != relative
                or receipt.get("source_sha256") != artifact.get("source_sha256")
                or receipt.get("pool_id") != pool or artifact.get("pool_id") != pool
                or receipt.get("trade_date") != compact or artifact.get("trade_date") != compact or not safe(artifact)):
            raise EvidenceError("STAGE_SECURITY_NAME_AUTHORITY_UNVERIFIED")
        names = {}
        for row in artifact["rows"]:
            ticker, name = row.get("code"), row.get("stock_name")
            if (row.get("target_date") == compact and isinstance(ticker, str) and ticker.isdecimal() and len(ticker) == 6
                    and isinstance(name, str) and name and name != ticker and safe(row)):
                names.setdefault(ticker, set()).add(name)
        return {ticker: next(iter(values)) for ticker, values in names.items() if len(values) == 1}, {
            "trade_date": day, "market": "A", "lane": "SECURITY_NAME",
            "producer": artifact.get("producer_id"), "run_id": receipt_sha,
            "input_sha256": artifact["source_sha256"], "manifest_sha256": manifest_sha, "artifact_sha256": digest,
            "cutoff_at": None, "execution_mode": "READ_ONLY_REFERENCE", "gap_reasons": [],
        }
    except _FAILURE:
        return {}, None
