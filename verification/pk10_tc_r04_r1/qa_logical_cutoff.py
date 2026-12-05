"""Exercise the pinned deployed logical reader with synthetic poisoned anchors."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

# Isolated Python omits the script directory from its search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from logical_cutoff import MODE, CutoffViolation, post_2024_rows, read_before_cutoff


OWNER_SHA256 = "b73cb6e3164b81a77620c431229f1e77184d8be18a82a2b598961a05b0637cb6"
EXPECTED_FILTERS = {
    "selector": [("trade_date", "<", "2025")],
    "backtest": [("trade_date", "<=", 20241231)],
}
COLUMNS = ("ts_code", "trade_date", "fixture_value")
CONSUMER_LAYERS = ("feature", "label", "engine", "selection", "referee", "stat")
POISON = 999


def _load_owner(path):
    source = path.read_bytes()
    actual_sha = hashlib.sha256(source).hexdigest()
    if actual_sha != OWNER_SHA256:
        raise ValueError(f"Unexpected deployed owner SHA-256 {actual_sha}")
    owner = ModuleType("research_panel_logical")
    owner.__file__ = str(path)
    exec(compile(source, str(path), "exec"), owner.__dict__)
    return owner


def _write_fixture(owner, root, role, date_blocks, date_type):
    schema = pa.schema(
        [
            ("ts_code", pa.string()),
            ("trade_date", date_type),
            ("fixture_value", pa.int32()),
        ]
    )
    blocks = []
    for index, dates in enumerate(date_blocks, start=1):
        symbol = f"{index:06d}.SZ"
        member = root / f"{role}_member_{index}.parquet"
        fixture = pa.Table.from_arrays(
            [[symbol] * len(dates), dates, [10, 20, POISON]],
            schema=schema,
        )
        pq.write_table(fixture, member)
        blocks.append(owner.descriptor(member, symbols=[symbol]))

    anchor = root / f"{role}.parquet"
    anchor.write_bytes(
        owner.anchor_bytes(schema, blocks, rows=sum(map(len, date_blocks)))
    )
    return anchor


def _reject_invalid_dates(role, raw):
    if role == "selector":
        bad_dates = (None, "2024/12/31", "2024-02-30", "20240230")
    else:
        bad_dates = (None, 2024123, 20240230)
    date_index = raw.schema.get_field_index("trade_date")
    date_field = raw.schema.field(date_index)
    for value in bad_dates:
        one = raw.slice(0, 1).set_column(
            date_index, date_field, pa.array([value], type=date_field.type)
        )

        def invalid_reader(source, *, columns, filters):
            return one

        try:
            read_before_cutoff(invalid_reader, "synthetic", role=role, columns=COLUMNS)
        except CutoffViolation:
            continue
        raise AssertionError(f"{role}: guard accepted invalid trade_date {value!r}")
    return len(bad_dates)


def _verify_role(owner, root, role, date_blocks, date_type):
    anchor = _write_fixture(owner, root, role, date_blocks, date_type)
    assert isinstance(owner.parquet.ParquetFile(anchor), owner.LogicalFile)
    raw = owner.parquet.read_table(anchor, columns=list(COLUMNS))
    assert raw.num_rows == sum(map(len, date_blocks))
    raw_post_count = post_2024_rows(raw, role)
    raw_poison_count = pc.sum(pc.equal(raw["fixture_value"], POISON)).as_py()
    assert raw_post_count == raw_poison_count == len(date_blocks)

    requested_filters = []

    def owner_reader(source, *, columns, filters):
        requested_filters.append(filters)
        return owner.parquet.read_table(source, columns=columns, filters=filters)

    def leaky_reader(source, *, columns, filters):
        return raw

    def run_pipeline(reader, taps):
        table = read_before_cutoff(reader, anchor, role=role, columns=COLUMNS)
        for layer in ("reader_outbound", *CONSUMER_LAYERS):
            taps[layer] = post_2024_rows(table, role)
            assert taps[layer] == 0, (role, layer, taps[layer])
            assert pc.sum(pc.equal(table["fixture_value"], POISON)).as_py() == 0
        return table

    taps = {}
    filtered = run_pipeline(owner_reader, taps)
    assert requested_filters == [EXPECTED_FILTERS[role]]
    expected_dates = sorted(day for dates in date_blocks for day in dates[:2])
    filtered_dates = sorted(filtered["trade_date"].to_pylist())
    assert filtered_dates == expected_dates
    cutoff_days = {dates[1] for dates in date_blocks}
    cutoff_count = sum(day in cutoff_days for day in filtered_dates)
    assert cutoff_count == len(date_blocks)

    leaked_taps = {}
    try:
        run_pipeline(leaky_reader, leaked_taps)
    except CutoffViolation as error:
        assert str(error) == f"{role}: post_2024_rows={raw_post_count}"
    else:
        raise AssertionError(f"{role}: guard accepted a leaky reader")
    assert not leaked_taps

    return {
        "date_type": str(date_type),
        "reader_filter": requested_filters[0],
        "read_via_logical_file": True,
        "raw_fixture_rows": raw.num_rows,
        "raw_fixture_sentinel_rows": raw_poison_count,
        "raw_fixture_post_2024_rows": raw_post_count,
        "cutoff_day_rows": cutoff_count,
        "outbound_rows": filtered.num_rows,
        "post_2024_rows": taps,
        "leaky_reader_rejected": True,
        "leaky_reader_consumer_calls": len(leaked_taps),
        "invalid_date_rejections": _reject_invalid_dates(role, raw),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-module", required=True, type=Path)
    parser.add_argument("--scratch-dir", required=True, type=Path)
    args = parser.parse_args()
    run_root = Path(__file__).resolve().parents[3]
    scratch = args.scratch_dir.resolve(strict=True)
    if run_root not in scratch.parents or not scratch.is_dir():
        parser.error("--scratch-dir must be an existing subdirectory of this ACT-125-R1 run")

    owner = _load_owner(args.owner_module)
    with TemporaryDirectory(prefix="step4_", dir=scratch) as fixture_dir:
        root = Path(fixture_dir)
        results = {
            "selector": _verify_role(
                owner,
                root,
                "selector",
                [
                    ["20241230", "20241231", "20250102"],
                    ["2024-12-30", "2024-12-31", "2025-01-02"],
                ],
                pa.string(),
            ),
            "backtest": _verify_role(
                owner, root, "backtest", [[20241230, 20241231, 20250102]], pa.int32()
            ),
        }
    result = {
        "mode": MODE,
        "evidence": "SYNTHETIC_LOGICAL_READER_AND_CONSUMER_TAPS",
        "owner_module_sha256": OWNER_SHA256,
        "roles": results,
    }
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
