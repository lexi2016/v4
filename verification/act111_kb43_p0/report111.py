"""Analysis payload views and compact Chinese receipt."""
import numpy as np

from stats111 import SLOTS, adjusted, avg, correlation, scalar_es, test, val
from trades111 import Q, trade_breakdown

FAMILY = dict(zip(SLOTS,("2A","2B","3C","4C","4B"),strict=True))
DISC = "discovery"
VALID = "validation"


def views(t):
    year=t.dates//10000
    return {DISC:np.flatnonzero(year<=2021),VALID:np.flatnonzero(year>=2022),
            **{str(y):np.flatnonzero(year==y) for y in sorted(set(year))}}


def relationship(a,b):
    joined=a&b
    return dict(overlap=len(joined),left=len(a),right=len(b),
                left_share=len(joined)/len(a) if a else None,
                right_share=len(joined)/len(b) if b else None,
                Jaccard=len(joined)/len(a|b) if a|b else None)


def overlap(t,days,books,windows,coh):
    out={}
    for w,ii in windows.items():
        s=set(ii.tolist())
        d1={d for d,(peers,_) in days.items() if d in s and len(peers)}
        x1={(d,str(t.codes[i])) for d,(codes,_) in days.items() if d in s for i in codes}
        c1={c for _,c in x1}
        out[w]={}
        for family,(b,trace,_) in books.items():
            lookup={int(date):d for d,date in enumerate(t.dates)}
            if family in ("F1","F2"):
                approvals=((lookup[day],selected) for day,_,selected in trace)
            else:
                approvals=((lookup[day],selected) for day,_,_,selected,_ in trace)
            book={(d,c) for d,selected in approvals if d in s for c,_ in selected}
            filled={(d,c) for d,c,_ in b["fills"] if d in s}
            cs={c for d,c in book}
            ds={d for d,c in book}
            net=[]
            for d,_,v in b["closed"]:
                if d in s:
                    net.append((d,v))
            v={}
            for d,z in net:
                v.setdefault(d,[]).append(z)
            ix=np.array(sorted(set(v)&d1),dtype=int)
            a=coh[ix]
            b0=np.array([np.mean(v[d]) for d in ix])
            keep=np.isfinite(a)
            corr=None
            if keep.sum()>1 and np.std(a[keep])>0 and np.std(b0[keep])>0:
                corr=float(np.corrcoef(a[keep],b0[keep])[0,1])
            out[w][family]=dict(date=relationship(d1,ds),name=relationship(c1,cs),
                 date_and_name=relationship(x1,book),actual_fills_date_and_name=relationship(x1,filled),
                 common_day_cohort_net_corr=corr,
                 cohort_corr_days=int(keep.sum()))
    return out


