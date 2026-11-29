"""Expose exact, owner-bound preselection rows from the isolated V4Store."""
from collections import defaultdict
import json
import re
from urllib.parse import parse_qs

from v4_core.api.routes_stage import _page_entry
from v4_core.storage.db import normalize_symbol

PATH = "/api/v4/preselection-pools"
FALSE_FLAGS = ("production_allowed", "buy_gate_updated", "orders_sent")
MAIN_POOL = "a_d1_premarket_pool"
POOL_ORDER = (
    MAIN_POOL, "a_d1_fupan_watchlist_pool", "a_d1_stage7_fenshi_review_pool",
    "a_share_research_recommendation_pool", "a_share_baimao_research_map",
    "hkconnect_d1_top100", "wechat_public_account_v3_preselect",
)


def a_identity(row):
    # The independent owner publishes both A.###### and exchange-qualified symbols.
    symbol = normalize_symbol(row["symbol"])
    match = re.fullmatch(r"(?:A\.)?(\d{6})|(?:(\d{6})\.(?:SH|SZ|BJ))", symbol)
    if match is None:
        raise ValueError("R21_D1_A_SYMBOL_NOT_BOUND")
    return next(code for code in match.groups() if code is not None)


def aggregate_a_rows(rows):
    by_code = {}
    for row in rows:
        code = a_identity(row)
        ref = {"pool_id": row["pool_name"], "artifact_sha256": row["owner_artifact_sha256"],
               "receipt_sha256": row["owner_receipt_sha256"]}
        if code not in by_code:
            by_code[code] = {**row, "source_pool_refs": [ref]}
        elif ref not in by_code[code]["source_pool_refs"]:
            by_code[code]["source_pool_refs"].append(ref)
    return list(by_code.values())


def write_flags():
    return {**dict.fromkeys(FALSE_FLAGS, False), "RESEARCH_ONLY": True,
            "write_performed": False, "write_policy": "read_only"}


def native_number(args, key, default):
    value = args.get(key, [str(default)])
    if len(value) != 1 or not value[0].isdigit() or not 1 <= len(value[0]) <= 7:
        return None
    return int(value[0])


class BoundPreselection:
    def __init__(self, store, proof_path):
        source = json.loads(proof_path.read_bytes())
        if set(source["dates"]) != {"20261127", "20261130"} or any(source[k] is not False for k in FALSE_FLAGS):
            raise ValueError("R21_D1_PROOF_DATE_OR_CLASS_INVALID")
        self.proof = source["dates"]
        self.store = store

    def requested(self, query_string):
        args = parse_qs(query_string, keep_blank_values=True)
        if set(args) - {"date", "limit", "offset", "page"}:
            return None
        selected = args.get("date", [])
        limit, offset, page = (native_number(args, key, default)
                               for key, default in (("limit", 200), ("offset", 0), ("page", 1)))
        if len(selected) != 1 or selected[0] not in self.proof or limit is None or not 1 <= limit <= 300:
            return None
        if offset is None or page is None or page < 1:
            return None
        return self.page(selected[0], limit, offset if offset > 0 else (page - 1) * limit, page)

    def page(self, date, limit, offset, page):
        proof = self.proof[date]
        grouped = defaultdict(list)
        for raw in self.store.get_preselection_pools(date):
            value = raw["payload"]
            owner = proof["pools"].get(raw["pool_name"])
            if (owner is None or raw["trade_date"] != date or value["target_date"] != date
                    or value["signal_date"] != proof["source_signal_date"]
                    or raw["status"] != owner["status"]
                    or value["owner_artifact_sha256"] != owner["artifact"]["sha256"]
                    or value["owner_receipt_sha256"] != owner["receipt"]["sha256"]
                    or any(value[k] is not False for k in FALSE_FLAGS)):
                raise ValueError("R21_D1_ROW_BINDING_MISMATCH")
            grouped[raw["pool_name"]].append({
                **value,
                "pool_name": raw["pool_name"], "market": raw["market"], "symbol": raw["symbol"],
                "canonical_symbol": normalize_symbol(raw["symbol"]) or raw["symbol"],
                "name": raw["display_name"], "display_name": raw["display_name"],
                "status": raw["status"],
            })
        if any(len(grouped[key]) != fact["row_count"] for key, fact in proof["pools"].items()):
            raise ValueError("R21_D1_ROW_COUNT_MISMATCH")
        rows, pools, pages = [], [], {}
        pool_order = [*POOL_ORDER, *sorted(proof["pools"].keys() - set(POOL_ORDER))]
        for key in pool_order:
            fact = proof["pools"].get(key)
            if fact is None:
                continue
            entries = sorted(grouped[key], key=lambda row: (row["pool_rank"], row["symbol"]))
            rows.extend(entries)
            visible = entries[offset:offset + limit]
            pagination = _page_entry(len(entries), offset, limit, len(visible))
            pages[key] = pagination
            market = entries[0]["market"] if entries else "WECHAT" if key.startswith("wechat_") else "A"
            pools.append({
                "pool_id": key, "market": market, "status": fact["status"],
                "pool_size": len(entries), "returned_rows": len(visible), "page_offset": offset, "page_limit": limit,
                "complete": pagination["complete"], "has_more": pagination["has_more"], "rows": visible,
                "source_role": fact["role"], "cannot_confirm": fact["cannot_confirm"],
                "source_sha256": fact["artifact"]["sha256"], "source_receipt_sha256": fact["receipt"]["sha256"],
            })
        if len(rows) != proof["count"]:
            raise ValueError("R21_D1_ROW_TOTAL_MISMATCH")
        a_raw = [row for row in rows if row["market"] == "A"]
        main = [row for row in a_raw if row["pool_name"] == MAIN_POOL]
        main_ids = {a_identity(row) for row in main}
        a_rows = aggregate_a_rows(a_raw)
        a_source_only = [row for row in a_rows if a_identity(row) not in main_ids]
        hk_raw = [row for row in rows if row["market"] == "HK"]
        visible = rows[offset:offset + limit]
        root_page = _page_entry(len(rows), offset, limit, len(visible))
        aggregates = {"unified_rows": main, "a_all_pool_rows": a_rows, "a_source_only_rows": a_source_only}
        aggregate_rows, aggregate_pages = {}, {}
        for label, group in aggregates.items():
            aggregate_rows[label] = group[offset:offset + limit]
            aggregate_pages[label] = _page_entry(len(group), offset, limit, len(aggregate_rows[label]))
        return {
            "trade_date": date, "requested_date": date, "selected_date": date, "date": date,
            "source_signal_date": proof["source_signal_date"], "source_manifest_sha256": proof["owner_manifest"]["sha256"],
            "status": "PARTIAL", "data_status": "PARTIAL", "pool_count": len(pools), "pools": pools,
            "row_count": len(rows), "rows": visible, **aggregate_rows,
            "unified_row_count": len(main), "unified_rows_complete": aggregate_pages["unified_rows"]["complete"],
            "a_all_pool_row_count": len(a_rows), "a_all_pool_complete": aggregate_pages["a_all_pool_rows"]["complete"],
            "a_source_only_row_count": len(a_source_only),
            "a_source_only_rows_complete": aggregate_pages["a_source_only_rows"]["complete"],
            "market_totals": {"A": len(a_rows), "HK": len({row["canonical_symbol"] for row in hk_raw})},
            "market_raw_totals": {"A": len(a_raw), "HK": len(hk_raw)},
            "pagination": {**root_page, "arrays": aggregate_pages, "pools": pages},
            "page": {"page": page, "limit": limit, "offset": offset, "total": len(rows)},
            **write_flags(),
        }
