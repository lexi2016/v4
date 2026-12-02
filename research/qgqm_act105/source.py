"""Use the signed four-end opaque ingress and project only admitted application rows."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from types import ModuleType

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .engine import DEFENSIVE_L2, HALT, TRADE, Tape

FIRST, LAST = "2018-06-01", "2023-12-29"
ENDPOINTS = ("daily", "adj_factor", "suspend_d", "trade_cal")
INPUTS = {
    "pool.json": ("1GYs9K9ih6eptt8U5S_vzNE1nwOtVGTu8", 68_037,
                  "f656f2c3356cd6fe07bc29983f730598fa8a1e9d8f82ab49e797a2cc96affec3"),
    "master.json": ("1Ll781pfi0XvXXZRcYVpLmIuJKOSutrG-", 1_346_936,
                    "f29685e1538bd91c935ac05846a30de692b6d344465f1d4dde1e2ae0d39381ff"),
    "dot.json": ("1NN9MjRyW4_ybzaabC-zl3upGr9aACKWE", 1_611_010,
                 "bfba6cddd5e15c4c0cd937750d0ed9988ea09a271fb188beb3175ac1e68cf4a5"),
}
POOL_SHA = "ef6c5fce6f240983954be44459b9454497a8e24b67595c22236f5998461a098b"
INGRESS_SHA = "a39c3d83394676b616bb6c276328be0eb8eaf5d094afff4d14e2b27b8812b663"
PANEL_ROOT = Path("/Volumes/Ventoy/Parquet面板/全量回测数据_20261109/batches")
COLUMNS = {
    "daily": ("open", "high", "low", "close", "vol", "amount"),
    "adj_factor": ("adj_factor",),
    "suspend_d": ("suspend_type",),
}
HALT_TIMING = (None, "", "全天", "09:30-15:00", "09:30:00-15:00:00")


class GateError(RuntimeError):
    """The identified signed input or its authorized boundary failed."""


def require(condition, message):
    if not condition:
        raise GateError(message)


def fingerprint(data):
    return {"bytes": len(data), "sha256": sha256(data).hexdigest()}


def signed_inputs(directory, identities):
    data = {}
    for name, (file_id, size, digest) in INPUTS.items():
        raw = (directory / name).read_bytes()
        snapshot = {**fingerprint(raw), "file_id": file_id}
        identities[name] = snapshot
        require((snapshot["bytes"], snapshot["sha256"]) == (size, digest), f"INPUT_SHA_MISMATCH {name}")
        data[name] = json.loads(raw)
    proof = data["pool.json"]
    ids = tuple(proof["allowed_security_ids"])
    require(len(ids) == len(set(ids)) == proof["allowed_pool_count"] == 3875, "POOL_COUNT_OR_DUPLICATE")
    require(ids == tuple(sorted(ids)) and all(re.fullmatch(r"[0-9]{6}\.(SH|SZ)", x) for x in ids),
            "POOL_NONCANONICAL_ID")
    require(sha256("\n".join(ids).encode()).hexdigest() == proof["allowed_pool_sha256"] == POOL_SHA,
            "POOL_SUBSET_SHA")
    attested = proof["excluded_sets_attested"]
    require(proof["all_intersections_zero"] is True and len(attested) == 6
            and all(record["intersection_with_allowed_pool"] == 0 for record in attested.values())
            and attested["junda_display_anchor"]["security_id"] not in ids, "POOL_CUSTODIAN_EXCLUSION")
    identities["pool_scope"] = {"count": len(ids), "sha256": POOL_SHA, "attestation_id": proof["attestation_id"],
                                "exclusion_audit": proof["audit_level"], "application_intersection_status": "FENCED"}
    dot = data["dot.json"]
    symbol_col, l2_col = (dot["columns"].index(field) for field in ("symbol", "l2"))
    dictionary = {k: v["name_zh"] for k, v in dot["l2_dictionary"].items()}
    allowed = set(ids)
    mapping = {}
    for row in dot["rows"]:
        symbol = row[symbol_col]
        if symbol in allowed:
            require(symbol not in mapping, "DUPLICATE_ALLOWED_DOT_ID")
            mapping[symbol] = dictionary[row[l2_col]]
    labels = tuple(mapping.get(symbol) for symbol in ids)
    exact_matches = sorted(DEFENSIVE_L2.intersection(dictionary.values()))
    near_names = sorted(name for name in dictionary.values() if name not in DEFENSIVE_L2 and
                        (any(word in name for word in DEFENSIVE_L2) or name == "运输与物流"))
    identities["dot_l2_projection"] = {
        "tag": "STATIC_V5_80_L2_PROXY_NON_PIT", "table_date": dot["D"], "mapped_count": len(mapping),
        "unmapped_count": len(ids) - len(mapping), "method": "Exact frozen L2 display-name membership",
        "defensive_l2_exact_matches": {name: labels.count(name) for name in exact_matches},
        "frozen_defensive_labels_without_exact_match": sorted(DEFENSIVE_L2.difference(exact_matches)),
        "near_l2_labels_not_merged": {name: labels.count(name) for name in near_names},
    }
    master = data["master.json"]["unified_source"]
    return master, ids, labels


def authenticate_market(master, archive_root, ingress_path, source_audit):
    calendar = tuple(master["calendar_common"])
    require(len(calendar) == 1358 and calendar == tuple(sorted(set(calendar)))
            and calendar[0] == FIRST and calendar[-1] == LAST, "SIGNED_CALENDAR_FENCE")
    require(all(date.fromisoformat(x).isoformat() == x for x in calendar), "SIGNED_CALENDAR_FORMAT")
    require(archive_root.is_dir(), "VENTOY_SIGNED_ARCHIVE_UNAVAILABLE")
    code = ingress_path.read_bytes()
    require(sha256(code).hexdigest() == INGRESS_SHA, "FROZEN_INGRESS_SHA")
    ingress = ModuleType("act105_frozen_ingress")
    ingress.__file__ = str(ingress_path)
    exec(compile(code, str(ingress_path), "exec"), ingress.__dict__)
    ingress.ARCHIVE = archive_root.resolve(strict=True)
    payloads = {}
    for endpoint in ENDPOINTS:
        manifest = master["source_manifests"][endpoint]
        audit, payload = ingress.verify_endpoint(endpoint, ingress.ENDS[endpoint], manifest,
                                                [day.replace("-", "") for day in calendar])
        source_audit[endpoint] = audit
        if endpoint != "trade_cal":
            payloads[endpoint] = payload
    return calendar, payloads


@dataclass
class DecodeFence:
    allowed: frozenset[str]
    dates: frozenset[str]
    ids: pa.Array = field(init=False, repr=False)
    rows: dict = field(default_factory=lambda: dict.fromkeys(COLUMNS, 0))
    rejected_later: int = 0

    def __post_init__(self):
        self.ids = pa.array(sorted(self.allowed), type=pa.string())

    def decode(self, endpoint, day, raw):
        # Run the date/endpoint gate before constructing Arrow's input or decoder.
        if isinstance(day, str) and re.fullmatch(r"[0-9]{8}", day) and day >= "20240101":
            self.rejected_later += 1
        require(endpoint in COLUMNS and day in self.dates and "20180601" <= day <= "20231229",
                "PREDECODE_ENDPOINT_OR_DATE_FENCE")
        reader = pq.ParquetFile(pa.BufferReader(raw))
        mandatory = ["ts_code", "trade_date", *COLUMNS[endpoint]]
        names = set(reader.schema_arrow.names)
        require(set(mandatory) <= names, "PROJECTED_SOURCE_SCHEMA")
        columns = mandatory
        if endpoint == "suspend_d" and "suspend_timing" in names:
            columns.append("suspend_timing")
        table = pq.read_table(pa.BufferReader(raw), columns=columns,
                              filters=[("ts_code", "in", sorted(self.allowed))], use_threads=False)
        if table.num_rows:
            ids = pc.index_in(table["ts_code"], value_set=self.ids)
            day_match = pc.equal(pc.cast(table["trade_date"], pa.string()), day)
            require(ids.null_count == 0 and day_match.null_count == 0 and pc.all(day_match).as_py() is True,
                    "APPLICATION_PROJECTION_ESCAPE")
        else:
            ids = pa.chunked_array([], type=pa.int32())
        self.rows[endpoint] += table.num_rows
        return ids.to_numpy(zero_copy_only=False), table


def _numeric(table, column):
    return pc.cast(table[column], pa.float64()).to_numpy(zero_copy_only=False)


def market_tape(calendar, payloads, ids, labels, fence, progress):
    tape = Tape.empty(calendar, ids, labels)
    for r, day in enumerate(calendar):
        key = day.replace("-", "")
        daily_cols, daily = fence.decode("daily", key, payloads["daily"].pop(key))
        factor_cols, adj = fence.decode("adj_factor", key, payloads["adj_factor"].pop(key))
        halt_cols, halt = fence.decode("suspend_d", key, payloads["suspend_d"].pop(key))
        require(len(daily_cols) == len(set(daily_cols)) and len(factor_cols) == len(set(factor_cols)),
                "DUPLICATE_DAILY_OR_FACTOR_ID")
        partial = halt["suspend_timing"].to_pylist() if "suspend_timing" in halt.column_names else [None] * len(halt_cols)
        notice = {}
        for col, marker, timing in zip(halt_cols, halt["suspend_type"].to_pylist(), partial, strict=True):
            notice[col] = notice.get(col, True) and marker == "S" and timing in HALT_TIMING
        for col, legal in notice.items():
            if legal:
                tape.state[r, col] = HALT
        factors = np.full(len(ids), np.nan)
        factors[factor_cols] = _numeric(adj, "adj_factor")
        opening, high, low, close, volume, amount = (_numeric(daily, name) for name in COLUMNS["daily"])
        same_factors = factors[daily_cols]
        valid = (np.isfinite(opening) & np.isfinite(high) & np.isfinite(low) & np.isfinite(close)
                 & (low > 0) & (low <= np.minimum(opening, close)) & (high >= np.maximum(opening, close))
                 & np.isfinite(same_factors) & (same_factors > 0) & np.isfinite(volume) & (volume > 0))
        columns = daily_cols[valid]
        for values, target in zip((opening, high, low, close),
                                  (tape.opening, tape.high, tape.low, tape.close), strict=True):
            target[r, columns] = (values * same_factors)[valid]
        tape.volume[r, columns] = volume[valid]
        tape.amount[r, columns] = np.where(np.isfinite(amount) & (amount >= 0), amount, np.nan)[valid]
        tape.state[r, columns] = TRADE
        if (r + 1) % 200 == 0 or r + 1 == len(calendar):
            progress(r + 1, len(calendar), fence.rows.copy())
    require(not any(payloads.values()), "UNACCOUNTED_SOURCE_PAYLOADS")
    return tape