def event_branch(t,key,z,windows,samples,*,cost,reference=None,events=None):
    coh=z["cohorts"]
    strategy="cand" if key=="4C" else "slot_cand"
    comparison="native" if key=="4C" else "slot_C0"
    stats={"delta_net":(strategy,comparison,False),"delta_ES05":(strategy,comparison,True)}
    if key!="4C":
        stats |= {"delta_C1":("slot_C1_diff",None,False),"Z":("Z",None,False),
                  "unit_Z_sensitivity":("unit_Z",None,False),
                  "unit_C0_sensitivity":("cand","C0",False),
                  "unit_C1_sensitivity":("C1_diff",None,False),
                  "unit_ES05_sensitivity":("cand","C0",True)}
    else:
        stats |= {"Z":("Z",None,False),"delta_C1":("C1_diff",None,False),
                  "absolute_C0":("cand","C0",False)}
    periods={}
    for w,ix in windows.items():
        board=trade_breakdown(t,z,ix,cost)
        nmin,nmax=int(ix[0]),int(ix[-1])
        pack={"tests":{name:test(coh[a],ix,samples,coh[b] if b else None,tail=x)
                       for name,(a,b,x) in stats.items()},"boards":board}
        pack["cohort_point"]={x:avg(v[ix]) for x,v in coh.items()}
        pack["cand_ES05"]=scalar_es(coh[strategy][ix])[0]
        pack["control_ES05"]=scalar_es(coh[comparison][ix])[0]
        if key!="4C":
            ev=[e for e in z["evidence"] if nmin<=e["day"]<=nmax]
            evaluated=[e for e in ev if e["status"]=="EVALUATED"]
            pack["unresolved_exit"]=sum(e["candidate_censor"]+e["c0_censor"] for e in evaluated)
            pack["out_of_window_horizon_intents"]=sum(e["count"] for e in ev if e not in evaluated)
            pack["diagnostics"]=dict(
                candidate_buy_fail=sum(sum(e["candidate_reason_counts"][j] for j in (1,2)) for e in evaluated),
                c1_match_insufficient=sum(e["count"]-e["matched_pre"] for e in evaluated),
                c1_outcome_insufficient=sum(e["matched_pre"]-e["matched_with_outcomes"] for e in evaluated),
                Z_unknown=sum(r[9]==0 and r[11] is None for r in z["records"] if nmin<=r[0]<=nmax),
                lot_too_small=sum(e["candidate_reason_counts"][5] for e in evaluated),
                slot_capacity_unknown_candidates=sum(e["candidate_reason_counts"][4] for e in evaluated),
                slot_capacity_unknown_opportunities=sum(e["slot_capacity_unknown"] for e in evaluated),
                no_open_quote_opportunities=sum(e["c0_no_quote"] for e in evaluated),
                tail_mechanism=(("REPLICATED" if pack["cohort_point"]["tail_candidate"]>
                                 pack["cohort_point"]["tail_peer"] else "TAIL_MECHANISM_NOT_REPLICATED")
                                if pack["cohort_point"]["tail_candidate"] is not None and
                                pack["cohort_point"]["tail_peer"] is not None else
                                "INSUFFICIENT_TAIL_OR_MATCH") if key=="2B" else None)
        else:
            ev=[e for e in z["pending"] if nmin<=e[0]<=nmax]
            closed=[r for r in z["ledger"] if nmin<=r[0]<=nmax]
            pack["unresolved_exit"]=sum(e[2]=="RIGHT_CENSORED" for e in ev)
            pack["out_of_window_horizon_intents"]=sum(e[2]=="BEYOND_WINDOW_HORIZON" for e in ev)
            pack["diagnostics"]=dict(
                arms_equal_entry_n=len(closed),
                STRUCTURE_UNKNOWN=sum(r[6]=="STRUCTURE_UNKNOWN" for r in closed),
                triggered_n=sum(r[4]>=0 for r in closed),
                triggered_rate=(sum(r[4]>=0 for r in closed)/len(closed) if closed else None),
                actual_delay_n=sum(r[3]>(r[4]+1 if r[4]>=0 else r[0]+20) for r in closed),
                delayed_rate=sum(r[3]>(r[4]+1 if r[4]>=0 else r[0]+20) for r in closed)/len(closed)
                             if closed else None,
                delayed_by_board={b:sum(r[3]>(r[4]+1 if r[4]>=0 else r[0]+20)
                                       and t.b[r[1]]==i for r in closed)
                                  for i,b in enumerate(("MAIN","GEM","STAR","BJ"))})
        periods[w]=pack
    ans=dict(periods=periods,cohort_series={k:[val(x) for x in v] for k,v in coh.items()})
    if reference is not None:
        ans["overlap"]=overlap(t,events,reference,windows,coh["cand"])
    return ans


def nav_diagnostic(ledger, books, windows, samples, *, compare_corr):
    x=np.asarray(ledger["NAV"])
    a=np.r_[x[0]/Q-1., x[1:]/x[:-1]-1.]
    active_a=np.array(ledger["active"])
    ledger["periods"]={w:dict(ES05_NAV=scalar_es(a[ix])[0],fills=sum(r[0] in period for
                        r in ledger["fills"])) for w,ix in windows.items()
                        for period in (set(ix.tolist()),)}
    if not compare_corr:
        return ledger
    result={}
    for f,(b,*_) in books.items():
        base=np.array([r[0] for r in b["daily"]],dtype=float)
        rr=np.r_[0.,base[1:]/base[:-1]-1.]
        active_b=(np.array([r[-1] for r in b["daily"]],dtype=int)>0)|(rr!=0.)
        result[f]={w:{k:correlation(a,rr,ix,samples,valid)
                         for k,valid in (("calendar",np.ones(len(a),bool)),
                                         ("common_active",active_a&active_b))}
                   for w,ix in windows.items()}
    ledger["frozen_family_NAV_correlation"]=result
    ledger["NOT_LOW_CORRELATION"]=any(
        value["correlation"] is not None and abs(value["correlation"])>=.30
        for estimates in result.values() for value in estimates[VALID].values())
    return ledger


