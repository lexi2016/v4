"""Run one preregistered ACT-104R1 with isolated phases and deterministic output."""
from argparse import ArgumentParser
from pathlib import Path
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scope104 import (
    LIMIT, METHOD, METHOD_SHA, NATIVE, OUT, STEM, contract, digest, expected_codes, read_json,
    sandbox, v1_hashes, write_json, admit, require,
)

PRE = OUT / "ACT104R1_PREFLIGHT.json"
CANARY = OUT / "ACT104R1_CANARY.json"
CALCULATED = OUT / "ACT104R1_COMPUTED.json"
READY = OUT / "ACT104R1_WRITER_SELF_QA.json"
SAMPLE = ("000001.SZ", "300750.SZ", "600000.SH")


def codes_for(phase):
    if phase == "canary":
        require(all(c in read_json(PRE)["codes"] for c in SAMPLE), "canary is not a certified subset")
        return SAMPLE
    if phase == "full":
        return read_json(PRE)["codes"]
    return ()


def main():
    parser = ArgumentParser()
    parser.add_argument("action", choices=("profile", "prepare", "canary", "full", "seal"))
    parser.add_argument("profile_for", nargs="?", choices=("prepare", "canary", "full", "seal"))
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.action == "profile":
        profile = OUT / (args.profile_for + ".sb")
        with profile.open("x", encoding="utf-8") as f:
            f.write(sandbox(args.profile_for, codes_for(args.profile_for)))
        return
    if args.action == "prepare":
        before = v1_hashes(contract())
        result = dict(method_sha256=digest(METHOD), v1_before=before, codes=expected_codes(), raw_reads=0,
                      runtime=sys.executable, pid=os.getpid(), profile_sha256=digest(OUT / "prepare.sb"))
        write_json(PRE, result)
        print("PREFLIGHT_PASS method frozen and 4451 symbols pinned before native data access", flush=True)
        return
    if args.action == "seal":
        seal()
        return
    from study104 import scan
    pre = read_json(PRE)
    require(pre["method_sha256"] == METHOD_SHA, "missing frozen preflight")
    state, entries, candidates, mapping, reports, sealed, probes = admit(codes_for(args.action), args.action)
    if args.action == "canary":
        canary(state, entries, candidates, probes)
        return
    prior = read_json(CANARY)
    require(prior["status"] == "CANARY_PASS" and prior["method_sha256"] == METHOD_SHA, "canary is missing")
    require(1 <= args.workers <= 10, "formal worker budget would exceed configured host allowance")
    px, facts, benchmark, receipt = scan(state, entries, candidates, args.workers)
    compute(state, candidates, px, facts, mapping, reports, benchmark, receipt, sealed, probes, args.workers)


