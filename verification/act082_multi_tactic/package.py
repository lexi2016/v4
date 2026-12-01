"""Prepare the five dispatch deliverables from the verified lane outputs only."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import json
import sys

from inputs import ACT081, GUARDS, file_sha, save
from reports import executive
from rules import NAMES

SUMMARY="ACT082_TACTIC_SUMMARY_TABLE.json"
MATRIX="ACT082_3X3_PERCENTILE_MATRIX.json"
TODAY="ACT082_TODAY_20261130_SCAN.json"
QA="ACT082_QA_AND_CAUSAL_RECEIPT.json"
REPORT="ACT082_EXECUTIVE_REPORT.md"
PACK="ACT082_MULTI_TACTIC_PERCENTILE_BACKTEST_PACK_20261130.zip"


def validation(summary,matrix,today,receipt):
    horizons={"2","5","10","20"}
    years={str(y) for y in range(2019,2024)}
    if not (set(summary["strategies"])==set(matrix["cells"])==set(NAMES) and
            matrix["matrix_cell_count"]==396 and receipt["denominator_failures"]==0 and
            receipt["independent_qa"]["mismatches"]==0 and receipt["independent_qa"]["date_count"]>=25):
        raise ValueError("scope or QA missing")
    for code,cells in matrix["cells"].items():
        if set(cells)!=horizons:
            raise ValueError("missing strategy horizon")
        for h,grid in cells.items():
            if len(grid)!=9:
                raise ValueError("3x3 results incomplete")
            all_stats=summary["strategies"][code]["horizons"][h]["all_BASE50M"]
            missing=summary["strategies"][code]["horizons"][h]["rank_unavailable_diagnostic"]
            for m in ("valid_trigger_count","win_trade_count","loss_trade_count","flat_trade_count","valid_non_event_count"):
                if sum(x[m] for x in grid.values())+missing[m]!=all_stats[m]:
                    raise ValueError("rank-known plus unknown rollup did not reconcile")
            for row in [all_stats,missing,*grid.values()]:
                if (set(row["annual"])!=years or row["win_trade_count"]+row["loss_trade_count"]+row["flat_trade_count"]!=row["valid_trigger_count"]
                        or sum(x["trigger_count"] for x in row["annual"].values())!=row["valid_trigger_count"]):
                    raise ValueError("annually decomposed quantity count failed")
                c=row["counts"]
                if (c["BASE_50M"]!=c["unknown_event_status"]+c["confirmed_event_candidates"]+c["confirmed_non_event_candidates"]
                        or sum(c["event_outcome_causes"].values())!=c["confirmed_event_candidates"]
                        or sum(c["control_outcome_causes"].values())!=c["confirmed_non_event_candidates"]):
                    raise ValueError("partition closure failed")
    if today["asof_date"]!=20261130 or today.get("today_historical_forward_outcomes_computed")!=0:
        raise ValueError("close lane dates or guards are not valid")
    if today["status"]=="PARTIAL_CURRENT_OBSERVATION":
        candidate_union=set().union(*map(set,today["top5_by_tactic"].values()))
        if (len(candidate_union)!=today["top5_union_symbols"] or candidate_union!=set(today["candidates"])
                or today["source"]["out_of_window_market_rows_returned"]!=0
                or any(len(v)>5 for v in today["top5_by_tactic"].values())
                or today["by_tactic"][NAMES[5]]["status"]!="NOT_EVALUABLE"
                or today["by_tactic"][NAMES[5]]["raw_hits_before_V01"] is not None):
            raise ValueError("current shortlist or missing coverage disclosure failed")
        for pick in today["candidates"].values():
            x=pick["recent_60_daily_OHLCV_W_Y_J"]
            if (len(x)>60 or len(x)==0 or x[-1]["date"]!=20261130 or x[0]["date"]<today["first_allowed_trade_date"]
                    or pick["individual_750_rank"] is not None or pick["weekly_wy_relation"]!="UNKNOWN"):
                raise ValueError("admitted top-candidate chart/redline QA failed")
    elif today["status"]!="CANNOT_CONFIRM_BOUNDED_CLOSE_COVERAGE" or today.get("qualified_unique_symbols") is not None:
        raise ValueError("missing close data must carry typed null values")


def main(run):
    previous=run.parent/"ACT081_IS_OUTCOME_20261130.Ho1ibiXR"/"ACT081_IS_OUTCOME_EVALUATION_PACK_20261130.zip"
    if file_sha(previous)!=ACT081:
        raise ValueError("locked ACT081 comparator changed")
    with ZipFile(previous) as z:
        reference=json.loads(z.read("ACT081_PRIMARY_HYPOTHESES_RESULTS.json"))["H1"]
    read=lambda n:json.loads((run/n).read_bytes())
    summary,matrix,today,receipt=(read(n) for n in (SUMMARY,MATRIX,TODAY,"HISTORICAL_QA_CHECKPOINT.json"))
    raw=summary["strategies"]["T01_B1_RAW"]["horizons"]["5"]["all_BASE50M"]
    if not (abs(raw["absolute_net_mean"]-reference["absolute_net_mean"])<2e-12
            and abs(raw["same_day_excess_net_mean"]-reference["matched_increment_mean"])<2e-12):
        raise ValueError("raw B1 should exactly reconcile with ACT081 H1 T+5")
    validation(summary,matrix,today,receipt)
    receipt.update({
        "status":"PASS_HISTORICAL_WITH_TYPED_CURRENT_COVERAGE",
        "ACT081_T01_T5_reference_match":True,
        "current_lane":{k:today.get(k) for k in ("status","asof_date","source","execution","limitations",
                        "qualified_unique_symbols","top5_union_symbols","today_historical_forward_outcomes_computed")},
        "frozen_formula_operations":read("HISTORICAL_PREREGISTRATION.json")["formula_operationalizations"],
        "source_code_sha256":{p.name:file_sha(p) for p in sorted(Path(__file__).resolve().parent.glob("*.py"))},
        "run_preregistration_sha256":{name:file_sha(run/name) for name in ("HISTORICAL_PREREGISTRATION.json","B_IMPLEMENTATION_FREEZE.json","CLOSE_IMPLEMENTATION_FREEZE.json") if (run/name).exists()},
        "package_validation":{"strategy_count":11,"horizon_count":4,"cross_cells_validated":396,"rank_unavailable_separate":True,
                              "year_set_validation":True,"cohort_rollup_validation":True,"single_trade_count_validation":True},
        "governance":GUARDS,
    })
    save(run/QA,receipt)
    with (run/REPORT).open("x",encoding="utf-8") as f:
        f.write(executive(summary,today,receipt))
    expected={n:(run/n).read_bytes() for n in (SUMMARY,MATRIX,TODAY,QA,REPORT)}
    path=run/PACK
    with ZipFile(path,"x") as z:
        for n,data in expected.items():
            entry=ZipInfo(n,(2026,11,30,0,0,0))
            entry.compress_type=ZIP_DEFLATED
            z.writestr(entry,data,compresslevel=9)
    with ZipFile(path) as z:
        if z.testzip() or set(z.namelist())!=set(expected) or any(z.read(n)!=v for n,v in expected.items()) or path.stat().st_size>9_000_000:
            raise ValueError("package size or identity gate failed")
    result={"path":str(path),"bytes":path.stat().st_size,"sha256":file_sha(path),"deliverable_members":5,
            "size_limit":9_000_000,"member_sha256":{n:sha256(v).hexdigest() for n,v in expected.items()},
            "close_qualified_unique":today.get("qualified_unique_symbols"),"close_top5_union":today.get("top5_union_symbols"),
            "close_status":today["status"],"historical_QA_mismatches":receipt["independent_qa"]["mismatches"]}
    save(run/"LOCAL_ZIP_RECEIPT.json",result)
    print(json.dumps({k:v for k,v in result.items() if k!="member_sha256"},ensure_ascii=False),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
