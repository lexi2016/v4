"""Create the frozen ACT084 account delivery from ledger checkpoint only."""
from collections import defaultdict
from hashlib import sha256
from math import fsum,sqrt
from pathlib import Path
from resource import RUSAGE_SELF,getrusage
from zipfile import ZIP_DEFLATED,ZipFile,ZipInfo
import gzip
import json
import sys
import time

import numpy as np

from acct_inputs import CONFIGS,GUARDS,INITIAL,ORDERS,file_sha,now,save
from run_y import CHECKPOINT

OUT={
    "metrics":"ACT084_ACCOUNT_METRICS_SUMMARY.json",
    "curves":"ACT084_EQUITY_CURVES_DAILY.json",
    "ledger":"ACT084_TRADE_LEDGER_SUMMARY.json",
    "qa":"ACT084_QA_AND_CAUSAL_RECEIPT.json",
    "report":"ACT084_EXECUTIVE_REPORT.md",
}
ARCHIVE="ACT084_REFINED_MODE_ACCOUNT_BACKTEST_PACK_20261201.zip"
CURVES_CORE=("EXIT_1_T10","EXIT_2_T10","EXIT_2_T20","EXIT_3_R4_T10")


def tail(x):
    seq=np.sort(x)
    n=len(seq)
    if not n:
        return None
    a,b=divmod(n,20)
    return float((fsum(seq[:a])+(seq[a]*b/20 if b else 0))/(n/20))


def value_metrics(nav,previous):
    path=np.r_[previous,nav]
    maxima=np.maximum.accumulate(path)
    r=path[1:]/path[:-1]-1.
    return dict(start_nav_cny=float(previous),ending_nav_cny=float(nav[-1]),net_return=float(nav[-1]/previous-1),
                max_drawdown=float(np.min(path/maxima-1.)),daily_net_ES05=tail(r),negative_daily_returns=int(np.count_nonzero(r<0.)),
                daily_mean_net_return=float(np.mean(r)),
                daily_returns=r)


def years_and_months(nav,days,scheme):
    date_array=np.asarray(days)
    groups=date_array//scheme
    out={}
    for key in np.unique(groups):
        index=np.flatnonzero(groups==key)
        calc=value_metrics(nav[index],INITIAL if index[0]==0 else nav[index[0]-1])
        calc.pop("daily_returns")
        out[str(key)]={**calc,"session_count":len(index),"first_date":int(date_array[index[0]]),"last_date":int(date_array[index[-1]])}
    return out


def scenario_metrics(row):
    days=row["dates"]; curve=row["curve"]
    nav=np.array([z["NAV"] for z in curve],float)
    basic=value_metrics(nav,INITIAL)
    returns=basic.pop("daily_returns")
    std=float(np.std(returns,ddof=1))
    cagr=(float(nav[-1])/INITIAL)**.2-1.
    trades=row["closed"]
    win=[t for t in trades if t["realized_pnl_cny"]>0.]
    loss=[t for t in trades if t["realized_pnl_cny"]<0.]
    rwin=[t["realized_net_return"] for t in win]
    rloss=[t["realized_net_return"] for t in loss]
    mark=curve[-1]
    capital=float(mark["position_value"])
    held=[len(x["positions"]) for x in curve]
    years=years_and_months(nav,days,10000)
    month=years_and_months(nav,days,100)
    final_positions={code:{
             "exposure_units":p["qty"],"latest_adjusted_mark":p["mark"],"closing_market_value_cny":p["qty"]*p["mark"],
             "entry_date":days[p["bought"]],"entry_basis_cny":p["basis"],"still_pending_at_cutoff":bool(p["pending"]),
             "pending_reason":p["pending"]["reason"] if p["pending"] else None,
             "planned_due_outside_2023":bool(p["pending"] and p["pending"]["due"]>=len(days))}
             for code,p in mark["positions"].items()}
    return {**basic,"fixed_2019_2023_years":5,"CAGR":cagr,
            "Calmar":cagr/abs(basic["max_drawdown"]) if basic["max_drawdown"] else None,
            "Sharpe_rf0_252_sessions":float(np.mean(returns))*sqrt(252)/std if std>0 else None,
            "closed_trade_count":len(trades),"buy_fill_count":row["counters"]["buy_executions"],
            "sell_fill_count":row["counters"]["sell_executions"],"winner_trades":len(win),"loser_trades":len(loss),
            "flat_trades":len(trades)-len(win)-len(loss),"realized_win_rate":len(win)/len(trades) if trades else None,
            "profit_loss_ratio_CNY":(fsum(x["realized_pnl_cny"] for x in win)/len(win))/
                                    (-fsum(x["realized_pnl_cny"] for x in loss)/len(loss)) if win and loss else None,
            "profit_loss_ratio_net_return":(fsum(rwin)/len(rwin))/(-fsum(rloss)/len(rloss)) if rwin and rloss else None,
            "mean_close_utilization":float(np.mean([z["position_value"]/z["NAV"] for z in curve])),
            "mean_number_of_close_positions":float(np.mean(held)),
            "flat_close_session_count":held.count(0),"flat_close_session_share":held.count(0)/len(held),
            "has_position_close_session_count":len(held)-held.count(0),"forced_outstanding_close_sessions":sum(
                     bool(z["portfolio_upper_limit_locks"]) for z in curve),
            "end_cash_cny":mark["cash"],"end_marked_position_value_cny":capital,
            "end_open_positions":final_positions,"end_open_position_count":len(held) and held[-1],
            "end_unrealized_change_cny":fsum(v["closing_market_value_cny"]-v["entry_basis_cny"] for v in final_positions.values()),
            "annual":years,"monthly":month,"positive_years":sum(x["net_return"]>0 for x in years.values())}