def canary(state, entries, candidates, probes):
    import numpy as np
    from study104 import classify, one_price_proxies, paired, risk_gate, scan, union_recent, values
    selected = [a for a in entries if a[0]["code"] in SAMPLE]
    px, facts, bm, receipt = scan(state, selected, candidates, 3)
    require(set(px) == set(SAMPLE) and receipt["symbols"] == 3
            and receipt["expected_prefix_bytes"] == receipt["actual_prefix_bytes"]
            and receipt["latest_record_date"] == LIMIT and receipt["prohibited_2024_plus_bytes"] == 0,
            "actual prefix canary failed size/date proof")
    for day, count in enumerate(bm[10]["paired_counts"]):
        ratios = [q["close"][day+10] / q["open"][day+1] for q in px.values()
                  if q["buy"][day+1] and q["sell"][day+10]]
        require(len(ratios) == count and np.isclose(sum(ratios), bm[10]["gross"][day], atol=1e-13, rtol=1e-13),
                "canary frozen benchmark arithmetic")
    one = np.array([True, True, True])
    candidate = np.array([100., 109.5, 130.8525])
    up, down, unknown = one_price_proxies(one, candidate, .095)
    gem, _, _ = one_price_proxies(one, candidate, .195)
    require(up.tolist() == [False, True, True] and gem.tolist() == [False, False, True]
            and unknown.tolist() == [True, False, False] and not down.any(), "inclusive main/GEM proxy boundaries")
    c = np.array([100., 100., 101., 101.])
    o = np.array([100., 100., 100., 100.])
    w = np.array([100., 100., 100., 100.])
    y = np.array([100., 100., 100., 100.])
    js = np.array([19.99, 20., 40., 80.])
    vr = np.array([.849, .70, 1.35, 1.349])
    p = classify(c, o, w, y, js, vr, np.array([100., 100., 101., 102.]), np.ones(4, bool))
    require(p.tolist() == [1, 2, 4, 0], "verbatim P1/P2/P3 thresholds")
    x = np.zeros((7, 1), dtype=bool)
    x[1] = True
    require(union_recent(x)[:, 0].tolist() == [False, True, True, True, True, True, False], "overlap time direction")
    x = np.linspace(10., 15., 60)
    risk = risk_gate(x, x + .10, x + .5, x - .5, np.r_[np.full(59, 1.), 2.])
    require(np.all(risk[:-1] == 2) and risk[-1] == 1, "V01 history and known hit")
    require(values(np.array([-3., -2., -1., 1.]))["ES05"] == -3.,
            "small-n left-tail finite-sample definition")
    d = np.array([.03, .01, np.nan, .05])
    r = paired(d, np.zeros(4), np.ones(4, bool), 5)
    require(r["matched_days"] == 3 and np.isclose(r["mean"], .03) and r["day_cluster_t"] > 2.,
            "common date cluster check")
    write_json(CANARY, dict(status="CANARY_PASS", method_sha256=METHOD_SHA, source=receipt, sandbox=probes,
                            source_probes=list(SAMPLE), ACT082_V01_tape_rows=sum(x["v01_rows"] for x in facts.values()),
                            tests=["signed H10 opening/close ratio", "strict P thresholds", "both board proxies",
                                   "causal overlap bounds", "V01 unknown/hit", "ES05", "paired clustered t"]))
    print("CANARY_PASS " + str(receipt), flush=True)


