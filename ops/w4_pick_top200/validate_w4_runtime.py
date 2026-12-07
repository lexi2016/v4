"""Read-only running-result reconciliation before packaging W4."""
from datetime import datetime
from hashlib import file_digest
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
E=ROOT/"evidence"

def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()

def load(name):
    return json.loads((E/name).read_bytes())

def reconcile_daily(daily_path, aggregate, expected_sessions):
    daily=pd.read_csv(E/daily_path)
    assert not daily.duplicated(["universe","trade_date","group","baseline","top_k"]).any()
    assert daily.trade_date.nunique()==expected_sessions
    assert (daily.intersection<=daily[["left_selected","right_selected"]].min(axis=1)).all()
    assert (daily.union==daily.left_selected+daily.right_selected-daily.intersection).all()
    assert np.allclose(daily.jaccard,np.where(daily.union>0,daily.intersection/daily.union,np.nan),equal_nan=True)
    tail=sorted(daily.trade_date.unique())[-21:]
    assert daily.loc[daily.trade_date.isin(tail),"delta_h20_60bp"].isna().all()
    valid_values=0
    reconciled_rows=0
    for (view,group,baseline,top_k),part in daily.groupby(["universe","group","baseline","top_k"]):
        for state, select in (("ALL",part),("R1",part[part.regime.eq("R1")]),
                              ("NORMAL_R2_R5",part[part.regime.isin(("R2","R3","R4","R5"))])):
            mask=(aggregate.universe==view)&(aggregate.group==group)&(aggregate.baseline==baseline)
            observed=aggregate.loc[mask & (aggregate.regime==state) & (aggregate.top_k==top_k)]
            assert len(observed)==1,(view,group,baseline,state)
            row=observed.iloc[0]
            reconciled_rows+=1
            union=select.loc[select.union>0]
            assert row.paired_days==len(union)
            assert row.overlap_count==int(union.intersection.sum())
            assert row.union_count==int(union.union.sum())
            assert row.group_only_top200_hits==int(select.right_only_hits.sum())
            assert row.baseline_only_top200_hits==int(select.left_only_hits.sum())
            assert math.isclose(row.mean_jaccard_on_union_days,union.jaccard.mean(),rel_tol=1e-11,abs_tol=1e-12) or (
                pd.isna(row.mean_jaccard_on_union_days) and pd.isna(union.jaccard.mean()))
            for c in select.columns:
                if c.startswith("delta_h"):
                    mapped=c.replace("delta_h","net_increment_h")
                    assert pd.isna(row[mapped]) and row[mapped+"_n"]==0, (view,group,baseline,mapped)
                    values=select[c].dropna()
                    if len(values):
                        mean=math.fsum(values)/len(values)
                        assert math.isclose(mean,values.mean(),rel_tol=1e-11,abs_tol=1e-12)
                        aggregate.loc[row.name,mapped]=mean
                        aggregate.loc[row.name,mapped+"_n"]=len(values)
                        valid_values+=1
    return {"rows":len(daily),"sessions":expected_sessions,"universes":sorted(daily.universe.unique()),
            "reconciled_rows":reconciled_rows,"nonempty_net_increment_cells":valid_values,
            "bytes":(E/daily_path).stat().st_size,"sha256":sha(E/daily_path)}

