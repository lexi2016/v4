"""Thin, date-bound views over the same native publication."""
from dataclasses import replace
from datetime import datetime
from functools import cached_property
from hashlib import sha256
import json
from pathlib import Path
import re

from v4_core.composite_manifest import PublicationUnavailable, read_json_file
from v4_core.contracts.native_stock_evidence import native_stock_evidence, post_close_quote
from v4_core.contracts.workflows import HOURLY_RESEARCH_SLOTS, SAFE, SHA256, STAGE_CLOCKS, WORKFLOWS, ZONE, timestamp
from v4_core.read_models.a_close_review import a_close_intersections
from v4_core.read_models.manager_evidence import manager_close_review, screen_disclosures
from v4_core.read_models.research_projections import machine_cards_v1, unavailable_stock_clues_v1
from v4_core.read_models.vertical import VerticalReads
from v4_core.read_models.workbench_native import KIND as WORKBENCH_KIND, SLOT as WORKBENCH_SLOT
from v4_core.read_models.review_evidence import bind_hk_close_observation, hk_close_cache_evidence, summarize_hk_review
from v4_core.runner.native_d1 import POOL_MARKETS, STAGE7_POOL, stage7_supplement
from v4_core.runner.evidence import EvidenceError, symbol as pool_symbol
from v4_core.runner.schedule import MAIN_STAGES

READ_ONLY = {**SAFE, "RESEARCH_ONLY": True, "write_performed": False}
_REVIEW_CLOCKS = ("09:25", "09:35", "10:00", "11:30", "14:00", "15:00")
_SOP_DOCUMENTS = {
    "overview": "SOP.md", "stage-selection": "operations/STAGE_SELECTION_SOP.md",
    "repair-20261028-29": "operations/records/2026-10-28_29-stage-selection-repair.md",
}
_SOP_ALIASES = {"sop": "overview", "selection": "stage-selection"}
# 8873 exposes these optional D-1 sources even when no approved rows exist.
_OPTIONAL_D1_EMPTY_SOURCES = {
    "a_share_baimao_research_map": ("白毛卡点研究池", "BAIMAO_RESEARCH_MAP_NOT_FOUND"),
    "wechat_public_account_v3_preselect": ("公众号股票池", "WECHAT_V3_PRESELECT_UPSTREAM_MISSING"),
}
_POOL_MARKET_ALIASES = {"A": "A", "A_SHARE": "A", "HK": "HK", "HK_CONNECT": "HK"}
_POOL_UNAVAILABLE = {"CANNOT_CONFIRM", "NOT_MATERIALIZED", "MISSING", "DATA_BLOCKED_EMPTY", "FAILED", "ERROR"}


_OWNER_DISPLAY_POOLS = {
    "a_d1_fupan_watchlist_pool": (
        "a_share_fupan_observation_pool", "VERIFIED_D1_FUPAN_REVIEW", "FUPAN_WATCHLIST_POOL_READY_DATA_PARTIAL"),
    "a_share_research_recommendation_pool": (
        "a_share_research_recommendation_pool", "VERIFIED_HOURLY_RESEARCH", "RESEARCH_RECOMMENDATION_POOL_READY"),
    STAGE7_POOL: (STAGE7_POOL, "VERIFIED_D1_STAGE7_REPLAY", "CANNOT_CONFIRM"),
}
_OWNER_DISPLAY_FIELDS = ("pool_score", "source_tag", "source_tags", "role", "theme", "research_title")


def _owner_display_symbol(row):
    raw = row.get("ts_code") or row["symbol"]
    if re.fullmatch(r"(?:A\.)?[0-9]{6}", raw):
        code = raw.rsplit(".", 1)[-1]
        exchange = "SH" if code.startswith(("51", "52", "56", "58", "60", "68")) else (
            "SZ" if code.startswith(("00", "15", "16", "18", "30")) else (
                "BJ" if code.startswith(("43", "83", "87", "88", "92")) else ""))
        raw = f"{code}.{exchange}"
    return pool_symbol(raw, "A")


def _owner_display_group(root, registry, pool, expected_sha, day, signal):
    lane, role, status = _OWNER_DISPLAY_POOLS[pool]
    compact = day.replace("-", "")
    directory = Path("preselection_pools") / compact
    artifact_ref = directory / f"{pool}.json"
    artifact, digest = read_json_file(root, artifact_ref)
    receipt, receipt_sha = read_json_file(root, directory / "receipts" / f"{pool}.json")
    identity = {"trade_date": compact, "pool_id": pool, "source_role": role}
    source_sha = artifact.get("source_sha256")
    if (artifact.get("schema_version") != "v3_5.preselection_pool.v1"
            or receipt.get("schema_version") != "v3_5.preselection_pool_receipt.v1"
            or any(artifact.get(k) != v or receipt.get(k) != v for k, v in identity.items())
            or artifact.get("market") != "A" or artifact.get("status") != status
            or any(artifact.get(k) is not v for k, v in SAFE.items())
            or digest != expected_sha or registry.get(pool) != digest
            or receipt.get("artifact_sha256") != digest or receipt.get("artifact_path") != artifact_ref.as_posix()
            or not SHA256.fullmatch(str(source_sha)) or receipt.get("source_sha256") != source_sha):
        raise ValueError("D1_OWNER_DISPLAY_AUTHORITY_UNBOUND")
    if pool == STAGE7_POOL and (artifact.get("source_merge_role") != "SOURCE_ONLY"
                               or artifact.get("stage_selection_eligible") is not False):
        raise ValueError("D1_OWNER_STAGE7_DISPLAY_SCOPE_UNBOUND")
    source_rows, reasons = artifact.get("rows"), artifact.get("cannot_confirm")
    if (not isinstance(source_rows, list) or not 0 < len(source_rows) <= 1500
            or not isinstance(reasons, list) or not all(isinstance(reason, str) and reason for reason in reasons)):
        raise ValueError("D1_OWNER_DISPLAY_ROWS_UNBOUND")
    rows, seen = [], set()
    for rank, row in enumerate(source_rows, 1):
        if (row.get("market") != "A" or row.get("pool_id") != pool
                or row.get("target_date") != compact or row.get("signal_date") != signal.replace("-", "")
                or row.get("pool_rank") != rank or any(row.get(k) is not v for k, v in SAFE.items())):
            raise ValueError("D1_OWNER_DISPLAY_ROW_SCOPE_UNBOUND")
        if pool == STAGE7_POOL and (row.get("source_merge_role") != "SOURCE_ONLY"
                                   or row.get("stage_selection_eligible") is not False):
            raise ValueError("D1_OWNER_STAGE7_DISPLAY_ROW_UNBOUND")
        code = _owner_display_symbol(row)
        if code in seen:
            raise ValueError("D1_OWNER_DISPLAY_DUPLICATE_SYMBOL")
        seen.add(code)
        rows.append({**{k: row[k] for k in _OWNER_DISPLAY_FIELDS if k in row},
                     "market": "A", "symbol": code, "name": row.get("stock_name") or code,
                     "signal_date": signal, "target_date": day, "trade_date": day,
                     "rank": rank, "pool_rank": rank, "source_merge_role": "SOURCE_ONLY",
                     "stage_selection_eligible": False, "recommendation_status": "WATCH_ONLY", **SAFE})
    partial = pool == STAGE7_POOL or "PARTIAL" in status
    return lane, {"market": "A", "rows": rows, "status": "PARTIAL_WITH_ROWS" if partial else "READY",
                  "data_origin": "VERIFIED_SHARED_PRESELECTION_DISPLAY", "cannot_confirm": reasons[:8],
                  "source_binding": {**identity, "role": role, "signal_date": signal, "target_date": day,
                                     "artifact_sha256": digest, "receipt_sha256": receipt_sha,
                                     "source_sha256": source_sha, "upstream_status": status,
                                     "stage_selection_eligible": False}}


