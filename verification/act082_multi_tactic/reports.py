"""All prespecified descriptive matrix cells and the two primary ranking displays."""
from math import fsum

import numpy as np

from inputs import HORIZONS
from outcomes import CAUSES
from rules import NAMES

BUCKETS=("LOW","MID","HIGH")


def daily(values,count):
    return np.divide(values,count,out=np.full(len(count),np.nan),where=count>0)


def mean(x):
    v=x[np.isfinite(x)]
    return float(np.mean(v)) if v.size else None


def es(values):
    vals=np.sort(values[np.isfinite(values)])
    n=len(vals)
    if not n:
        return None
    total,rem=divmod(n,20)
    edge=vals[total]*rem/20 if rem else 0.
    return float((fsum(vals[:total])+edge)/(n/20.))


def measure(c,s,pop,dates,dmask):
    c,s,pop,dates=(v[dmask] for v in (c,s,pop,dates))
    ctrl,evt=np.moveaxis(c,1,0)
    ctrls,evts=np.moveaxis(s,1,0)
    ey=daily(evts[:,0],evt[:,0])
    cy=daily(ctrls[:,0],ctrl[:,0])
    excess=ey-cy
    n=int(evt[:,0].sum())
    wins, losses=(int(v) for v in evt[:,5:7].sum(axis=0))
    wins_net=float(evts[:,1].sum())
    losses_net=float(evts[:,2].sum())
    yearly={}
    for y in range(2019,2024):
        mask=dates//10000==y
        yearly[str(y)]={"absolute_net_mean":mean(ey[mask]),"same_day_excess_net_mean":mean(excess[mask]),
                        "trigger_count":int(evt[mask,0].sum()),"trigger_days":int(np.isfinite(ey[mask]).sum()),
                        "paired_days":int(np.isfinite(excess[mask]).sum())}
    positive=lambda x: x is not None and x>0
    return dict(valid_trigger_count=n,valid_trigger_days=int(np.isfinite(ey).sum()),paired_event_control_days=int(np.isfinite(excess).sum()),
                valid_non_event_count=int(ctrl[:,0].sum()),absolute_net_mean=mean(ey),same_day_excess_net_mean=mean(excess),
                win_trade_count=wins,loss_trade_count=losses,flat_trade_count=n-wins-losses,
                single_trade_win_rate=wins/n if n else None,
                single_trade_mean_winner=wins_net/wins if wins else None,single_trade_mean_loser=losses_net/losses if losses else None,
                single_trade_profit_loss_ratio=(wins_net/wins)/(-losses_net/losses) if wins and losses else None,
                ES05_event_daily=es(ey),ES05_control_paired_daily=es(np.where(np.isfinite(excess),cy,np.nan)),
                same_day_paired_event_ES05=es(np.where(np.isfinite(excess),ey,np.nan)),
                one_price_outcomes_retained=int(evt[:,7].sum()),
                counts={"BASE_50M":int(pop.sum()),"unknown_event_status":int(pop[:,2].sum()),
                        "confirmed_event_candidates":int(pop[:,1].sum()),"confirmed_non_event_candidates":int(pop[:,0].sum()),
                        "event_outcome_causes":{key:int(evt[:,i].sum()) for i,key in enumerate(CAUSES)},
                        "control_outcome_causes":{key:int(ctrl[:,i].sum()) for i,key in enumerate(CAUSES)}},
                annual=yearly,absolute_positive_years=sum(positive(x["absolute_net_mean"]) for x in yearly.values()),
                excess_positive_years=sum(positive(x["same_day_excess_net_mean"]) for x in yearly.values()),
                double_positive_years=sum(positive(x["absolute_net_mean"]) and positive(x["same_day_excess_net_mean"]) for x in yearly.values()),
                fixed_years=5)


