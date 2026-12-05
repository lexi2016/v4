from datetime import date
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ops import v4_closed_book_reader as reader


def write_manifest(root, manifest):
    payload = json.dumps(manifest, sort_keys=True).encode()
    (root / "manifest.json").write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


@pytest.fixture
def release(tmp_path):
    root = tmp_path.resolve() / "fixture_release"
    root.mkdir()
    days = pa.array([reader.START, reader.END], type=pa.date32())
    prices = pa.table({"trade_date": days, "security_code": ["600519.SH", "000001.SZ"], "close": [202.52, 11.70]})
    files = {}
    for role in sorted(reader.ROLES):
        path = root / f"{role}.parquet"
        table = prices.select(["trade_date"]) if role == "calendar" else prices
        pq.write_table(table, path)
        data = path.read_bytes()
        files[role] = {"path": path.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                       "rows": len(table)}
    manifest = {
        "schema": "v4.closed_book_release.v1", "status": "ISSUED", "market": "A", "run_id": "TEST_ONLY",
        "request": {"start": "2015-01-05", "end": "2024-12-31"}, "files": files,
        "adjustment_pit_certified": True, "eligibility_pit_certified": True,
        "safety": {"RESEARCH_ONLY": True, "production_allowed": False, "orders_sent": False, "FIT": 0},
    }
    return root, manifest, write_manifest(root, manifest)


def read(root, pin, **kwargs):
    options = {"role": "raw_prices", "start": reader.START, "end": reader.END, **kwargs}
    return reader.read_release(root, pin, **options)


def test_release_reads_every_role_and_applies_request_projection(release):
    root, _, pin = release
    for role in reader.ROLES:
        assert read(root, pin, role=role)["trade_date"].to_pylist() == [reader.START, reader.END]
    assert read(root, pin, end=reader.START, security_codes=["600519.SH"], columns=["close"]).to_pylist() == [
        {"close": 202.52},
    ]
    assert read(root, pin, security_codes=[]).num_rows == 0


@pytest.mark.parametrize("case", ["bad_sha", "out_of_range", "wrong_market", "hold", "escape"])
def test_rejected_requests_open_no_payloads(release, monkeypatch, case):
    root, manifest, pin = release
    opened = []
    original = reader._open_regular

    def count(fd, name):
        opened.append(name)
        return original(fd, name)

    monkeypatch.setattr(reader, "_open_regular", count)
    request = {}
    if case == "bad_sha":
        pin = "0" * 64
    elif case == "out_of_range":
        request["end"] = date(2025, 1, 1)
    elif case == "wrong_market":
        request["market"] = "HK"
    elif case == "hold":
        manifest["status"] = "HOLD_NOT_ISSUED"
        pin = write_manifest(root, manifest)
    elif case == "escape":
        manifest["files"]["raw_prices"]["path"] = "../outside.parquet"
        pin = write_manifest(root, manifest)
    with pytest.raises(reader.ClosedBookError):
        read(root, pin, **request)
    assert set(opened) <= {"manifest.json"}


@pytest.mark.parametrize("kind", ["link", "hardlink", "tamper", "other_role_tamper"])
def test_payloads_reject_unsafe_files_before_decoding(release, monkeypatch, kind):
    root, _, pin = release
    path = root / ("daily_eligibility.parquet" if kind == "other_role_tamper" else "raw_prices.parquet")
    if kind in ("link", "hardlink"):
        outside = root.parent / "outside.parquet"
        path.rename(outside)
        if kind == "link":
            path.symlink_to(outside)
        else:
            os.link(outside, path)
    else:
        with path.open("r+b") as stream:
            stream.write(b"FAIL")

    def unexpectedly_decoded(*args):
        pytest.fail("payload was decoded before all payload bindings passed")

    monkeypatch.setattr(reader, "_decode", unexpectedly_decoded)
    with pytest.raises(reader.ClosedBookError):
        read(root, pin)


def test_symlinked_package_root_is_rejected(release):
    root, _, pin = release
    other = root.parent / "alias"
    other.symlink_to(root, target_is_directory=True)
    with pytest.raises(reader.ClosedBookError):
        read(other, pin)


def test_payload_date_outside_even_if_manifest_matches(release):
    root, manifest, _ = release
    file = root / "raw_prices.parquet"
    pq.write_table(pa.table({"trade_date": pa.array([date(2025, 1, 1)], type=pa.date32())}), file)
    data = file.read_bytes()
    manifest["files"]["raw_prices"].update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), rows=1)
    with pytest.raises(reader.ClosedBookError, match="Payload dates escape"):
        read(root, write_manifest(root, manifest))


