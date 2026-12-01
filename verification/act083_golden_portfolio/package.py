"""Report-only stage. Reads sealed aggregate/selected trades and latest radar outputs."""
from collections import Counter
from hashlib import sha256
from io import StringIO
from pathlib import Path
from resource import RUSAGE_SELF,getrusage
from zipfile import ZIP_DEFLATED,ZipFile,ZipInfo
import csv
import gzip
import json
import re
import sys
import time

import numpy as np
import pyarrow.parquet as pq

from hist_inputs import ACT082_SHA, GUARDS,file_sha,now,save
from hist_y import HORIZONS,MODELS

SUMMARY="ACT083_PORTFOLIO_BACKTEST_SUMMARY.json"
AUDIT="ACT083_SELECTED_STOCKS_AUDIT.json"
RADAR="ACT083_DAILY_RADAR_SAMPLE_SCAN.json"
TDX="ACT083_DAILY_RADAR_TDX_CODES.txt"
SCRIPT="run_act083_daily_golden_radar.py"
QA="ACT083_QA_AND_CAUSAL_RECEIPT.json"
REPORT="ACT083_EXECUTIVE_REPORT.md"
ARCHIVE="ACT083_GOLDEN_PORTFOLIO_BACKTEST_AND_RADAR_PACK_20261201.zip"
NAME_SOURCE=Path("/Users/lexi/Library/Application Support/com.lexi.research.shared/security/a_share_security_master_latest.parquet")
NAME_SHA="b2534b37fcd71a002acadf2aee9a2cf091e572949239c2982ba305b511ba31d2"
TAPE="B_SELECTION_CHECKPOINT.json.gz"
PALETTE=("LOW","MID","HIGH")


def interval_counter(records,dates):
    """Exposure means any part of a session was held, including entry and exit."""
    cal=np.asarray(dates)
    ix={d:i for i,d in enumerate(dates)}
    n=len(dates)
    output={}
    for portfolio in ("ALL_GOLDEN_HITS","TOP10_DAILY"):
        chosen=[r for r in records if r["in_top10"] or portfolio=="ALL_GOLDEN_HITS"]
        routes={}
        for mode,h in zip(MODELS,HORIZONS,strict=True):
            k=np.zeros(n+1,np.int64); uncertainty=np.zeros(n+1,np.int64)
            no_entry=right=ambiguous=0
            for row in chosen:
                v=row["outcomes"][mode]
                if row["entry_day"] is None:
                    right+=1
                    continue
                enter=ix[row["entry_day"]]
                if v["status"]=="ENTRY_MISSING_OR_INVALID":
                    no_entry+=1
                    continue
                if v["status"]=="VALID":
                    stop=ix[v["exit_date"]]
                    if not enter<=stop<=min(n-1,enter-1+h+(mode.startswith("R4"))):
                        raise ValueError("recorded exposure window beyond execution limit")
                    k[enter]+=1; k[stop+1]-=1
                else:
                    ambiguous+=1
                    # Unresolved price path/exit creates uncertainty through
                    # the farthest contractual exit, truncated to domain.
                    far=min(n-1,enter-1+h+(mode.startswith("R4")))
                    if far>=enter:
                        uncertainty[enter]+=1; uncertainty[far+1]-=1
            definite=np.cumsum(k)[:-1]>0
            unknown=np.cumsum(uncertainty)[:-1]>0
            unknown_only=unknown&~definite
            empty=~unknown&~definite
            yearly={}
            for key in ("ALL","2019","2020","2021","2022","2023"):
                mask=np.ones(n,bool) if key=="ALL" else cal//10000==int(key)
                yearly[key]=dict(trading_days=int(mask.sum()),realized_position_days=int(np.count_nonzero(definite&mask)),
                  empty_days_under_guarded_simulation=int(np.count_nonzero(empty&mask)),
                  unknown_only_position_days=int(np.count_nonzero(unknown_only&mask)),
                  unresolved_open_or_exit_impact_days_including_realized=int(np.count_nonzero(unknown&mask)))
                z=yearly[key]
                if z["trading_days"]!=z["realized_position_days"]+z["empty_days_under_guarded_simulation"]+z["unknown_only_position_days"]:
                    raise ValueError("position-day partition failed")
            routes[mode]=dict(years=yearly,unresolved_trade_intervals=ambiguous,exact_entry_missing_no_modeled_position=no_entry,
                              entry_beyond_domain=right)
        output[portfolio]=routes
    return dict(scope="Any intraday simulated holding qualifies for a position-day, across overlapping trades.",
      unknown_rule="If entry could lie within the domain and a data problem or cutoff prevents a usable exit, a day without any realized holding is unknown through the farthest contractual exit in the sample. No post-horizon inventory was imputed.",
      calculation="Difference-array interval union over sealed selected cases. No price access or Y recomputation.",
      portfolios=output)


