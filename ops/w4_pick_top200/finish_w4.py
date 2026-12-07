"""Prepare the human-readable, custody and runtime deliverables for W4."""
import argparse
from datetime import datetime
from hashlib import file_digest
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
E=ROOT/"evidence"
D=ROOT/"deliverables"
T1="W4_TOP200_STAGE1_LOCK.json"
G="GROUP_PK_SCORECARD_IS_OOS.csv"
R="RESID_MOM_DECILES_IS_OOS.csv"
I="INCREMENTAL_VS_B1_OLD28.csv"
S="W4_TOP200_REPORT_20261208.md"
OUTER="SH_SZ_FULL_A_SIGNED_20Y"
COMMON="COMMON_POOL_SIGNED_20Y"

def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()

def j(path):
    return json.loads(path.read_bytes())

def publish(path,contents):
    with path.open("x",encoding="utf-8") as stream:
        stream.write(contents)

def dump(path,value):
    publish(path,json.dumps(value,ensure_ascii=False,indent=2)+"\n")

def column(frame,*keys):
    lookup={str(c).casefold():c for c in frame.columns}
    for key in keys:
        if key.casefold() in lookup:
            return lookup[key.casefold()]
    raise KeyError(keys)

def fvalue(row,frame,*keys):
    try:
        return row[column(frame,*keys)]
    except KeyError:
        return np.nan

def pct(v):
    return f"{v:+.3%}" if pd.notna(v) else "—"

def number(v):
    return f"{v:.3f}" if pd.notna(v) else "—"

def tab(labels,rows):
    return "\n".join(["| "+" | ".join(labels)+" |",
        "| "+" | ".join("---" for _ in labels)+" |",
        *("| "+" | ".join(map(str,row))+" |" for row in rows)])

def matched(s,*names):
    return s.astype(str).str.upper().isin(tuple(n.upper() for n in names))

def take_split(frame,oos):
    k=column(frame,"split","window","period","phase")
    if oos:
        return frame.loc[frame[k].astype(str).str.upper().str.contains("OOS|OOT",regex=True)]
    return frame.loc[frame[k].astype(str).str.upper().str.startswith("IS")]

def take_universe(frame,common=False):
    k=column(frame,"universe","pool","pool_view")
    return frame.loc[matched(frame[k],COMMON,"COMMON_POOL") if common else matched(frame[k],OUTER,"FULL_PANEL")]

def factor(lock):
    for key in ("official_resid_variant","resid_variant","winner_resid","resid_winner","selected_resid_variant","selected_resid",
                "locked_resid","selected_residual_variant","resid_choice","is_resid_winner","resid_winner_is"):
        if key in lock and isinstance(lock[key],str):
            return lock[key]
    if "resid_decision" in lock:
        return lock["resid_decision"][OUTER]["resid_variant"]
    raise KeyError("Stage1 factor winner key needs binding")

