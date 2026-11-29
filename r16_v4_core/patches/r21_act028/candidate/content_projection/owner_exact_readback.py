"""Bound exact-day ACT-028 read projections. No producer imports or network access."""
from hashlib import sha256
import json
import re
from urllib.parse import parse_qs

from v4_core.api.routes_stage import _page_entry
from v4_core.storage.db import normalize_symbol

from .read_preselection import native_number

MANIFEST_SHA256 = "c3982357118f12cd440c372d5f4463a25615f8ae340d10557555e7045e165b53"
SCHEMA = "r21_act028_exact_readback.v1"
ARTICLES_PATH = "/api/v4/research/articles"
CLASSIFICATION_PATH = "/api/v4/research/workbench/days/2026-11-24"
ARCHIVE_DATES = ("20261124", "20261125", "20261127")
SAFETY = ("production_allowed", "buy_gate_updated", "orders_sent")
NAME_FIELDS = ("display_name", "stock_name", "name")
STAGE_LEGACY_FIELDS = (
    "score", "stage_score", "last_price", "prev_close_price", "current_change_pct", "open_price", "high_price", "low_price",
    "support", "pressure", "support_primary_price", "pressure_price", "invalidation_price", "action_level", "next_validation_time",
)
WORKBENCH_IDENTITY = (
    "schema", "source_date", "observation_date", "revision", "generation", "input_sha256", "source_selector_sha256",
)
CLASSIFICATION_METADATA = ("classification_catalogs", "classification_identity_counts", "classification_status")
POOL_ARRAYS = ("unified_rows", "a_all_pool_rows", "a_source_only_rows")
STAGE_ARRAYS = ("rows", "unified_rows", "items")
SOURCE_DATES = ("20261125", "20261127")
EXPECTED_DOCS = {
    *(f"articles-{day}" for day in ARCHIVE_DATES), "pools-20261124", "pools-20261125", "pool-names-20261127",
    "classification-20261124", *(f"stage-{day}" for day in SOURCE_DATES),
}
_SHA = re.compile(r"[0-9a-f]{64}")


def compact(date):
    return str(date or "").replace("-", "")


def row_identity(row, market=None):
    raw = row.get("canonical_symbol") or row.get("symbol") or row.get("code") or row.get("ts_code")
    symbol = str(raw or "").strip().upper()
    kind = market or row.get("market")
    if kind == "HK" or symbol.startswith("HK.") or re.fullmatch(r"[0-9]{1,5}\.HK(?:_CONNECT)?", symbol):
        match = re.fullmatch(r"HK\.([0-9]{1,5})|([0-9]{1,5})\.HK(?:_CONNECT)?", symbol)
        return "HK." + (match[1] or match[2]).zfill(5) if match else ""
    normalized = normalize_symbol(symbol)
    match = re.fullmatch(r"(?:A\.)?([0-9]{6})|([0-9]{6})\.(?:SH|SZ|BJ)", normalized or symbol)
    return "A." + (match[1] or match[2]) if match else ""


def safe(row):
    return all(row.get(k) is False for k in SAFETY)


def file_bytes(root, name, limit):
    path = root / name
    if path.resolve(strict=True) != path or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("ACT028_SNAPSHOT_PATH_OR_SIZE_INVALID")
    return path.read_bytes()


def snapshot_ref(ref):
    return {"capture_sha256": [r["sha256"] for r in ref["sources"]], "snapshot_sha256": ref["sha256"],
            "source_mode": "OWNER_EXACT_DAY_ARCHIVE", "read_only": True, "natural_verified": False}


