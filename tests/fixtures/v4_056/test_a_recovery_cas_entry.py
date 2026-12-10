"""Run the actual scheduler CLI with and without an explicit recovery binding."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

import pytest


OVERLAYS = Path(__file__).resolve().parents[3] / "ops/release_overlays/v4_056"


@pytest.mark.parametrize("with_predecessor", [True, False])
def test_actual_scheduler_cli_requires_exact_recovery_ref_and_keeps_natural_path(tmp_path, with_predecessor):
    app = os.environ.get("V4_V056_RECOVERY_BASE_APP")
    if not app:
        pytest.skip("requires a sealed original Main scheduler application")
    import pyarrow as pa
    import pyarrow.parquet as pq

    work = tmp_path.resolve()
    home = work / "home"
    v4 = home / "Library/Application Support/com.lexi.v4.local"
    v35 = home / "Library/Application Support/com.lexi.v35.local/state"
    data = v4 / "state/data"
    producer = v35 / "receipts"
    root = v35 / "formula_runs"
    pair_root = v35 / "managed"
    date = (datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(days=1)).strftime("%Y%m%d")
    generation, rec_id = "d" * 64, "b" * 32
    recovery_dir = producer / "qfq_recovery" / date / rec_id
    manifest = v4 / "candidates/sealed/startup-manifest.json"
    dig = lambda raw: hashlib.sha256(raw).hexdigest()
    def write(path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload))
        return ref(path)
    def ref(path):
        return {"path": str(path), "sha256": dig(path.read_bytes())}

    release = write(manifest, {"release_id": "sealed"})
    failure = write(producer / f"a-{date}.json", {"status": "FAILED", "lane": "A", "target_date": date})
    coverage = {"raw_accepted": 3, "raw_quarantined": 1, "factor_excluded": 1, "dated_rows": 2}
    role_data, pointers, outputs = {}, {}, {}
    for role in ("selector", "backtest"):
        target = v35 / f"{role}.parquet"
        schema = pa.schema([("ts_code", pa.string()), ("trade_date", pa.int64())],
            metadata={b"a_share_qfq_contract_v1": json.dumps({"generation_id": generation}).encode()})
        pq.write_table(pa.Table.from_arrays([pa.array(["000001.SZ", "000002.SZ"]),
                                           pa.array([int(date)] * 2)], schema=schema), target)
        role_data[role], outputs[role] = ref(target), str(target)
        pointer = v35 / f"{role}.txt"
        pointer.write_text(str(target) + "\n")
        pointers[role] = ref(pointer)
    input_sha = "f" * 64
    staged = {"generation_id": generation, "status": "CANDIDATE_READY", "target_date": int(date),
        "input_sha256": input_sha, "candidates": outputs, "counts": {role: {"target_date_symbols": 2} for role in role_data},
        "daily_symbol_coverage": {"raw_accepted_count": 3, "raw_quarantined_target_codes": ["x"],
                                  "factor_excluded_target_codes": ["w"], "accepted_target_codes": ["a", "b"]}}
    run = root / ("qfq_" + generation[:20])
    artifacts = {key: write(run / name, staged)
                 for key, name in (("stage", "stage_status.json"), ("candidate", "candidate_receipt.json"))}
    pair_body = {"schema": "v4.immutable_pair.v1",
                 "identity": {"generation_id": generation, "asof_date": int(date), "input_sha256": input_sha},
                 "roles": role_data}
    pair_id = dig(json.dumps(pair_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    pair = write(pair_root / "generations" / (pair_id + ".json"), {**pair_body, "id": pair_id}) | {"id": pair_id}
    write(pair_root / "current.json", {"current": pair})
    prepared = write(recovery_dir / "prepared.json", {"schema": "v4.a_qfq_recovery_transaction.v1",
        "generation_id": generation, "intent_sha256": "e" * 64, "artifacts": artifacts})
    receipt_path = recovery_dir / "receipt.json"
    receipt = write(receipt_path, {
        "schema": "v4.a_qfq_recovery_receipt.v1", "target_date": date, "status": "PARTIAL_WITH_ROWS",
        "authority_status": "REBUILD_REQUIRED", "origin": "RECOVERY", "generation_id": generation,
        "recovery_id": rec_id, "release_id": "sealed", "release_manifest_sha256": release["sha256"],
        "available_at": f"{date[:4]}-{date[4:6]}-{date[6:]}T21:30:05+08:00", "coverage": coverage,
        "intent_sha256": "e" * 64, "transaction": prepared, "artifacts": artifacts, "pointers": pointers,
        "pair": pair, "original_failed_receipt": failure, "RESEARCH_ONLY": True, "fit_count": 0,
        "production_allowed": False, "buy_gate_updated": False, "orders_sent": False, "pit_certified": False,
        "natural_execution_verified": False, "provider_invoked": False, "production_switch": "NO_GO",
        "NO_PARAMETER_TUNING": True, "futu_history_calls": 0,
    })
    # Apply the exact overlay to a disposable entry. The module's normal data,
    # receipt and pointer validators and its commit_lane CAS remain unchanged.
    cli = work / "publish_research_panel_runtime_receipt.py"
    cli.write_bytes((Path(app) / "ops" / cli.name).read_bytes())
    subprocess.run(["/usr/bin/patch", "--batch", str(cli), str(OVERLAYS / "main_a_recovery_cas.patch")],
                   capture_output=True, text=True, check=True)
    shim = """import importlib.util, runpy, sys