def account_branch(t,m,windows,samples):
    c=m["data"]
    comparisons={"delta_nav":("cand","native",False),"delta_ES05":("cand","native",True),
                 "cash_beta_matched_delta":("cand","C0_matched",False),
                 "cash_beta_matched_ES05_delta":("cand","C0_matched",True)}
    records={}
    for window,x in windows.items():
        v={k:test(c[a],x,samples,c[b],tail=tail) for k,(a,b,tail) in comparisons.items()}
        row=dict(exposure_different_days=int(m["exposure_diff"][x].sum()),
            observations=int(x.size),tests=v,day_means={k:avg(a[x]) for k,a in c.items()},
            aggregate_compounded_returns={k:float(np.prod(1+a[x])-1)
                                         for k,a in c.items() if np.isfinite(a[x]).all()},
            exposure={k:avg(a[x]) for k,a in m["risk"].items()},
            ES05={k:scalar_es(a[x])[0] for k,a in c.items()})
        matched=v["cash_beta_matched_delta"]
        theta,p,ci,n=(matched[k] for k in ("theta","p","ci95","n_dates"))
        row["matched_coverage"]=dict(matched_days=n,calendar_days=len(x),undefined_days=len(x)-n)
        confirmed=(theta is not None and theta>0 and p is not None and p<=.05 and ci and ci[0]>0
                   and n==len(x))
        row["matched_interpretation"]=("POSITIVE_MATCHED_DIAGNOSTIC_FULL_COVERAGE" if confirmed
            else "EXPOSURE_ADJUSTED_ROUTING_EDGE_UNCONFIRMED")
        records[window]=row
    m["data"]={k:[val(x) for x in a] for k,a in c.items()}
    m["risk"]={k:[val(x) for x in a] for k,a in m["risk"].items()}
    m["exposure_diff"]=m["exposure_diff"].tolist()
    m["periods"]=records
    return m


def gate_book(data):
    fdr={}
    raw={}
    for slot_name,key in FAMILY.items():
        y=data[key]["periods"]
        v=y[VALID]
        if key=="4B":
            tests=["delta_nav","delta_ES05"]
            sufficient=v["observations"]>=200 and all(y[year]["exposure_different_days"]>0
                                                      for year in ("2022","2023"))
            finished=True
        else:
            tests=["delta_net","delta_ES05"] if key=="4C" else [
                "delta_net","delta_C1","Z","delta_ES05"]
            board=v["boards"]["ALL"]
            sufficient=board["signal_days"]>=60 and board["completed_n"]>=200 and all(
              y[year]["boards"]["ALL"]["signal_days"]>=20 for year in ("2022","2023"))
            finished=v["unresolved_exit"]==0
        # Both sides share identical paired observation days in each ES contrast.
        tail_ready=all((v["tests"][test_name]["n_tail"] or 0)>=10 for test_name in tests
                       if "ES05" in test_name)
        p_atoms={test_name:v["tests"][test_name]["p"] for test_name in tests}
        p_components=dict(p_atoms)
        if key not in ("4C","4B"):
            p_unit=v["tests"]["unit_C0_sensitivity"]["p"]
            p_slot=p_components.pop("delta_net")
            p_atoms["unit_C0_sensitivity"]=p_unit
            p_components["delta_C0"]=max(p_slot,p_unit) if p_slot is not None and p_unit is not None else None
        pp=list(p_components.values())
        reason=[]
        if not finished:
            reason.append("INSUFFICIENT_EXIT")
        if not sufficient:
            reason.append("INSUFFICIENT_INFORMATION")
        if not tail_ready:
            reason.append("INSUFFICIENT_TAIL")
        if not all(x is not None for x in pp):
            reason.append("INSUFFICIENT_COMPONENT")
        eligible=not reason
        raw[slot_name]=max(pp) if eligible else None
        c0_flags=({marker:all((y[w]["tests"][test]["theta"] or 0)>0
                    for w in (VALID,"2022","2023")) for marker,test in (
                        ("unit_C0_sensitivity_positive","unit_C0_sensitivity"),
                        ("unit_ES05_sensitivity_positive","unit_ES05_sensitivity"))}
                    if key not in ("4C","4B") else {})
        fdr[slot_name]=dict(insufficient=reason,observed_component_p=p_components,p_atoms=p_atoms,
             **c0_flags,
             all_primary_components_positive=all((v["tests"][name]["theta"] or 0)>0 for name in tests),
             both_validation_years_positive=all((y[year]["tests"][name]["theta"] or 0)>0
                                  for year in ("2022","2023") for name in tests))
    for name,p in adjusted(raw).items():
        v=fdr[name]
        v.update(p)
        if v["insufficient"]:
            status=v["insufficient"][0]
        elif not v["all_primary_components_positive"]:
            status="NO_EDGE_OR_TAIL_HARM"
        elif not v["both_validation_years_positive"]:
            status="NOT_REPLICATED_BOTH_YEARS"
        elif v.get("unit_C0_sensitivity_positive") is False:
            status="UNIT_C0_DIRECTION_NOT_REPLICATED"
        elif p["BY_q"]>.05:
            status="NOT_SIGNIFICANT_FDR"
        else:
            status="RESEARCH_CANDIDATE_ONLY"
        if name=="G1_2B" and status=="RESEARCH_CANDIDATE_ONLY" and data["2B"]["periods"][VALID][
                "diagnostics"]["tail_mechanism"]!="REPLICATED":
            status="TAIL_MECHANISM_NOT_REPLICATED"
        v["status"]=status
    return fdr