def percentages(q,denom):
    return {k:{"count":v,"share":v/denom if denom else None} for k,v in q.items()}


def ledger_stats(rows):
    out={}
    for book in rows:
        path=book["mode"]+"/"+book["exit"]
        x=book["closed"]
        wins=sorted((a for a in x if a["realized_pnl_cny"]>0),key=lambda a:(-a["realized_pnl_cny"],a["exit_day"],a["code"],a["entry_day"]))[:20]
        losses=sorted((a for a in x if a["realized_pnl_cny"]<0),key=lambda a:(a["realized_pnl_cny"],a["exit_day"],a["code"],a["entry_day"]))[:20]
        attempts=book["counters"]["open_list_orders_attempted"]
        q=book["queued"]
        deferred={k:v for k,v in book["sell_deferrals"].items() if not k.startswith("BY_")}
        n1=sum(book["realized_exits"].values())
        n2=sum(book["skips"].values())
        if not (n1==book["counters"]["sell_executions"]==len(x) and n2+book["counters"]["buy_executions"]==attempts
                and book["counters"]["buy_executions"]-n1==len(book["curve"][-1]["positions"])):
            raise ValueError("reported account trade denominator failed")
        out[path]={"filled_exit_reasons":percentages(book["realized_exits"],n1),"trigger_or_order_queue_reasons":percentages(q,sum(q.values())),
                   "opening_order_fail_reasons":percentages(book["skips"],attempts),
                   "sell_retry_deferral_reasons":percentages(deferred,sum(deferred.values())),
                   "sell_retry_deferrals_by_exit_reason":{k[3:]:v for k,v in book["sell_deferrals"].items() if k.startswith("BY_")},
                   "total_opening_attempts":attempts,"total_closed_trades":n1,"total_enqueued_exit_orders":sum(q.values()),
                   "R2_effect":dict(forced_open_orders=q.get("R2_HIGH_FORCE_EXIT",0),forced_realized=n1 and book["realized_exits"].get("R2_HIGH_FORCE_EXIT",0),
                       deferred_forced_attempts=book["sell_deferrals"].get("BY_R2_HIGH_FORCE_EXIT",0),blocked_session_count=book["counters"].get("HIGH_dates",0),
                       forced_holdout_calendar_count=book["counters"].get("forced_exposure_dates",0)),
                   "total_realized_pnl_cny":fsum(a["realized_pnl_cny"] for a in x),
                   "recorded_buyer_fees_cny_on_closed":fsum(a["buy_fee"] for a in x),
                   "recorded_seller_fees_cny":fsum(a["sell_fee"] for a in x),
                   "top20_realized_winners_CNY":wins,"top20_realized_losers_CNY":losses,
                   "other_account_counter":book["counters"]}
    return dict(task="ACT084",scope="Causally simulated fills using positive volume and conservative one-price direction, not broker fills.",
                ranking="Realized account P&L CNY (includes both costs). Ties by exit date, code, entry date. Cases distinct per closed trade.",
                scenarios=out)


