"""Strict gate replay only. Real input and three isolated negatives."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import sys

import pyarrow as pa
import pyarrow.parquet as pq

mode = sys.argv[1]
scratch = Path(sys.argv[2]).resolve(strict=True)
job = plistlib.loads((Path.home() / "Library/LaunchAgents/com.lexi.review-core.daily.plist").read_bytes())
startup = job["ProgramArguments"]
config = job["EnvironmentVariables"]
os.environ.update(config)
os.environ.update(PYTHONDONTWRITEBYTECODE="1", V4_RUNTIME_GRAPH_INBOX=str(scratch / "graph"), TMPDIR=str(scratch))
release_app = Path(startup[startup.index("--release-root") + 1]) / "app"
startup_pythonpath = [str(release_app), startup[startup.index("--shared-package-root") + 1]]
os.environ["PYTHONPATH"] = os.pathsep.join(startup_pythonpath)
sys.path[:0] = startup_pythonpath
os.chdir(job["WorkingDirectory"])
from review_core import macos_daily
from review_core.macos_daily import _verified_selector_reader

reader_path = Path(config["REVIEW_CORE_LOGICAL_SELECTOR_READER"])
reader = _verified_selector_reader(reader_path)
main_app = reader_path.parents[1]
sys.path.insert(0, str(main_app))
from ops.selector_pointer_contract import build_selector_pointer_contract, write_selector_pointer_contract_atomic

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")

if mode=='real':
    date='20261211'
    pointer=Path(startup[startup.index('--selector-pointer')+1])
    data_root=Path(startup[startup.index('--data-root')+1])
else:
    data_root = scratch / "data"
    data_root.mkdir()
    date = "20261214"
    target = "20261215"
    cutoff = "2026-12-14T17:30:00+08:00"
    generation = hashlib.sha256(b"V4-064 synthetic strict startup only").hexdigest()
    source = scratch / "fixture_input.json"
    dump(source, dict(synthetic=True, market="A", trade_date=int(date), ts_code="000001.SZ",
                      observed_at="2026-12-14T16:30:00+08:00", effective_date=int(date),
                      input=[10.0, 11.0], qfq=[10.0, 11.0]))
    owner = scratch / "candidate_receipt.json"
    anchor = scratch / "selector.parquet"
    block = scratch / "synthetic_A_block.parquet"
    pointer = scratch / "CURRENT_SELECTOR_READY_PANEL.txt"
    pq.write_table(pa.table(dict(ts_code=["000001.SZ"], trade_date=pa.array([int(date)], type=pa.int32()))), block)
    footer = dict(schema="a_share_qfq_panel_v1", asof_date=int(date), generation_id=generation,
                  generation_manifest_path=str(owner), logical_reader_sha256=digest(reader_path),
                  pit_certified=mode != "pit_safe_only", synthetic_fixture=True,
                  pit_source=dict(path=str(source), sha256=digest(source)), target_trade_date=target, cutoff=cutoff,
                  RESEARCH_ONLY=True, production_allowed=False, buy_gate_updated=False, orders_sent=False)
    schema = pq.read_schema(block).with_metadata({reader.META: json.dumps(footer).encode()})
    anchor.write_bytes(reader.anchor_bytes(schema, [reader.descriptor(block, symbols=["000001.SZ"])], rows=1))
    proof = dict(footer, status="READY", final_status="PASS_QFQ_FULL_HISTORY", selector=str(anchor),
                 candidate_sha256={"selector": digest(anchor)}, authority={"generation_id": generation})
    dump(owner, proof)
    dump(scratch / "stage_status.json", proof)
    side = build_selector_pointer_contract(selector_path=anchor, source_date=date, target_trade_date=target,
                                           cutoff=cutoff, generation=generation, producer="synthetic_test_only",
                                           source_manifest_path=owner, source_manifest_sha256=digest(owner))
    write_selector_pointer_contract_atomic(pointer, anchor, side)
    if mode=="future":
        sp=next(scratch.glob("CURRENT*json"))
        dump(sp,dict(json.loads(sp.read_bytes()),cutoff="2026-12-15T19:30:00+08:00",cutoff_at="2026-12-15T19:30:00+08:00"))
    if mode == "tampered_source_manifest":
        dump(owner, dict(proof, extra_after_promotion=True))

def controlled_downstream_scheduler(*args,**kwargs):
    raise RuntimeError("UNEXPECTED_ADMISSION")
macos_daily.scheduler.run_once = controlled_downstream_scheduler
args = startup[startup.index("--")+1:]
for flag, value in {"--data-root": data_root, "--selector-pointer": pointer,
                    "--receipt-root": scratch / "receipts", "--origin": "manual"}.items():
    args[args.index(flag) + 1] = str(value)
args.remove("--allow-network")
args.extend(("--date", date, "--release-root", startup[startup.index("--release-root") + 1],
             "--shared-package-root", startup[startup.index("--shared-package-root") + 1],
             "--working-directory", job["WorkingDirectory"], "--python-path", startup[startup.index("--python") + 1]))
raise SystemExit(macos_daily.main(args))