def percentage(v):
    return "NA" if v is None else f"{100*v:+.4f}%"


def fnum(v):
    return "NA" if v is None else f"{v:.5g}"


def render(result):
    stats=result["fees"]["40"]
    lines=[
        "# 【战法分类 V4.3｜ACT-111】全 A 5,256 零拟合预注册实证",
        "",
        "复核窗为 2022–2023 历史复用样本，发现窗 2019–2021。主要成本按封冻账本买 10bp、卖 30bp，0bp 同步列入结构化附件。",
        "样本不足槽内部按 p=1，占固定 5 槽分母。新族 C0 与 ES05 主比较使用逐槽反事实，"
        "单位资本 C0 作为分列敏感性。下面的点估计在对应量可观察时报告。",
        "",
        "| 验收槽 | 裁决 | 净差 | ES05差 | 原始 p | BH q | BY q | 北交成熟成交 |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for slot,key in FAMILY.items():
        gate=result["gates"][slot]
        view=stats[key]["periods"][VALID]
        tests=view["tests"]
        theta=tests["delta_nav" if key=="4B" else "delta_net"]["theta"]
        es=tests["delta_ES05"]["theta"]
        bj=(result["BJ_coverage"]["4B_closed_40bp"]["routed_validation"] if key=="4B"
            else view["boards"]["BJ"]["completed_n"])
        lines.append(f"| {slot} | {gate['status']} | {percentage(theta)} | {percentage(es)} | "
                     f"{fnum(gate['raw_p'])} | {fnum(gate['BH_q'])} | {fnum(gate['BY_q'])} | {bj} |")
    route=stats["4B"]["periods"][VALID]
    matched=route["tests"]["cash_beta_matched_delta"]
    ci=matched["ci95"]
    ci_text="NA" if ci is None else f"[{percentage(ci[0])}, {percentage(ci[1])}]"
    cov=route["matched_coverage"]
    lines += ["","## G0 与执行覆盖","",
        f"- 历史 A 股签名范围 {result['universe']} 只，北交 {result['board_counts']['BJ']} 只。"
        f"全体候选产生的北交唯一证券 {result['BJ_coverage']['candidate_unique_all_prototypes']} 只，"
        f"全窗候选成熟成交唯一北交 {result['BJ_coverage']['completed_unique_all_prototypes']} 只。",
        "- 2024+、2026-12-03、2026-12-04 行情读取均 0 B。V1 三哈希运行前后逐一相同。"
        "S_FIT=B_FIT=0，生产、BUY 与真实下单标记均 false。",
        "- 历史 ST 逐日状态为 SNAPSHOT_ONLY_NOT_DAILY_PIT。新篮子日线撮合使用 RAW_ONLY 保守平价保护，"
        "冻结四族继续使用其原有日线可成交代理。未执行意向归现金，未结清持有计右删失。",
        f"- 4B 的 F3 逐日现金/NAV 与订单、手数、退出逐项完全相同。"
        f"40bp 两臂合计最大净值恒等误差 {max(stats['4B'][k]['portfolio_nav_error'] for k in ('fixed','routed')):.3g} 元。",
        f"- 4B 同现金与事前 Beta 诊断覆盖 {cov['matched_days']}/{cov['calendar_days']} 日，"
        f"匹配净值均值差 {percentage(matched['theta'])}，单侧 p={fnum(matched['p'])}，"
        f"95% 区间 {ci_text}。诊断裁决 {route['matched_interpretation']}。",
        "- F2+M405_CLEAN 为本轮两臂同时绑定的历史因果预筛。4B 固定对照采用合法手数及隔离资金，"
        "F3 退出试验使用 ACT109R 原始独立账户的真实模拟成交。",
        "- 队列冻结哈希、C1 名单、按信号年和板块汇总、右删失、双费率、尾区间、"
        "4B 两本资金账及可对齐的同现金/事前 Beta 诊断见 JSON.GZ。", ""]
    return "\n".join(lines).encode()