def curves_summary(rows):
    values={}
    for row in rows:
        if row["mode"]!="MODE_A_CORE" or row["exit"] not in CURVES_CORE:
            continue
        peak=INITIAL
        curve=[]
        for x in row["curve"]:
            value=x["NAV"]
            peak=max(value,peak)
            curve.append(dict(trade_date=x["date"],net_assets_cny=value,equity_multiple=value/INITIAL,
                      drawdown=value/peak-1,holding_count=len(x["positions"]),
                      breadth_state="HIGH" if x["high"] else "UNATTACHED",cash_cny=x["cash"],
                      stock_value_cny=x["position_value"],closing_R2_force_pending=x["portfolio_upper_limit_locks"]))
        values[row["exit"]]=curve
    return values


def p(v):
    return "不可估" if v is None else f"{v:+.2%}"


def ratio(v):
    return "不可估" if v is None else f"{v:.2f}"


def executive(metrics,qa):
    lines=["# ACT-084 收口精选账户回测","",
           "用 100 万元初始资金模拟沪深账户，每日最多 10 槽。退出、顺延、成本和现金按交易账本逐日计入。",
           "这些过滤条件源于同一时期已知回测和人工审核，本轮为样本内体检。","",
           "| 模式 | 退出 | 五年总收益 | CAGR | 最大回撤 | Calmar | 夏普 | 正收益年度 |",
           "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for mode,k in ORDERS:
        row=metrics[mode][k]
        lines.append(f"| {mode} | {k} | {p(row['net_return'])} | {p(row['CAGR'])} | {p(row['max_drawdown'])} | "
                     f"{ratio(row['Calmar'])} | {ratio(row['Sharpe_rf0_252_sessions'])} | {row['positive_years']}/5 |")
    lines += ["","| 模式 / 退出 | 2019 | 2020 | 2021 | 2022 | 2023 |",
              "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for mode,k in ORDERS:
        result=metrics[mode][k]["annual"]
        lines.append(f"| {mode} / {k} | "+" | ".join(p(result[str(y)]["net_return"]) for y in range(2019,2024))+" |")
    core=metrics["MODE_A_CORE"]
    for k in ("EXIT_2_T10","EXIT_2_T20","EXIT_3_R4_T10"):
        base=core["EXIT_1_T20" if k.endswith("T20") else "EXIT_1_T10"]
        v=core[k]
        lines += ["",f"{k} 相对同期限无止损，五年收益差 {p(v['net_return']-base['net_return'])}，"
                      f"最大回撤差 {p(v['max_drawdown']-base['max_drawdown'])}，日净收益 ES05 差 {p(v['daily_net_ES05']-base['daily_net_ES05'])}。"]
    lines += ["","交易使用因果复权经济份额模拟。最小交易手数、历史涨跌停和实盘成交可确认度均有限。",
              "一字同向为保守执行代理。最后交易日未退出的仓位按最新允许标记保留，并在汇总逐组披露。",
              "",f"全量 1214 个交易日现金与持仓独立重放。29 个样本日复核无差异，最大账本误差 "
              f"{max(x['max_error_cny'] for x in qa['independently_verified']['scenario_checks'].values()):.3g} 元。",
              "历史 2024+ 探测、数值读取和收益计算均为 0。S_FIT=0，B_FIT=0。研究用途。",""]
    return "\n".join(lines)


def main(run):
    tic=time.monotonic()
    q=json.loads((run/"OFFICIAL_ACCOUNT_QA_CHECKPOINT.json").read_bytes())
    if (q["status"]!="OFFICIAL_ACCOUNT_RUN_PASS" or q["official_Y_attempts"]!=1 or
            q["independently_verified"]["independent_mismatches"]!=0 or file_sha(run/CHECKPOINT)!=q["stage_b"]["checkpoint_sha256"]):
        raise ValueError("sealed one-shot postcondition failed")
    with gzip.open(run/CHECKPOINT,"rt",encoding="utf-8") as f:
        rows=[json.loads(line) for line in f]
    if [(x["mode"],x["exit"]) for x in rows]!=ORDERS or any(len(x["dates"])!=1214 for x in rows):
        raise ValueError("exact nine-account matrix incomplete")
    grouped=defaultdict(dict)
    for x in rows:
        grouped[x["mode"]][x["exit"]]=scenario_metrics(x)
        m=grouped[x["mode"]][x["exit"]]
        if m["closed_trade_count"]+m["end_open_position_count"]!=m["buy_fill_count"]:
            raise ValueError("end of scope closed vs open holdings failed")
    mscope=dict(task="ACT084",scope=q["scope"],guards=GUARDS,historical_pit="CANNOT_CONFIRM",initial_capital_cny=INITIAL,
                trades_use_fractional_adjusted_economic_units=True,annual_and_total_mdd="Peak-trough on close-NAV incl opening anchor",
                year_and_month_opening_mark="previous available period-closing NAV (first opening equals 1,000,000)",
                exposure="positions marked at admissible observed close, suspended names hold previous admissible mark",
                signal_pool_filter_provenance="A criteria chosen with known 2019–23 evidence and manual review. No out-of-sample claim.",
                matrix=grouped)
    save(run/OUT["metrics"],mscope)
    curves=curves_summary(rows)
    with ZipFile(run/"FROZEN_SIGNAL_INPUTS.zip") as z:
        breadth=json.loads(z.read("META.JSON"))["breadth"]
    if list(curves)!=list(CURVES_CORE):
        raise ValueError("required four core curves absent")
    for seq in curves.values():
        for i,x in enumerate(seq):
            v=breadth[i]
            x["breadth_state"]="LOW" if v<.349120 else "MID" if v<.554590 else "HIGH"
            x["breadth"]=v
    save(run/OUT["curves"],dict(task="ACT084",mode="MODE_A_CORE",curves=curves))
    save(run/OUT["ledger"],ledger_stats(rows))
    q["max_daily_cash_position_error_cny"]=max(
        max(a["verification"]["max_error_cny"],a["worst_cash_position_identity_cny"]) for a in rows)
    if q["max_daily_cash_position_error_cny"]>=1e-6:
        raise ValueError("all-date accounting threshold failed before package")
    q["freeze"]={k:file_sha(run/k) for k in ("METHOD_FREEZE.json","Y_IMPLEMENTATION_FREEZE.json","X.sb","Y.sb")}
    q["installed_code_sha256"]={p.name:file_sha(p) for p in sorted(Path(__file__).resolve().parent.glob("*.py"))}
    q["presentation"]={"market_bytes_read":0,"outcome_recalculations":0,
        "wall_before_pack":time.monotonic()-tic,"peak_rss_bytes":getrusage(RUSAGE_SELF).ru_maxrss}
    q["execution_flags"]={"buy_fee":.0005,"sell_fee":.0015,"max_slots":10,"settlement_trade_day":"D+1",
        "one_price_direction_conservative_proxy":True,"opening_model_real_tradability":"CANNOT_CONFIRM",
        "terminal_open_positions_marked_not_sold":True,"end_data_outside_2023_used":False}
    save(run/OUT["qa"],q)
    with (run/OUT["report"]).open("x",encoding="utf-8") as f:
        f.write(executive(grouped,q))
    raw={v:(run/v).read_bytes() for v in OUT.values()}
    target=run/ARCHIVE
    with ZipFile(target,"x") as z:
        for n,data in raw.items():
            i=ZipInfo(n,(2026,12,1,0,0,0));i.compress_type=ZIP_DEFLATED
            z.writestr(i,data,compresslevel=9)
    if target.stat().st_size>9_000_000:
        raise ValueError("Drive single-file ceiling failed")
    with ZipFile(target) as z:
        if z.testzip() or set(z.namelist())!=set(raw) or any(z.read(n)!=v for n,v in raw.items()):
            raise ValueError("Zip artifact member identity failed")
    core=grouped["MODE_A_CORE"]
    def brief(x):
        return {k:x[k] for k in ("net_return","CAGR","max_drawdown","Calmar","positive_years","closed_trade_count",
                                 "end_open_position_count")}
    m={"status":"LOCAL_ZIP_OK_PENDING_REVIEW","path":str(target),"bytes":target.stat().st_size,"sha256":file_sha(target),
       "members":{n:{"sha256":sha256(v).hexdigest(),"bytes":len(v)} for n,v in raw.items()},
       "final_reported":now(),"max_book_error":q["max_daily_cash_position_error_cny"],
       "focus":{k:brief(v) for k,v in core.items()},
       "full_unfiltered_controls":{k:brief(v) for k,v in grouped["MODE_B_FULL_GOLDEN"].items()}}
    save(run/"LOCAL_ZIP_RECEIPT.json",m)
    print(json.dumps({k:v for k,v in m.items() if k!="members"},ensure_ascii=False),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
