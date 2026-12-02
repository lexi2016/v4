#!/usr/bin/env python3
"""ACT095 read-only bounded data run and auditable two-file report."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "act094_four_arms"))
import run_four_arms as old
from bound_data import FIRST, ALIGN, LAST, bind_sources, file_sha
from checks095 import fixtures
from evaluation import (
    account_window, common_excess, dynamic_pairs, fixed_pairs, gates, paired_window,
    span_years, static_numbers,
)
from extension import CLOSE, benchmark_for, simulate
from portfolio import metrics
from rules095 import AW, FT, EXT, TESTS, COHORTS, brake_days, collect, simulate_fixed

OUT = HERE.parents[2] / "output"
STEM = "ACT095_RSI_V43_20261202"
PROFILE = "ACT095_SCOPE.sb"
SETUP = "ACT095_PREFLIGHT.json"
CANARY = "ACT095_CANARY.json"
COMPUTED = "ACT095_COMPUTED.json"
DISPATCH = OUT / "ACT095_DRIVE_DISPATCH.txt"
DISPATCH_SHA = "ba9d14e878759ada43d646844930aa43d1fb93a8f07840b00b5f76823cf17991"
METHOD = HERE / "ACT095_METHOD_FREEZE.md"
METHOD_SHA = "996c4e2ef3456ea33ac7033dbaf272369267f775a24db0415dfdacd5853c2df5"
BINDINGS = {
    old.ANCHOR: (old.ARCHIVE, old.ANCHOR_SHA, 3_377_621),
    "ACT094_V43_FOUR_ARMS_20261202.json": (
        Path("/Users/lexi/Desktop/待删除文件夹/ACT094_V43_FOUR_ARMS_20261202/output"),
        "60b3b1532153e038b307f094b4e9ca5a6ad07052ac5a7bffa85570a03f0b335d", 6_546_560),
}
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False, buy_gate_updated=False, orders_sent=False)
BOOKS = old.ORIGINAL
LEGACY = old.LEGACY
WINDOWS = {"main": FIRST, "pft": ALIGN}
BASE = "c3279b14b7b6ec46d7a8f1ba343c73db1a7890c0"


def sandbox():
    read = [f'(subpath {json.dumps(str(d),ensure_ascii=False)})'
            for d in (HERE, HERE.parent / "act094_four_arms")]
    read += [f'(literal {json.dumps(str(root/name),ensure_ascii=False)})'
             for name,(root,_,_) in BINDINGS.items()]
    return old.prior.sandbox(OUT) + "\n(allow file-read-data " + " ".join(read) + ")\n"


def scope():
    if OUT.resolve() != OUT or not OUT.is_dir() or old.prior.PHANTOM.exists():
        raise ValueError("unexpected ACT095 path or phantom exists")
    if GUARDS != old.GUARDS or file_sha(DISPATCH) != DISPATCH_SHA or file_sha(METHOD) != METHOD_SHA:
        raise ValueError("guard, dispatch, or frozen method bytes changed")
    for name,(path,digest,size) in BINDINGS.items():
        local = OUT/name
        if local.resolve() != path/name or local.stat().st_size != size or file_sha(local) != digest:
            raise ValueError(f"pinned signed input changed: {name}")
    if file_sha(OUT/old.prior.PROJECTION) != old.prior.PROJECTION_SHA or file_sha(OUT/old.prior.CONTRACT) != old.prior.CONTRACT_SHA:
        raise ValueError("pinned restricted industry projection or prior contract changed")
    return json.loads((OUT/old.prior.CONTRACT).read_bytes())


def v1(contract):
    pins = old.protected_v1()
    if pins != contract["sources"]["v1_sha256"]:
        raise ValueError("ACT086 V1 frozen source fingerprint changed")
    return pins


def admit(contract):
    pre = json.loads((OUT/SETUP).read_bytes())
    profile_sha = file_sha(OUT/PROFILE)
    if (pre["v1_before"] != contract["sources"]["v1_sha256"]
            or pre["profile_sha"] != profile_sha or (OUT/PROFILE).read_text() != sandbox()):
        raise ValueError("preflight and actual sandbox profile differ")
    _, mapping, refs, raw = old.prior.load_pins(OUT)
    a93, a94 = tuple(json.loads((OUT/name).read_bytes()) for name in BINDINGS)
    for ancestor, name in ((a93, "act093_evo"), (a94, "act094_four_arms")):
        if {k:ancestor[k] for k in GUARDS} != GUARDS:
            raise ValueError("signed artifact governance conditions differ")
        if ancestor["inputs"]["Dot_V580_projection_sha256"] != old.prior.PROJECTION_SHA:
            raise ValueError("signed projection identity differs")
        for filename,h in ancestor["inputs"]["source_code_sha256"].items():
            if file_sha(HERE.parent/name/filename) != h:
                raise ValueError(f"signed ancestor code bytes changed: {name}/{filename}")
    state, entries, candidates, _, probes, sealed = bind_sources(old.prior.PHANTOM/"logical_child")
    source, _ = old.prior.act092.module_refs()
    denied = {"original_consolidated_dot_read_denied": ("file-read-data", raw),
              "provisional_status_read_denied": ("file-read-data", OUT/"ST_ASOF_PROJECTION.json"),
              "provisional_status_dir_denied": ("file-read-data", OUT/"status_source"),
              "ACT086_canonical_recorder_read_denied": ("file-read-data", old.V1_SOURCE),
              "unapproved_source_write_denied": ("file-write-data", HERE)}
    probes.update({k:source.sandbox_check(op,path)==1 for k,(op,path) in denied.items()})
    probes["output_write_allowed"] = source.sandbox_check("file-write-data", OUT) == 0
    if not all(probes.values()):
        raise ValueError("physical sandbox probes failed: "+str([k for k,v in probes.items() if not v]))
    dates = state["dates"]
    if (len(entries), sum(e["valid_prefix_bytes"] for e,_ in entries), len(dates), len(dates[dates.index(ALIGN):]), dates[-1]) != (
            4451,416898976,1214,959,LAST):
        raise ValueError("pinned price budget, cutoff, or dual-window date count changed")
    if (state["pins"] != {k:a93["inputs"][k] for k in state["pins"]}
            or sealed != a93["inputs"]["ACT084_sealed_tape_sha256"]
            or sealed != a94["inputs"]["ACT084_frozen_signal_tape_sha256"]):
        raise ValueError("price, universe, or signal tape lineages disagree")
    return state, entries, candidates, mapping, refs, a93, a94, probes, sealed


def check_any(condition, text):
    if not condition:
        raise ValueError(text)


def canary(data):
    state, entries, candidates, _, _, a93, a94, probes, _ = data
    checks = fixtures()
    prices, facts, bm, receipt = collect(state, entries, candidates, 3, examples=True)
    d0 = state["dates"]
    acc = bm[10]
    for d, count in enumerate(acc["paired_counts"]):
        values = [q["close"][d+10]/q["open"][d+1] for q in prices.values()
                  if q["buy"][d+1] and q["sell"][d+10]]
        check_any(count == len(values) and np.isclose(acc["gross"][d], sum(values), rtol=1e-15, atol=1e-15),
                  "bounded sample same-D T+10 comparator changed")
    checks.append("four exact real native prefixes and direct same-D T+10 arithmetic")
    comparisons = 0
    for code, p in prices.items():
        for d in range(20,len(d0)):
            close = p["close"][d-20:d+1]
            value = facts[code]["id20"][d]
            expected = (-np.sign(close[-1]-close[0])*np.sum(np.sign(np.diff(close)))/20.
                        if np.isfinite(close).all() else np.nan)
            check_any(np.isnan(value) if np.isnan(expected) else value == expected,
                      "D-inclusive ACT095 FIP varied from independently recomputed literal formula")
            comparisons += bool(np.isfinite(value))
    check_any(comparisons > 0 and receipt["symbols"] == 4 and receipt["prohibited_2024_plus_bytes"] == 0,
              "canary sample legal source accounting failed")
    checks.append("FIP and missing bars on four actual adjusted price clocks")
    for arm in (AW,FT):
        for fee in ("40","20"):
            for window,first in WINDOWS.items():
                q = a93["ledger"][f"{fee}_H10_{arm}"]["account_daily"][d0.index(first):]
                x = [row[11]-row[12] for row in q if row[11] is not None]
                check_any(np.isclose(np.mean(x),a93["windows"][window][fee]["10"][arm]["excess_vs_all_A_T10"],
                                     rtol=0.,atol=1e-14), "signed ACT093 canary arithmetic differs")
                y = a94["accounts_audit"][fee][arm]["daily_nav_and_nominal"][d0.index(first):]
                x = [row[2]-q[j][12] for j,row in enumerate(y) if row[2] is not None]
                check_any(np.isclose(np.mean(x),a94["windows"][window][fee][arm]["excess_vs_all_A_T10"],
                                     rtol=0.,atol=1e-14), "signed ACT094 canary arithmetic differs")
    checks.append("both dual-cost dual-window inputs independently re-aggregated on signed trade rows")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",checks=checks,source=receipt,
                                    sandbox=probes,observed_real_id20=comparisons))
    print(f"ACT095 CANARY_PASS checks={len(checks)}", flush=True)


def exact_match(bp, state, px, mapping, planned, promoted, benchmark, a93, a94, cd5):
    dates,breadth = state["dates"],state["breadth"]
    fee = str(bp)
    proof = {}
    for arm in (AW,FT):
        orig,_,hashed = old.old.run_one(arm,10,bp,dates,breadth,planned[arm],px,mapping,promoted)
        orig_audit = old.cash_tape(orig,dates,benchmark)
        match93 = old.tape_check(orig_audit,a93["ledger"][f"{fee}_H10_{arm}"],arm)
        match93["windows"] = {}
        match93["engine_sha256"] = hashed
        replay = old.cash_tape(cd5[arm],dates,benchmark)
        digest = sha256(json.dumps(replay,sort_keys=True).encode()).hexdigest()
        signed = a94["accounts_audit"][fee][arm]
        check_any(digest==signed["cash_audit_sha256"]
                  and [[x[1],x[10],x[11]] for x in replay["account_daily"]]==signed["daily_nav_and_nominal"]
                  and replay["attempts"]==signed["attempts"] and replay["rejected"]==signed["rejected"],
                  f"ACT094 CD5 exact daily replay differed: {fee} {arm}")
        match94 = dict(status="EXACT_EQUAL",daily_rows=len(replay["account_daily"]),cash_audit_sha256=digest,windows={})
        for window,first in WINDOWS.items():
            m = LEGACY.summarize(orig,dates,benchmark,bp,first)
            m["top1_daily_excess_trim"] = old.trim_excess(orig,dates,benchmark,first)
            m["high_slice"] = old.prior.high_slice(dates,breadth,orig,benchmark,first)
            check_any(m==a93["windows"][window][fee]["10"][arm],
                      f"ACT093 exact {arm} {fee} {window} drift")
            match93["windows"][window] = dict(status="EXACT_EQUAL",fields=len(m),metrics=static_numbers(m))
            m = metrics(cd5[arm],dates,breadth,benchmark,bp,first)
            expected = a94["windows"][window][fee][arm]
            check_any(m=={k:expected[k] for k in m} and set(expected)-set(m)=={"daily_nav_return_pearson"},
                      f"ACT094 exact {arm} {fee} {window} drift")
            match94["windows"][window] = dict(status="EXACT_EQUAL",fields=len(m),metrics=static_numbers(m))
        proof[arm] = {"ACT093":match93,"ACT094":match94}
    return proof


def trace_digest(values):
    return sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()


def build_metrics(book, pair, dates, breadth, bench, bp, label, first):
    start = dates.index(first)
    z = account_window(book,dates,start,len(dates)-1)
    z.update(paired_window(pair,dates,start,len(dates)-1))
    if label != EXT:
        rec = metrics(book,dates,breadth,bench,bp,first)
        z.update(static_numbers(rec))
        z["fixed_horizon_signed_conventions"] = rec
    z["annual"] = {}
    for year,(d0,d1) in span_years(dates,first).items():
        r = account_window(book,dates,d0,d1)
        r.update(paired_window(pair,dates,d0,d1))
        z["annual"][year] = r
    return z


def compute(data, workers):
    start = time.monotonic()
    state, entries, candidates, mapping, refs, a93, a94, probes, sealed = data
    can = json.loads((OUT/CANARY).read_bytes())
    check_any(can["status"] == "CANARY_PASS" and can["sandbox"] == probes, "real canary not verified")
    dates,breadth = state["dates"],state["breadth"]
    px,facts,acc,receipt = collect(state,entries,candidates,workers)
    check_any(receipt == a93["qa"]["source"] == a94["qa"]["source"], "fixed source accounting does not match both signed runs")
    bm = old.prior.benchmark_view(dates,acc[10],10)
    bm_sha = old.digest_bench(bm,refs,a93)
    check_any(bm==a94["benchmark_H10"],"ACT094 exact independent H10 benchmark failed")
    veto,promoted,_ = old.old.heat_state(px,facts,mapping,len(dates))
    planned,_,_ = old.old.prepared(candidates,px,facts,breadth,veto,promoted)
    run = {}
    audit = {}
    for bp in LEGACY.COSTS:
        accounts,audits = {},{}
        for label in COHORTS[:-1]:
            book,evidence,engine = simulate_fixed(label,bp,dates,breadth,planned,px,facts,mapping,promoted)
            accounts[label] = book
            audits[label] = dict(**evidence, engine_sha256=engine)
        accounts[EXT],audits[EXT] = simulate(bp,dates,breadth,planned,px,facts,mapping,promoted)
        run[bp] = accounts
        audit[bp] = audits
    dynamic = benchmark_for([run[bp][EXT]["endpoints"] for bp in LEGACY.COSTS],px,bm)
    windows = {w:{} for w in WINDOWS}
    parity = {}
    for bp in LEGACY.COSTS:
        fee = str(bp)
        bench = np.asarray(bm["net_by_cost"][fee])
        books = run[bp]
        parity[fee] = exact_match(bp,state,px,mapping,planned,promoted,bench,a93,a94,books)
        for label,b in books.items():
            tape = old.cash_tape(b,dates,bench)
            audit[bp][label]["cash_ledger_sha256"] = trace_digest(tape)
            audit[bp][label]["attempts"] = b["attempts"]
            audit[bp][label]["rejected"] = b["rejected"]
            audit[bp][label]["fill_delay_total_sessions"] = b["delayed_total_sessions"]
            audit[bp][label]["terminal_inventory"] = b["closing_inventory_count"]
            audit[bp][label]["maximum_cash_identity_error_cny"] = b["largest_cash_identity_error"]
        per_day = {label:fixed_pairs(b,bench) for label,b in books.items() if label != EXT}
        per_day[EXT], diagnostic = dynamic_pairs(books[EXT],dynamic,bench,bp)
        for window,first in WINDOWS.items():
            count = len(dates)-1
            block = {label:build_metrics(b,per_day[label],dates,breadth,bench,bp,label,first) for label,b in books.items()}
            block[EXT]["D10_EXECUTED_SUBSET_DIAGNOSTIC"] = paired_window(diagnostic,dates,dates.index(first),count)
            for label in COHORTS:
                block[label]["2022_common_D_diagnostic_vs_AW"] = common_excess(
                    per_day[label],per_day[AW],dates,20220101,20221231)
            windows[window][fee] = block
        for label, t in audit[bp].items():
            t["days"] = [[row[0],*per_day[label].get(i,(None,None,0))] for i,row in enumerate(books[label]["daily"])]
        print(f"ACT095 EVALUATED {fee}bp seven books including dynamic benchmark",flush=True)
    oracle = {f"{span}_{mode}":[[dates[d],v,n] for d,(v,n) in records.items()]
              for (span,mode),records in dynamic.items() if (span,mode)!=(10,CLOSE)}
    approved = {
        "source_market_bytes_are_locked": receipt["actual_prefix_bytes"]==416898976 and receipt["symbols"]==4451,
        "prohibited_2024_plus_bytes_zero": receipt["prohibited_2024_plus_bytes"]==0,
        "no_synthetic_bars": receipt["synthetic_bars"]==0,
        "zero_S_FIT_and_B_FIT": GUARDS["S_FIT"]==GUARDS["B_FIT"]==0,
        "no_production_buy_or_orders": not any(GUARDS[x] for x in ("PRODUCTION_ALLOWED","buy_gate_updated","orders_sent")),
        "research_only": GUARDS["RESEARCH_ONLY"],
        "sandbox_verified": all(probes.values()),
        "ACT093_and_ACT094_AW_FT_exact": all(z["status"]=="EXACT_EQUAL"
                                                 for fee in parity.values() for arm in fee.values() for z in arm.values())
    }
    check_any(all(approved.values()), "governance or exact replay failure")
    result = dict(task="ACT-095",status="COMPUTED_SELF_QA_PASS",**GUARDS,
                  inputs=dict(**state["pins"],base_commit=BASE,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                              ACT093_file_id="1JyqFjk_uxo1qIw9bB_eX-n5l7xo6jh9n",ACT093_sha256=old.ANCHOR_SHA,
                              ACT094_file_id="1RnyZqPMncCf8f5prla5fosPIAN9oouOO",ACT094_sha256=next(reversed(BINDINGS.values()))[1],
                              Dot_V580_file_id=old.prior.DOT_ID,Dot_V580_original_sha256=old.prior.DOT_SHA,
                              Dot_V580_projection_sha256=old.prior.PROJECTION_SHA,ACT084_frozen_signal_tape_sha256=sealed,
                              source_code_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))}),
                  methodology=METHOD.read_text(),
                  qa=dict(source=receipt,sandbox=probes,profile_sha256=file_sha(OUT/PROFILE),
                          canary_sha256=file_sha(OUT/CANARY),ACT086_V1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],
                          signed_replays=parity,benchmark_H10_exact_sha256=bm_sha,
                          original_consolidated_dot_BYTES_read=0,provisional_status_bytes_read=0,gate_inputs=approved),
                  dates=dates,breadth=breadth.tolist(),brake_days=[d for d,v in zip(dates,brake_days(breadth),strict=True) if v],
                  benchmark_H10=bm,alternating_exit_all_A_gross_columns=["signal_D","mean_gross_ratio","eligible_count"],
                  EXT30_matched_horizon_benchmark=oracle,audit_daily_columns=["close_NAV","nominal_mean_net","paired_AllA_mean","nominal_count"],
                  account_audits=audit,windows=windows,
                  resources=dict(workers=workers,wall_seconds=time.monotonic()-start,
                                 max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,runtime=sys.executable))
    BOOKS.write_json(OUT/COMPUTED,result)


def pct(x, signed=False):
    return "N/A" if x is None else (f"{x:+.4%}" if signed else f"{x:.4%}")


def calmar(x):
    return "N/A" if x is None else f"{x:.4f}"


def report(result):
    win = result["windows"]
    labels = AW,FT,*TESTS
    lines = ["# ACT-095 RSI 三臂正交消融", "",
             "主窗 2019-01-02 至 2023-12-29（1,214 日），PFT 2020-01-17 至 2023-12-29（959 日）。每格 40/20bp。ES05 为配对信号日名义收益尾均，NAV ES05 见 JSON。2022 硬门同时比较当年 NAV 年化与各自配对全 A 超额。",
             "",
             "| 对照/试验 | 主窗超额 | PFT 超额 | 主窗/PFT 去 Top1% 超额 | 主窗/PFT ES05 | 主窗/PFT MaxDD | 主窗/PFT CAGR | 主窗/PFT Calmar | 逐年超额 2019→2023（主窗年度切片） | 40bp 晋级门 |",
             "|---|---:|---:|---|---|---|---|---|---|---|"]
    for label in labels:
        def dual(window, key, fmt):
            return "/".join(fmt(win[window][fee][label][key]) for fee in ("40","20"))
        def stacked(key, fmt=pct):
            return f"{dual('main',key,fmt)}<br>{dual('pft',key,fmt)}"
        year_text = " · ".join(
            f"{y} "+"/".join(pct(win["main"][fee][label]["annual"][str(y)]["paired_excess"],True)
                            for fee in ("40","20"))
            for y in range(2019,2024))
        g = result["promotion_40bp"].get(label)
        verdict = "签名对照"
        if g is not None:
            failed = "、".join(k for k,v in g["combined"].items() if not v)
            verdict = f"{g['status']}（{failed}）" if failed else "PASS（V4.3-CANDIDATE）"
        lines.append(
            f"| {label} | {dual('main','paired_excess',lambda x:pct(x,True))} | {dual('pft','paired_excess',lambda x:pct(x,True))} "
            f"| {stacked('paired_excess_trim_top1',lambda x:pct(x,True))} | {stacked('ES05_paired_nominal_daily')} "
            f"| {stacked('MaxDD')} | {stacked('account_CAGR')} | {stacked('Calmar',calmar)} | {year_text} | {verdict} |")
    lines += ["", "ACT093 与 ACT094 的 AW/FT 各自原口径全部逐值一致。静态账户按固定 D+10 配对。EXT30 逐笔按同 D、同实际可执行计划间距及开收盘类型与全 A 配对，强制结算顺延只计入 NAV。",
              "",
              "4,451 个锁定日线前缀读取 416,898,976 B，最晚 2023-12-29，2024+ 读取 0 B，ACT086 V1 三件套前后 SHA-256 一致。S_FIT=B_FIT=0，生产关闭。"]
    return "\n".join(lines)+"\n"


def finish(contract):
    x = json.loads((OUT/COMPUTED).read_bytes())
    current = v1(contract)
    check_any(x["qa"]["ACT086_V1_before"]==current, "ACT086 V1 changed across full execution")
    x["qa"]["ACT086_V1_after"] = current
    x["qa"]["gate_inputs"]["ACT086_V1_unchanged"] = True
    m,p = x["windows"]["main"]["40"],x["windows"]["pft"]["40"]
    x["promotion_40bp"] = {label:gates(p[label],m[label],m[label]["annual"]["2022"],p[AW],m[AW],m[AW]["annual"]["2022"],
                                      x["qa"]["gate_inputs"]) for label in TESTS}
    BOOKS.write_json(OUT/(STEM+".json"),x)
    BOOKS.write_new(OUT/(STEM+".md"),report(x))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage",choices=("preflight","canary","compute","finalize"))
    parser.add_argument("--workers",type=int,default=6)
    args = parser.parse_args()
    contract = scope()
    if args.stage=="preflight":
        initial = v1(contract)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=initial,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif args.stage=="finalize":
        finish(contract)
    else:
        check_any(1<=args.workers<=14, "invalid ACT095 native worker budget")
        data = admit(contract)
        if args.stage=="canary":
            canary(data)
        else:
            compute(data,args.workers)


if __name__ == "__main__":
    main()