def representative_and_cases(run,rows):
    reg=json.loads((run/"HISTORICAL_METHOD_FREEZE.json").read_bytes())
    native=run.parent/"ACT078_STEP1B_20261129"/"full"/"ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"
    if file_sha(native)!=reg["predecessor_pins"][native.name]:
        raise ValueError("presentation date breadth source pin mismatch")
    with ZipFile(native) as z:
        b={int(x["trade_date"].replace("-","")):float(x["breadth_fraction"])
            for x in csv.DictReader(StringIO(z.read("ACT078_STEP1B_MARKET_TIMELINE.csv").decode()))}
    years=reg["representative_weeks"]
    week_days={d for week in years for d in week["actual_days"]}
    eligible=[x for x in rows if x["outcomes"]["NO_STOP_T10"]["status"]=="VALID"]
    def score(q):
        return q["outcomes"]["NO_STOP_T10"]["net"]
    win=sorted((x for x in eligible if score(x)>0),key=lambda x:(-score(x),x["D"],x["code"]))[:25]
    loss=sorted((x for x in eligible if score(x)<0),key=lambda x:(score(x),x["D"],x["code"]))[:25]
    weeks=[x for x in rows if x["D"] in week_days]
    if not (len(win)==len(loss)==25 and len({(x["code"],x["D"]) for x in rows})==len(rows)):
        raise ValueError("representative weekly or top case dedup failed")
    derive_codes={r["code"] for r in [*weeks,*win,*loss]}
    if file_sha(NAME_SOURCE)!=NAME_SHA:
        raise ValueError("report-only stock master identity changed")
    arrow=pq.read_table(NAME_SOURCE,columns=["trade_date","ts_code","name"],filters=[("ts_code","in",sorted(derive_codes))])
    name_records=arrow.to_pylist()
    by_code={x["ts_code"]:(x["name"],int(x["trade_date"])) for x in name_records}
    if len(by_code)!=len(name_records) or any(code not in derive_codes for code in by_code):
        raise ValueError("named presentation-only security master did not close")
    def en(row):
        fr=b[row["D"]]
        m=0 if fr<.349120 else 1 if fr<.554590 else 2
        info=by_code.get(row["code"])
        return {**row,"stock_name":info[0] if info else None,"stock_name_asof":info[1] if info else None,
            "name_binding":"CURRENT_MASTER_NOT_HISTORICAL_PIT" if info else "CANNOT_CONFIRM_NAME",
            "market_breadth":fr,"market_bucket":PALETTE[m],"stock_bucket":PALETTE[row["stock_rank_index"]],
            "primary_golden_cell":f"{PALETTE[m]}×{PALETTE[row['stock_rank_index']]}",
            "nominal_limit_like_status":"BOARD_PROXY_NOT_CONFIRMED_EXCHANGE_LIMIT"}
    groups=[]
    for week in years:
        dates={str(d):[en(x) for x in sorted(weeks,key=lambda y:(y["D"],y["code"])) if x["D"]==d] for d in week["actual_days"]}
        groups.append({**week,"daily_all_golden_hits":dates,"candidate_count":sum(map(len,dates.values()))})
    both=int(sum(z["candidate_count"] for z in groups))
    if both!=len(weeks):
        raise ValueError("representative week output not complete")
    return dict(task="ACT083",representative_weeks=groups,representative_total_selected_stock_days=both,
                top25_winners=[en(x) for x in win],top25_losers=[en(x) for x in loss],
                eligible_for_topcase_count=len(eligible),topcase_criterion=reg["featured_top_case"],
                unique_case_identity="trade_date D + canonical stock code",
                names=dict(source_sha256=NAME_SHA,lookup_scope="presentation only, not PIT and not used in model/selection",
                  mapped_distinct_codes=len(by_code),unavailable_distinct_codes=len(derive_codes-set(by_code))))