def main():
    original="INCREMENTAL_VS_B1_OLD28.csv"
    is_detail="INCREMENTAL_VS_B1_OLD28_IS_DAILY.csv"
    is_common_detail="INCREMENTAL_VS_B1_OLD28_IS_COMMON_DAILY.csv"
    oos_original="INCREMENTAL_VS_B1_OLD28_OOS.csv"
    oos_detail="INCREMENTAL_VS_B1_OLD28_OOS_DAILY.csv"
    lock=load("W4_TOP200_STAGE1_LOCK.json")
    is_run=load("W4_STAGE1_RESULTS.json")
    oos=load("W4_OOS_SINGLE_PASS_RECEIPT.json")
    is_daily=load("INCREMENTAL_VS_B1_OLD28_IS_DAILY_RECEIPT.json")
    assert lock["is_result_sha256"]==sha(E/"W4_STAGE1_RESULTS.json")==oos["is_result_sha256"]
    assert oos["status"]=="OOS_SINGLE_PASS_COMPLETE" and oos["OOS_opened_after_lock"] is True
    assert oos["assessment"]=="REVEALED_DEV_OOT_2022_2026" and oos["oos_sessions"]==1192
    assert oos["lock_sha256"]==sha(E/"W4_TOP200_STAGE1_LOCK.json")
    assert oos["IS_2022_plus_read_bytes"]==lock["IS_2022_plus_quote_bytes"]==lock["IS_2022_plus_parquet_footer_bytes"]==0
    is_common_daily=load("INCREMENTAL_VS_B1_OLD28_IS_COMMON_DAILY_RECEIPT.json")
    for receipt, file in ((is_daily,is_detail),(is_common_daily,is_common_detail)):
        assert receipt["output_sha256"]==sha(E/file) and receipt["OOS_input_bytes_read"]==0
        assert receipt["stage1_result_sha256"]==lock["is_result_sha256"]
    assert all(sha(E/n)==pin for n,pin in lock["is_csv_sha256"].items())
    assert all(sha(E/n)==pin for n,pin in oos["output_sha256"].items())
    for s1,s2 in [("RESID_MOM_DECILES_IS_OOS.csv","RESID_MOM_DECILES_OOS.csv"),
                  ("GROUP_PK_SCORECARD_IS_OOS.csv","GROUP_PK_SCORECARD_OOS.csv")]:
        for f in (s1,s2):
            db=pd.read_csv(E/f)
            assert len(db)==(300 if f=="RESID_MOM_DECILES_OOS.csv" else 600)
            assert set(db.target)=={"NOMINAL_H1","NOMINAL_H2","NOMINAL_H3","BUYABLE_CLOSE_H2","BUYABLE_CLOSE_H3"}
            assert set(db.universe)=={"SH_SZ_FULL_A_SIGNED_20Y","COMMON_POOL_SIGNED_20Y"}
            if "topk_selected" in db:
                assert (db.topk_hits<=db.topk_selected).all()
            if "decile" in db:
                assert set(db.decile)==set(range(1,11))
                assert (db.hits<=db.observations).all()
    assert is_run["is_sessions"]==3407
    is_agg=pd.read_csv(E/original)
    oos_agg=pd.read_csv(E/oos_original)
    is_outer_metrics=reconcile_daily(is_detail,is_agg,3407)
    is_common_metrics=reconcile_daily(is_common_detail,is_agg,3407)
    oos_metrics=reconcile_daily(oos_detail,oos_agg,1192)
    assert is_outer_metrics["reconciled_rows"]+is_common_metrics["reconciled_rows"]==len(is_agg)==120
    assert oos_metrics["reconciled_rows"]==len(oos_agg)==120
    reconciled=E/"W4_INCREMENTAL_RECONCILED.csv"
    with reconciled.open("x") as stream:
        pd.concat((is_agg,oos_agg),ignore_index=True).to_csv(stream,index=False,float_format="%.16g")
    stats={
      "status":"PASS","original_lock_sha256":sha(E/"W4_TOP200_STAGE1_LOCK.json"),
      "IS_daily":is_outer_metrics,
      "IS_common_daily":is_common_metrics,
      "OOS_daily":oos_metrics,
      "raw_aggregates_sha256":{name:sha(E/name) for name in (original,oos_original)},
      "published_incremental_sha256":sha(reconciled),
      "reason":"The two frozen runner aggregators omit the bp suffix of the daily key. Reconstruct summary from date-level outputs with the same scope and no OOS rerun.",
      "code_review_result":load("W4_INDEPENDENT_REVIEW.json")["status"],
      "port_access":0,"FIT":0,"B2_runs":0,
      "runtime_logs":{name:sha(E/name) for name in ("stage1_run.log","is_daily_export.log","is_common_daily_export.log","stage2_run.log")},
      "validated_at":datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    }
    with (E/"W4_RUNTIME_RECONCILIATION.json").open("x") as file:
        json.dump(stats,file,ensure_ascii=False,indent=2)
        file.write("\n")
    print(json.dumps(stats,ensure_ascii=False))

if __name__=="__main__":
    main()