def registered_optional_pool_display(state, reads, owner):
    """Read only exact-day, release-pinned display artifacts from the existing owner."""
    scope = getattr(state, "d1_owner_display_scope", None)
    base = reads.publication.owned.get("pool", {}).get("d1")
    if (owner is None or not isinstance(scope, dict) or reads.day != scope.get("day")
            or not base or base["publication_id"] != scope.get("native_base_publication_id")):
        return None
    pins = scope.get("artifacts")
    if not isinstance(pins, dict) or not pins or not pins.keys() <= _OWNER_DISPLAY_POOLS.keys():
        return None
    signal = scope.get("signal_date")
    main = base["payload"]["pools"].get("a_share_main_pool") or {}
    if signal != (main.get("source_binding") or {}).get("signal_date"):
        return None
    root = owner.root / "data"
    try:
        registry, registry_sha = read_json_file(root, Path("preselection_pools") / reads.compact / "manifest.json")
    except (PublicationUnavailable, OSError, ValueError):
        return None
    groups = {}
    for pool, digest in pins.items():
        try:
            lane, group = _owner_display_group(root, registry, pool, digest, reads.day, signal)
        except (PublicationUnavailable, OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
        groups[lane] = group
    if not groups:
        return None
    authority = {"manifest_sha256": registry_sha, "sources": {lane: g["source_binding"] for lane, g in groups.items()}}
    sha = sha256(json.dumps(authority, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"groups": groups, "sha256": sha}


def match_trade_date(value: str | None) -> str:
    if value is not None:
        from v4_core.contracts.publication import trade_date

        return trade_date(value)
    return datetime.now(ZONE).date().isoformat()


def _page(n: int, start: int, size: int) -> dict:
    displayed = max(0, min(n - start, size))
    has_more = start + displayed < n
    return {"total_rows": n, "returned_rows": displayed, "offset": start, "limit": size,
            "complete": not has_more, "has_more": has_more,
            "next_offset": start + size if has_more else None}


def snapshot_for_manager_run(native, head, day, run_id, *, exact=False):
    if not SHA256.fullmatch(run_id):
        return None
    prefix = f"{day}/manager/"
    ancestors = (head,) if exact else native.manifests.history(head)
    return next((version for version in ancestors if any(
        key.startswith(prefix) and digest == run_id for key, digest in version.references.items()
    )), None)


class WorkflowReads:
    def __init__(self, index, day: str, *, publication_id=None, kinds=None,
                 include_bindings=True, snapshot=None, binding_slots=frozenset(), project_research_news=False):
        self.index = index
        self.day = match_trade_date(day)
        self.compact = self.day.replace("-", "")
        self.publication = index.resolve(self.day, publication_id=publication_id, kinds=kinds,
                                         include_bindings=include_bindings, snapshot=snapshot,
                                         binding_slots=binding_slots, project_research_news=project_research_news)
        self.snapshot = self.publication.composite_snapshot
        self.requested_pin = publication_id
        self.metadata = {**READ_ONLY, "trade_date": self.compact,
                         "publication_id": self.publication.publication_id}

    def read_product(self, day: str, kind: str, slot: str, *, publication_id: str | None = None) -> dict | None:
        native = self.index.native
        if self.snapshot is None:
            return native.read(day, kind, slot, publication_id=publication_id)
        key = f"{day}/{kind}/{slot}"
        try:
            if publication_id is None or self.snapshot.references.get(key) == publication_id:
                if day == self.day:
                    if record := self.publication.owned.get(kind, {}).get(slot):
                        return record
                return native.read_pinned(self.snapshot, day, kind, slot)
        except PublicationUnavailable:
            return None
        return None

    def manager_snapshot(self, run_id):
        if not run_id or self.snapshot is None or self.requested_pin is not None:
            return self
        try:
            bound = snapshot_for_manager_run(self.index.native, self.snapshot, self.day, run_id)
            if bound is not None and bound.publication_id != self.snapshot.publication_id:
                return WorkflowReads(self.index, self.day, publication_id=bound.publication_id)
        except (KeyError, PublicationUnavailable):
            pass
        return self

    def stage(self, stage: str | None, market=None, limit=50, *, same_source_replay=None):
        stage = stage or (max(self.publication.owned_stages, key=STAGE_CLOCKS.get)
                          if self.publication.owned_stages else "STAGE_0925")
        result = VerticalReads(self.publication, stage).stage(market, limit)
        if same_source_replay is not None and stage == "STAGE_0925":
            groups = self.publication.owned_stages.get(stage, {})
            slot_ref = f"{self.day}/stage/{stage}"
            claimed_but_unavailable = self.snapshot and slot_ref in self.snapshot.references and not groups
            if "A" not in groups and not claimed_but_unavailable:
                if evidence := same_source_replay.a_auction_stage(result):
                    group, source = evidence
                    # Project with the same stage DTO builder. Never persist this view as a native stage.
                    replay = replace(
                        self.publication,
                        owned_stages={**self.publication.owned_stages, stage: {**groups, "A": group}},
                        source_index={**self.publication.source_index, f"A/{stage}": source},
                    )
                    result = VerticalReads(replay, stage).stage(market, limit)
                    result["same_source_replay"] = same_source_replay.auction_evidence()
        observation = self.publication.owned.get("observation", {}).get(stage)
        if observation:
            record = observation["payload"]
            result["late_observation"] = {
                "status": "OBSERVATION_UNVERIFIED", "recommendation_status": "WATCH_ONLY",
                "publication_id": observation["publication_id"], "execution_mode": observation["execution_mode"],
                "observed_at": observation["observed_at"], "markets": {
                    key: {**group, "rows": group["rows"][:limit] if limit > 0 else group["rows"]}
                    for key, group in record["markets"].items()
                }, **READ_ONLY,
            }
        return result

    def pools(self, *, limit: int, offset: int, page: int, owner_display=None) -> dict | None:
        owned_pools = self.publication.owned.get("pool", {})
        record = owned_pools.get("d1")
        if not record:
            return self.unavailable_pools(limit=limit, offset=offset, page=page) if self.snapshot else None
        payload = record["payload"]
        groups = payload["pools"]
        rejected, gaps = dict(payload.get("rejected_pools", {})), list(payload["cannot_confirm"])
        supplement = owned_pools.get("d1_stage7")
        attached = stage7_supplement(record, supplement)
        if attached:
            groups = {**groups, STAGE7_POOL: attached}
            rejected = {key: value for key, value in rejected.items() if key != STAGE7_POOL}
            gaps = [gap for gap in gaps if gap.partition(":")[0] != STAGE7_POOL]
            gaps.extend(f"{STAGE7_POOL}:{gap}" for gap in attached["cannot_confirm"])
        shared = payload.get("shared_display")
        shared_groups = shared["groups"] if shared and shared["target_date"] == self.day else {}
        research_display = owned_pools.get("d1_research_display")
        research_lane = "a_share_research_recommendation_pool"
        if research_display:
            transfer = research_display["payload"]
            source = (transfer.get("group") or {}).get("source_binding") or {}
            base_lane = groups.get(research_lane) or shared_groups.get(research_lane) or {}
            base_sha = (base_lane.get("source_binding") or {}).get("artifact_sha256")
            preserves_base = ((base_sha is None and not base_lane.get("rows"))
                              or (isinstance(base_sha, str)
                                  and base_sha != source.get("artifact_sha256")
                                  and base_sha in transfer.get("ancestor_artifact_sha256", ())))
            if (preserves_base and transfer.get("schema") == "v4.d1.research_display_transfer.v1"
                    and transfer.get("target_date") == self.day and transfer.get("pool_id") == research_lane
                    and source.get("stage_selection_eligible") is False
                    and transfer.get("calendar_sha256") == payload.get("calendar_sha256")
                    and transfer.get("signal_date") == (
                        (groups.get("a_share_main_pool") or {}).get("source_binding") or {}).get("signal_date")):
                shared_groups = {**shared_groups, research_lane: transfer["group"]}
                if not shared:
                    shared = {"target_date": self.day, "signal_date": transfer["signal_date"],
                              "manifest_sha256": source["manifest_sha256"]}
            else:
                research_display = None
        display_name_binding = self._workbench_names(shared["signal_date"]) if shared_groups else None
        native_stage7_verified = bool(attached or STAGE7_POOL in groups)
        if shared_groups:
            # This projection is separate from the owner pools consumed by the stage runner.
            # A verified native group retains its own rows and rank, including a true Stage7 carry.
            groups = {**shared_groups, **groups}
            if research_display:
                groups[research_lane] = shared_groups[research_lane]
        display_groups = {}
        if owner_display:
            display_groups = {lane: group for lane, group in owner_display["groups"].items()
                              if not (groups.get(lane) or {}).get("rows")}
            groups = {**groups, **display_groups}
            rejected = {lane: reason for lane, reason in rejected.items() if lane not in display_groups}
            gaps = [gap for gap in gaps if gap.partition(":")[0] not in display_groups]
            gaps.extend(f"{lane}:{reason}" for lane, group in display_groups.items()
                        for reason in group["cannot_confirm"])
        start = offset if offset > 0 else max(0, (page - 1) * limit)
        effective_rows, memberships, pools, pool_pages = {}, [], [], {}
        official_a_names = set()
        missing_a_names = set()
        for lane, data in groups.items():
            market = _POOL_MARKET_ALIASES.get(data["market"])
            status = data.get("status") or ("READY" if data["rows"] else "READY_EMPTY")
            visible_empty = lane in shared_groups and status == "CANNOT_CONFIRM" and not data["rows"]
            if (not market or (status in _POOL_UNAVAILABLE and not visible_empty)
                    or (status == "READY_EMPTY" and data["rows"])):
                reasons = data.get("cannot_confirm") or ["NATIVE_D1_POOL_STATUS_OR_MARKET_UNVERIFIED"]
                rejected.setdefault(lane, reasons[0])
                continue
            try:
                codes = [pool_symbol(selected["symbol"], market) for selected in data["rows"]]
            except EvidenceError as exc:
                rejected.setdefault(lane, str(exc))
                continue
            lineage = (research_display if research_display and lane == research_lane
                       else supplement if attached and lane == STAGE7_POOL else record)
            launch = {"input_sha256": lineage["input_sha256"], "publication_id": lineage["publication_id"]}
            if lane in display_groups:
                binding = data["source_binding"]
                launch = {"input_sha256": binding["source_sha256"], "publication_id": None,
                          "source_owner": "VERIFIED_SHARED_PRESELECTION_DISPLAY",
                          "artifact_sha256": binding["artifact_sha256"], "receipt_sha256": binding["receipt_sha256"],
                          "source_role": binding["role"], "display_projection_sha256": owner_display["sha256"]}
            items = []
            for selected, code in zip(data["rows"], codes, strict=True):
                row = {**selected, "symbol": code, "market": market, "canonical_symbol": code,
                       "display_name": selected["name"], "pool_name": lane,
                       "status": "READY", "source_launch": launch}
                if shared_groups and market == "A":
                    name = display_name_binding["names"].get(code) if display_name_binding else None
                    if isinstance(name, str) and re.search(r"[\u3400-\u9fff]", name):
                        official_a_names.add(code)
                        row.update(name=name, stock_name=name, display_name=name, name_evidence={
                            "signal_date": shared["signal_date"], "publication_id": display_name_binding["publication_id"],
                            "master_sha256": display_name_binding["master_sha256"], "status": "OFFICIAL_TDX_BOUND",
                        })
                    else:
                        missing_a_names.add(code)
                        row.update(name=code, display_name=code, stock_name=None, source_name_evidence=selected["name"],
                                   name_evidence={"signal_date": shared["signal_date"], "status": "OFFICIAL_TDX_UNVERIFIED"})
                elif lane == "a_share_main_pool" and row.get("name") in (None, "", code, code.split(".", 1)[0]):
                    signal = selected.get("signal_date")
                    if signal is not None:
                        prior = match_trade_date(signal)
                        names = self.pool_names.get(prior)
                        if names and (name := names["names"].get(code)):
                            row.update(name=name, display_name=name, name_evidence={
                                "signal_date": prior,
                                "publication_id": names["publication_id"],
                                "master_sha256": names["master_sha256"],
                            })
                items.append(row)
                key = (market, code)
                old = effective_rows.get(key)
                if old:
                    if lane not in old["source_pool_launches"]:
                        old["source_pools"].append(lane)
                        old["source_pool_launches"][lane] = row["source_launch"]
                    if not old.get("name") and row.get("name"):
                        old.update(name=row["name"], display_name=row["name"])
                else:
                    effective_rows[key] = {**row, "source_pools": [lane],
                                           "source_pool_launches": {lane: row["source_launch"]}}
            memberships.extend(items)
            pagination = _page(len(items), start, limit)
            pool_pages[lane] = pagination
            pools.append({"pool_id": lane, "market": market, "status": status,
                          "data_origin": data.get("data_origin"), "cannot_confirm": data.get("cannot_confirm", []),
                          "source_binding": data.get("source_binding"),
                          **({"publication_id": lineage["publication_id"], "execution_mode": lineage["execution_mode"],
                              "base_publication_id": record["publication_id"]} if lineage is supplement else {}),
                          "pool_size": len(items), "page_offset": start, "page_limit": limit,
                          **pagination, "rows": items[start:start + limit]})
        for lane, (label, default_gap) in _OPTIONAL_D1_EMPTY_SOURCES.items():
            if lane in pool_pages:
                continue
            reason = rejected.get(lane) or default_gap
            pagination = _page(0, start, limit)
            pool_pages[lane] = pagination
            pools.append({
                **READ_ONLY,
                "pool_id": lane, "display_name": label, "market": "A",
                "status": "CANNOT_CONFIRM", "data_origin": None,
                "source_binding": None, "cannot_confirm": [reason],
                "trade_date": self.compact, "pool_size": 0,
                "page_offset": start, "page_limit": limit, **pagination, "rows": [],
            })
            gaps.append(f"{lane}:{reason}")
        aa = [row for (market, _), row in effective_rows.items() if market == "A"]
        unified = []
        for row in memberships[start:start + limit]:
            effective = effective_rows[row["market"], row["symbol"]]
            unified.append({**row, "source_pools": effective["source_pools"],
                            "source_pool_launches": effective["source_pool_launches"]})
        a_page = _page(len(aa), start, limit)
        root_page = _page(len(memberships), start, limit)
        absent = (POOL_MARKETS.keys() | rejected.keys() | {"wechat_materials"}) - pool_pages.keys()
        lane_gaps = {reason.partition(":")[0]: reason.partition(":")[2] for reason in gaps}
        for lane in ("a_share_bridge_pool", "a_share_quant_pool", "a_share_trend_pool"):
            if lane in absent and lane in lane_gaps and not lane_gaps[lane]:
                lane_gaps[lane] = "D1_LANE_RULE_AUTHORITY_UNAVAILABLE"
        video_lane = "a_share_video_pool"
        video_gap = "D1_VIDEO_SECOND_REVIEW_UNAVAILABLE"
        if (video_lane in absent and video_lane in lane_gaps and not lane_gaps[video_lane]
                and video_gap in groups.get("a_share_fupan_observation_pool", {}).get("cannot_confirm", [])):
            lane_gaps[video_lane] = video_gap
        unavailable_pools = {
            name: {"status": "CANNOT_CONFIRM", "row_count": None, "rows": [],
                   "cannot_confirm": [rejected.get(name) or lane_gaps.get(name) or "NATIVE_D1_OWNER_SOURCE_UNAVAILABLE"]}
            for name in sorted(absent & (lane_gaps.keys() | rejected.keys()))
        }
        gaps.extend(f"{name}:{reason}" for name, reason in rejected.items() if name not in lane_gaps)
        if shared_groups and len(official_a_names) != len(aa):
            gaps.append("D1_SHARED_DISPLAY_TDX_NAMES_INCOMPLETE")
        incomplete = bool(gaps or rejected)
        if effective_rows:
            result = "PARTIAL_WITH_ROWS" if incomplete else "READY"
        else:
            result = "CANNOT_CONFIRM" if incomplete else "MATERIALIZED_EMPTY"
        a_visible = aa[start:start + limit]
        canonical_subpools = (
            ("a_share_main_pool", "a_d1_premarket_pool", "A", "NATIVE_D1_MAIN_POOL_UNAVAILABLE"),
            ("a_share_fupan_observation_pool", "a_d1_fupan_watchlist_pool", "A", "NATIVE_D1_FUPAN_POOL_UNAVAILABLE"),
            (STAGE7_POOL, STAGE7_POOL, "A", "NATIVE_D1_STAGE7_REPLAY_UNMATERIALIZED"),
            ("a_share_research_recommendation_pool", "a_share_research_recommendation_pool", "A", "NATIVE_D1_HOURLY_RESEARCH_UNAVAILABLE"),
            ("hk_connect_pool", "hkconnect_d1_top100", "HK", "NATIVE_D1_HK_POOL_UNAVAILABLE"),
            ("wechat_materials", "wechat_materials", "A", "NATIVE_WECHAT_SAME_DAY_UPSTREAM_UNMATERIALIZED"),
        )
        canonical_subpools += tuple(
            (lane, lane, "A", reason)
            for lane, (_, reason) in _OPTIONAL_D1_EMPTY_SOURCES.items()
        )
        if shared_groups:
            registered = {lane for lane, _, _, _ in canonical_subpools}
            canonical_subpools += tuple(
                (lane, lane, data["market"], "D1_SHARED_DISPLAY_SOURCE_UNCONFIRMED")
                for lane, data in groups.items() if lane not in registered)
        pool_group_map = {item["pool_id"]: item for item in pools}
        subpool_coverage_summary = {}
        for lane, ui_alias, mkt, default_gap in canonical_subpools:
            if lane in pool_group_map:
                grp = pool_group_map[lane]
                subpool_coverage_summary[lane] = {
                    "pool_id": lane,
                    "ui_pool_id": ui_alias,
                    "market": mkt,
                    "status": grp["status"],
                    "row_count": grp["pool_size"],
                    "reason": grp["cannot_confirm"][0] if grp.get("cannot_confirm") else None,
                }
            else:
                reason = rejected.get(lane) or lane_gaps.get(lane) or default_gap
                subpool_coverage_summary[lane] = {
                    "pool_id": lane,
                    "ui_pool_id": ui_alias,
                    "market": mkt,
                    "status": "CANNOT_CONFIRM",
                    "row_count": None,
                    "reason": reason,
                }
        return {
            **self.metadata, "status": result, "data_status": result, "date": self.compact,
            "requested_date": self.compact, "selected_date": self.compact, "pool_count": len(pools), "pools": pools,
            "row_count": len(memberships), "rows": unified, "unified_rows": unified,
            "unified_row_count": len(memberships), "effective_row_count": len(effective_rows),
            "a_all_pool_rows": a_visible, "a_all_pool_row_count": len(aa),
            "a_source_only_rows": a_visible, "a_source_only_row_count": len(aa),
            "market_totals": {"A": len(aa), "HK": len(effective_rows) - len(aa)},
            "pagination": {**root_page, "arrays": {"unified_rows": root_page,
                           "a_all_pool_rows": a_page, "a_source_only_rows": a_page}, "pools": pool_pages},
            "source_mode": "NATIVE_D1_PRESELECTION",
            "input_fingerprint": (sha256(f'{record["publication_id"]}:{owner_display["sha256"]}'.encode()).hexdigest()
                                  if display_groups else record["publication_id"]),
            **({"owner_display_projection_sha256": owner_display["sha256"]} if display_groups else {}),
            "cannot_confirm": gaps,
            "execution_mode": record["execution_mode"],
            "prepared_evidence_asof": record["payload"].get("prepared_evidence_asof"),
            "rejected_pools": rejected, "unavailable_pools": unavailable_pools,
            "subpool_coverage_summary": subpool_coverage_summary,
            **({"shared_d1_display": {"manifest_sha256": shared["manifest_sha256"],
                                     "signal_date": shared["signal_date"], "target_date": shared["target_date"],
                                     "a_name_coverage": {"named": len(official_a_names), "total": len(aa)},
                                     "a_official_name_missing_codes": sorted(missing_a_names),
                                     "stage7_native_product_bound": native_stage7_verified}}
               if shared_groups else {}),
            "page": {"page": page, "limit": limit, "offset": start, "total": len(memberships)}, "write_policy": "read_only",
        }

    @cached_property
    def pool_names(self) -> dict:
        product = self.publication.owned.get("pool", {}).get("d1")
        if product is None:
            return {}
        pool = product["payload"]["pools"].get("a_share_main_pool", {})
        signals = {match_trade_date(row["signal_date"]) for row in pool.get("rows", [])
                   if row.get("signal_date") is not None
                   and row.get("name") in (None, "", row["symbol"], row["symbol"].split(".", 1)[0])}
        return {day: self._workbench_names(day) for day in sorted(signals)}

    def _workbench_names(self, day: str) -> dict | None:
        if self.snapshot is not None:
            names = self.index.native.workbench_names(self.snapshot, day)
            return names if names and names["observation_date"] == self.day else None
        candidate = self.read_product(day, WORKBENCH_KIND, WORKBENCH_SLOT)
        if candidate is None:
            return None
        payload = candidate["payload"]
        if payload.get("schema") != "v4.native_workbench_day.v1" or payload.get("observation_date") != self.day:
            return None
        return {"names": payload["security_names"], "publication_id": candidate["publication_id"],
                "master_sha256": payload["source_refs"]["security_master"]["sha256"]}

    def unavailable_pools(self, *, limit: int, offset: int, page: int) -> dict:
        start = offset if offset > 0 else max(0, (page - 1) * limit)
        pagination = _page(0, start, limit)
        reason = "NATIVE_D1_PRESELECTION_UNAVAILABLE"
        return {**self.metadata, "status": "CANNOT_CONFIRM", "data_status": "CANNOT_CONFIRM",
                "date": self.compact, "requested_date": self.compact, "selected_date": self.compact,
                "pool_count": 0, "pools": [], "row_count": 0, "rows": [], "unified_rows": [],
                "unified_row_count": 0, "effective_row_count": 0, "a_all_pool_rows": [],
                "a_all_pool_row_count": 0, "a_source_only_rows": [], "a_source_only_row_count": 0,
                "market_totals": {"A": 0, "HK": 0},
                "pagination": {**pagination, "arrays": {key: pagination for key in
                               ("unified_rows", "a_all_pool_rows", "a_source_only_rows")}, "pools": {}},
                "source_mode": "NATIVE_D1_PRESELECTION", "input_fingerprint": None,
                "cannot_confirm": [reason], "execution_mode": None, "prepared_evidence_asof": None,
                "rejected_pools": {}, "unavailable_pools": {},
                "page": {"page": page, "limit": limit, "offset": start, "total": 0}, "write_policy": "read_only"}

    def research(self, mode="EXACT", *, same_source_replay=None):
        result = VerticalReads(self.publication).research(mode)
        if self.publication.owned.get("announcements"):
            result["official_announcements"] = self.announcements()
        return same_source_replay.research(result) if same_source_replay is not None else result

    def announcements(self, *, symbol=None, event_id=None, product_sha256=None, limit=100):
        record = self.publication.owned.get("announcements", {}).get("exact")
        if not record or (product_sha256 and product_sha256 != record["publication_id"]):
            return {**self.metadata, "status": "CANNOT_CONFIRM", "items": [], "count": None,
                    "cannot_confirm": ["HKEX_BOUND_BODY_PUBLICATION_UNAVAILABLE"]}
        payload = record["payload"]
        binding = {**self.metadata, "provider": payload["provider"],
                   "execution_mode": record["execution_mode"], "product_sha256": record["publication_id"],
                   "directory_sha256": payload["directory_sha256"]}
        rows = [row for row in payload["documents"] if not symbol or symbol in row["stock_symbols"]]
        if event_id is not None:
            match = next((row for row in rows if row["event_id"] == event_id), None)
            return ({**binding, "status": "READY", "event_id": event_id, "body": match["body_text"],
                     "evidence": {key: value for key, value in match.items() if key != "body_text"}}
                    if match else {**binding, "status": "CANNOT_CONFIRM", "event_id": event_id,
                                   "cannot_confirm": ["HKEX_EVENT_NOT_BOUND"]})
        return {**binding, "status": payload["status"] if rows else "CANNOT_CONFIRM", "count": len(rows),
                "items": [{key: value for key, value in row.items() if key != "body_text"} for row in rows[:limit]],
                "publication_cutoff_at": payload["publication_cutoff_at"],
                "coverage": {key: payload[key] for key in ("directory_rows", "pdf_candidates", "body_count")},
                "cannot_confirm": payload["cannot_confirm"] if rows else ["HKEX_SYMBOL_NOT_BOUND"]}

    def announcement_screen(self) -> dict:
        sources = self.publication.owned.get("announcements", {})
        if not (disclosed := sources.get("exact")):
            return {}
        return screen_disclosures(disclosed, self.publication.owned.get("pool", {}).get("d1"),
                                  sources.get("connect-membership"))

    def manager_bound_review(self, plan: dict) -> dict | None:
        close = self.publication.owned.get("review", {}).get("close")
        if not close:
            return None
        model = close["payload"].get("market_reviews", {}).get("HK", {}).get("model_selection_review")
        if not isinstance(model, dict):
            return None
        return manager_close_review(self.day, plan, close, bind_hk_close_observation(
            model, self.index, self.day, read=self.read_product))

    def research_items(self, kind: str, limit: int, *, mode="EXACT"):
        lane = self.research(mode)
        if kind == "stock-clues":
            # Hourly stock-mention rows do not prove a completed PDF corpus scan.
            body = unavailable_stock_clues_v1(self.compact, mode=mode, limit=limit, observation_count=0)
        else:
            rows = [{"payload": item} for item in lane["machine_cards"]]
            body = machine_cards_v1(rows, self.compact, mode=mode, limit=limit)
        return {**self.metadata, **body}

    def manager(self, *, run_id=None, phase=None, lane=None) -> dict:
        candidates = self.publication.owned.get("manager", {})
        active = list(candidates.values())
        if run_id:
            records = [self.read_product(self.day, "manager", slot, publication_id=run_id) for slot in candidates]
        else:
            records = active
        chosen = next((record for record in reversed(records) if record and
                       (not phase or record["payload"]["phase"] == phase.upper())), None)
        if chosen is None:
            reason = "NATIVE_MANAGER_PUBLICATION_UNAVAILABLE"
            unresolved = {
                key: {"status": "CANNOT_CONFIRM", "count": None, "rows": [],
                      "cannot_confirm": [reason, f"NATIVE_MANAGER_{key.upper()}_OWNER_EVIDENCE_UNAVAILABLE"]}
                for key in ("us_mapping", "oversold") if not lane or key == lane.lower()
            }
            return {**self.metadata, "date": self.compact, "status": "CANNOT_CONFIRM", "lanes": unresolved,
                    "versions": [], "cannot_confirm": [reason]}
        lanes = dict(chosen["payload"]["lanes"])
        missing_sources = {
            "us_mapping": "NATIVE_VERIFIED_COMPANY_RELATION_LEDGER_UNAVAILABLE",
            "oversold": "NATIVE_HK_EXACT_60_HIGH_5_VOLUME_CACHE_UNAVAILABLE",
        }
        for key, reason in missing_sources.items():
            value = lanes.get(key, {})
            old_reason = f"MANAGER_SOURCE_UNAVAILABLE:{key}"
            if old_reason in value.get("cannot_confirm", []):
                lanes[key] = {**value, "cannot_confirm": [*value["cannot_confirm"], reason]}
        lane = lane.lower() if lane else None
        versions = {rec["publication_id"]: rec for rec in (*active, chosen)}
        return {**self.metadata, "date": self.compact, "status": "READY" if all(
                    item["status"] in {"READY", "READY_EMPTY"} for item in lanes.values()) else "PARTIAL",
                "run_id": chosen["publication_id"], "scheduler_run_id": chosen["run_id"],
                "phase": chosen["payload"]["phase"], "stage_publication_id": chosen["payload"]["stage_publication_id"],
                "cutoff_at": chosen["payload"].get("cutoff_at"), "plan_input_sha256": chosen["input_sha256"],
                **({"workbench_bindings": chosen["payload"]["workbench_bindings"]}
                   if "workbench_bindings" in chosen["payload"] else {}),
                "execution_mode": chosen["execution_mode"],
                "lanes": {lane: lanes[lane]} if lane in lanes else lanes if not lane else {},
                "versions": [{"phase": rec["payload"]["phase"], "run_id": rec["publication_id"],
                              "observed_at": rec["observed_at"]} for rec in versions.values()]}

    def stock_binding(self, symbol: str) -> tuple[dict, dict]:
        records = self.publication.owned.get("stocks", {})
        return next(((record, row) for record in reversed(records.values()) for row in record["payload"]["rows"]
                     if row["symbol"] == symbol), ({}, {}))

    def stock_evidence(self, symbol: str) -> tuple[dict, list, dict | None]:
        record, row = self.stock_binding(symbol)
        if not record:
            return {}, [], None
        assets, position = native_stock_evidence(row, self.day, symbol, timestamp(record["observed_at"], self.day))
        provenance = {**self.metadata, "owner_publication_id": record["publication_id"],
                      "source_sha256": record["input_sha256"], "execution_mode": record["execution_mode"]}
        return provenance, assets, position

    def stock(self, symbol: str, stage=None):
        ordered = sorted(self.publication.owned_stages, key=STAGE_CLOCKS.get, reverse=True)
        stages = [stage] if stage else ordered
        selection = next((item for key in stages if (item := VerticalReads(self.publication, key).stock(symbol))), None)
        record, extras = self.stock_binding(symbol)
        quote = post_close_quote(extras, self.day, timestamp(record["observed_at"], self.day)) if record else None
        auxiliary = any(extras.get(key) is not None for key in ("f10", "score", "bars", "tracking_clues"))
        research = self.research()
        events = [event for event in research["stock_research_timeline"] if event.get("stock_code") == symbol]
        selection = selection or {"stage_selection": None, "research_events": events,
                                  "research_event_count": len(events) if self.publication.research else None}
        disclosures = self.announcements(symbol=symbol) if symbol.endswith(".HK") else None
        return {**selection, **self.metadata, "symbol": symbol,
                "status": ("READY" if auxiliary or selection.get("stage_selection") or events else "PARTIAL" if quote else "CANNOT_CONFIRM"),
                "market": "HK" if symbol.endswith(".HK") else "A", "f10": extras.get("f10"),
                "score": extras.get("score"), "bars": extras.get("bars"), "cutoff_at": extras.get("cutoff_at"),
                "tracking_clues": extras.get("tracking_clues"), "quote_evidence": quote,
                "official_announcements": disclosures,
                "cannot_confirm": [] if auxiliary else ["NATIVE_STOCK_AUXILIARY_EVIDENCE_UNAVAILABLE"]}

    def review(self, complete=None) -> dict:
        snapshots = self.publication.owned.get("review", {})
        close = snapshots.get("close")
        if close:
            complete = close["payload"]
        target_stage = (max(self.publication.owned_stages, key=STAGE_CLOCKS.get)
                        if self.publication.owned_stages else "STAGE_0935_0940")
        report = VerticalReads(self.publication, target_stage).review(complete)
        if intersections := a_close_intersections(self.index, self.day, read=self.read_product):
            a_review = report["market_reviews"]["A"]
            counts = intersections["a_pool"]["hit_count"], intersections["seven_stage"]["hit_count"], intersections["pool_stage_top200_intersection"]["count"]
            text = f"来源池命中 {counts[0]}/200 · 阶段名单命中 {counts[1]}/200 · 三路交集 {counts[2]}/200"
            evidence = {"source": "原生来源池 × 阶段名单 × 收盘 Top200", "name": "原生来源池 × 阶段名单 × 收盘 Top200",
                        "status": intersections["status"], "reason": text, "value": text,
                        "sha256": intersections["top200"]["input_sha256"], "id": "a_close_intersections"}
            a_review.update(top200_intersections=intersections, source_evidence=[*a_review.get("source_evidence", []), evidence],
                            source_status_rows=[*a_review.get("source_status_rows", []), evidence])
        hk = report["market_reviews"].get("HK", {})
        if cache := hk_close_cache_evidence(self.day, self.read_product):
            hk["post_close_hk100"] = cache
        if isinstance(model := hk.get("model_selection_review"), dict):
            hk["model_selection_review"] = summarize_hk_review(bind_hk_close_observation(
                model, self.index, self.day, read=self.read_product))
        if not self.publication.owned:
            return report
        current = report["intraday_research"]
        bound_slots = {time: snapshots[time.replace(":", "")]["payload"] for time in _REVIEW_CLOCKS
                       if time.replace(":", "") in snapshots}
        verified = [slot for slot, payload in bound_slots.items() if payload.get("status") in {"READY", "READY_EMPTY"}]
        current.update(evidence={"verified_slots": verified, "available_slots": list(bound_slots),
                                 "partial_slots": [slot for slot in bound_slots if slot not in verified]},
                       expected_slots=list(_REVIEW_CLOCKS),
                       slots=[{"slot": time, **payload} for time, payload in bound_slots.items()],
                       missing_slots=[time for time in _REVIEW_CLOCKS if time not in bound_slots])
        return report

    def preopen(self, executions: list[dict]) -> dict:
        record = self.publication.owned.get("preopen", {}).get("0700")
        payload = record["payload"] if record else {}
        slot = next((item for item in executions if item["slot_id"] == "slot_1_preopen_research"), None)
        required = ("materials", "announcements", "morning_news", "us_market")
        gaps = [f"PREOPEN_{key.upper()}_EVIDENCE_UNAVAILABLE" for key in required if payload.get(key) is None]
        return {**self.metadata, "status": "CANNOT_CONFIRM" if gaps else "READY",
                "execution_ref": slot["execution_ref"] if slot else None, "slot": slot,
                "sources": payload, "cannot_confirm": gaps}

    def workflow(self, key: str, *, symbol=None, stage=None) -> dict:
        if key == "selection":
            payload = {"stage": self.stage(stage), "pools": self.pools(limit=200, offset=0, page=1),
                       "manager": self.manager()}
        elif key == "stock":
            payload = {"stock": self.stock(symbol, stage) if symbol else None}
        elif key == "research":
            payload = {"lane": self.research(), "clues": self.research_items("stock-clues", 50),
                       "cards": self.research_items("machine-cards", 50)}
        else:
            payload = {"review": self.review()}
        return {**self.metadata, "workflow": key, "title": WORKFLOWS[key], "data": payload}


def read_sop(root: Path, document: str) -> dict:
    key = _SOP_ALIASES.get(document, document)
    name = _SOP_DOCUMENTS.get(key)
    path = root / name if name else None
    if path is None or path.resolve() != path or not path.is_file():
        return {**READ_ONLY, "doc_id": key, "status": "CANNOT_CONFIRM", "reason": "SOP_DOCUMENT_UNAVAILABLE"}
    with path.open("rb") as handle:
        raw = handle.read(2 * 1024**2 + 1)
    if not raw or len(raw) > 2 * 1024**2:
        return {**READ_ONLY, "doc_id": key, "status": "CANNOT_CONFIRM", "reason": "SOP_DOCUMENT_SIZE_UNVERIFIED"}
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {**READ_ONLY, "doc_id": key, "status": "CANNOT_CONFIRM", "reason": "SOP_DOCUMENT_ENCODING_UNVERIFIED"}
    title = next((line[2:].strip() for line in content.splitlines() if line.startswith("# ")), name)
    return {**READ_ONLY, "status": "READY", "id": key, "doc_id": key, "title": title,
            "document": name, "relative_path": name, "content": content, "sha256": sha256(raw).hexdigest(),
            "updated_at": datetime.fromtimestamp(path.stat().st_mtime, ZONE).isoformat()}


def _native_window_row(index, day: str, clock: str, phase: str, run: dict, origins: dict, *, snapshot=None) -> dict:
    status = run.get("schedule_status", "SCHEDULED")
    finished = run.get("completed_at") or run.get("evidence_observed_through")
    capture = run.get("native_capture") or {}
    workload = run.get("workload") or {}
    paired = run.get("paired_workloads") or {}
    outcome = paired.get("native_publications") or (workload if phase == "native_workflow" else {})
    execution_mode = run.get("execution_mode")
    proof = []
    research_counts = []
    for item in outcome.get("publications", []) if index is not None else []:
        if (not isinstance(item, dict) or item.get("run_id") != run.get("lease_token")
                or item.get("kind") not in {"stage", "research", "pool", "observation", "manager",
                                            "review", "announcements", "preopen", "stocks"}):
            continue
        try:
            if snapshot is None:
                record = index.native.read(day, item["kind"], item["slot"], publication_id=item["publication_id"])
            else:
                record = index.native.read_pinned(snapshot, day, item["kind"], item["slot"])
                if not record or record["publication_id"] != item["publication_id"]:
                    continue
            observed = timestamp(record["observed_at"], day) if record else None
            if (observed is None or not timestamp(run["scheduled_for"], day) <= observed <= timestamp(finished, day)
                    or record["run_id"] != item["run_id"] or record["input_sha256"] != item["input_sha256"]
                    or record["execution_mode"] != execution_mode):
                continue
        except (OSError, ValueError, TypeError, KeyError):
            continue
        proof.append(item)
        if item["kind"] == "research":
            payload = record["payload"]
            if type(payload.get("article_count")) is int and type(payload.get("stock_pool_count")) is int:
                research_counts.append((payload["article_count"], payload["stock_pool_count"], payload.get("status")))
    business_data_date = day.replace("-", "") if proof else None
    facts = "、".join(f"{item['kind']}/{item['slot']}" for item in proof)
    if facts and execution_mode == "NATURAL" and run.get("pid") and run.get("candidate_commit_sha"):
        message = f"自然调度已发布 {facts}，调度 PID {run['pid']}，提交 {run['candidate_commit_sha']}"
    elif facts:
        message = f"{execution_mode} 已发布 {facts}"
    else:
        message = None
    origin = origins.get(capture.get("stage_manifest_sha256"))
    if origin and origin["window"] < clock and any(
        origin["role"] == f"{item['kind']}/{item['slot']}" and origin["source_sha256"] == item["input_sha256"]
        for item in proof
    ):
        message += f"，来源为 {origin['window']} 自然采集，采集 PID {origin['pid']}"
    else:
        origin = None
    if research_counts:
        articles, stocks, _ = research_counts[0]
        message += f"，归档文章 {articles} 篇，关联股票 {stocks} 只"
    seen = datetime.now(ZONE)
    try:
        duration = int((timestamp(finished, day) - timestamp(run["observed_at"], day)).total_seconds() * 1000)
        freshness = "SAME_DAY_RECEIPT" if seen.date().isoformat() == day else "HISTORICAL_RECEIPT"
    except (ValueError, TypeError, KeyError):
        duration, freshness = None, None
    capture_status = capture.get("status")
    return {
        "status": status, "last_run": finished or run.get("observed_at"), "duration_ms": duration,
        "result_code": status, "receipt_freshness": freshness,
        "receipt_path": f"daily_windows/{day}_{clock.replace(':', '')}.jsonl" if run else None,
        "execution_mode": execution_mode, "dispatch_pid": run.get("pid"), "attempt_id": run.get("attempt_id"),
        "candidate_commit_sha": run.get("candidate_commit_sha"), "release_manifest_sha256": run.get("release_manifest_sha256"),
        "capture_status": capture_status, "collector_invoked": capture.get("collector_invoked"),
        "capture_performed": capture.get("capture_performed"), "new_capture_verified": capture.get("new_capture_verified"),
        "business_data_date": business_data_date, "business_run_id": proof[0]["run_id"] if proof else None,
        "business_evidence_status": "NATIVE_PUBLICATION_BOUND" if proof else "CANNOT_CONFIRM",
        "data_update_status": ("PARTIAL" if status == "PARTIAL" or any(row[2] == "PARTIAL" for row in research_counts)
                               else "PUBLISHED") if proof else "CANNOT_CONFIRM",
        "business_message": message, "breakpoint": capture.get("reason") or run.get("error"),
        "native_publications": proof, "capture_origin": origin,
    }


def schedule_registrations(logs: Path, day: str, index, *, snapshot=None) -> dict:
    """Project same-window receipts and verify product evidence under the supplied snapshot."""
    from v4_core.runner.cli import NATIVE_WORKFLOW_WINDOWS
    from v4_core.runner.state import last_window_record

    timeline, registrations = {}, {}
    prefix = logs / "daily_windows"
    safe_day = match_trade_date(day)
    for path in sorted(prefix.glob(f"{safe_day}_*.jsonl")):
        if path.resolve() != path or not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{4}\.jsonl", path.name):
            continue
        stamp = path.stem[-4:]
        point = (int(stamp[:2]), int(stamp[2:]))
        clock = f"{stamp[:2]}:{stamp[2:]}"
        window = NATIVE_WORKFLOW_WINDOWS.get(point)
        if window is None:
            continue
        try:
            with path.open("rb") as handle:
                record, _ = last_window_record(handle)
            if (record and record.get("window") == clock and record.get("trade_date") == safe_day
                    and record.get("phase") == window[1]
                    and timestamp(record.get("scheduled_for"), safe_day).strftime("%H:%M:%S") == f"{clock}:00"):
                timeline[clock] = record
        except (OSError, ValueError):
            continue
    origins = {}
    for clock, record in timeline.items():
        if record.get("execution_mode") != "NATURAL":
            continue
        capture = record.get("native_capture") or {}
        for key in ("next_window_acquisition", "next_stage_acquisition"):
            origin = capture.get(key) or {}
            if (origin.get("capture_performed") is True and origin.get("new_capture_verified") is True
                    and all(isinstance(origin.get(name), str) for name in ("stage_manifest_sha256", "source_sha256", "role"))):
                origins[origin["stage_manifest_sha256"]] = {
                    "window": clock, "pid": record.get("pid"), "role": origin["role"],
                    "source_sha256": origin["source_sha256"], "candidate_commit_sha": record.get("candidate_commit_sha"),
                    "release_manifest_sha256": record.get("release_manifest_sha256"),
                }
    for (hour, minute), stage in MAIN_STAGES.items():
        clock = f"{hour:02d}:{minute:02d}"
        run = timeline.get(clock, {})
        phase = NATIVE_WORKFLOW_WINDOWS[(hour, minute)][1]
        facts = _native_window_row(index, safe_day, clock, phase, run, origins, snapshot=snapshot)
        registrations[stage.stage_id] = {
            "workload_id": stage.stage_id, "enabled": True, "stage_id": stage.stage_id,
            "graph_task_spec_id": stage.stage_id, "legacy_task_id": stage.stage_id, "execution_allowed": True,
            "owner": "v4_core.workflow_owner", "next_due": clock, **facts,
        }
        folded = (run.get("paired_workloads") or {}).get("folded_tasks", {})
        for task in stage.tasks:
            work_id = f"{stage.stage_id}/{task.name}"
            task_facts = folded.get(task.name) or {}
            registrations[work_id] = {
                "workload_id": work_id, "enabled": True, "stage_id": stage.stage_id,
                "graph_task_spec_id": work_id, "legacy_task_id": work_id, "execution_allowed": True,
                "owner": "v4_core.workflow_owner", "next_due": task.verify_at,
                "status": task_facts.get("status", "SCHEDULED"), "last_run": task_facts.get("finished_at"),
                "receipt_path": facts["receipt_path"] if task_facts else None,
            }
    for clock, record in timeline.items():
        point = tuple(int(value) for value in clock.split(":"))
        if point in MAIN_STAGES:
            continue
        stamp = clock.replace(":", "")
        work_id = f"research/{stamp}" if stamp in HOURLY_RESEARCH_SLOTS else f"native/{stamp}"
        registrations[work_id] = {
            "workload_id": work_id, "enabled": True, "stage_id": None,
            "graph_task_spec_id": work_id, "legacy_task_id": work_id, "execution_allowed": True,
            "owner": "v4_core.workflow_owner", "next_due": clock,
            **_native_window_row(index, safe_day, clock, record["phase"], record, origins, snapshot=snapshot),
        }
    return {"registrations": list(registrations.values()), "timeline": timeline}
