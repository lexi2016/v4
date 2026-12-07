"""Compare the date-only signed RAW observations with the official dated Reader."""

import csv
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np

from append_daily_prop_qfq import (
    FLAGS, HOME, NEW, NEW_GENERATION, PRICES, TASK, UPSTREAM,
    bind_generation, file_sha, raw_series,
)


OWNER_APP = HOME / ("Library/Application Support/com.lexi.v4.local/candidates/"
                    "v4-a-daily-20261207-official-cash-replay-r1/app")
INTERFACE = UPSTREAM / "workspace/数据/data_layer_interface_current/DATA_LAYER_INTERFACE.py"


def main():
    receipt, snapshot, _ = bind_generation(NEW_GENERATION, NEW)
    sys.path.insert(0, str(OWNER_APP))
    spec = importlib.util.spec_from_file_location("w3_r05_verified_selector", INTERFACE)
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    bound_selector = Path(receipt["candidates"]["selector"])
    observed = Path(reader.get_current_selector_panel_path())
    basis = reader._canonical_basis(bound_selector)
    if basis["generation_id"] != NEW_GENERATION or str(basis["a_share_price_adjustment_asof"]) != str(NEW):
        raise ValueError("DATED_SELECTOR_GENERATION_CANNOT_BE_AUTHENTICATED")
    result = reader.load_selector_ready(columns=list(PRICES), start_date=str(NEW), end_date=str(NEW),
                                        panel_path=bound_selector)
    universe = {k: v for k, v in snapshot["symbols"].items() if v.get("history_end_date") == NEW}
    if (str(result.attrs["panel_metadata"]["generation_id"]) != NEW_GENERATION
            or result["ts_code"].duplicated().any() or not result["trade_date"].astype(str).eq(str(NEW)).all()
            or set(result["ts_code"]) != set(universe)):
        raise ValueError("DATED_SELECTOR_EXACT_KEY_WITNESS_FAILED")
    part = TASK / "day_20261207"
    with (part / "W3_R05_QFQ_SCALE_BRIDGE.csv").open() as in_stream:
        event_codes = {row["ts_code"] for row in csv.DictReader(in_stream)}
    if event_codes != {code for code, item in universe.items()
                       if any(ev["ex_date"] == NEW for ev in item["events"])}:
        raise ValueError("EVENT_GROUP_DOES_NOT_RECONCILE")
    summaries = {tag: {"rows": 0, "max_absolute_price_difference": 0.0}
                 for tag in ("NO_EFFECTIVE_EVENT_SH_SZ", "NO_EFFECTIVE_EVENT_BJ", "EFFECTIVE_EVENT")}
    mismatches = []
    for code, *values in result[["ts_code", *PRICES]].itertuples(index=False, name=None):
        last = raw_series(code, universe[code], NEW, {})[-1]
        if last["date"] != NEW:
            raise ValueError(f"DATED_RAW_WITNESS_MISSING {code}")
        raw = np.array([last[k] for k in PRICES], dtype=float) / 100
        error = float(np.max(np.abs(raw - np.array(values, dtype=float))))
        tag = "EFFECTIVE_EVENT" if code in event_codes else (
            "NO_EFFECTIVE_EVENT_BJ" if code.endswith(".BJ") else "NO_EFFECTIVE_EVENT_SH_SZ")
        metrics = summaries[tag]
        metrics["rows"] += 1
        if np.isfinite(error):
            metrics["max_absolute_price_difference"] = max(metrics["max_absolute_price_difference"], error)
        if not np.isfinite(error) or error >= 1e-12:
            mismatches.append({"ts_code": code, "difference": error if np.isfinite(error) else None})
    if mismatches:
        raise ValueError(f"DATED_SELECTOR_AND_SAME_DAY_RAW_DIFFER rows={len(mismatches)} first={mismatches[:8]}")
    report = {**FLAGS, "status": "PASS_DATED_SELECTOR_KEY_PRICE_WITNESS", "generation_id": NEW_GENERATION,
              "date": NEW, "current_pointer_equals_bound_selector": observed == bound_selector,
              "selector": str(bound_selector), "selector_sha256": file_sha(bound_selector),
              "reader_interface": str(INTERFACE), "reader_interface_sha256": file_sha(INTERFACE),
              "append_receipt_sha256": file_sha(part / "W3_R05_1207_DATA_RECEIPT.json"),
              "selector_basis": basis["adjustment_convention"], "rows": len(result),
              "groups": summaries}
    with (part / "W3_R05_1207_DATED_SELECTOR_WITNESS.json").open("x") as out:
        json.dump(report, out, indent=2)
        out.write("\n")
    print(json.dumps(summaries))


if __name__ == "__main__":
    main()