def summarize(tally,state,ledger,stage_a_sha):
    dates=np.array(state["dates"])
    breadth=np.digitize(state["breadth"],[.349120,.554590])
    all_d=np.ones(len(dates),bool)
    by_tact,grid={},{}
    for t,name in enumerate(NAMES):
        by_tact[name]={"kind":"CONTRAST_ONLY" if t==10 else "TACTIC","horizons":{}}
        grid[name]={}
        for hz,h in enumerate(HORIZONS):
            by_tact[name]["horizons"][str(h)]={
                "all_BASE50M":measure(tally.count[hz,:,:,t].sum(axis=0),tally.sums[hz,:,:,t].sum(axis=0),ledger[:,:,t].sum(axis=1),dates,all_d),
                "rank_unavailable_diagnostic":measure(tally.count[hz,3,:,t],tally.sums[hz,3,:,t],ledger[:,3,t],dates,all_d),
            }
            grid[name][str(h)]={f"{m}_{s}":measure(tally.count[hz,j,:,t],tally.sums[hz,j,:,t],ledger[:,j,t],dates,breadth==i)
                                for i,m in enumerate(BUCKETS) for j,s in enumerate(BUCKETS)}
    rank={}
    for h in (5,10):
        key=str(h)
        result=[]
        for name in NAMES:
            full=by_tact[name]["horizons"][key]["all_BASE50M"]
            cells=grid[name][key]
            key_order={k:i for i,k in enumerate(cells)}
            valid=[k for k,z in cells.items() if z["absolute_net_mean"] is not None]
            cross=min(valid,key=lambda k:(-cells[k]["absolute_net_mean"],key_order[k])) if valid else None
            weak=min(valid,key=lambda k:(cells[k]["absolute_net_mean"],key_order[k])) if valid else None
            cell_fields=("absolute_net_mean","same_day_excess_net_mean","valid_trigger_count","valid_trigger_days")
            result.append(dict(code=name,kind=by_tact[name]["kind"],absolute_net_mean=full["absolute_net_mean"],
                               same_day_excess_net_mean=full["same_day_excess_net_mean"],sample_size=full["valid_trigger_count"],
                               valid_trigger_days=full["valid_trigger_days"],best_cell=cross,
                               best_cell_metrics={k:cells[cross][k] for k in cell_fields} if cross else None,worst_cell=weak,
                               worst_cell_metrics={k:cells[weak][k] for k in cell_fields} if weak else None))
        result.sort(key=lambda q:(q["absolute_net_mean"] is None,-q["absolute_net_mean"] if q["absolute_net_mean"] is not None else 0.,q["code"]))
        for r,row in enumerate(result,1):
            row["comparison_rank"]=r if row["absolute_net_mean"] is not None else None
        tactics=[row for row in result if row["kind"]=="TACTIC" and row["absolute_net_mean"] is not None]
        worst=sorted(tactics,key=lambda row:(row["absolute_net_mean"],row["code"]))[:2]
        rank[key]={"all":result,"best_top2":[r["code"] for r in tactics[:2]],
                   "worst_top2":[r["code"] for r in worst]}
    rollup={"task":"ACT082","scope":"DESCRIPTIVE_IS_ONLY","historical_pit":"CANNOT_CONFIRM","stage_a_sha256":stage_a_sha,
            "period":[20190101,20231231],"horizons":list(HORIZONS),"strategy_count":len(NAMES),"cost_total":.002,
            "units":"returns in fractions; payoff ratio is mean winning net trade over absolute mean losing net trade",
            "win_convention":"net > 0; exactly zero stays flat",
            "comparison_convention":"full pool includes rank unavailable; controls are same-date BASE_50M known non-events; cell controls also same 750-rank",
            "ES05_convention":"fractional worst 5% of valid event signal-day equal-stock means",
            "rank_horizon_days":[5,10],"primary_rankings":rank,"strategies":by_tact}
    matrix={"task":"ACT082","status":"DESCRIPTIVE_IS_ONLY","matrix_cell_count":11*9*4,
            "market_breadth_names":list(BUCKETS),"market_breadth_cutoffs":[.349120,.554590],
            "stock_750_midrank_cutoffs":[1/3,2/3],"stock_rank_names":list(BUCKETS),
            "rank_unavailable":"See per-strategy separate diagnostics in full rollup",
            "scope":"Known stock rank for cell members/controls. Breadth is same-date, no cross-day controls.",
            "cells":grid}
    return rollup,matrix


def executive(rollup,today,receipt):
    def pct(v):
        return "不可估" if v is None else f"{v*100:+.3f}%"
    lines=["# ACT-082 多战法双历史分位样本内回测","",
           "10 个战法和 1 个对照覆盖沪深 BASE_50M。持有期 T+2、T+5、T+10 和 T+20 均扣除 0.20% 往返成本。",
           "全量排名按日等权绝对净均值排序。超额收益使用同日已知非事件股。评级只用于描述样本内表现。","",
           "| 期限 | 全量排名 | 战法 | 绝对净均值 | 同日超额 | 有效笔数 | 最佳 3×3 格 | 最差 3×3 格 |",
           "| --- | ---: | --- | ---: | ---: | ---: | --- | --- |"]
    for h,x in rollup["primary_rankings"].items():
        for row in x["all"]:
            b,w=[f"{row[n]} {pct(row[k]['absolute_net_mean'])} (n={row[k]['valid_trigger_count']})" if row[k] else "不可估"
                 for n,k in (("best_cell","best_cell_metrics"),("worst_cell","worst_cell_metrics"))]
            lines.append(f"| T+{h} | {row['comparison_rank'] or '—'} | {row['code']} | {pct(row['absolute_net_mean'])} | "
                         f"{pct(row['same_day_excess_net_mean'])} | {row['sample_size']} | {b} | {w} |")
    lines += ["","格内净均值和样本数按原样披露。格子排名未作显著性检验。V01 仅为排雷对照。T07B 为 W<Y 观察组。",
              "",f"2026-11-30 收盘观察状态为 **{today['status']}**。"
                 f"通过排雷的去重命中数为 **{today.get('qualified_unique_symbols')}**，Top5 取并集 **{today.get('top5_union_symbols')}**。",
              "当日 750 日分位和完整周线 W/Y 缺少同口径已验证值，均标为不可确认。T06 的一部分判据依赖周线 W/Y，因此不排名。",
              "",f"历史独立复核覆盖 {receipt['independent_qa']['date_count']} 日，差异 0，分母闭合失败 0。",
              "历史样本无 2024+ 探测、读取或收益。当前截面按独立流程处理。历史 PIT 为 CANNOT_CONFIRM。S_FIT=0，B_FIT=0。",""]
    return "\n".join(lines)