from pathlib import Path
r = Path(sys.argv.pop(1))
entry = sys.argv.pop(1)
for tag in ('a_recovery','a_recovery_publish','a_recovery_cas'):
    name = 'ops.a_qfq_' + tag.removeprefix('a_')
    spec = importlib.util.spec_from_file_location(name, r / (tag + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
runpy.run_path(entry, run_name='__main__')"""
    env = dict(os.environ, HOME=str(home), PYTHONPATH=str(app), V4_RELEASE_ID="sealed",
        V4_RELEASE_MANIFEST_PATH=str(manifest), V4_RELEASE_MANIFEST_SHA256=release["sha256"],
        V4_RESEARCH_PANEL_A_RETURN_ROOT=str(root), V4_STORAGE_PAIR_ROOT=str(pair_root),
        V4_STORAGE_PAIR_DATA_ROOT=str(v35))
    argv = [sys.executable, "-B", "-c", shim, str(OVERLAYS), str(cli), "--date", date, "--data-root", str(data),
            "--producer-receipt-root", str(producer), "--selector-pointer", pointers["selector"]["path"],
            "--backtest-pointer", pointers["backtest"]["path"]]
    def call(*args):
        return subprocess.run([*argv, *args], cwd=app, env=env, text=True, capture_output=True, timeout=15)

    normal = call()
    assert normal.returncode == 2, normal.stderr
    statuses = json.loads(normal.stdout)
    assert statuses["lanes"]["A"]["status"] == "CANNOT_CONFIRM"
    prior = statuses["lanes"]["A"]["canonical_sha256"]
    predecessor = ("--supersedes-sha256", prior) if with_predecessor else ()
    if not with_predecessor:
        Path(statuses["paths"]["A"]).unlink()
    hk_before = Path(statuses["paths"]["HK"]).read_bytes()

    common = ("--a-recovery-receipt", str(receipt_path), "--a-recovery-sha256")
    stale = call(*common, "c" * 64, *predecessor)
    assert stale.returncode == 2 and "A_RECOVERY_INPUT_SHA_MISMATCH" in stale.stdout
    pair_path, current_path = Path(pair["path"]), pair_root / "current.json"
    original = {path: path.read_bytes() for path in (pair_path, current_path, receipt_path)}
    wrong = {**pair_body, "id": pair_id,
             "identity": {**pair_body["identity"], "input_sha256": "1" * 64}}
    bad_pair = write(pair_path, wrong) | {"id": pair_id}
    write(current_path, {"current": bad_pair})
    bad_receipt = write(receipt_path, {**json.loads(original[receipt_path]), "pair": bad_pair})
    rejected = call(*common, bad_receipt["sha256"], *predecessor)
    assert rejected.returncode == 2 and "A_DAILY_PAIR_CURRENT_BINDING_CONFLICT" in rejected.stdout
    for path, raw in original.items():
        path.write_bytes(raw)
    good = call(*common, receipt["sha256"], *predecessor)
    assert good.returncode == 0, (good.stdout, good.stderr)
    node = json.loads(good.stdout)["lanes"]["A"]
    assert (node["origin"], node["status"], node["row_count"], node["publication_status"]) == ("RECOVERY", "PARTIAL", 2, "PUBLISHED")
    assert node["pit_certified"] is False
    again = call(*common, receipt["sha256"], *predecessor)
    assert again.returncode == 0 and json.loads(again.stdout)["lanes"]["A"]["publication_status"] == "NOOP"
    assert ref(Path(failure["path"])) == failure
    assert Path(statuses["paths"]["HK"]).read_bytes() == hk_before