class OwnerExactReadback:
    def __init__(self, root):
        raw = file_bytes(root, "manifest.json", 256 * 1024)
        if sha256(raw).hexdigest() != MANIFEST_SHA256:
            raise ValueError("ACT028_SNAPSHOT_MANIFEST_SHA_MISMATCH")
        manifest = json.loads(raw)
        if (manifest.get("schema") != SCHEMA or set(manifest.get("documents", {})) != EXPECTED_DOCS
                or manifest.get("read_only") is not True or not safe(manifest)):
            raise ValueError("ACT028_SNAPSHOT_MANIFEST_INVALID")
        self.documents = {}
        self.ref = {}
        for key, entry in manifest["documents"].items():
            if (entry.get("filename") != f"{key}.json" or not entry.get("sources")
                    or any(not _SHA.fullmatch(r.get("sha256", "")) or r.get("http") != 200
                           for r in entry["sources"])):
                raise ValueError("ACT028_SNAPSHOT_MEMBER_BINDING_INVALID")
            content = file_bytes(root, entry["filename"], 5 * 1024 * 1024)
            if len(content) != entry["bytes"] or sha256(content).hexdigest() != entry["sha256"]:
                raise ValueError("ACT028_SNAPSHOT_MEMBER_SHA_MISMATCH")
            self.documents[key] = json.loads(content)
            self.ref[key] = snapshot_ref(entry)

    def articles(self, query):
        dates = query.get("archive_date", [])
        if set(query) != {"archive_date"} or len(dates) != 1 or dates[0] not in ARCHIVE_DATES:
            return None
        key = "articles-" + dates[0]
        return {**self.documents[key], "archive_readback": self.ref[key]}

    def classification(self, payload):
        key = "classification-20261124"
        owner = self.documents[key]
        if (not safe(payload) or any(payload.get(field) != owner["identity"][field] for field in WORKBENCH_IDENTITY)
                or not isinstance(payload.get("rows"), list)):
            return payload
        facts = owner["rows"]
        rows = [self.classified_row(row, facts) for row in payload["rows"]]
        if ({r.get("symbol") for r in rows} != facts.keys() or len(rows) != len(facts)
                or any(r.get("classification") != facts[r["symbol"]]["classification"] for r in rows)):
            return {**payload, "rows": rows}
        return {**payload, **owner["metadata"], "rows": rows, "classification_readback": self.ref[key]}

    @staticmethod
    def classified_row(row, facts):
        fact = facts.get(row.get("symbol"))
        if fact is None or row.get("group_states") != fact["group_states"]:
            return row
        current = row.get("classification")
        owner = fact["classification"]
        if current is not None and (not isinstance(current, dict) or current.get("classification") is not None
                                    or any(k not in owner or owner[k] != value for k, value in current.items()
                                           if k != "classification")):
            return row
        return {**row, "classification": owner}

    def historical_pools(self, query_string):
        args = parse_qs(query_string, keep_blank_values=True)
        dates = args.get("date", [])
        if (set(args) - {"date", "limit", "offset", "page"} or len(dates) != 1
                or dates[0] not in ("20261124", "20261125")):
            return None
        limit = native_number(args, "limit", 200)
        offset = native_number(args, "offset", 0)
        page = native_number(args, "page", 1)
        if limit is None or not 1 <= limit <= 300 or offset is None or page is None or page < 1:
            return None
        offset = offset or (page - 1) * limit
        key = "pools-" + dates[0]
        archive = self.documents[key]
        arrays, array_pages = {}, {}
        for name in POOL_ARRAYS:
            members = archive[name]
            arrays[name] = members[offset:offset + limit]
            array_pages[name] = _page_entry(len(members), offset, limit, len(arrays[name]))
        groups, group_pages = [], {}
        for group in archive["pools"]:
            members = group["rows"]
            shown = members[offset:offset + limit]
            meta = _page_entry(len(members), offset, limit, len(shown))
            incomplete = not members and group.get("status") not in {"READY", "VALID_EMPTY"}
            if incomplete:
                meta["complete"] = False
            group_pages[group["pool_id"]] = meta
            groups.append({**group, "rows": shown, "pool_size": len(members), "returned_rows": len(shown),
                           "page_offset": offset, "page_limit": limit, "complete": meta["complete"],
                           "has_more": meta["has_more"]})
        flat = [row for group in groups for row in group["rows"]]
        more = any(p["has_more"] for p in (*array_pages.values(), *group_pages.values()))
        root_page = {**_page_entry(archive["row_count"], offset, limit, len(flat)),
                     "has_more": more, "next_offset": offset + limit if more else None,
                     "complete": not more and archive["data_status"] == "READY_WITH_ROWS"}
        arrays.update({
            "unified_rows_complete": array_pages["unified_rows"]["complete"],
            "a_all_pool_complete": array_pages["a_all_pool_rows"]["complete"],
            "a_source_only_rows_complete": array_pages["a_source_only_rows"]["complete"],
        })
        return {**archive, **arrays, "rows": flat, "pools": groups, "requested_date": dates[0], "selected_date": dates[0],
                "date": dates[0], "status": archive["data_status"],
                "pagination": {**root_page, "arrays": array_pages, "pools": group_pages},
                "page": {"page": page, "limit": limit, "offset": offset, "total": archive["row_count"]},
                "archive_readback": self.ref[key], "RESEARCH_ONLY": True, "natural_verified": False,
                "execution_verified": False, "write_performed": False, **dict.fromkeys(SAFETY, False)}

    def pool_names(self, payload):
        key = "pool-names-20261127"
        if compact(payload.get("trade_date")) != "20261127" or not safe(payload):
            return payload
        names = self.documents[key]

        def named(row, facts):
            fact = facts.get(row_identity(row))
            return {**row, **fact} if fact else row

        groups = [{**g, "rows": [named(r, names["pools"].get(g["pool_id"], {})) for r in g["rows"]]}
                  for g in payload["pools"]]
        arrays = {name: [named(r, names[name]) for r in payload[name]] for name in POOL_ARRAYS}
        flat = [named(r, names["pools"].get(r.get("pool_name"), {})) for r in payload["rows"]]
        return {**payload, **arrays, "rows": flat, "pools": groups, "name_readback": self.ref[key]}

    def stage(self, payload, date, stage):
        date = compact(date)
        if date not in SOURCE_DATES or compact(payload.get("trade_date")) != date or not safe(payload):
            return payload
        payload_stage = payload.get("stage_id") or payload.get("stage")
        if payload_stage != stage:
            return payload
        fact = self.documents["stage-" + date].get(stage)
        if not fact:
            return payload

        def selected(row, kind=None):
            ref = fact.get(row_identity(row, kind))
            if not ref or row.get("rank") != ref["rank"]:
                return row
            if any(row.get(k) is not None and ref.get(k) is not None and row[k] != ref[k]
                   for k in ("score", "stage_score", "last_price")):
                return row
            return {**row, **{k: v for k, v in ref.items() if k in NAME_FIELDS or k not in row and k != "rank"}}

        markets = {kind: {**block, "rows": [selected(r, kind) for r in block.get("rows", [])]}
                   for kind, block in payload.get("markets", {}).items()}
        arrays = {name: [selected(r) for r in payload[name]] for name in STAGE_ARRAYS if name in payload}
        return {**payload, **arrays, "markets": markets, "display_readback": self.ref["stage-" + date]}

    def stage_batch(self, payload, date):
        if compact(date) not in SOURCE_DATES or not safe(payload):
            return payload
        return {**payload, "items": [{**item, "payload": self.stage(item["payload"], date, item["stage"])}
                                    for item in payload.get("items", [])]}