def test_actual_hold_candidate_opens_no_payloads(monkeypatch):
    if not (manifest_path := os.environ.get("V4_CLOSED_BOOK_HOLD_MANIFEST")):
        pytest.skip("Requires the actual HOLD manifest under review")
    path = Path(manifest_path)
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    opened = []
    original = reader._open_regular

    def count(fd, name):
        opened.append(name)
        return original(fd, name)

    monkeypatch.setattr(reader, "_open_regular", count)
    with pytest.raises(reader.ClosedBookError, match="not a certified"):
        read(path.parent, pin)
    assert opened == ["manifest.json"]


def test_bse_reconciliation_keeps_exact_alias_and_isolates_conflicts():
    from ops.export_v4_closed_book_raw_candidate import SCHEMA
    from ops.reconcile_v4_closed_book_bse_candidate import reconcile_bse

    day = date(2023, 1, 5)
    old, new, unknown = "832469.BJ", "920469.BJ", "920002.BJ"

    def row(code, day, amount):
        return dict(trade_date=day, security_code=code, exchange="BJ", market="A",
                    open=12.1, high=13.0, low=12.0, close=13.0, amount_raw=amount, volume_raw=100)

    second = date(2023, 1, 6)
    table = pa.Table.from_pylist([
        row(old, day, 1280.0), row(new, day, 1280.0),
        row(old, second, 1275.0), row(new, second, 1270.0),
        row(new, date(2023, 1, 4), 1270.0), row(unknown, day, 1268.0),
    ], schema=SCHEMA)
    data, receipt, conflicts = reconcile_bse(table, {old: (old, day), new: (old, day)})
    assert data.to_pylist() == [row(old, day, 1280.0)]
    assert receipt["identical_alias_rows_removed"] == 1
    assert receipt["price_conflict_source_rows"] == 2
    assert receipt["unknown_source_identity_by_code"] == {unknown: 1}
    assert receipt["before_official_listing_by_code"] == {new: 1}
    assert [bar["amount_raw"] for bar in conflicts[0]["source_bars"]] == [1275.0, 1270.0]


def test_closed_book_runner_cannot_open_external_market_files(release):
    sandbox = Path("/usr/bin/sandbox-exec")
    if sys.platform != "darwin" or not sandbox.exists():
        pytest.skip("Requires a Mac with sandbox-exec")
    root, _, pin = release
    outside = root.parent / "future_outside.parquet"
    pq.write_table(pa.table({"trade_date": pa.array([date(2025, 1, 1)], type=pa.date32())}), outside)
    blocked = [outside]
    if active := os.environ.get("V4_CLOSED_BOOK_DENIED_SOURCE"):
        active = Path(active).resolve(strict=True)
        with active.open("rb"):
            blocked.append(active)

    exe = Path(sys.executable).resolve()
    source = Path(reader.__file__).resolve()
    runtime = [Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve(), Path("/System"), Path("/usr/lib")]
    quote = lambda path: json.dumps(str(path), ensure_ascii=False)
    profile = [
        "(version 1)", "(deny default)", "(allow sysctl-read)",
        "(allow file-read-metadata)",
        f"(allow process-exec (literal {quote(exe)}))",
        f"(allow file-read* (literal {quote(exe)}) (literal {quote(source)}))",
        *(f"(allow file-read* (subpath {quote(path)}))" for path in [*runtime, root]),
        *(f"(allow file-read-data (literal {quote(path)}))" for path in root.parents),
        '(allow file-read* (literal "/dev/null") (literal "/dev/urandom"))',
    ]
    program = """
import importlib.util, pathlib, sys
root, pin, module_path, *blocked = sys.argv[1:]
spec = importlib.util.spec_from_file_location("v4_closed_book_reader", module_path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
value = module.read_release(root, pin, role="raw_prices", start="2015-01-05", end="2024-12-31")
assert value.num_rows == 2
for path in blocked:
    try:
        pathlib.Path(path).open("rb").close()
    except PermissionError:
        continue
    raise AssertionError(f"Outside market payload was readable: {path}")
print(f"allowed_rows={value.num_rows} denied_external_opens={len(blocked)}")
"""
    result = subprocess.run(
        [str(sandbox), "-p", "\n".join(profile), str(exe), "-I", "-B", "-c", program,
         str(root), pin, str(source), *map(str, blocked)],
        cwd=root, text=True, capture_output=True, check=False, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"allowed_rows=2 denied_external_opens={len(blocked)}"
    print(result.stdout.strip())
