"""Bind the signed quote projection and W3-P0 continuation without rewriting either."""
from datetime import date
from importlib import import_module
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from evidence import digest, pinned, read

OPS = Path(__file__).resolve().parent.parent
QUOTE_FIELDS = ("trade_date", "ts_code", "open", "high", "low", "close", "volume", "amount",
                "raw_open", "raw_high", "raw_low", "raw_close", "qfq_relative_factor")
R09_SHA = "f05c084fd64aa50d35ae46508547db09fbb2a5f591d3fe9399ba3d8979b362a0"
BASE_SHA = "b3900c17d07b52c9e71868a907d424c485792ef026dd8ae2be46771e9639512b"
ROUTING_SHA = "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12"


def file_for(files, token):
    found = [Path(name) for name in files if token in name]
    if len(found) != 1:
        raise ValueError(f"FILE_ROLE_AMBIGUOUS {token}")
    return found[0]


def bind_file(path, sha):
    path = Path(path)
    if digest(path) != sha:
        raise ValueError(f"BOUND_FILE_MISMATCH {path.name}")
    return path


def bound_adapters(lock):
    for name, sha in lock["code_sha256"].items():
        bind_file(OPS / name, sha)
    for path, sha in lock["upstream_sha256"].items():
        bind_file(path, sha)
    locations = lock["upstream_sha256"]
    own = [OPS / name for name in ("w4_r09_whitebox_path_quality",
                                  "w4_r08_whitebox_top200_dual_score",
                                  "w4_r07_whitebox_risk_control/research")]
    upstream = [file_for(locations, name).parent for name in
                ("whitebox_model.py", "whitebox_data.py", "sub_inputs.py", "top200_labels.py")]
    sys.path[:0] = list(map(str, [*own, *upstream]))
    loader, factor, labels, reader = [import_module(name) for name in
                                     ("sub_inputs", "sub_factors", "top200_labels", "whitebox_data")]
    reader.source_modules = lambda: (None, loader, labels, factor)
    return loader, factor, labels, reader


def market_sources(config):
    lock = pinned(config["r09_lock"], R09_SHA)
    manifest = pinned(config["market_manifest"], BASE_SHA)
    files = manifest["files"]
    entries = {}
    for role, token in (("quotes", "DAILY_BASE_"), ("pool", "COMMON_POOL_"),
                        ("static", "PINNED_STATIC_STATUS"), ("coverage", "ANNUAL_COVERAGE")):
        item = files[file_for(files, token).name]
        entries[role] = bind_file(item["path"], item["sha256"])
    entries["routing"] = bind_file(config["routing"], ROUTING_SHA)
    return lock, manifest, entries


def table(path, columns, **kw):
    return pq.read_table(path, columns=list(columns), use_threads=False, **kw).to_pandas()


def read_history(entries):
    quotes = table(entries["quotes"], QUOTE_FIELDS)
    pool = table(entries["pool"], ("trade_date", "ts_code"))
    routing = pd.read_csv(entries["routing"], usecols=["trade_date", "market_regime"],
                          dtype={"trade_date": str})
    return quotes, pool, routing


def continued(quotes, pool, routing, manifests, anchor_generation):
    """Project published W3 scale bridges in memory and append day-only partitions."""
    generation = anchor_generation
    identities = []
    for item in manifests:
        path = Path(item["path"])
        meta = pinned(path, item["sha256"])
        if (meta["old_generation"] != generation or meta["historical_manifest"]["sha256"] != BASE_SHA
                or not meta["all_current_days_factor_is_one"] or meta["FIT"] != 0
                or not meta["RESEARCH_ONLY"] or meta["orders_sent"] or meta["production_allowed"]
                or meta["buy_gate_updated"] or meta["market"]["trade_date"] != meta["date"]):
            raise ValueError("W3_CONTINUATION_ANCHOR_OR_IDENTITY")
        files = meta["files"]
        sources = {name: bind_file(path.parent / name, descriptor["sha256"])
                   for name, descriptor in files.items()}
        new_quotes = table(sources[file_for(files, "PROP_QFQ_BASE").name], QUOTE_FIELDS)
        new_pool = table(sources[file_for(files, "COMMON_POOL").name], ("trade_date", "ts_code"))
        scale = pd.read_csv(sources[file_for(files, "SCALE_BRIDGE").name], dtype={"ts_code": str})
        breadth = pd.read_csv(sources[file_for(files, "BREADTH_AND_REGIME").name], dtype={"trade_date": str})
        day = date.fromisoformat(meta["date"])
        if (str(day) <= routing.trade_date.iloc[-1] or set(new_quotes.trade_date) != {day}
                or set(new_pool.trade_date) != {day} or len(breadth) != 1
                or breadth.trade_date.iloc[0] != str(day) or not np.allclose(new_quotes.qfq_relative_factor, 1.0)
                or not set(new_pool.ts_code) <= set(new_quotes.ts_code)
                or scale.ts_code.duplicated().any() or not set(scale.effective_date.astype(str)) <= {str(day)}
                or not new_quotes.ts_code.str.endswith((".SH", ".SZ")).all()):
            raise ValueError("W3_CONTINUATION_DAY_OR_POOL_MISMATCH")
        factors = scale.old_history_to_new_scale.to_numpy()
        if not np.isfinite(factors).all() or (factors <= 0).any():
            raise ValueError("W3_BRIDGE_NOT_POSITIVE_FINITE")
        selected = quotes.ts_code.isin(scale.ts_code)
        positions = quotes.loc[selected, "ts_code"].map(scale.set_index("ts_code").old_history_to_new_scale)
        fields = ["open", "high", "low", "close", "qfq_relative_factor"]
        quotes.loc[selected, fields] = quotes.loc[selected, fields].mul(positions, axis=0)
        quotes = pd.concat((quotes, new_quotes), ignore_index=True)
        pool = pd.concat((pool, new_pool), ignore_index=True)
        routing = pd.concat((routing, breadth[["trade_date", "market_regime"]]), ignore_index=True)
        generation = meta["new_generation"]
        identities.append({"date": str(day), "generation": generation, "receipt_sha256": item["sha256"],
                           "file_sha256": {name: descriptor["sha256"] for name, descriptor in files.items()}})
    return quotes, pool, routing, generation, identities
