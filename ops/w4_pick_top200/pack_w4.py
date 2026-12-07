"""Build and validate the W4 light bundle after review and custody checks."""
from hashlib import file_digest
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT=Path(__file__).resolve().parent
OUT=ROOT/"deliverables"
ARCHIVE=ROOT/"V4_W4_PICK_TOP200_DATA_01_20261208.zip"
MANDATORY=("W4_TOP200_STAGE1_LOCK.json","W4_TOP200_REPORT_20261208.md",
           "RESID_MOM_DECILES_IS_OOS.csv","GROUP_PK_SCORECARD_IS_OOS.csv",
           "INCREMENTAL_VS_B1_OLD28.csv","UNIT_TESTS_AND_SMOKE_RECEIPT.json",
           "TEMP_CLEANUP_RECEIPT.json")
MAX_BYTES=8_500_000

def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()

def identity(path):
    return {"bytes":path.stat().st_size,"sha256":sha(path)}

def write_json(path,obj):
    with path.open("x",encoding="utf-8") as stream:
        json.dump(obj,stream,indent=2,ensure_ascii=False)
        stream.write("\n")

def main():
    entries={name:OUT/name for name in MANDATORY}
    proof_names=["DISPATCH_SOURCE_EXTRACT.md","stage1_sandbox_witness.json","stage1.sb",
                 "universe_scope_approval.json","W4_RUN_CONTRACT.json","W4_TWO_UNIVERSE_SMOKE_WITNESS.json",
                  "W4_IS_SMOKE_RECEIPT.json","offline_tests.log","W4_INDEPENDENT_REVIEW.json","W4_OOS_SINGLE_PASS_RECEIPT.json",
                 "W4_MARKET_SCOPE_WITNESS.json","W4_RUNTIME_RECONCILIATION.json",
                  "INCREMENTAL_VS_B1_OLD28_IS_DAILY_RECEIPT.json","INCREMENTAL_VS_B1_OLD28_IS_COMMON_DAILY_RECEIPT.json",
                 "W4_OOS_B_DECILE_APPEND_RECEIPT.json","W4_INDEPENDENT_RUNTIME_REVIEW.json"]
    entries.update({f"audit/{name}":ROOT/"evidence"/name for name in proof_names})
    sources=ROOT/"evidence/W4_SOURCE_SYNC_RECEIPT.json"
    if sources.is_file():
        entries["audit/"+sources.name]=sources
    for p in sorted((ROOT/"research").glob("*")):
        if p.suffix in (".py",".txt"):
            entries["repro/research/"+p.name]=p
    for name in ("prepare_inputs.py","seal_stage1.py","finish_w4.py","pack_w4.py","validate_w4_runtime.py"):
        entries["repro/"+name]=ROOT/name
    entries["repro/evidence/check_outer_smoke.py"]=ROOT/"evidence/check_outer_smoke.py"
    entries["repro/evidence/reconcile_is_common_daily.py"]=ROOT/"evidence/reconcile_is_common_daily.py"
    entries["repro/evidence/export_w4_oos_b_deciles.py"]=ROOT/"evidence/export_w4_oos_b_deciles.py"
    sums={name:identity(path) for name,path in entries.items()}
    manifest=OUT/"CHECKSUMS_SHA256.json"
    write_json(manifest,{"hash":"SHA-256","members":sums,
                     "scope":"Every member except CHECKSUMS_SHA256.json. ZIP SHA-256 is recorded outside."})
    entries[manifest.name]=manifest
    assert not ARCHIVE.exists()
    with ZipFile(ARCHIVE,"x",compression=ZIP_DEFLATED,compresslevel=9) as z:
        for name,path in entries.items():
            z.write(path,name)
    size=ARCHIVE.stat().st_size
    assert size<=MAX_BYTES,(size,MAX_BYTES)
    with ZipFile(ARCHIVE) as z:
        assert z.testzip() is None and set(z.namelist())==set(entries)
        for name in entries:
            with z.open(name) as stream:
                assert file_digest(stream,"sha256").hexdigest()==sha(entries[name])
    info={"status":"PASS","file":ARCHIVE.name,"bytes":size,"sha256":sha(ARCHIVE),
          "members":len(entries),"local_zip_readback":True}
    write_json(ROOT/"evidence/W4_PACKAGE_RECEIPT.json",info)
    print(json.dumps(info))

if __name__=="__main__":
    main()