def executive(summary,aud,radar,q):
    def p(x):
        return "不可估" if x is None else f"{100*x:+.3f}%"
    def w(x):
        return "不可估" if x is None else f"{100*x:.2f}%"
    lines=["# ACT-083 黄金格组合回测与收盘雷达","",
       "结论来自 2019–2023 年沪深 BASE_50M 样本内体检，按固定黄金格、R1–R3 及每日分组运行。往返成本 0.20%。",
       "", "| 组合 | T+10 退出 | 净均 | 胜率 | 盈亏比 | ES05 | 有效笔数 |",
       "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
    for label,r in summary["portfolios"].items():
        for x in ("NO_STOP_T10","R4_T10"):
            z=r["outcomes"][x]["ALL"]
            lines.append(f"| {label} | {x} | {p(z['absolute_net_mean'])} | {w(z['single_trade_win_rate'])} | "
                         f"{z['profit_loss_ratio']:.3f} | {p(z['event_ES05'])} | {z['valid_trades']} |")
    income=summary["capital_band_reference"]
    lines+=["", "R4 用收盘触发，以准确次日开盘为退出点。组合表同时给出两退出方式共同有效的股票事件比较及逐年持仓日分区。",
            "", "## 成交额分档","",
            "| 成交额档 | 同日等权净均（ALL，无止损 T+10） | 同日超额 | 有效笔数 |",
            "| --- | ---: | ---: | ---: |"]
    for band,r in income["report"].items():
        lines.append(f"| {band} | {p(r['absolute_net_mean'])} | {p(r['same_day_base50_excess'])} | {r['valid_trades']} |")
    lines += ["","## 典型案例结构抽查","",
      "| 类型 | 最高优先级战法 | 黄金格 | 成交额档 | 周线 W/Y | T+10 无止损 | T+10 R4 |",
      "| --- | --- | --- | --- | --- | ---: | ---: |"]
    for typ,examples in (("高收益",aud["top25_winners"]),("低收益",aud["top25_losers"])):
        for row in examples[:2]:
            x=row["outcomes"]
            lines.append(f"| {typ} | {row['primary_tactic']} | {row['primary_golden_cell']} | {row['amount_band']} | "
                         f"{row['weekly_wy_relation']} | {p(x['NO_STOP_T10']['net'])} | {p(x['R4_T10']['net'])} |")
    lines += ["", f"最好的成交额分层为 **{income['best_band']}**。成交额仅表示流动性分组，机构持仓不可确认。",
      "", f"10 个代表周在打开收益前按市场广度选定，共 {aud['representative_total_selected_stock_days']} 条选股记录。另列固定 T+10 无止损的 25 条正向与 25 条负向典型案例。",
      "", f"最新已验证收盘 **{radar['D']}**，大盘广度 {w(radar['market_breadth']['fraction'])}（{radar['market_breadth']['bucket']}），"
          f"全量去重黄金格 **{radar['all_golden_hit_count']}** 只。"
          f"T06 原始命中 {radar['coverage'].get('T06_RAW_HIT',0)}，黄金格命中 {radar['coverage'].get('T06_FINAL_GOLDEN_HIT',0)}。",
      f"BASE_50M {radar['BASE_50M_classification']['BASE50']} 只，其中 750 日可算 {radar['coverage'].get('RANK_750_READY',0)}，"
          f"114 周可算 {radar['coverage'].get('CLOSED_WEEK_114_READY',0)}。不成熟或有缺口的单股保留未知。",
      "", f"历史 24 个随机日与 5 个年末压力日，{q['independent_qa']['independent_scalar_outcomes']} 项独立端点核对零差异。"
          "历史 2024+ 日期头探测、原始数值读取和收益计算均为 0。最新雷达收益计算为 0。S_FIT=0，B_FIT=0。",
      "历史 PIT 为 CANNOT_CONFIRM。研究用途，不涉及下单或生产接入。",""]
    return "\n".join(lines)


def run(run):
    t=time.monotonic()
    q=json.loads((run/"HISTORICAL_QA_CHECKPOINT.json").read_bytes())
    q["guards"]=GUARDS
    if not (q["status"]=="HISTORICAL_PASS" and q["denominator_failures"]==q["independent_qa"]["mismatches"]==0
            and file_sha(run/TAPE)==q["stage_b"]["detail_checkpoint"]
            and file_sha(run/"B_AGGREGATE_CHECKPOINT.npz")==q["stage_b"]["checkpoint"]):
        raise ValueError("immutable X/Y checkpoint verification failed")
    preliminary=run/SUMMARY
    summary=json.loads(preliminary.read_bytes())
    with gzip.open(run/TAPE,"rt",encoding="utf-8") as r:
        rows=[json.loads(x) for x in r]
    with np.load(run/"B_AGGREGATE_CHECKPOINT.npz",allow_pickle=False) as f:
        dates=f["dates"].tolist()
    if len(rows)!=q["stage_a"]["confirmed_golden"] or sum(r["in_top10"] for r in rows)!=q["stage_a"]["TOP10"]:
        raise ValueError("packaging selected counts differ from freeze")
    radar=json.loads((run/RADAR).read_bytes())
    text=(run/TDX).read_text("ascii").splitlines()
    if (radar["outcome_calculations"]!=0 or radar["window"]["exchange_sessions"]<800 or radar["complete_market_weeks"]<120
            or radar["window"]["returned_market_values_outside_date_window"]!=0
            or text!=[x["tdx_code"] for x in radar["all_hits_sorted_for_TDX"]]
            or radar["all_golden_hit_count"]!=len(set(text)) or any(not re.fullmatch("[0-9]{6}",v) for v in text)):
        raise ValueError("radar and account-side TDX list did not reconcile")
    exposure=interval_counter(rows,dates)
    for key,result in summary["portfolios"].items():
        result["position_day_exposure"]=exposure["portfolios"][key]
    summary["exposure_policy"]={k:v for k,v in exposure.items() if k!="portfolios"}
    aud=representative_and_cases(run,rows)
    q.update(current_radar={k:radar[k] for k in ("D","pins","basis","operational","coverage","window","outcome_calculations","complete_market_weeks")},
             historical_stage_profile_sha256={k:file_sha(run/name) for k,name in (("A","HISTORICAL_A.sb"),("B","HISTORICAL_B.sb"),("radar","RADAR.sb"))},
             portfolio_native_ACT082_zip_sha256=ACT082_SHA,
             portfolio_post_outcome_report_only=dict(price_rows_read=0,Y_recomputations=0,
               exposure_interval_rerendered=True,representative_rows=aud["representative_total_selected_stock_days"]),
             dependency_pins_sha256=file_sha(Path(__file__).resolve().parent/"RADAR_REUSE_PINS.json"),
             source_code_sha256={p.name:file_sha(p) for p in sorted(Path(__file__).resolve().parent.glob("*.py"))})
    q["report_stage_timing"]=dict(wall_prepackage_seconds=time.monotonic()-t,peak_rss_bytes=getrusage(RUSAGE_SELF).ru_maxrss)
    (run/"PORTFOLIO_ORIGINAL_SUMMARY_CHECKPOINT.json").write_bytes(preliminary.read_bytes())
    # Save augmented summary under a temporary name before replacing our local
    # preliminary renderer output. The original exact bytes have been retained.
    temp=run/"SUMMARY_WITH_AUDIT_STAGE.json"
    save(temp,summary)
    temp.replace(preliminary)
    save(run/AUDIT,aud)
    save(run/QA,q)
    with (run/REPORT).open("x",encoding="utf-8") as f:
        f.write(executive(summary,aud,radar,q))
    script=Path(__file__).resolve().parent/SCRIPT
    fields={n:(run/n).read_bytes() for n in (SUMMARY,AUDIT,RADAR,TDX,QA,REPORT)}
    fields[SCRIPT]=script.read_bytes()
    zip_path=run/ARCHIVE
    with ZipFile(zip_path,"x") as z:
        for n,v in fields.items():
            zi=ZipInfo(n,(2026,12,1,0,0,0));zi.compress_type=ZIP_DEFLATED
            z.writestr(zi,v,compresslevel=9)
    with ZipFile(zip_path) as z:
        if len(z.namelist())!=7 or z.testzip() or any(z.read(k)!=v for k,v in fields.items()) or zip_path.stat().st_size>9_000_000:
            raise ValueError("delivery ZIP exact 7 scope failed")
    m=dict(status="LOCAL_ZIP_OK_READY_FOR_INDEPENDENT_REVIEW",path=str(zip_path),bytes=zip_path.stat().st_size,
           sha256=file_sha(zip_path),members={k:dict(bytes=len(v),sha256=sha256(v).hexdigest()) for k,v in fields.items()},
           radar_count=radar["all_golden_hit_count"],radar_T06_count=radar["coverage"].get("T06_FINAL_GOLDEN_HIT",0),
           representative_rows=aud["representative_total_selected_stock_days"],report_finished=now())
    save(run/"LOCAL_ZIP_RECEIPT.json",m)
    print(json.dumps({k:v for k,v in m.items() if k!="members"},ensure_ascii=False),flush=True)


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve())