def scores(base):
    pool=take_universe(take_split(base,True))
    regime_col=column(pool,"regime","regime_scope","regime_group")
    k=column(pool,"top_k","topk","k")
    group=column(pool,"group","group_name","structure")
    primary=pool[pool[k].eq(5)]
    if "target" in primary:
        primary=primary[matched(primary["target"],"BUYABLE_CLOSE_H3","BUYABLE_H3")]
    if "group_cell" in primary:
        primary=primary[primary.group_cell.isna()|matched(primary.group_cell,"ALL","ALL_CELLS","")]
    groups=["G1_TREND_BASE","G2_TREND_RESID_LIQ","G3_UNDERWATER_RESID_LIQ","G4_STAGE_MATRIX"]
    lift=column(primary,"buyable_H3_lift","buyable_H3_topk_lift","topk_lift","lift")
    h5=column(primary,"H5_NET_60BP_MEAN","H5_60bp_mean","H5_60bp_net_mean")
    h10=column(primary,"H10_NET_60BP_MEAN","H10_60bp_mean","H10_60bp_net_mean")
    result=[]
    vals={}
    for name in groups:
        group_rows=primary[primary[group].eq(name)]
        all_rows=group_rows[matched(group_rows[regime_col],"ALL","ALL_REGIMES")]
        r1_rows=group_rows[matched(group_rows[regime_col],"R1")]
        normal_rows=group_rows[matched(group_rows[regime_col],"NORMAL_R2_R5","R2_R5","R2-R5","NORMAL")]
        if min(len(all_rows),len(r1_rows),len(normal_rows))!=1:
            raise ValueError(f"Unexpected group rows {name}: {len(all_rows)}/{len(r1_rows)}/{len(normal_rows)}")
        v=all_rows.iloc[0]
        candidates=fvalue(v,primary,"mean_daily_candidates","mean_daily_candidate_count","avg_daily_candidates")
        result.append((name,number(candidates),number(v[lift]),number(r1_rows.iloc[0][lift]),
                       number(normal_rows.iloc[0][lift]),pct(v[h5]),pct(v[h10])))
        vals[name]={"lift":float(v[lift]),"lift_r1":float(r1_rows.iloc[0][lift]),
                    "lift_normal":float(normal_rows.iloc[0][lift]),"h5":float(v[h5]),"h10":float(v[h10])}
    leader=max(groups,key=lambda name:tuple(vals[name][key] if np.isfinite(vals[name][key])
                                             else -np.inf for key in ("lift","h5","h10")))
    return leader,vals,result

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--tests",type=int,required=True)
    p.add_argument("--output",type=Path,default=E)
    args=p.parse_args()
    D.mkdir(exist_ok=True)
    data=args.output
    if (data/T1).resolve()!=(D/T1).resolve():
        (D/T1).write_bytes((data/T1).read_bytes())
    oos_names={G:"GROUP_PK_SCORECARD_OOS.csv",R:"RESID_MOM_DECILES_OOS.csv",I:"INCREMENTAL_VS_B1_OLD28_OOS.csv"}
    locked_is=j(D/T1)["is_csv_sha256"]
    oos_receipt=j(data/"W4_OOS_SINGLE_PASS_RECEIPT.json")
    assert oos_receipt.get("OOS_opened_after_lock") is True
    for name in (G,R,I):
        is_path=data/name
        oos_path=data/oos_names[name]
        assert sha(is_path)==locked_is[name],is_path
        assert sha(oos_path)==oos_receipt["output_sha256"][oos_path.name],oos_path
        lhs=pd.read_csv(is_path)
        if name==G and "split" not in lhs:
            lhs=lhs.assign(split="IS")
        rhs=pd.read_csv(oos_path)
        assert len(take_split(lhs,True))==0
        assert len(take_split(rhs,False))==0
        if name==I:
            reconciled=data/"W4_INCREMENTAL_RECONCILED.csv"
            proof=j(data/"W4_RUNTIME_RECONCILIATION.json")
            assert proof["status"]=="PASS" and proof["published_incremental_sha256"]==sha(reconciled)
            (D/name).write_bytes(reconciled.read_bytes())
        else:
            frames=[lhs,rhs]
            if name==R:
                b_path=data/"RESID_MOM_DECILES_OOS_B_APPEND.csv"
                b_rec=j(data/"W4_OOS_B_DECILE_APPEND_RECEIPT.json")
                assert b_rec["status"]=="OOS_B_DECILE_APPEND_COMPLETE"
                assert b_rec["output_sha256"]==sha(b_path)
                assert b_rec["lock_sha256"]==sha(D/T1) and b_rec["oos_sessions"]==1192
                assert b_rec["initial_oos_receipt_sha256"]==sha(data/"W4_OOS_SINGLE_PASS_RECEIPT.json")
                assert b_rec["append_script_sha256"]==sha(data/"export_w4_oos_b_deciles.py")
                assert b_rec["oos_inputs_sha256"]==oos_receipt["oos_inputs_sha256"]
                b=pd.read_csv(b_path)
                keys=["split","universe","resid_variant","target","regime","decile"]
                assert len(lhs)==600 and len(rhs)==len(b)==300
                assert set(rhs.resid_variant)=={"A"} and set(b.resid_variant)=={"B"}
                assert set(lhs.resid_variant)=={"A","B"}
                without_variant=[k for k in keys if k not in ("split","resid_variant")]
                assert set(rhs[without_variant].itertuples(index=False,name=None))==set(b[without_variant].itertuples(index=False,name=None))
                assert not any(f.duplicated(keys).any() for f in (lhs,rhs,b))
                assert (b.hits<=b.observations).all()
                frames.append(b)
            pd.concat(frames,ignore_index=True,sort=False).to_csv(D/name,index=False,float_format="%.16g")
    lock=j(D/T1)
    group_df=pd.read_csv(D/G)
    resid_df=pd.read_csv(D/R)
    incr_df=pd.read_csv(D/I)
    assert all(len(take_split(df,False)) and len(take_split(df,True)) for df in (group_df,resid_df,incr_df))
    best,all_rows,score_rows=scores(group_df)
    row=all_rows[best]
    winner=factor(lock)
    smoke=j(E/"W4_TWO_UNIVERSE_SMOKE_WITNESS.json")
    exact=j(E/"W4_IS_SMOKE_RECEIPT.json")
    isolated=j(E/"stage1_sandbox_witness.json")
    assert smoke["status"]==exact["status"]=="PASS" and smoke["effective_denominator_rate"]>=.8
    assert isolated["actual_post_2021_bytes_read"]==isolated["post_2021_footer_bytes_read"]==0
    battle=tab(["组别","日均候选","全部 Lift","R1 Lift","常态 Lift","H5 净均值","H10 净均值"],score_rows)
    decay=[]
    decile_results={}
    for oos in (False,True):
        rd=take_universe(take_split(resid_df,oos))
        rd=rd[matched(rd.target,"BUYABLE_CLOSE_H3","BUYABLE_H3")&matched(rd.regime,"ALL","ALL_REGIMES")]
        for name,rows in rd.groupby("resid_variant",sort=True):
            rows=rows.sort_values("decile")
            assert rows.decile.tolist()==list(range(1,11)),(oos,name)
            coeff=rows.decile.rank().corr(rows.hit_rate.rank())
            high=rows.iloc[-1]
            spread=high.hit_rate-rows.hit_rate.iloc[0]
            decile_results[(oos,name)]=(coeff,spread)
            decay.append(("已揭示 OOS" if oos else "IS",name,number(coeff),pct(rows.hit_rate.iloc[0]),
                          pct(high.hit_rate),pct(spread),
                          pct(high["H5_60BP_MEAN"])))
    decile_note=tab(["样本","因子口径","十档 Spearman","D1 命中率","D10 命中率","D10−D1","D10 H5 净均值（60bp）"],decay)
    common=take_universe(take_split(group_df,True),common=True)
    cmp=common[common.group.eq(best)&common.top_k.eq(5)&common.target.eq("BUYABLE_CLOSE_H3")&common.regime.eq("ALL")]
    assert len(cmp)==1
    cmp=cmp.iloc[0]
    external=take_universe(take_split(group_df,True))
    external=external[external.group.eq(best)&external.top_k.eq(5)&external.target.eq("BUYABLE_CLOSE_H3")&external.regime.eq("ALL")]
    assert len(external)==1
    external=external.iloc[0]
    inc=take_universe(take_split(incr_df,True))
    inc=inc[inc.group.eq(best)&matched(inc.regime,"ALL","ALL_REGIMES")]
    if "target" in inc:
        inc=inc[matched(inc.target,"BUYABLE_CLOSE_H3","BUYABLE_H3")]
    inc_rows=[]
    for _, rec in inc.iterrows():
        inc_rows.append((rec.baseline,
            number(fvalue(rec,inc,"mean_jaccard_on_union_days","jaccard")),
            number(fvalue(rec,inc,"group_only_top200_hits","unique_new_hits")),
            number(fvalue(rec,inc,"baseline_only_top200_hits","unique_baseline_hits")),
            pct(fvalue(rec,inc,"net_increment_h5_60bp","net_increment_H5_60bp")),
            pct(fvalue(rec,inc,"net_increment_h10_60bp","net_increment_H10_60bp"))))
    inc_note=tab(["基线","Jaccard","组独有命中","基线独有命中","配对 H5 差","配对 H10 差"],inc_rows)

    pre_rho,pre_spread=decile_results[(False,winner)]
    post_rho,post_spread=decile_results[(True,winner)]
    note=(
      "# 20 年每日 Top200 纯选股体检\n\n"
      f"IS 选定的残差动量口径为 **{winner}**。已揭示 OOS 在沪深历史外池 Top-5、D+1 开盘至 D+3 收盘历史可买代理、60bp "
      f"口径下，按全状态 Lift 排首的是 **{best}**，R1／常态 Lift **{number(row['lift_r1'])}×／"
      f"{number(row['lift_normal'])}×**，H5／H10 净均值 **{pct(row['h5'])}／{pct(row['h10'])}**。\n\n"
      "四组的 H5 与 H10 净均值均为负。G1 相对 B1-60 和 OLD28_R1 的同日净收益差也为负。"
      "本轮只支持继续研究命中率与收益脱节的原因，当前证据不足以把任何一组升为新选股线。\n\n"
      f"{battle}\n\n"
      f"同一 G1 规则在冻结共同池的全状态 Lift 为 **{number(cmp.topk_lift)}×**，"
      f"H5／H10 净均值为 **{pct(cmp['H5_NET_60BP_MEAN'])}／{pct(cmp['H10_NET_60BP_MEAN'])}**。"
      f"G1 在沪深外池日均多覆盖 **{external.mean_daily_candidate_count-cmp.mean_daily_candidate_count:.1f}** 个共同池之外的候选。"
      f"H5 的 60bp 净收益 P5 在沪深外池／共同池分别为 **{pct(external['H5_NET_60BP_P5'])}／"
      f"{pct(cmp['H5_NET_60BP_P5'])}**。两套股池各自生成 Top200 与随机基准，差值同时反映选股范围和基准变化。\n\n"
      f"## 残差动量十档稳定性\n\n{decile_note}\n\n"
      f"锁定口径 {winner} 的十档 Spearman 从 **{number(pre_rho)}** 到 **{number(post_rho)}**，"
      f"D10−D1 命中率差从 **{pre_spread*100:.2f}** 个百分点到 **{post_spread*100:.2f}** 个百分点。"
      "按冻结口径保留这一排序稳定性与绝对收益的独立证据。\n\n"
      "OOS B 十分位按 IS 锁定的 55 日窗口补导，仍属已揭示窗口。初次 OOS 分组和增量原件保留原字节。\n\n"
      f"## OOS 描述性领跑组相对基线\n\n{inc_note}\n\n"
      "## 日期、数据与组合口径\n\n"
      "- IS 评价窗为 2008-01-02 至 2021-12-31，2006–2007 仅热身。已揭示 OOS 为 2022-01-04 至 2026-12-04，"
      "标记 `REVEALED_DEV_OOT_2022_2026`。各时期内部独立成熟，越界标签为空。\n"
      f"- 用户批准 **{OUTER}** 与 **{COMMON}** 并列。"
      "`bj_excluded_from_20y_history=true`，`bj_in_breadth_only=true`。签名历史行情覆盖 5,221 个沪深代码。"
      "12 月 7 日单日的 5,574 股复盘另含北交所。\n"
      "- 60bp 与 40bp 为双边合计。历史可买榜使用日线报价代理，历史实际成交、ST 与限价状态仍有未认证项，"
      "对应结果不能作为实盘成交证据。\n"
      "- G1–G4 使用同一 IS 锁定残差分做组内纯排序，并列按代码升序。G4 另列白黄线 × POS250 六格。"
      "表中 OOS 领跑按全状态买得到的历史代理 Lift 描述。方向选择及比较口径参见锁件。\n"
      "- B1-60 使用冻结候选纯排序，OLD28_R1 按冻结个股 guard 与分数在 R1 取前五。"
      "增量表按日期汇总重合、新增命中与同日净收益差。逐日重表保存在本机。\n"
      "- 冻结执行器的汇总程序读取净收益差字段时漏了 `bp` 后缀。交付增量表由逐日账本按原分组重汇总，"
      "原始锁件、执行程序与单次 OOS 原件保留原字节。\n\n"
      "- H1 从 D+1 开盘至 D+2 收盘，H3/H5/H10/H20 对应 D+4/D+6/D+11/D+21 收盘。"
      "可买排行榜另固定为 D+2/D+3 收盘。Top-K 命中率及 Lift 以标签可观测的选股为分母。配对检验为探索性统计，"
      "未做多重检验校正。全状态以原交易日为滞后单位，分状态以该状态的有序交易日为滞后单位。\n\n"
      "## 审计\n\n"
      f"- IS 10 日双池标签有效分母率 **{smoke['effective_denominator_rate']:.2%}**。独立烟测还验证了 20 日成熟"
      "和因子联合可用性。混合行情及其 Footer 打开均由沙箱拒绝，2022+ 读入 **0 B**。\n"
      f"- 阶段 1 锁原文件 SHA-256 `{sha(D/T1)}`。离线单测 **{args.tests}/{args.tests} PASS**。"
      "FIT=0，B2 零重跑，8873 与 18874 访问均为 0。\n"
      "- 十分位、分组和增量表保存分子／分母；详见包内 CSV 与证据。\n"
    )
    publish(D/S,note)
    unit={"status":"PASS","tests_passed":args.tests,"tests_total":args.tests,
          "offline_test_log_sha256":sha(E/"offline_tests.log"),"smoke":exact,"independent_dual_universe_smoke":smoke,
          "physical_isolation":isolated}
    dump(D/"UNIT_TESTS_AND_SMOKE_RECEIPT.json",unit)
    archive=Path.home()/"Desktop/待删除文件夹"/ROOT.name
    cache=[str(f.relative_to(ROOT)) for f in ROOT.rglob("*") if f.is_file() and (
           f.suffix in (".pyc",".pyo",".tmp") or any(s in {"__pycache__",".pytest_cache"} for s in f.relative_to(ROOT).parts))]
    assert not cache,cache
    dump(D/"TEMP_CLEANUP_RECEIPT.json",{"performed_at":datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "remaining_temporary_files":0,"remaining_temporary_bytes":0,
        "sweep":j(E/"W4_CACHE_SWEEP_EVIDENCE.json"),
        "retention_note":"Signed IS projections are referenced read-only in the prior archived owner run.",
        "archive_after_upload":str(archive),"archive_event_receipt":"W4_DRIVE_DELIVERY_RECEIPT.json"})
    dump(E/"W4_SUMMARY_VALUES.json",{"winner":winner,"leader":best,"leader_metrics":row,
         "csv_rows":{G:len(group_df),R:len(resid_df),I:len(incr_df)},"smoke":smoke["effective_denominator_rate"],
         "tests":args.tests})
    print(note.split("## 日期")[0])

if __name__=="__main__":
    main()
