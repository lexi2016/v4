"""Bind signed IS inputs to the existing W2 rankings without opening mixed source files."""

import csv
from fractions import Fraction
import gzip
from hashlib import file_digest
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
W2 = ARCHIVE / "V4_W2_R10_FINAL_INTEGRATION_20261207"
LIVE_RECEIPT = ARCHIVE / "V4_W3_R05_PROP_QFQ_APPEND_AND_1208_UNHOLD/book_20261207/W3_R05_1207_BOOK_RECEIPT.json"


def digest(path):
    with Path(path).open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def load(path):
    return json.loads(Path(path).read_bytes())


def write(path, payload):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False)


def identify(path):
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": digest(path)}


def build():
    smoke = load(ROOT / "is/REUSED_TAPE_SMOKE_RECEIPT.json")
    proof = load(ROOT / "is/IS_SANDBOX_WITNESS_BOUND.json")
    assert smoke["status"] == proof["status"] == "PASS"
    assert smoke["effective_denominator_rate"] >= 0.80 and proof["IS_2022_plus_read_bytes"] == 0
    source_manifest = ROOT / "control/IS_INPUTS.json"
    manifest = load(source_manifest)
    policy_path = W2 / "W2_R10_POLICY_LOCK.json"
    policy_sha = digest(policy_path)
    assert policy_sha == load(LIVE_RECEIPT)["W2_policy_sha256"]
    policy = load(policy_path)
    assert policy["alpha"] == 0.50
    assert digest(W2 / "W2_R10_DEV_SOURCE_PINS.json") == policy["dev_source_pins_sha256"]
    for name in ("w2_inputs.py", "w2_book.py"):
        assert digest(W2 / name) == policy["code_sha256"][name]
    for name in ("b160_engine.py", "edge_rolling.py"):
        path, pin = next((p, h) for p, h in policy["source_code_sha256"].items() if Path(p).name == name)
        assert digest(path) == pin

    sys.path.insert(0, str(W2))
    import w2_inputs
    from w2_book import produce_intents

    project = w2_inputs._projection
    replacements = {w2_inputs.BASE: Path(manifest["quotes"]), w2_inputs.POOL: Path(manifest["pool"])}

    def pure_projection(path, columns, start, end):
        assert end <= w2_inputs.DATE_END_DEV
        return project(replacements.get(path.name, path), columns, start, end)

    def pure_calendar(end, count):
        route = pd.read_csv(manifest["calendar"], dtype={"trade_date": str})
        assert len(route) == count and route.trade_date.is_unique and route.trade_date.is_monotonic_increasing
        assert route.trade_date.iat[-1] == str(end)
        return (route.trade_date.to_numpy(dtype="datetime64[D]"),
                route.market_regime.str.removeprefix("R").to_numpy(dtype=np.int8),
                {**manifest["files"]["calendar"], "rows": count, "last": str(end), "physical_is_only": True})

    w2_inputs._projection = pure_projection
    w2_inputs._route_days = pure_calendar
    tape = w2_inputs.load_development()
    first = int(tape.days.searchsorted(np.datetime64("2008-01-01")))
    stop = len(tape.days)
    assert str(tape.days[-1]) == "2021-12-31"
    base_path = ROOT / "is/INCUMBENT_PURE_RANK_TOP5_IS.csv"
    intents_path = ROOT / "is/INCUMBENT_W2_INTENTS_IS.csv.gz"
    counts = {"B1-60": 0, "OLD28_R1": 0, "OLD28_UNGATED": 0, "V4_DUALCORE": 0}
    with base_path.open("x", newline="") as base_handle, gzip.open(intents_path, "xt", newline="") as intent_handle:
        base = csv.writer(base_handle)
        intents = csv.writer(intent_handle)
        base.writerow(("trade_date", "arm", "ts_code", "rank"))
        intents.writerow(("trade_date", "arm", "ts_code", "rank", "leg", "holding_sessions", "weight"))
        alpha = Fraction(str(policy["alpha"]))
        for d in range(first, stop):
            day = str(tape.days[d])
            b1_codes = tape.b1_edge[d][:5]
            pft_codes = tape.pft_ranked[d][:5]
            old28_r1 = pft_codes if tape.regimes[d] == 1 else pft_codes[:0]
            for arm, ids in [("B1-60", b1_codes), ("OLD28_R1", old28_r1), ("OLD28_UNGATED", pft_codes)]:
                for rank, code in enumerate(tape.codes[ids], start=1):
                    base.writerow((day, arm, str(code), rank))
                    counts[arm] += 1
            layers = produce_intents(tape, "V4_DUALCORE", alpha, d, d + 1)[d]
            for leg, picks in layers.items():
                for rank, stock_id in enumerate(picks.ids, start=1):
                    intents.writerow((day, "V4_DUALCORE", str(tape.codes[stock_id]), rank,
                                      leg, 10 if leg == "B1" else 5, float(picks.weight)))
                    counts["V4_DUALCORE"] += 1
    manifest["baselines"] = str(base_path)
    manifest["files"]["baselines"] = identify(base_path)
    manifest["incumbent"] = str(intents_path)
    manifest["files"]["incumbent"] = identify(intents_path)
    manifest["incumbent_policy"] = {"policy_sha256": policy_sha, "alpha": float(alpha), "policy": "W2_V4_DUALCORE"}
    write(ROOT / "is/IS_INPUTS_BOUND.json", manifest)
    write(ROOT / "is/INCUMBENT_IS_SOURCE_RECEIPT.json", {
        "status": "PASS", "scope": "IS", "records": counts, "W2_policy_sha256": policy_sha,
        "cutoff": str(tape.days[-1]), "open_mixed_files": 0, "fit_count": 0,
        "sources": tape.trace, "control_source_sha256": digest(Path(__file__)),
        "outputs": [identify(base_path), identify(intents_path)],
    })
    print("PASS incumbent IS sources", counts, flush=True)


if __name__ == "__main__":
    build()
