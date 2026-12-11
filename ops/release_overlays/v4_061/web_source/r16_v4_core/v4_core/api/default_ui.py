"""Pool identifiers expected by the immutable default V4 frontend."""

from io import BytesIO
import json
from typing import Any

from starlette.responses import JSONResponse

from v4_core.contracts.workflows import SAFE


class JSONBodyLimitExceeded(ValueError):
    pass


class IncrementalJSONResponse(JSONResponse):
    """Encode archive DTOs without building a second full-size JSON string."""

    def __init__(self, *args, maximum_body_bytes: int | None = None, **kwargs):
        self._maximum_body_bytes = maximum_body_bytes
        super().__init__(*args, **kwargs)

    def render(self, content: Any) -> bytes:
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with BytesIO() as body:
            for chunk in encoder.iterencode(content):
                encoded = chunk.encode("utf-8")
                if self._maximum_body_bytes is not None and body.tell() + len(encoded) > self._maximum_body_bytes:
                    raise JSONBodyLimitExceeded("Response exceeds configured byte limit")
                body.write(encoded)
            return body.getvalue()


_ORIGINAL_POOL_IDS = {
    "a_share_main_pool": "a_d1_premarket_pool",
    "a_share_fupan_observation_pool": "a_d1_fupan_watchlist_pool",
    "hk_connect_pool": "hkconnect_d1_top100",
}


def _pool_id(value: str) -> str:
    return _ORIGINAL_POOL_IDS.get(value, value)


def _pool_row(row: dict) -> dict:
    updated = dict(row)
    for key in ("pool_id", "pool_name"):
        if isinstance(updated.get(key), str):
            updated[key] = _pool_id(updated[key])
    if isinstance(updated.get("source_pools"), list):
        updated["source_pools"] = [_pool_id(key) for key in updated["source_pools"]]
    if isinstance(updated.get("trade_date"), str):
        updated["trade_date"] = updated["trade_date"].replace("-", "")
    return updated


def _pool_group(group: dict, trade_date: str) -> dict:
    output = {**group, "pool_id": _pool_id(group["pool_id"]), "rows": [_pool_row(row) for row in group["rows"]]}
    source = group.get("source_binding")
    if (group["pool_id"] == "hk_connect_pool" and group["status"] == "READY" and group["pool_size"] == 100
            and group.get("data_origin") == "NATIVE_FROM_VERIFIED_UPSTREAM_SIGNALS"
            and isinstance(source, dict) and source.get("role") == "HK_CONNECT_D1_TOP100_0_2"):
        output.update(status="STRICT_0_2_READY", trade_date=trade_date, source_role="SHARED_VERIFIED_HK_0_2",
                      source_row_count=group["pool_size"], source_run_id=source["run_id"],
                      source_sha256=source["source_sha256"], producer_id="v4_core.workflow_owner", **SAFE)
    return output


def default_ui_pool_payload(native: dict) -> dict:
    payload = dict(native)
    payload.update(schema_version="v3_preselection_pools.v1", module_id="unified_preselection_pools",
                   ok=bool(native["row_count"]), data_status="READY_WITH_ROWS" if native["data_status"] == "READY"
                   else native["data_status"])
    payload["pools"] = [_pool_group(group, native["trade_date"]) for group in native["pools"]]
    projected_arrays = {}
    for key in ("rows", "unified_rows", "a_all_pool_rows", "a_source_only_rows"):
        source = native[key]
        identity = id(source)
        if identity not in projected_arrays:
            projected_arrays[identity] = [_pool_row(row) for row in source]
        payload[key] = projected_arrays[identity]
    pagination = native["pagination"]
    payload["pagination"] = {**pagination, "pools": {
        _pool_id(key): page for key, page in pagination["pools"].items()
    }}
    return payload
