"""One set of business DTOs over the bound vertical-slice publication."""
from datetime import datetime
from typing import Any

from v4_core.publication_index import SLICE_STAGE, Publication
from v4_core.contracts.workflows import STAGE_CLOCKS
from v4_core.contracts.http_v1 import stage_a_count_v1
from v4_core.read_models.report_roles import canonical_title_code, project_report_roles, report_subject_count
from v4_core.runner.live_research_owner import SAFETY, STOCK, ZONE, canonical

_PUBLIC_READ = {"RESEARCH_ONLY": True, "write_performed": False, **SAFETY}
_DISPLAY_ONLY = {"execution_verified": False, "natural_verified": False}
_ALIASES = {"A": "A_SHARE", "HK": "HK_CONNECT"}


def _time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
        return (parsed if parsed.utcoffset() is not None else parsed.replace(tzinfo=ZONE)).astimezone(ZONE)
    except (ValueError, TypeError):
        return None


def _news(row: dict, publication: Publication, cutoff: str | None, stage: str) -> dict:
    if isinstance(row.get("news_quality_score"), (float, int)):
        return {"news_article_count": row.get("news_article_count"), "news_evidence_status": "OWNER_STAGE_SCORE"}
    if not publication.morning_news or not cutoff or not row.get("name"):
        return {"news_article_count": None, "news_evidence_status": "CANNOT_CONFIRM",
                "news_missing_reason": "STAGE_NEWS_SOURCE_OR_NAME_UNVERIFIED"}
    all_articles = publication.morning_news["articles"]
    name = row["name"]
    matches = {}
    boundary = _time(cutoff)
    for item in all_articles:
        published = _time(item.get("published_at"))
        body, url = item.get("body_text"), item.get("url")
        if (published is None or published.date().isoformat() != publication.trade_date or published > boundary
                or item.get("body_status", "ARTICLE_BODY_READ") != "ARTICLE_BODY_READ"
                or not isinstance(body, str) or name not in body or not isinstance(url, str) or not url):
            continue
        index = body.index(name)
        matches[url] = {
            "source_title": item.get("title"), "source_url": url, "published_at": item.get("published_at"),
            "logic_excerpt": body[max(0, index - 80): index + len(name) + 160].strip(),
            # Frozen owner contract, with no pool membership/intersection bonuses.
            "score": 42.0 + (6.0 if str(item.get("category") or "").strip() else 0.0),
        }
    if not matches:
        return {"news_evidence_status": "VERIFIED_NO_MATCH", "news_article_count": 0,
                "news_missing_reason": "截至该阶段的新闻正文未匹配到该股票"}
    entry = publication.source_index[f"A/{stage}"]
    return {
        "news_article_count": len(matches), "news_evidence_status": "VERIFIED_READ_ONLY_SUPPLEMENT",
        "news_missing_reason": "原阶段未生成新闻分；补关联分未计入原阶段分",
        "news_link": {
            "score": max(item["score"] for item in matches.values()), "article_count": len(matches),
            "articles": [{key: value for key, value in item.items() if key != "score"} for item in matches.values()],
            "mode": "READ_ONLY_SUPPLEMENT_NOT_IN_ORIGINAL_STAGE_SCORE", "pit_capture_verified": False,
            "articles_sha256": canonical(all_articles), "source_binding": publication.morning_news["source_binding"],
            "trade_date": publication.trade_date.replace("-", ""), "cutoff": boundary.time().isoformat(),
            "selection_artifact_sha256": entry["artifact_sha256"],
        },
    }


