import os
from pathlib import Path
import sys

work = Path(__file__).resolve().parent
app = Path(sys.argv[1])
sys.path[:0] = [str(app), str(work)]
import infrastructure
import stage_center._live_collectors_parts
import stage_center._runner_parts
for mod, path in (
    (infrastructure, "infrastructure"),
    (stage_center._live_collectors_parts, "stage_center/_live_collectors_parts"),
    (stage_center._runner_parts, "stage_center/_runner_parts"),
):
    mod.__path__ = [str(work.parent / sys.argv[3] / path), *mod.__path__]
import pytest
raise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", "--basetemp", sys.argv[2],
                              str(work / "test_a_auction_final.py")]))
