"""Verify the ACT-086 sources and freeze the original mechanical contract without market access."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

TASK = "ACT086_FROZEN_CONTRACT_EXECUTION_STRESS_AND_FORWARD_PAPER_V1"
FLAGS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
             buy_gate_updated=False, orders_sent=False)
BASELINE = "7d389a9de6e002870d5161169f03d7b9c80eac9c"
PINS = {
    "ACT078": ("ACT078_STEP1B_20261129/full", "ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip",
               "1r41vMaIJQKZaZMS4jC0vkanpJbdTyIlc", "46c0c012694d847d734adbe924a87317d987f4d0098830b7d506c3b4b7a01966", None),
    "ACT082": ("ACT082_MULTI_TACTIC_20261130.e3BUPBcT", "ACT082_MULTI_TACTIC_PERCENTILE_BACKTEST_PACK_20261130.zip",
               "1xomECVhD3YXKf6ozJZ3RvRjXeyk6x9ns", "b4df0a7d755262000f10a71d015f986a1d9c8bee766354b0784091cc0767d368", 234106),
    "ACT083": ("ACT083_GOLDEN_PORTFOLIO_20261201.ZYdBOoer", "ACT083_GOLDEN_PORTFOLIO_BACKTEST_AND_RADAR_PACK_20261201.zip",
               "1MipE5mEXpm2Qmjvpw5Pyni9uXwufCdeW", "974d9acf54bd20df5a62a744bddb37ae722ecdf3de9c11d6db79d8e09061d404", 615457),
    "ACT083B": ("ACT083B_DAILY_RADAR_KLINE_20261201.3IZFDnTF", "ACT083B_DAILY_RADAR_WITH_KLINE.json",
                "1gTxhK-R88v7NmV5jaC0kj3NVJj6yohcc", "b15fbcfe05c5af1d09d3e2e24aabc34bda59326f18aa82bbe08931b53b2c1485", 116673),
    "ACT084": ("ACT084_REFINED_MODE_ACCOUNT_20261201.S3kE26jJ", "ACT084_REFINED_MODE_ACCOUNT_BACKTEST_PACK_20261201.zip",
               "1eMwqXXENPSjiUTjVEbVH9Sfq321RdIhV", "501a62215546c26ae85a13f1f828172ffb8ad163f15dceb9b14e027b6e4afbc6", 330830),
}
KB_ROOT = Path("/Users/lexi/Desktop/学习/Z哥方法论")
KB = {
    "user_supplied_full_text": ("llm_wiki/sources/ten_charts/user-provided/完美B1图形_全文_逐页.txt", [19, 21, 22, 24, 25, 26, 28]),
    "secondary_yellow": ("upstream/zettaranc-knowledge_4512a341cdff/wiki/zettaranc/concepts/01-体系总览/七层应对.md", [5]),
    "secondary_B2": ("upstream/zettaranc-knowledge_4512a341cdff/wiki/zettaranc/concepts/03-买卖信号/B2战法.md", [6, 7, 15, 24]),
    "secondary_pit": ("upstream/zettaranc-knowledge_4512a341cdff/wiki/zettaranc/concepts/04-战法策略/坑口战法.md", [5, 16]),
    "secondary_2026_04_15_transcribed_yellow_anchor": ("references/zknowledge_materials_drive_20261030/content/offline/9fbd4678b46f3231.html", []),
}
SSE_CALENDAR = "https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20251222_10802510.shtml"
SZSE_CALENDAR = "https://www.szse.cn/disclosure/notice/general/t20251222_618087.html"
TACTICS = ["T06_B3_TREND_RELAY", "T03_SUPER_B1", "T01_B1_RAW", "T04_B2_CONFIRM", "T09_PIT_FILL", "T07A_VIOLENT_K_GT"]
CELLS = {
    "LOW/LOW": [TACTICS[3], TACTICS[5]],
    "LOW/MID": [TACTICS[2], TACTICS[3]],
    "LOW/HIGH": [TACTICS[4]],
    "MID/LOW": [TACTICS[1], TACTICS[2], TACTICS[3]],
    "MID/MID": [TACTICS[0]],
    "MID/HIGH": [TACTICS[0], TACTICS[1]],
}
TACTIC_TEXT = {
    TACTICS[0]: "D W>Y, completed weekly W>Y, MA20>MA60, prior 20 traded bars include C>max(prior 20 traded H), abs(C/W-1)<=0.03, VR5<=0.90, pct>=-1.5, positive W",
    TACTICS[1]: "D W>Y, prior 10 traded bars include C<W and VR5>=1.3, D VR5<=0.85, C>=0.98*Y, J<=0",
    TACTICS[2]: "BBI>W>Y and J<=13 with all values finite",
    TACTICS[3]: "D pct>=4, V>1.25*mean(previous 4 traded V), J<70, W>Y, upper shadow<=0.35, min(finite preceding 3 traded J excluding D)<13. STRICT additionally requires J<55",
    TACTICS[4]: "prior 25 traded bars include earlier H then later L with 1-L/H>=0.15, previous C<=max(previous W,Y), D C>max(W,Y), C>O, pct>=3.5, VR5>=1.3 and finite J<=85",
    TACTICS[5]: "D C>O, VR5>=2, pct>=5, upper shadow<=0.30, body>=0.55, daily W>Y",
}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


def file_pin(path, digest=None, size=None):
    actual = sha(path)
    actual_size = path.stat().st_size
    if (digest and actual != digest) or (size is not None and actual_size != size):
        raise ValueError(f"Source identity mismatch: {path.name}")
    return {"sha256": actual, "bytes": actual_size}


def source_path(artifacts, name):
    directory, artifact, *_ = PINS[name]
    return artifacts / directory / artifact


def upstream(artifacts, task):
    with ZipFile(source_path(artifacts, task)) as archive:
        return json.loads(archive.read(f"{task}_QA_AND_CAUSAL_RECEIPT.json"))


def main(artifacts, output, repo):
    pins = {}
    for task, (_, _, file_id, digest, size) in PINS.items():
        path = source_path(artifacts, task)
        pins[task] = {"file_id": file_id, "name": path.name, **file_pin(path, digest, size)}
    radar = read(source_path(artifacts, "ACT083B"))
    if radar["D"] != 20261130 or radar["outcome_calculations"] != 0:
        raise ValueError("Exposure sample is outside the frozen feature-only branch")
    exposure = {
        "guards": FLAGS,
        "upstream": pins,
        "direct_dispatch": {"file_id": "1LfpxfyEXyL-JgyCOIoCXI8TxHiqYqtXWLNLawYaFcAw",
                            "revision_id": read(output / "DISPATCH_AND_REDTEAM.json")["dispatch_revision"]},
        "secondary_submitter": {"file_id": "18mzws8FPA2tDdKGZZM5oPI7w4Sh3JLp76FAaGgcnXPY",
                                "type": "ACT085 submission request", "redteam_original_reply": "CANNOT_CONFIRM"},
        "kb_sources": {label: {"relative_path": path, "lines": lines, **file_pin(KB_ROOT / path)}
                       for label, (path, lines) in KB.items()},
        "history": [
            {"task": "ACT082", "history": "396 IS cells observed and used to choose"},
            {"task": "ACT083", "history": "6 strategies and 11 selected cells, golden portfolio and current radar exposed"},
            {"task": "ACT083B", "history": "2026-11-30 cross-section and eleven chart exhibits human reviewed"},
            {"task": "ACT084", "history": "nine 2019-2023 account scenarios exposed; both A-mode selections known"},
        ],
        "branches": {
            "historical_evaluation": {"from": 20190101, "through": 20231231, "historical_2024plus_reads": 0,
                                      "historical_2024plus_probes": 0, "historical_2024plus_outcomes": 0},
            "feature_warmup": {"from": radar["window"]["first_market_date"], "through": radar["D"],
                               "source_pins": radar["pins"], "outcome_calculations": radar["outcome_calculations"]},
            "human_exposure": {"signal_date": radar["D"], "charts": radar["all_golden_hit_count"],
                               "selection_outcomes": "ACT085 submission records CORE 5 and STRICT 3"},
            "forward": "New signals and outcomes only after signed full-session start; no 11/30 or exposed Dec backfill."
        },
        "semantic_gaps": {
            "T01": "RAW_B1 differs from the user-supplied complete perfect B1 structure. No new B1 filters.",
            "T04": "J<55 is the conservative frozen arm; prior-three min(J)<13 does not prove a B1 build-up wave.",
            "T09": "W/Y 重站代理，坑口结构待核",
            "EXIT_2": "Two closes below Y is an engineering proxy. The secondary direct text 452主题交易的三层防火墙 attributes the 2026-04-15 stream and uses the first Y break candle low as the anchor, then a later close below that low. Original broadcast audio/video CANNOT_CONFIRM.",
            "R2": "Exact market thresholds 0.349120 and 0.554590. Opening total account NAV / 10 is a sizing target.",
        }
    }
    write(output / "ACT086_PROVENANCE_EXPOSURE_AND_GAPS.json", exposure)

    old = artifacts / PINS["ACT084"][0]
    qa = {task: upstream(artifacts, task) for task in ("ACT082", "ACT083", "ACT084")}
    definitions = {
        "act082_multi_tactic": qa["ACT082"]["source_code_sha256"],
        "act083_golden_portfolio": qa["ACT083"]["source_code_sha256"],
        "act084_refined_account": qa["ACT084"]["installed_code_sha256"],
    }
    code = {}
    for lane, listing in definitions.items():
        for name, digest in listing.items():
            path = Path("verification") / lane / name
            code[str(path)] = file_pin(repo / path, digest)["sha256"]
    related = ["act081_is_outcome/bound.py", "act081_is_outcome/stage_a.py",
               "act083_golden_portfolio/RADAR_REUSE_PINS.json"]
    extras = {"verification/" + rel: sha(repo / "verification" / rel) for rel in related}
    act083_run = artifacts / PINS["ACT083"][0]
    deps_path = repo / "verification/act083_golden_portfolio/RADAR_REUSE_PINS.json"
    if sha(deps_path) != qa["ACT083"]["dependency_pins_sha256"]:
        raise ValueError("ACT083 dependency manifest mismatched original QA")
    frozen_qa = qa["ACT084"]
    frozen = {name: file_pin(old / name, expected) for name, expected in frozen_qa["freeze"].items()}
    method = read(old / "METHOD_FREEZE.json")
    y = read(old / "Y_IMPLEMENTATION_FREEZE.json")
    x = read(old / "X_FREEZE.json")
    if (not all(frozen_qa["installed_code_sha256"].get(n) == h for n, h in (method["X_code"] | y["Y_code"]).items())
            or y["method_sha"] != frozen["METHOD_FREEZE.json"]["sha256"]
            or y["x_sha"] != x["manifest"] or x != frozen_qa["stage_a"]):
        raise ValueError("ACT084 original QA and X/Y lock chain disagree")
    frozen["FROZEN_SIGNAL_INPUTS.zip"] = file_pin(old / "FROZEN_SIGNAL_INPUTS.zip", x["manifest"], x["frozen_bytes"])
    stage_b = frozen_qa["stage_b"]
    frozen["OFFICIAL_BOOKS_CHECKPOINT.json.gz"] = {
        "expected_SHA256_from_original_published_QA": stage_b["checkpoint_sha256"],
        "expected_bytes_from_original_published_QA": stage_b["checkpoint_bytes"],
    }
    additional_data = {
        "ACT082_STAGE_A": file_pin(artifacts / PINS["ACT082"][0] / "STAGE_A_FEATURES.zip", method["pinned_inputs"]["ACT082FeatureSHA"]),
        "ACT083_STAGE_A": file_pin(act083_run / "STAGE_A_FEATURES.zip", method["pinned_inputs"]["ACT083FeatureSHA"]),
    }
    contract = {
        "task": TASK, "version": 1, "guards": FLAGS,
        "base_commit": BASELINE,
        "forward_arm_exit": {"MODE_A_CORE": "EXIT_1_T10", "MODE_A_STRICT_B2": "EXIT_1_T10"},
        "historical_only": ["EXIT_2_T10", "EXIT_2_T20", "EXIT_1_T20", "EXIT_3_R4_T10", "MODE_B_FULL_GOLDEN"],
        "guards_history": {"last_date": 20231231, "raw_market_reads_this_task": 0, "historical_runner_invocations": 0},
        "reference_input_artifacts": pins, "upstream_tapes": additional_data, "ACT084_method_pins": method["pinned_inputs"],
        "ACT084_freeze_files": frozen, "original_QA_verified_source_sha256": code,
        "forward_additional_baseline_source_sha256": extras,
        "features": {
            "universes": "SH/SZ A-share main + ChiNext, STAR (688/689.SH) removed in A arms. No HK/BJ.",
            "liquidity": {"min_inclusive_cny": 50000000, "max_exclusive_cny": 200000000,
                          "amount20_basis": "raw turnover arithmetic mean for 20 consecutive exchange sessions with finite positive raw amount and valid traded bars"},
            "prices": "Historical causal adjusted native TDX prefix including effective GBBQ actions. Forward feature source V4 canonical A QFQ_ASOF, QFQ_EVENT_VOLUME, RAW_TURNOVER with owner identity and exact D-bound window.",
            "W": "EMA10 applied twice to close, first eligible price seed",
            "Y": "average of SMA14, SMA28, SMA57, SMA114 of close",
            "weekly": "Same W/Y applied to fully completed market-week closes, >=114 bars. No still-forming week. Canonical radar bounds its computation at trailing 800 exchange sessions and records that identity.",
            "J": "9 traded bars RSV; K=D=50 initially, iterated 2/3 prior plus 1/3 input; J=3K-2D. Rank uses same D price basis.",
            "BBI": "mean of close SMA3, SMA6, SMA12 and SMA24",
            "individual_bucket": {"midrank_formula": "(n_lower + n_equal/2) / 750, last 750 traded causal adjusted closes inclusive of D",
                                  "LOW": "p < 1/3", "MID": "1/3 <= p < 2/3", "HIGH": "p >= 2/3"},
            "breadth": {"market": "all MA60-evaluable SH/SZ A rows before BASE50 or sector filters; C>MA60",
                        "LOW": "x < 0.349120", "MID": "0.349120 <= x < 0.554590", "HIGH": "x >= 0.554590",
                        "low_cut": 0.349120, "high_cut": 0.554590,
                        "comparability": "ACT084 historical Step1B breadth vs current owner canonical breadth; record source and denominator"},
            "derived": "pct=100*(C/previous traded C-1), VR5=V/mean(V trailing 5 incl D), wick/body divided by H-L and 0 for zero-range candles",
            "UNKNOWN": "Retain typed uncertainty. Unknown breadth/rank/W-Y or V01 blocks admission when needed. Any known hits survive unrelated unknown tags. Non-finite J removes only gated T09/T04 tags. Missing required amount blocks admission. Missing raw execution evidence records UNKNOWN."
        },
        "R1": "Daily W>Y strictly, equality known fail.",
        "R2": method["signals"]["R2"],
        "R3": "V01 veto iff position in trailing-60 traded range >=0.75 and VR5>=2 and (C<O or upper wick>=0.45). Zero range or unavailable required fields is UNKNOWN.",
        "tactics": TACTIC_TEXT, "T09_display": "W/Y 重站代理，坑口结构待核", "cells": CELLS,
        "same_day_same_code": "Preserve all confirmed surviving tags, highest priority is primary.",
        "priority": TACTICS, "tie_break": "Ascending adjusted (H-L)/C then ascending exchange-qualified code after tag pruning",
        "initial_cash_CNY": 1000000, "slots": 10, "original_execution": method["signals"],
        "time_and_price": {
            "day": "Exchange session ordinal. D+1 refers to the immediately following exchange session.",
            "open": "Eligible due open exits sorted by code executed first. Then mark survivors to same-session valid adjusted open or prior carrying mark. Freeze common opening NAV /10 target. Buy D-close shortlist in order with cash cap and fees. This uses same-auction realized prices, see feasibility report.",
            "close": "Settle due close orders and EXIT_1_T10 at close of signal D+10. A new R2 decision uses only D-close HIGH and moves survivors to D+1 open. Mark observable adjusted close or carry prior mark. Determine next shortlist from D-close slots and holdings.",
            "limitations": "Completed-day one-price direction checks may depend on H/L through day end. Fractional adjusted economic units, no broker execution, no certified orderbook allocation, no T+0 recycling.",
            "archived_exit_2": "S1 (VR5>=2 and [C<O, or >=0.75 in 60-day price range and upper wick>=0.45]) or two consecutive valid closes below daily Y; S1 takes precedence. Missing breaks yellow streak. Dynamic earliest D+1 open, otherwise D+10 close, with R2 overriding surviving holdings."
        },
        "known_implementation_differences": [
            "The old ACT083 golden radar is not the ACT084 refined screener. It does not apply 200m cap or STAR/J masking and uses amount, slope and VR5 ahead of shape. ACT086 uses ACT084 mask/priorities.",
            "Legacy book derives size using actual adjusted execution-session opens after accounting for same-open sales; any order-before-auction same-match physical size is unverified.",
            "Legacy fills use an ex-post full daily one-price check and fractional adjusted units. Raw prices are attached as observations, not as executable quantities.",
            "At historical account boundary unresolved held positions retain last in-domain mark. No fabricated fills."
        ],
        "calendar_sources": [SSE_CALENDAR, SZSE_CALENDAR],
        "forward_first_twenty_signal_sessions": "ENGINEERING_COMPLETENESS_ONLY",
        "forward_frozen_implementation": "Bound by separate ACT086_FORWARD_FREEZE.json, which commits this exact contract SHA and the recorder plus baseline dependency SHA values.",
    }
    if sum(map(len, CELLS.values())) != 11:
        raise ValueError("Frozen cell cardinality changed")
    write(output / "ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json", contract)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    main(args.artifacts, args.output, args.repo)
