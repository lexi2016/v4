"""The side table cannot change the signed premarket candidate list."""
import json
from hashlib import sha256

import pytest

from ops.export_b1_frozen_rank_exclusions import export_exclusions


def digest(value):
    return sha256(value).hexdigest()


def raw(value):
    return json.dumps(value).encode()


def inputs(*, code="000002.SZ", name="二号", exclusion=True):
    freeze = "2026-12-10T02:05:33+08:00"
    signal, target = "2026-12-09", "2026-12-10"
    line1 = ("ts_code,stock_name,line_id,sub_strategy,score_or_rank,frozen_ts\n"
             f"000001.SZ,一号,LINE1_V4,B1-60,1,{freeze}\n"
             f"000003.SZ,三号,LINE1_V4,B1-60,3,{freeze}\n").encode()
    scores = ("ts_code,trade_date,edge_eligible,b160_entry_rank\n"
              f"000001.SZ,{signal},True,1.0\n{code},{signal},True,2.0\n"
              f"000003.SZ,{signal},True,3.0\n000004.SZ,{signal},True,4.0\n").encode()
    intent = raw({"RESEARCH_ONLY": True, "FIT": 0, "orders_sent": False, "production_allowed": False,
                  "buy_gate_updated": False, "signal_date": signal, "target_date": target,
                  "scored_file_sha256": {"B1": digest(scores)}, "picks": {"B1": {
                      "candidates": [{"ts_code": "000001.SZ", "rank": 1}, {"ts_code": "000003.SZ", "rank": 3}],
                      "slots": {"excluded_currently_held_in_score_order": ([code] if exclusion else []) + ["000004.SZ"]}
                  }}})
    receipt = raw({"target_trade_date": target, "max_trade_date": signal, "frozen_ts": freeze,
                   "intent_sha256": digest(intent),
                   "csv": {"bytes": len(line1), "sha256": digest(line1)}})
    names = raw({"trade_date": signal, "payload": {"schema": "v4.native_workbench_day.v1",
                 "observation_date": target, "security_names": {code: name}}})
    return [line1, receipt, intent, scores, names, digest(names)]


def test_export_preserves_exact_rank_and_lower_rank_exclusions_do_not_leak():
    source = inputs()
    content = export_exclusions(*source).decode().splitlines()
    assert len(content) == 2
    assert content[0].startswith("line_id,sub_strategy,signal_date,trade_date,entry_rank")
    assert content[1].startswith("LINE1_V4,B1-60,2026-12-09,2026-12-10,2,000002.SZ,二号,EXCLUDED_CURRENTLY_HELD")
    assert content[1].endswith(",".join([digest(source[0]), digest(source[2]), digest(source[3]), source[-1]]))


@pytest.mark.parametrize(("mutation", "match"), [
    ("unexplained", "UNEXPLAINED_RANK"),
    ("official_name_missing", "NAME_UNAVAILABLE"),
    ("wrong_bytes", "LINE1_SHA_MISMATCH"),
    ("wrong_name_sha", "NAME_AUTHORITY_SHA_MISMATCH"),
])
def test_reject_unverified_exclusion(mutation, match):
    source = inputs(exclusion=mutation != "unexplained",
                    name="" if mutation == "official_name_missing" else "二号")
    if mutation == "wrong_bytes":
        source[0] += b"\n"
    if mutation == "wrong_name_sha":
        source[-1] = "f" * 64
    with pytest.raises(ValueError, match=match):
        export_exclusions(*source)
