"""Run the canonical Stage7 CPU bridge with exact close and market-date controls."""
from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


DAY = "20261210"
STAGE = "STAGE_1445_1500"


def scenario(root, case):
    from ops.stage7_shared_store_bridge import publish_stage7_from_raw_run
    from stage_center.raw_store import publish_raw_artifact
    from stage_center.raw_store import RawStoreError

    count = 295 if case == "partial" else 298
    clock = "14:59:00" if case in {"partial", "missing-close"} else "15:00:00"
    source_date = "20261209" if case == "wrong-day" else DAY
    source_day = f"{source_date[:4]}-{source_date[4:6]}-{source_date[6:]}"
    rows = [{"batch_index": i, "code": f"SZ.{i:06d}", "name": "Synthetic",
             "update_time": f"{source_day} {clock}", "last_price": 10,
             "open_price": 10, "high_price": 11, "low_price": 9,
             "prev_close_price": "", "turnover": 125, "volume": 12,
             "bid_price": "", "ask_price": "", "bid_vol": "", "ask_vol": "",
             "window_start": f"{source_day} 14:46:00", "window_end": f"{source_day} {clock}",
             "bar_count": 14 if clock == "14:59:00" else 15,
             "temporal_cutoff_safe": True}
            for i in range(1, count + 1)]
    original = publish_raw_artifact(root / "raw", trade_date=source_date, stage_id=STAGE, market="A_SHARE",
        source_id="pytdx_hq", source_status="PARTIAL_WITH_ROWS" if case == "partial" else "READY",
        rows=rows, requested_rows=298, missing_symbols=("SZ.000296", "SZ.000297", "SZ.000298") if case == "partial" else (),
        cannot_confirm=("INCOMPLETE_TERMINAL_MINUTE",) if case == "partial" else (),
        window="14:45-15:00", cutoff_at="15:00:00")
    package = Path(os.environ["V4_STAGE_SCHEDULER_APP"]) / "upstreams/v3_shared_data"

    def publish():
        return publish_stage7_from_raw_run(root / "shared", root / "raw", DAY, original, shared_package_root=package)

    if case == "complete":
        result = publish()
        assert result["status"] == result["raw_status"] == "READY"
        assert result["raw_requested_rows"] == result["row_count"] == 298
        assert result["raw_manifest_sha256"] == original["manifest_sha256"]
        raw = Path(result["artifact_path"]).read_bytes().decode("utf-8-sig")
        carried = list(csv.DictReader(io.StringIO(raw)))
        assert len(carried) == 298
        assert {(row["trade_date"], row["bar_time"]) for row in carried} == {(DAY, "15:00:00")}
        provenance = json.loads(Path(result["manifest_path"]).read_bytes())["provenance"]
        assert (provenance["upstream_status"], provenance["upstream_requested_rows"]) == ("READY", "298")
    elif case == "partial":
        result = publish()
        assert (result["reason"], result["row_count"], result["raw_requested_rows"]) == (
            "STAGE7_UPSTREAM_COVERAGE_PARTIAL", 295, 298)
    else:
        reason = "TERMINAL_MINUTE" if case == "missing-close" else r"No such file|run trio incomplete"
        with pytest.raises((ValueError, OSError, RawStoreError), match=reason):
            publish()
    if case != "complete":
        assert not (root / "shared/latest.json").exists()


@pytest.mark.parametrize("case", ["complete", "partial", "missing-close", "wrong-day"])
def test_stage7_close_exact(case, tmp_path):
    app = os.environ.get("V4_STAGE_SCHEDULER_APP")
    if not app:
        pytest.skip("requires a sealed Stage scheduler application to replay")
    command = [sys.executable, "-B", str(Path(__file__).resolve()), str(tmp_path), case]
    env = dict(os.environ, PYTHONPATH=str(Path(app).resolve(strict=True)), PYTHONDONTWRITEBYTECODE="1")
    run = subprocess.run(command, check=False, capture_output=True, text=True, env=env, timeout=50)
    assert run.returncode == 0, run.stderr


if __name__ == "__main__":
    scenario(Path(sys.argv[1]), sys.argv[2])