class VerticalReads:
    def __init__(self, publication: Publication, stage_id: str = SLICE_STAGE):
        self.publication = publication
        self.stage_id = stage_id
        self.markets = (publication.owned_stages.get(stage_id, {}) if publication.owned
                        else publication.stage_markets if stage_id == SLICE_STAGE else {})
        self.compact = publication.trade_date.replace("-", "")
        self.metadata = {**publication.provenance(), **_PUBLIC_READ}

    def rows(self, market: str) -> list[dict]:
        market_data = self.markets.get(market)
        if not market_data:
            return []
        entry = self.publication.source_index[f"{market}/{self.stage_id}"]
        rows = []
        for fact in market_data["rows"]:
            symbol = fact["symbol"]
            name = fact.get("name") or fact.get("stock_name")
            if not name and market == "A":
                name = self.publication.names.get(symbol.split(".", 1)[0])
            ticker_status = "WATCH_ONLY" if fact["owner_selection_status"] == "WATCH_ONLY" else "CANNOT_CONFIRM"
            row = {
                **fact, "name": name, "stock_name": name, "display_name": name, "code": symbol, "market": market,
                "canonical_symbol": symbol, "trade_date": self.compact, "stage": self.stage_id, "stage_id": self.stage_id,
                "status": ticker_status, "trade_status": ticker_status, "recommendation_status": ticker_status,
                "data_completeness": market_data["data_completeness"], "source_verified": True,
                "execution_mode": entry["execution_mode"], "publication_id": self.publication.publication_id,
                "data_cutoff": fact.get("data_cutoff") or fact.get("source_last_bar_time") or entry.get("cutoff_at"),
                "formal_eligible": False,
                "selection_manifest_receipt_verified": True, **_DISPLAY_ONLY, **_PUBLIC_READ,
            }
            if market == "A" and row.get("news_link") is None:
                row.update(_news(row, self.publication, entry["cutoff_at"], self.stage_id))
            rows.append(row)
        return rows

    def stage(self, market: str | None, limit: int) -> dict:
        requested = {v: k for k, v in _ALIASES.items()}.get(market, market)
        choices = (requested,) if requested in _ALIASES else tuple(_ALIASES)
        totals, groups, all_rows = {}, {}, []
        for key, alias in _ALIASES.items():
            source = self.markets.get(key) if key in choices else None
            rows = self.rows(key) if source else []
            totals[key] = len(rows) if source is not None else None
            completeness = source["data_completeness"] if source else "CANNOT_CONFIRM"
            state = "PARTIAL_WITH_ROWS" if rows and completeness == "PARTIAL" else completeness
            gaps = source["gaps"] if source else ["SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID"]
            entry = self.publication.source_index.get(f"{key}/{self.stage_id}", {}) if source else {}
            all_rows.extend(rows)
            groups[key] = {
                "market": alias, "trade_date": self.compact, "stage_id": self.stage_id,
                "status": state, "selection_status": state, "source_status": completeness,
                "source_verified": bool(source), "data_completeness": completeness,
                "execution_mode": entry.get("execution_mode"), "recommendation_status": "WATCH_ONLY" if rows else "RESEARCH_ONLY",
                "display_mode": state, "data_level": state, "candidate_count": totals[key],
                "source_rows": entry.get("source_rows"), "requested_rows": None, "selected_rows": totals[key],
                "observation_count": totals[key], "rows": rows, "selection_manifest_receipt_verified": bool(source),
                "source_evidence": [f"selection manifest sha256={entry['manifest_sha256']}"] if source else [],
                "cannot_confirm": gaps, **_DISPLAY_ONLY,
            }
        visible = all_rows[:limit] if limit > 0 else all_rows
        for key, group in groups.items():
            group["rows"] = [row for row in visible if row["market"] == key]
        known = [totals[key] for key in choices]
        total = sum(known) if all(value is not None for value in known) else None
        actual = [groups[key]["data_completeness"] for key in choices]
        status = ("READY" if actual and all(status == "READY" for status in actual) else "PARTIAL_WITH_ROWS") if visible else (
            "READY_EMPTY" if total == 0 and actual and all(v == "READY_EMPTY" for v in actual) else "CANNOT_CONFIRM"
        )
        stage = {"stage_id": self.stage_id, "status": status, "display_status": status, "window": "09:35-09:40" if self.stage_id == SLICE_STAGE else STAGE_CLOCKS.get(self.stage_id)}
        return {
            **self.metadata, **_DISPLAY_ONLY, "schema_version": "v4.stage_workbench.v1",
            "trade_date": self.compact, "date": self.compact, "target_date": self.compact, "stage_id": self.stage_id,
            "status": status, "stage": stage, "market": requested or "ALL",
            "source_verified": any(groups[key]["source_verified"] for key in choices),
            "data_completeness": "PARTIAL" if status == "PARTIAL_WITH_ROWS" else status,
            "markets": groups, "market_summaries": groups,
            "selection_markets": {_ALIASES[key]: group for key, group in groups.items()},
            "selected_a_rows": stage_a_count_v1(totals.get("A")), "selected_hk_rows": totals.get("HK"),
            "selected_total_rows": total,
            "count": len(visible), "unified_rows": visible, "rows": visible, "items": visible,
            "execution_evidence": {"status": "SOURCE_BOUND" if self.markets else "CANNOT_CONFIRM",
                                   "trade_date": self.compact, "stage_id": self.stage_id, **_DISPLAY_ONLY, **_PUBLIC_READ,
                                   "cannot_confirm": list(self.publication.gaps)},
        }

    def research(self, mode="EXACT") -> dict:
        return project_report_roles(self._research_lane(mode))

    def _research_lane(self, mode="EXACT") -> dict:
        publication = self.publication
        known = publication.research is not None
        payload, binding, slots, _ = publication.research if known else ({}, {}, [], [])
        articles = payload.get("articles", [])
        stocks = payload.get("stock_pool", [])
        eligible = [dict(row) for row in stocks if STOCK.fullmatch(str(row.get("stock_code", "")))]
        quarantined = [row for row in stocks if not STOCK.fullmatch(str(row.get("stock_code", "")))]
        timeline = [{**row, "evidence_id": row.get("feed_event_id", row["article_id"]),
                     "event_id": row.get("feed_event_id", row["article_id"]),
                     "event_time": row.get("published_at")} for row in articles if isinstance(row.get("article_id"), str)]
        zsxq = [dict(article) for article in payload.get("topics", timeline)
                if str(article.get("source_type", "")).lower() == "zsxq"]
        native_archive = payload.get("native_daily_archive") is True
        source_status = payload.get("status", "CANNOT_CONFIRM")
        partial_archive = native_archive and source_status == "READY_WITH_DECLARED_GAPS"
        # The shipped lane contract uses READY to mean a materialized payload.
        # Keep archive authority and coverage in their own fields.
        status = "READY" if native_archive else "LIVE_HOURLY" if known else "NOT_MATERIALIZED"
        daily = payload.get("daily_archive_binding") or publication.source_index.get("ALL/RESEARCH_DAILY_ARCHIVE")
        daily_status = daily.get("status", "READY") if daily else "NOT_MATERIALIZED"
        hourly_status = "LIVE_HOURLY" if slots else "NOT_MATERIALIZED"
        messages = payload.get("key_investment_messages", [])
        gaps = [*publication.gaps, *payload.get("cannot_confirm", [])]
        if native_archive and not messages and payload["high_priority_status"]["status"] == "CANNOT_CONFIRM":
            gaps.append("LANE_PERIPHERAL_NOT_MATERIALIZED:key_investment_messages")
        return {
            **self.metadata, "schema_version": "v3_5.research_lane.v1", "research_date": self.compact,
            "status": status, "lane_status": "PARTIAL" if partial_archive else status, "daily_archive_status": daily_status,
            "daily_archive_binding": daily, "source_verified": known,
            "data_completeness": "PARTIAL" if partial_archive else source_status,
            **({"source_status": source_status} if native_archive else {}),
            "execution_mode": binding.get("execution_mode", "OWNER_LIVE_HOURLY") if known else None,
            "endpoint_mode": mode,
            **({} if known else {"reason": "RESEARCH_OWNER_PUBLICATION_UNAVAILABLE"}),
            "machine_cards": payload.get("machine_cards", []),
            "stock_research_daily": eligible, "stock_research_timeline": timeline, "research_pool_bridge": eligible,
            "key_investment_messages": messages,
            **({key: payload[key] for key in ("high_priority_status", "jyg_coverage")} if native_archive else {}),
            "external_finance": {"status": "CANNOT_CONFIRM"},
            "ai_news": {"status": "CANNOT_CONFIRM"},
            "news_workbench": {"status": "CANNOT_CONFIRM"},
            "research_event_count": len(timeline) if known else None,
            "stock_pool_original_count": len(stocks) if known else None,
            "quarantined_row_count": len(quarantined) if known else None, "stock_pool_quarantined": quarantined,
            "source_binding": binding, "morning_news": publication.morning_news or {"status": "CANNOT_CONFIRM", "articles": []},
            "hourly_research": {"status": hourly_status, "latest_slot": slots[-1]["slot"] if slots else None,
                                "slot_count": len(slots) if known else None,
                                "source_binding": slots[-1] if slots else {}, "slots": slots},
            "zsxq_hourly": {"status": source_status if native_archive else status,
                            "items": zsxq, "topic_count": len(zsxq) if known else None,
                            "item_count": len(zsxq) if known else None,
                            "slot_count": len(payload.get("zsxq_feed_slots", slots)) if known else None,
                            **({"source_scope": "EXACT_DAILY_ARCHIVE_WITH_BOUND_HOURLY_ZSXQ"} if native_archive else {})},
            "research_quality_summary": {"source_counts": payload.get("source_counts", {}),
                                         **({"source_count_basis": "DEDUPLICATED_SOURCE_ARTICLE",
                                              "archive_counts": daily["counts"]} if native_archive else {})},
            "cannot_confirm": list(dict.fromkeys(gaps)),
            "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY",
        }

    def stock(self, symbol: str) -> dict[str, Any] | None:
        market = "HK" if symbol.endswith(".HK") else "A"
        row = next((r for r in self.rows(market) if r["symbol"] == symbol), None)
        if row is None:
            return None
        lane = self.research()
        events = [event for event in lane["stock_research_timeline"]
                  if canonical_title_code(event.get("stock_code")) == canonical_title_code(symbol)]
        return {**self.metadata, "stage_id": self.stage_id, "symbol": symbol, "market": market,
                "stage_selection": row, "research_events": events,
                "research_event_count": len(events) if self.publication.research is not None else None,
                "recommendation_status": row["recommendation_status"]}

    def review(self, complete: dict | None = None) -> dict:
        stage = self.stage(None, 0)
        evidence = [{
            **row, "stock_code": row["symbol"], "stock_name": row["name"],
            "pct_change": row.get("current_change_pct"),
        } for row in stage["rows"]]
        lane = self._research_lane()
        status = "PARTIAL_STAGE_EVIDENCE" if evidence else "READY_EMPTY" if stage["status"] == "READY_EMPTY" else "CANNOT_CONFIRM"
        review = {
            **self.metadata, "trade_date": self.compact, "status": status, "headline": "阶段候选仅作 WATCH_ONLY 验证锚",
            "stage_validation_rows": [row for row in evidence if row["market"] == "A"],
            "review_surface": {"tier": "V3_RICH_PARTIAL", "status": status, "trade_date": self.compact},
        }
        if complete and (complete.get("trade_date") not in {self.compact, self.publication.trade_date}
                         or any(complete.get(key) is not False for key in SAFETY)):
            complete = None
        closed_markets = (complete or {}).get("market_reviews")
        closed_markets = closed_markets if isinstance(closed_markets, dict) else {}
        markets = {"A": {**review, "market": "A"},
                   "HK": {"market": "HK", "trade_date": self.compact, "status": "CANNOT_CONFIRM"}}
        for key in markets.keys() & closed_markets.keys():
            closed = closed_markets[key]
            if isinstance(closed, dict) and closed.get("trade_date") in {None, self.compact, self.publication.trade_date}:
                markets[key] = dict(closed)
        day_review = (complete or {}).get("research_review")
        completed_intraday = (complete or {}).get("intraday_research")
        return {
            **(complete or {}), **self.metadata, "trade_date": self.compact, "status": (complete or {}).get("status", status),
            "market_reviews": markets,
            "research_review": day_review if isinstance(day_review, dict) else {**self.metadata, "trade_date": self.compact, "status": status},
            "intraday_research": {**(completed_intraday if isinstance(completed_intraday, dict) else {}),
                                  **self.metadata, "trade_date": self.compact, "status": status,
                                  "stage_evidence": evidence, "hourly_research": lane["hourly_research"],
                                  "zsxq_topic_count": lane["zsxq_hourly"]["topic_count"],
                                  "report_subject_count": report_subject_count(lane)
                                  if self.publication.research is not None else None,
                                  "research_event_count": len(lane["stock_research_timeline"]) if self.publication.research is not None else None},
        }
