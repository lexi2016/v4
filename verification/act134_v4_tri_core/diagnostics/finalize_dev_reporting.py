"""Deterministically add source-coverage labels to corrected Stage 1 reporting."""
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deliverables import CURVES, FREEZE, RECEIPT, REPORT, SCORES, STAGE2_STARTED, SUMMARY
from inputs import digest, projected, read_json, save_json, sources


def verify_keys():
    pin = sources(mandatory_only=True)["pool"]
    proof = {}
    original = iter(projected("common_pool_validation", pin, ["trade_date", "ts_code"], 1, proof))
    target = pq.ParquetFile(SCORES, pre_buffer=False)
    needed = ["trade_date", "ts_code", "raw_score", "rank_in_pool", "top5_flag", "model_tag"]
    assert target.schema.names == needed and target.schema_arrow.metadata[b"coverage"] == b"STAGE1_DEVELOPMENT_ONLY"
    expected = next(original)
    offset = matched = scored = top5 = 0
    for batch in target.iter_batches(use_threads=False):
        got = batch.to_pandas(date_as_object=False)
        finish = 0
        while finish < len(got):
            n = min(len(expected) - offset, len(got) - finish)
            assert n > 0
            a, b = got.iloc[finish:finish+n], expected.iloc[offset:offset+n]
            assert np.array_equal(a.trade_date.to_numpy(), b.trade_date.to_numpy())
            assert np.array_equal(a.ts_code.to_numpy(), b.ts_code.to_numpy())
            offset += n
            finish += n
            matched += n
            if offset == len(expected):
                expected = next(original, None)
                offset = 0
        flagged = got.top5_flag
        valid = got.raw_score.notna()
        assert np.array_equal(valid, got.rank_in_pool.notna())
        assert np.array_equal(flagged, valid & got.rank_in_pool.le(5))
        assert not valid[got.trade_date.ge(pd.Timestamp("2021-12-20"))].any()
        assert not valid[got.model_tag.str.contains("OUT_OF_ROUTE|DISABLED|PURGED")].any()
        scored += int(valid.sum())
        top5 += int(flagged.sum())
    assert expected is None and offset == 0
    assert matched == 8_349_221
    assert proof["common_pool_validation"]["post_2021_rows_read"] == 0
    return {"common_pool_keys_exact_order_verified": matched, "scored_rows": scored, "top5_flags": top5,
            "validated_schema": needed, "purge_score_violations": 0,
            "post_2021_rows_read_in_validation": 0}


def coverage(frame, is_curves=False):
    if is_curves:
        dated = pd.to_datetime(frame.trade_date, errors="raise")
        needs = frame.track.isin(["B1", "PFT"]) & dated.lt(pd.Timestamp("2008-01-02"))
    else:
        names = frame.track.fillna("")
        uses = names.str.startswith(("B1", "PFT", "OLD28"))
        with_comparison = frame.get("comparison_track", pd.Series("", index=frame.index)).fillna("")
        uses |= with_comparison.isin(["B1", "PFT"])
        tag = frame.window.fillna("").str.split("-").str[0]
        needs = uses & (tag.isin(["2006", "2007"]) | frame.scope.eq("CORRELATION_MATRIX"))
    frame["score_coverage_note"] = np.where(needs, "2006_2007_NO_ARCHIVED_B1_OR_OLD28_SCORE_CASH_DIAGNOSTIC", "")
    return frame


def main():
    if STAGE2_STARTED.exists():
        raise RuntimeError("This reporting supplement is development-only")
    freeze = read_json(FREEZE)
    assert not freeze["frozen_dictionary"]["admitted_tracks"]
    verification = verify_keys()
    for path in (SUMMARY, CURVES):
        frame = coverage(pd.read_csv(path, low_memory=False), path == CURVES)
        tmp = path.with_suffix(".tmp")
        frame.to_csv(tmp, index=False, float_format="%.10g")
        if tmp.stat().st_size >= 30_000_000:
            raise RuntimeError("Reporting output exceeds 30 MB")
        tmp.replace(path)
    report = REPORT.read_text(encoding="utf-8")
    if "2006–2007 年源评分覆盖" not in report:
        report += (
            "\n## 开发段实际覆盖\n\n"
            "B1 和 OLD28 的归档评分从 2008-01-02 起覆盖。2006–2007 年源评分覆盖缺失，"
            "曲线中的该段现金仅用于展示统一日历。OLD28 在 2008–2016 年使用冻结历史归档，"
            "2017 年起使用 PFT FINAL MAIN 的冻结评价分数。\n\n"
            "战法评分覆盖 2006-01-04 至 2021-12-31 的 8,349,221 个有序共同池键，"
            "只有合法信号日且通过选股门槛的键有分数与排名。R6 和 R7 在业主批准的冻结五状态表中没有来源。"
            "Stage 2 启动次数为 0。\n"
        )
        REPORT.write_text(report, encoding="utf-8")
    receipt = read_json(RECEIPT)
    receipt["scope"] = {"stage": "STAGE1_DEVELOPMENT_ONLY", "common_pool_start": "2006-01-04",
                        "common_pool_end": "2021-12-31", "b1_old28_score_start": "2008-01-02",
                        "stage2": "NOT_RUN_NO_ADMITTED_TRACKS"}
    receipt["tactical_score_validation"] = verification
    for name in receipt["files"]:
        path = RECEIPT.parent / name
        receipt["files"][name] = {"bytes": path.stat().st_size, "sha256": digest(path)}
    save_json(RECEIPT, receipt)
    print("PASS score exact key order, schema, nullable rank, purge, score coverage and refreshed delivery hashes",
          verification, flush=True)


if __name__ == "__main__":
    main()
