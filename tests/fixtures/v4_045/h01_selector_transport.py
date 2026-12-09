"""Exercise deployable selector transports with their original package dependencies."""

from __future__ import annotations

import contextlib
import csv
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd


def _load(name: str, path: Path, *, package: bool = False):
    spec = importlib.util.spec_from_file_location(
        name, path, submodule_search_locations=[str(path.parent)] if package else None,
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _row(selector) -> dict:
    row = {
        "ts_code": "000661.SZ", "stock_code": None, "stock_name": None,
        "review_rank_v19": 0, "candidate_role": selector.V192_CANDIDATE_ROLE,
        "multi_head_final_role": "B2_FRESH_ENTRY", "entry_pool": True,
        "rank_usage_boundary": selector.V192_RANK_BOUNDARY, "formal_recommendation_allowed": False,
        "formula_source": selector.CANONICAL_FORMULA_SOURCE,
        "ref_hold_score": 4, "B1": 0, "B2": True, "B3": 0, "BG": True, "amount": 1_500_000_000,
    }
    row.update({key: 0 for key in (*selector.V192_ENTRY_FIELDS, *selector.V192_INTERMEDIATE_FIELDS)})
    row.update(primary_buy_signal=True, brick_buy=True, brick_resonance=False, gold_brick_context="none")
    return row


def verify_selector(selector, scratch: Path, expected_bool: str) -> None:
    panel = scratch / "panel.parquet"
    panel.write_bytes(b"isolated fixture")
    row = _row(selector)
    # Exercise pandas null, JSON null and empty CSV cells through the exact publisher.
    variants = [row | {"stock_code": pd.NA, "stock_name": float("nan")}, json.loads(json.dumps(row))]
    encoded = io.StringIO()
    writer = csv.DictWriter(encoded, fieldnames=row)
    writer.writeheader()
    writer.writerow(row)
    encoded.seek(0)
    variants.append(next(csv.DictReader(encoded)))
    verified = []
    for index, variant in enumerate(variants):
        store = scratch / str(index)
        selector.publish_v192_rows(
            store, panel_path=panel, signal_date="20260807", target_date="20260810",
            rows=[variant], oracle_sha256s=selector.FROZEN_ORACLE_SHA256S,
        )
        pool = selector.read_verified_v192_pool(store, target_date="20260810", expected_signal_date="20260807")
        assert pool.production_allowed is False and pool.buy_gate_updated is False and pool.orders_sent is False
        verified.append(pool.rows[0])
    assert all(value == verified[0] for value in verified)
    assert verified[0]["review_rank_v19"] == "1"
    assert verified[0]["formal_recommendation_allowed"] == expected_bool
    assert verified[0]["brick_buy"] == ("1" if expected_bool == "0" else "true")
    assert verified[0]["premarket_pool_score"] == "134.0"

    invalid_inputs = (
        pd.DataFrame(), [row | {"ts_code": float("nan")}], [row | {"brick_buy": "yes"}],
        [row | {"formal_recommendation_allowed": True}], [row | {"formal_recommendation_allowed": "True"}],
    )
    for invalid in invalid_inputs:
        try:
            selector.publish_v192_rows(
                scratch / "invalid", panel_path=panel, signal_date="20260807", target_date="20260810",
                rows=invalid, oracle_sha256s=selector.FROZEN_ORACLE_SHA256S,
            )
        except selector.StoreError:
            pass
        else:
            raise AssertionError("invalid row was accepted")
    assert not (scratch / "invalid" / "latest.json").exists()

    empty = lambda *args: pd.DataFrame(columns=["ts_code"])
    with patch.object(selector, "_date_bounded_panel_for_oracle", lambda *args: nullcontext(panel)):
        if hasattr(selector, "v192_oracle_bundle"):
            scope = patch.object(selector.v192_oracle_bundle, "read_window", empty)
        else:
            scope = contextlib.ExitStack()
            scope.enter_context(patch.object(selector, "verify_oracle_sources", lambda *args: selector.FROZEN_ORACLE_SHA256S))
            scope.enter_context(patch.object(selector, "_load_module", lambda *args: SimpleNamespace(read_window=empty)))
        with scope:
            try:
                selector.run_frozen_v192_oracle(panel, "20260807")
            except selector.StoreError as error:
                assert "no A-share rows" in str(error)
            else:
                raise AssertionError("empty DataFrame reached the scoring path")


def main() -> None:
    install, inventory, candidate_dir = map(Path, sys.argv[1:])
    manifest = json.loads(inventory.read_bytes())
    for index, entry in enumerate(manifest):
        rel = entry["relative"]
        installed = install / rel
        candidate = candidate_dir / rel
        assert _digest(installed) == entry["before"] and _digest(candidate) == entry["after"]
        package = f"bound_selector_transport_{index}"
        _load(package, installed.parent / "__init__.py", package=True)
        selector = _load(f"{package}.v192_selector", candidate)
        with tempfile.TemporaryDirectory(prefix="v4-045-selector-") as root:
            verify_selector(selector, Path(root), "0" if entry["wire_bool"] == "0/1" else "false")
        print(f"PASS {rel}")


if __name__ == "__main__":
    main()
