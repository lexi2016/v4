"""Freeze exact IS bytes and verified implementation before admitting OOS."""
from datetime import datetime
from hashlib import file_digest,sha256
import math
import json
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parent
E=ROOT/"evidence"
LOCK=E/"W4_TOP200_STAGE1_LOCK.json"
DATA=("RESID_MOM_DECILES_IS_OOS.csv","GROUP_PK_SCORECARD_IS_OOS.csv","INCREMENTAL_VS_B1_OLD28.csv")
OUTER="SH_SZ_FULL_A_SIGNED_20Y"

def read(path):
    return json.loads(path.read_bytes())

def digest(path):
    with path.open("rb") as f:
        return file_digest(f,"sha256").hexdigest()

def main():
    if not __debug__:
        raise RuntimeError("W4_CUSTODY_REQUIRES_ASSERTIONS_ENABLED")
    assert not LOCK.exists() and not (ROOT/"input_oos/inputs.json").exists()
    stage=read(E/"W4_STAGE1_RESULTS.json")
    required={"RESEARCH_ONLY":True,"FIT":0,"orders_sent":False,"production_allowed":False,
              "buy_gate_updated":False,"8873_18874_access":0}
    if stage.get("safety") != required:
        raise ValueError("W4_STAGE1_SAFETY_RECEIPT_MISMATCH")
    assert stage["status"]=="IS_STAGE1_COMPLETE_OOS_NOT_OPENED"
    assert stage["2022_plus_read_bytes"]==0 and stage["oos_manifest_opened"] is False
    assert set(stage["resid_decision"])=={OUTER,"COMMON_POOL_SIGNED_20Y"}
    decision=stage["resid_decision"][OUTER]["official_resid_variant"]
    assert decision in ("A","B")
    assert all(x["official_resid_variant"]==decision for x in stage["resid_decision"].values())
    assert stage["is_sessions"]==3407 and stage["is_end"]=="2021-12-31"
    assert read(E/"universe_scope_approval.json")["user_approved"] is True
    assert stage["universe"]["bj_excluded_from_20y_history"] and stage["universe"]["bj_in_breadth_only"]
    assert read(E/"W4_TWO_UNIVERSE_SMOKE_WITNESS.json")["status"]=="PASS"
    assert read(E/"W4_IS_SMOKE_RECEIPT.json")["status"]=="PASS"
    assert read(E/"W4_INDEPENDENT_REVIEW.json")["status"]=="PASS"
    profile=read(E/"stage1_sandbox_witness.json")
    assert len(profile["blocked_open_attempts"])>=6
    assert profile["actual_post_2021_bytes_read"]==profile["post_2021_footer_bytes_read"]==0
    assert profile["profile_sha256"]==digest(ROOT/profile["profile"])
    test_log=(E/"offline_tests.log").read_text()
    assert "\nOK\n" in test_log
    sources=sorted((ROOT/"research").glob("*.py"))
    assert (ROOT/"research/run_w4_stage2.py").is_file()
    review=read(E/"W4_INDEPENDENT_REVIEW.json")
    assert set(review["code_sha256"])=={
        "research/run_w4.py","research/w4_core.py","research/test_w4_core.py","research/run_w4_stage2.py"}
    for relative,pin in review["code_sha256"].items():
        assert digest(ROOT/relative)==pin,relative
    launch={line.split()[1]:line.split()[0] for line in (E/"approved_sources.sha256").read_text().splitlines()}
    executed={key:launch[key] for key in ("research/run_w4.py","research/w4_core.py","research/test_w4_core.py")}
    assert all(digest(ROOT/key)==pin for key,pin in executed.items())
    scope=read(E/"W4_MARKET_SCOPE_WITNESS.json")
    assert scope["pure_is_distinct_symbols_by_exchange"]["BJ"]==0
    assert scope["signed_original_distinct_codes_by_exchange"]["BJ"]==0
    assert scope["signed_original_breadth_codes_by_exchange"]["BJ"]>0
    groups=("G1_TREND_BASE","G2_TREND_RESID_LIQ","G3_UNDERWATER_RESID_LIQ","G4_STAGE_MATRIX")
    primary=[row for row in stage["group_pk_scorecard"]
             if row["group"] in groups and row["regime"]=="ALL" and row["top_k"]==5
             and row["universe"]==OUTER and row["target"]=="BUYABLE_CLOSE_H3"]
    assert {row["group"] for row in primary}==set(groups) and len(primary)==len(groups)
    def group_key(row):
        metrics=(row.get("topk_lift"),row.get("H5_NET_60BP_MEAN"),row.get("H10_NET_60BP_MEAN"))
        return tuple(v if isinstance(v,(int,float)) and math.isfinite(v) else -math.inf for v in metrics)
    lead=max(primary,key=group_key)
    body={
      "task":"V4-W4-PICK-TOP200-DATA-01","status":"FROZEN_IS_ONLY",
      "frozen_at":datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
      "stage1_cutoff":"2021-12-31","IS_2022_plus_quote_bytes":0,"IS_2022_plus_parquet_footer_bytes":0,
      "IS_2022_plus_read_bytes":0,"FIT":0,"official_resid_variant":decision,
      "is_group_leader":lead["group"],
      "is_group_leader_metrics": {k:lead.get(k) for k in ("topk_lift","H5_NET_60BP_MEAN","H10_NET_60BP_MEAN")},
      "resid_decision":stage["resid_decision"],"universe":stage["universe"],
      "bj_excluded_from_20y_history":True,"bj_in_breadth_only":True,
      "is_result_sha256":digest(E/"W4_STAGE1_RESULTS.json"),
      "is_csv_sha256":{name:digest(E/name) for name in DATA},
      "code_sha256":{str(f.relative_to(ROOT)):digest(f) for f in sources},
      "executed_is_code_sha256":executed,
      "market_scope_witness":scope,
      "stage1_launch_source_hashes_sha256":digest(E/"approved_sources.sha256"),
      "controller_code_sha256":{name:digest(ROOT/name) for name in ("prepare_inputs.py","seal_stage1.py")},
      "stage1_input_sha256":stage["input_is_file_sha256"],
      "stage1_input_manifest_sha256":digest(ROOT/"input_is/inputs.json"),
      "smoke_sha256":digest(E/"W4_IS_SMOKE_RECEIPT.json"),
      "dual_pool_smoke_sha256":digest(E/"W4_TWO_UNIVERSE_SMOKE_WITNESS.json"),
      "independent_review_sha256":digest(E/"W4_INDEPENDENT_REVIEW.json"),
      "offline_tests_sha256":digest(E/"offline_tests.log"),
      "physical_isolation":profile,
      "method":stage["method"],
      "rule_interpretations":{
         "signal_axis":"Trading session D close, valid stock OHLCV only; ascending ts_code tie break.",
         "buyable_targets_exit":"D+2/D+3 close; entry D+1 open.",
         "performance_horizon":"Buy D+1 open, sell D+H+1 close; H1 is D+2. Exits beyond own stage are IMMATURE_TAIL.",
         "historical_terms":"Daily quote proxy; historical price bands, actual auction fill, and PIT ST coverage unconfirmed.",
         "risk_modes":"R1 versus R2–R5, plus all dates.",
         "outcome_denominators":"Top-K selected counts and daily precision/Lift use observable outcomes for the target; unknown predictions are not counted as misses. Aggregate unobserved pick counts are unavailable. The local H3 daily Top5 file retains picked counts.",
         "p_value_interpretation":"Exploratory HAC20 paired check. ALL uses trading-calendar slots. Regime rows use the ordered sessions retained by that regime, not full-calendar lags between those sessions.",
         "factor_layer":"RESID A 60d >=45; B t-59..t-5 >=40; same intercept over sample residual SD.",
         "official_selection":"IS outer H3-proxy decile Spearman, then D10-D1 hit gap, then D10 H5 60bp, A exact tie.",
         "common_pool_standalone_factor_winner_is_diagnostic":True,
         "group_comparison_primary":"IS outer H3-buyable Top-5 all-regime Lift, then 60bp H5 and H10 mean; ascending group name on exact tie. OOS reports the same metrics descriptively for all frozen groups.",
         "topk_group_ranking":"Official RESID descending, ts_code ascending, same score in every group.",
         "oos_mode":"REVEALED_DEV_OOT_2022_2026",
         "cost_bps_round_trip":[60,40],
      },
      "immature_tail_days":{"BUYABLE_CLOSE_H2":2,"BUYABLE_CLOSE_H3":3,"NOMINAL_H1":1,"NOMINAL_H2":2,
                            "NOMINAL_H3":3,"H1":2,"H3":4,"H5":6,"H10":11,"H20":21},
      "safety":{**stage["safety"],"B2_runs":0,"pit_certified":False},
    }
    body["lock_sha256"]=sha256(json.dumps(body,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    with LOCK.open("x",encoding="utf-8") as f:
        json.dump(body,f,ensure_ascii=False,indent=2)
        f.write("\n")
    print(json.dumps({"factor":decision,"lock_file_sha256":digest(LOCK),"canonical_body_sha256":body["lock_sha256"]}))

if __name__=="__main__":
    main()
