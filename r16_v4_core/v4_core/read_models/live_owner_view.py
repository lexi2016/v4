"""Exact-day owner evidence for the isolated read-only replay surface."""
from dataclasses import replace

from v4_core.composite_manifest import PublicationUnavailable
from v4_core.read_models.vertical import VerticalReads
from v4_core.runner.evidence import EvidenceError
from v4_core.runner.a_share_intraday_quote_fallback import (
    latest_receipt_path as intraday_fallback_receipt_path,
    read_a_stage_fallback_selection,
)
from v4_core.runner.live_research_owner import (
    RESEARCH_PERIPHERALS, ZONE, canonical, owner_read, read_hourly_publication, read_morning_news,
    read_research_peripheral,
)
from v4_core.runner.main_windows import _materialize_market, observe_stage_receipt
from v4_core.runner.schedule import MAIN_STAGES


_STAGE_STARTS = {spec.stage_id: start for start, spec in MAIN_STAGES.items()}


class LiveOwnerView:
    """One current-head request scope, with no published product writes."""

    @classmethod
    def open(cls, index, replay, snapshot, day, publication_id, opted_in):
        if replay is None or snapshot is None or (publication_id is not None and not opted_in):
            return None
        now = index.clock().astimezone(ZONE)
        if day != now.date().isoformat():
            return None
        if publication_id is not None:
            try:
                head = index.native.manifests.active()
            except PublicationUnavailable:
                return None
            if head is None or head.publication_id != snapshot.publication_id:
                return None
        return cls(replay.root, day, now, native_root=getattr(getattr(index, "native", None), "root", None))

    def __init__(self, root, day, now, *, native_root=None):
        self.root = root
        self.day = day
        self.now = now
        self.native_root = native_root

    def metadata(self, **sources):
        return {
            "owner_live_generation": canonical({"trade_date": self.day, "sources": sources}),
            "owner_live_sources": sources,
        }

    def research_inputs(self, *, hourly, morning):
        roots = (self.root / "data", self.root / "workspace/v3_shared_data/.runtime/data")
        research = owner_read(read_hourly_publication, roots[0], self.day, self.now) if hourly else None
        news = owner_read(read_morning_news, roots[1], self.day, asof=self.now) if morning else None
        # The underlying reader removes items observed after the request time.
        # A nonempty verified source filtered to nothing is not a verified empty result.
        if news is not None and (news.get("status") != "MORNING_NEWS_READY" or not news["articles"]):
            news = None
        return research, news

    def research_peripherals(self):
        return {
            source: payload for source in RESEARCH_PERIPHERALS
            if (payload := owner_read(read_research_peripheral, self.root / "data", self.day, self.now, source))
            is not None
        }

    @staticmethod
    def research_sources(research, news):
        sources = {}
        if research is not None:
            _, _, slots, _ = research
            sources["hourly_research"] = [{
                "slot": slot["slot"], "artifact": slot["artifact"], "receipt": slot["receipt"],
            } for slot in slots]
        if news is not None:
            sources["morning_news"] = {**news["source_binding"], "article_count": news["article_count"]}
        return sources

    def research(self, reads, payload, mode, *, inputs=None, peripherals=None):
        publication = reads.publication
        research, news = inputs if inputs is not None else self.research_inputs(
            hourly=publication.research is None, morning=publication.morning_news is None,
        )
        sources = self.research_sources(research, news)
        if sources:
            gaps = publication.gaps
            if research is not None:
                gaps = tuple(gap for gap in gaps if gap != "RESEARCH_OWNER_PUBLICATION_UNAVAILABLE") + tuple(research[3])
            view = replace(publication, research=publication.research if research is None else research,
                           morning_news=publication.morning_news if news is None else news, gaps=gaps)
            payload = {**payload, **VerticalReads(view).research(mode)}
            if research is not None:
                payload.pop("reason", None)
        peripherals = peripherals or {}
        sources.update({source: item["source_binding"] for source, item in peripherals.items()})
        return {**payload, **peripherals, **self.metadata(**sources)} if sources else payload

    def stage(self, reads, payload, market, limit):
        stage = payload["stage_id"]
        if stage not in _STAGE_STARTS:
            return payload
        publication = reads.publication
        native = publication.owned_stages.get(stage, {})
        if f"{self.day}/stage/{stage}" in reads.snapshot.references and not native:
            return payload
        choices = ("HK",) if stage == "STAGE_1545_1555" else ("A", "HK")
        requested = payload["market"]
        missing = [key for key in choices if (requested not in {"A", "HK"} or key == requested) and (
            key not in native or (native[key]["data_completeness"] == "CANNOT_CONFIRM" and not native[key]["rows"])
        )]
        if not missing:
            return payload
        hour, minute = _STAGE_STARTS[stage]
        start = self.now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if start > self.now:
            return payload
        root = self.root.parent.parent / "com.lexi.v4.local/state/stage"
        recovery_fallback = False
        observed = owner_read(observe_stage_receipt, root, start, stage, self.now)
        if observed is None:
            observed = owner_read(observe_stage_receipt, root, start, stage, self.now, repair=True)
            if observed is not None:
                recovery_fallback = True
        receipt, owner = observed if observed is not None else (None, None)
        groups, index, bindings, gaps = {}, {}, {}, {}
        if receipt is not None:
            for key in missing:
                try:
                    material = _materialize_market(root, self.day, stage, key, owner)
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    gaps[key] = str(exc) if isinstance(exc, EvidenceError) else "STAGE_OWNER_MARKET_EVIDENCE_UNAVAILABLE"
                    continue
                if not material["owner_rows"] or material["status"] not in {"READY", "PARTIAL"}:
                    continue
                selection, raw = material["owner_selection"], material["source"]
                groups[key] = {"rows": material["owner_rows"], "data_completeness": material["status"],
                               "gaps": list(dict.fromkeys(material["cannot_confirm"] + selection["cannot_confirm"]))}
                bindings[key] = {
                    "selection": {part: selection[part] for part in ("artifact", "manifest", "receipt")},
                    "raw": {part: raw[part] for part in ("artifact", "manifest", "receipt")},
                }
                index[f"{key}/{stage}"] = {
                    "execution_mode": "OWNER_RECOVERY_READ_ONLY" if recovery_fallback else "OWNER_NATURAL_READ_ONLY",
                    "cutoff_at": raw["cutoff_at"] if "STAGE_RAW_TEMPORAL_CUTOFF_UNVERIFIED" not in groups[key]["gaps"] else None,
                    "source_rows": raw["row_count"], "manifest_sha256": selection["manifest_canonical_sha256"],
                    "artifact_sha256": selection["artifact"]["sha256"],
                    "receipt_sha256": selection["receipt_canonical_sha256"], "source_binding": bindings[key],
                }
        if "A" in missing and "A" not in groups and self.native_root is not None:
            fb = read_a_stage_fallback_selection(self.native_root, self.day, stage)
            if fb is not None:
                groups["A"] = {
                    "rows": fb["rows"],
                    "data_completeness": fb["status"],
                    "gaps": fb["cannot_confirm"],
                }
                bindings["A"] = fb["source_binding"]
                index[f"A/{stage}"] = {
                    "execution_mode": "NON_FUTU_INTRADAY_QUOTE_FALLBACK",
                    "cutoff_at": fb["captured_at"],
                    "source_rows": fb["source_rows"],
                    "manifest_sha256": fb["receipt_sha256"],
                    "artifact_sha256": fb["rows_sha256"],
                    "receipt_sha256": fb["receipt_sha256"],
                    "source_binding": bindings["A"],
                }
                gaps.pop("A", None)
        if not groups:
            return payload
        view = replace(
            publication,
            owned_stages={**publication.owned_stages, stage: {**native, **groups}},
            source_index={**publication.source_index, **index},
            gaps=tuple(gap for gap in publication.gaps if gap != "STAGE_PUBLICATION_UNAVAILABLE"),
        )
        result = VerticalReads(view, stage).stage(market, limit)
        if stage != "STAGE_0925" and index.get(f"A/{stage}", {}).get("execution_mode") in {"OWNER_NATURAL_READ_ONLY", "OWNER_RECOVERY_READ_ONLY"}:
            missing_names = [row for row in result["rows"] if row["market"] == "A" and not row.get("name")]
            if missing_names:
                from v4_core.runner.zsxq_owner_export import _stock_master_at

                names, name_binding = owner_read(_stock_master_at, reads.index.native, self.day, start,
                                                 exact_observation_day=True) or ({}, {})
                # Supplement the rendered DTO after stage ranking and research projection.
                named = 0
                for row in missing_names:
                    if name := names.get(row["symbol"]):
                        row.update(name=name, stock_name=name, display_name=name)
                        named += 1
                if named:
                    bindings["A"]["security_name"] = {**name_binding, "display_names_added": named}
        for key, reason in gaps.items():
            result["markets"][key]["cannot_confirm"] = [reason]
        sources = {
            "stage": stage,
            "runner_receipt": receipt.identity() if receipt is not None else {
                "mode": "NON_FUTU_INTRADAY_QUOTE_FALLBACK",
                "path": str(intraday_fallback_receipt_path(self.native_root, self.day)),
            },
            "markets": bindings,
        }
        return {**payload, **result, **self.metadata(**sources)}