def compute(state, candidates, px, facts, mapping, reports, benchmark, receipt, sealed, probes, workers):
    import resource
    from scope104 import GUARDS, source_pins, A100, EVO
    from study104 import WINDOWS, analysis_window, exact_families
    marker = reports["ACT099"]["qa"]["source"]
    require(receipt == marker and receipt["symbols"] == 4451 and receipt["actual_prefix_bytes"] == 416898976
            and receipt["latest_record_date"] == LIMIT and receipt["prohibited_2024_plus_bytes"] == 0
            and receipt["synthetic_bars"] == 0 and receipt["native_prefix_reads_per_symbol"] == 1,
            "full read differs from the signed bounded receipt")
    require(set(px) == set(read_json(PRE)["codes"]), "raw and admitted sample codes disagree")
    h10 = EVO.benchmark_view(state["dates"], benchmark[10], 10)
    h10_sha = A100.same(h10, reports["ACT099"]["all_A_endpoint_benchmarks"]["10"], "prior signed H10")
    require(h10_sha == A100.same(h10, reports["ACT102"]["benchmarks_exact"]["10"], "ACT102 H10")
            == A100.same(h10, reports["ACT103"]["benchmark_exact_H10"], "ACT103 H10"), "signed H10 close-return lineage changed")
    print("ACT104R1 full raw read matches all authenticated historical receipts", flush=True)
    membership, family_proof, f3k10, temperature = exact_families(state, candidates, px, facts, mapping, reports)
    print("ACT104R1 signed D family membership and F3-K10 actual account identity matched", flush=True)
    result = {}
    for name, a in WINDOWS.items():
        result[name] = analysis_window(px, facts, membership, state["dates"], temperature, *a)
        print(f"ACT104R1 {name} aggregation complete", flush=True)
    z = dict(task="ACT-104R1", status="COMPUTED_PENDING_POSTRUN_V1", **GUARDS,
             UNIVERSE_SCOPE="LOCKED_4451_HIST_PREFIX_LE_20231229",
             HISTORICAL_ST_PIT_STATUS="NOT_AVAILABLE_IN_4451_PREFIX_DISCLOSED",
             max_date_allowed=LIMIT, prohibited_2024_plus_bytes=receipt["prohibited_2024_plus_bytes"],
             synthetic_bars=receipt["synthetic_bars"], market_data_20261203_bytes_read=0,
             original_consolidated_dot_BYTES_read=0, provisional_status_bytes_read=0)
    z.update(method=METHOD.read_text(), method_sha256=METHOD_SHA, source=receipt, source_pins=source_pins(),
             step_inputs=state["pins"], frozen_signal_tape_sha256=sealed, historical_L2_only_sha256=EVO.PROJECTION_SHA,
             inherited_H10_sha256=h10_sha, protected_v1_before=read_json(PRE)["v1_before"], sandbox=probes,
             named_source_scope=dict(canary_sha256=digest(CANARY), preflight_sha256=digest(PRE),
                                     profile_sha256={k: digest(OUT / (k + ".sb")) for k in ("prepare", "canary", "full")}),
             actual_frozen_F3_K10_account=f3k10, family_D_definition_identity=family_proof,
             v01_sealed_tape_exact_rows=sum(p["v01_rows"] for p in facts.values()), windows=result,
             resources=dict(runtime=sys.executable, workers=workers, max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
             source_code_sha256={k.name: digest(k) for k in (Path(__file__), Path(__file__).with_name("scope104.py"),
                                                            Path(__file__).with_name("study104.py"))})
    write_json(CALCULATED, z)


def percent(x, signed=False):
    if x is None:
        return "—"
    return format(x, "+.2%" if signed else ".2%")


def dec(x):
    return "—" if x is None else f"{x:.2f}"


def report(z):
    from study104 import GROUPS, PROTOTYPES, TEMPERATURES
    v = z["windows"]["validation"]
    lines = [
        "# 战法分类 V4.3 · ACT-104R1 型 4 双窗原型",
        "",
        "## 0. 数据与治理",
        "",
        "G0 PASS。UNIVERSE_SCOPE = LOCKED_4451_HIST_PREFIX_LE_20231229；"
        "HISTORICAL_ST_PIT_STATUS = NOT_AVAILABLE_IN_4451_PREFIX_DISCLOSED。",
        "4,451 只前缀各读一次，416,898,976 B，至 2023-12-29。锁定源排除北交所及历史链既有科创板范围。"
        "2024+／12-03 当日行情／原始 Dot／临时状态均 0 B，合成 0，ACT086 V1 三哈希首尾一致。",
        "研究专用、零 FIT、未改 BUY 门或发单。非逐日 PIT ST 或交易所限价认证。",
        "",
        "## 1. 双窗与口径",
        "",
        "2019-01-02 至 2021-12-31 描述，2022-01-04 至 2023-12-29 原规则验证。日线 W≥Y、20 日成交额 "
        "5,000 万至 2 亿（上限开）、60 日振幅 2.2–6.5%、V01 明确通过。四族冻结 D 信号任一命中即排除。"
        "F3-K10 实际批准、成交只作签名旁证。D 和 D+1 按正量有效日线和同价涨停代理过滤，主板 9.5%，"
        "创业／科创 19.5%。目标使用 D+5/D+10 的可观察正量收盘，计入可观察的一字下跌。跨窗和缺收盘分别记载。",
        "",
        "## 2. 固定原型与配对结果",
        "",
        "P1 低位缩量，P2 白线平台，P3 初启放量。C0 为射程内其余无标签。基准在同日对锁定 4,451 "
        "中符合相同端点条件的股票等权，再对共同比较日等权。40bp 双边为买 10bp、卖 30bp。"
        "t 为按日聚类值；JSON 另有 H−1 滞后的 Newey–West t、温度分层、匹配日期、费率和端点诊断。",
    ]
    for wn, w in z["windows"].items():
        label = "发现窗" if wn == "discovery" else "验证窗"
        lines.extend([
            "", f"**{label}，{w['session_count']} 日，{w['months']} 月**", "",
            "|费率|期|组|成熟 n|月均触发|均值|中位|胜率|ES05|超锁定基准 / t|超 C0 / t|",
            "|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for fee in ("40", "0"):
            for horizon in ("5", "10"):
                for g in GROUPS:
                    r = w["metrics"][horizon][fee][g]
                    base, c0 = r["all_4451"], r["C0"]
                    c0_result = "—" if c0 is None else f"{percent(c0['mean'], True)} / {dec(c0['day_cluster_t'])}"
                    lines.append(f"|{fee}|{horizon}|{g}|{r['n']}|{dec(r['monthly_triggers'])}|{percent(r['mean'], True)}|"
                                 f"{percent(r['median'], True)}|{percent(r['win_rate'])}|{percent(r['ES05'])}|"
                                 f"{percent(base['mean'], True)} / {dec(base['day_cluster_t'])}|{c0_result}|")
    lines.extend([
        "", "## 3. 验证窗晋级判定", "",
        "D 重合为无标签定义的机械零。滚动 D-4..D 使用原型可入样本作分母，下表报四族并集。JSON 保留逐族"
        "和排除前同日重合。G2 与 G3 必须在同一持有期达标。", "",
        "|原型|排除前 D 并集|入样后 D / 五日并集|G1|T+5 G2/G3|T+10 G2/G3|裁决|",
        "|---|---:|---:|---|---|---|---|",
    ])
    flag = lambda x: "PASS" if x else "FAIL"
    for p in PROTOTYPES:
        gates = z["gates"]["prototype"][p]
        d = v["overlap"]["after_D_exclusion"][p]["same_D"]
        recent = v["overlap"]["after_D_exclusion"][p]["rolling_5"]
        before = v["overlap"]["before_D_exclusion"][p]
        g5, g10 = (gates["by_horizon"][k] for k in ("5", "10"))
        lines.append(f"|{p}|{percent(before['rates'][-1])}|{percent(d['rates'][-1])} / "
                     f"{percent(recent['rates'][-1])} ({recent['counts'][-1]}/{recent['denominator']})|{flag(gates['G1'])}|"
                     f"{flag(g5['G2'])}/{flag(g5['G3'])}|{flag(g10['G2'])}/{flag(g10['G3'])}|{gates['status']}|")
    lines.extend(["", "**验证窗 40bp 四温度档**（每格依次为 T+5/T+10 成熟数与相对基准均值）", "",
                  "|档位|C0|P1|P2|P3|", "|---|---:|---:|---:|---:|"])
    for temp in TEMPERATURES:
        parts = [temp]
        for g in GROUPS:
            row = [v["metrics"][k]["40"][g]["temperature"][temp] for k in ("5", "10")]
            parts.append(" / ".join(f"{r['n']} {percent(r['all_4451']['mean'], True)}" for r in row))
        lines.append("|" + "|".join(parts) + "|")
    lines.extend(["", "## 4. 可复核产物", "",
                  "同名 JSON.GZ 含双窗完整统计、池身份和逐日配对分母。"
                  "分类纯度是历史研究结果。FAIL 原型进入墓碑。"])
    return "\n".join(lines) + "\n"


def seal():
    import gzip
    import json
    from hashlib import sha256
    from study104 import gates
    z = read_json(CALCULATED)
    f = contract()
    after = v1_hashes(f)
    require(after == z["protected_v1_before"] and z["status"] == "COMPUTED_PENDING_POSTRUN_V1",
            "after-run governance changed")
    z["protected_v1_after"] = after
    z["status"] = "WRITER_READY_FOR_INDEPENDENT_REVIEW"
    z["gates"] = dict(G0="PASS", prototype=gates(z["windows"]["validation"]))
    z["named_source_scope"]["profile_sha256"]["seal"] = digest(OUT / "seal.sb")
    raw = (json.dumps(z, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()
    gz = gzip.compress(raw, compresslevel=6, mtime=0)
    md = report(z).encode("utf-8")
    require(len(gz) <= 9_000_000 and len(md) <= 8_000 and gzip.decompress(gz) == raw
            and json.loads(raw)["gates"] == z["gates"], "deliverable bounds or parity failed")
    details = {}
    for ext, body in ((".json.gz", gz), (".md", md)):
        path = OUT / (STEM + ext)
        with path.open("xb") as f:
            f.write(body)
        require(path.read_bytes() == body, "local output read-back differs")
        details[ext] = dict(path=str(path), bytes=len(body), sha256=sha256(body).hexdigest())
    write_json(READY, dict(signal="ACT104R1_WRITER_READY", G0="PASS", deliverables=details,
                          dispositions={k: r["status"] for k, r in z["gates"]["prototype"].items()}))
    print("ACT104R1_WRITER_READY " + str(details), flush=True)


if __name__ == "__main__":
    main()
