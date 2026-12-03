"""One frozen run and two review-ready ACT105 research deliverables."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import argparse
import gzip
import json
import resource
import sys
import time

import numpy as np

import scope105 as scope
import stats105 as stats


def replay_freeze(frozen):
    prior = json.loads(scope.local(scope.FAILED_PREP))
    prior_sha = scope.file_sha(scope.FAILED_PREP)
    original_cuts = json.loads(scope.local(scope.FAILED_THRESHOLDS))
    canary = json.loads(scope.local(scope.CANARY))
    scope.require(original_cuts["preoutcome_freeze_sha256"] == canary["preoutcome_freeze_sha256"] == prior_sha
                  and canary["status"] == "PASS" and prior["v1_before"] == scope.v1_hashes()
                  and all(prior["control"][k] == v for k, v in frozen.items() if k != "python_source_sha256")
                  and prior["control"]["python_source_sha256"]["stats105.py"] == frozen["python_source_sha256"]["stats105.py"],
                  "replay changed earlier frozen analysis or threshold lineage")
    return dict(first_attempt_preoutcome_sha256=prior_sha, first_attempt_code_sha256=prior["control"]["python_source_sha256"],
                discovery_checkpoint_sha256=scope.file_sha(scope.FAILED_THRESHOLDS), cuts=original_cuts["discovery"],
                first_attempt_native_read=scope.PROOF, initial_error="sandbox denied checkpoint readback before output write",
                canary_reused=True, formal_passes=2, formal_native_bytes=2 * scope.NATIVE_BUDGET)


def prepare(replay):
    frozen = scope.control()
    entries, _ = scope.universe()
    codes = [r["code"] for r in entries]
    scope.require(set(scope.CANARY_CODES) <= set(codes), "canary symbols are absent")
    hashes = {}
    for phase, symbols in (("canary", scope.CANARY_CODES), ("full", codes)):
        payload = scope.profile(phase, symbols).encode()
        with scope.profile_path(phase).open("xb") as file:
            file.write(payload)
        hashes[phase] = sha256(payload).hexdigest()
    scope.write_json(scope.PREP, dict(control=frozen, profiles_sha256=hashes,
                                     index_scope=scope.PROOF, v1_before=scope.v1_hashes(),
                                     packaging_recovery=replay_freeze(frozen) if replay else None))
    print(f"ACT105 input/method freeze {scope.PREP.name} method_sha256={frozen['method_sha256']}", flush=True)


def phase_inputs(phase):
    prep = json.loads(scope.local(scope.PREP))
    scope.require(prep["control"] == scope.control() and prep["v1_before"] == scope.v1_hashes()
                  and prep["profiles_sha256"][phase] == scope.file_sha(scope.profile_path(phase), 2 * 1024 * 1024),
                  "pre-outcome freeze or protected V1 changed")
    entries, calendar, dates, breadth, actions, hashes, inp, src = scope.native_admission()
    membership, lineage, regimes = scope.lineage(dates, breadth, hashes)
    if phase == "canary":
        entries = [e for e in entries if e["code"] in scope.CANARY_CODES]
    probes = scope.probes(inp, [e["code"] for e in entries], phase)
    return prep, entries, calendar, dates, breadth, actions, hashes, inp, src, membership, lineage, regimes, probes


def scalar_checks():
    # Fixed hand-computed method checks. No synthetic OHLCV records enter the reader.
    scope.require(stats.classify(100., 114., 98., 100., 100., 10., 1.5) == 1, "N1 boundary")
    scope.require(stats.classify(105., 107., 103., 106., 100., 80., 1.) == 2, "N2 inclusive boundary")
    scope.require(stats.classify(100., 101., 97., 97.5, 100., 50., 1.25) == 4, "N3 inclusive boundary")
    scope.require(stats.classify(100., 114., 94., 97.5, 90., 80., 1.5) == 7, "overlapping flags")
    scope.require(stats.classify(100., 114., 94., 97.5, 90., np.nan, 1.5) == stats.MISSING, "missing is not clean")
    d = stats.quantiles(np.arange(5.))
    scope.require(d["P10"] == .4 and d["P80"] == 3.2, "linear cut points")
    values = stats.net_returns(np.array([1.]), 40)
    scope.require(abs(values[0] - (.997 / 1.001 - 1.)) < 1e-15, "entry/sell fees")
    groups = stats.group_masks(np.array([0, 1, 7, 8]))
    scope.require(groups["CLEAN"].tolist() == [True, False, False, False]
                  and groups["MISSING"].tolist() == [False, False, False, True], "complete-case label masks")
    return True


def canary(inputs):
    prep, entries, calendar, _, _, actions, hashes, inp, src, _, lineage, _, probes = inputs
    receipts = []
    scalar_checks()
    for entry in entries:
        code = entry["code"]
        raw = inp.read_prefix(entry)
        scope.require(sha256(raw).hexdigest() == hashes[code], "canary numeric SHA changed")
        slots, fields, _, _ = stats.observed(entry, raw, calendar, actions, src)
        d = len(slots) - 25
        scope.require(d > 59, "insufficient past for canary")
        cutoff = calendar[slots[d]]
        samples = np.frombuffer(raw, dtype=src.NATIVE)
        keep = np.searchsorted(samples["date"], cutoff, side="right")
        capped_slots, capped_fields, _, _ = stats.observed(entry, raw[:int(keep) * 32], calendar, actions, src)
        scope.require(np.array_equal(slots[:d+1], capped_slots)
                      and all(np.array_equal(a[:d+1], b, equal_nan=True) for a, b in zip(fields, capped_fields, strict=True)),
                      "canary prefix invariance failed")
        receipts.append(dict(ticker=code, actual_prefix_bytes=len(raw), final_native_date=int(samples["date"][-1]),
                             logical_D_invariance_date=int(cutoff), raw_sha256=hashes[code]))
    total = sum(q["actual_prefix_bytes"] for q in receipts)
    scope.require(total == sum(e["valid_prefix_bytes"] for e in entries) and len(receipts) == len(scope.CANARY_CODES),
                  "native canary budget mismatch")
    scope.write_json(scope.CANARY, dict(status="PASS", preoutcome_freeze_sha256=scope.file_sha(scope.PREP),
                                       bytes_read=total, native_checks=receipts, lineage=lineage,
                                       os_sandbox=probes, scalar_checks=True))
    print(f"ACT105 non-outcome native canary PASS {len(receipts)} symbols {total} B", flush=True)


def collect(inputs, workers):
    _, entries, calendar, dates, _, actions, hashes, inp, src, membership, _, _, _ = inputs
    wanted = defaultdict(set)
    for rows in membership.values():
        for d, _, code in rows:
            wanted[code].add(d)
    discovery_last = np.searchsorted(dates, scope.WINDOWS["discovery"][1])
    ending = np.where(np.arange(len(dates)) <= discovery_last, discovery_last, len(dates) - 1)
    scope.require(dates[discovery_last] == scope.WINDOWS["discovery"][1]
                  and dates[discovery_last + 1] == scope.WINDOWS["validation"][0], "window seam changed")
    tasks = ((r, hashes[r["code"]], wanted.get(r["code"], ())) for r in entries)

    def work(task):
        return stats.read_stock(task, calendar, actions, dates, ending, inp, src)

    by_code, native_hashes = {}, []
    total = latest = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, (code, rows, used, last_date, h) in enumerate(pool.map(work, tasks, buffersize=2*workers), 1):
            total += used
            latest = max(latest, last_date)
            native_hashes.append([code, used, h])
            if rows:
                by_code[code] = rows
            if i % 1000 == 0:
                print(f"ACT105 native prefixes {i}/{len(entries)} {total} B", flush=True)
    scope.require(total == scope.NATIVE_BUDGET and len(native_hashes) == len(entries) == scope.PROOF["symbols"]
                  and latest == scope.LIMIT and set(by_code) == set(wanted), "full raw scope failed")
    audit = {f: [[d, r, c, *by_code[c][d]] for d, r, c in keys] for f, keys in membership.items()}
    return audit, sha256(scope.canonical(native_hashes)).hexdigest()


def pct(x):
    return "—" if x is None else f"{100*x:.2f}"


def num(x):
    return "—" if x is None else f"{x:.2f}"


def short_name(label):
    return "ANY" if label == "N_ANY" else label


def report(z):
    lines = [
        "# ACT-105｜F1/F2 负面左尾风险形态",
        "",
        "G0 PASS。锁定 4,451 股、416,898,976 B，最大日期 2023-12-29，"
        "2024+、12/03 行情、原 Dot、临时状态、合成行情均为 0 B/行。ACT-086 V1 前后三哈希一致。",
        "",
        "UNIVERSE_SCOPE = LOCKED_4451_HIST_PREFIX_LE_20231229；"
        "HISTORICAL_ST_PIT_STATUS = NOT_AVAILABLE_IN_4451_PREFIX_DISCLOSED。",
        "",
        "F1 原始 D 池 37,470，F2 原始 D 池 38,465。发现窗 2019-01-02 至 2021-12-31，"
        "验证窗 2022-01-04 至 2023-12-29。阈值由各族发现窗成熟 ALL 独立标定，P10/P80 含等值。"
        "缺特征入 MISSING，保留在 ALL 内。H5/H10 估值截在各窗，0bp 与验证窗自有分位见 GZ。",
        "",
        "## 双窗 40bp 明细",
        "",
        "|族|窗|H|D池|可执行|原始跨窗H|执行后跨窗H|终点缺|成熟|",
        "|-|-|-|-:|-:|-:|-:|-:|-:|",
    ]
    for window, name in (("discovery", "发现"), ("validation", "验证")):
        for family, panel in z["windows"][window].items():
            for h, data in panel["horizons"].items():
                base = data["counts"]["ALL"]
                end = base["endpoint_counts"]
                lines.append(f"|{family}|{name}|{h}|{base['raw']}|{base['executable']}|"
                             f"{base['raw_endpoint_cross_window']}|{end['CROSS_WINDOW_ENDPOINT']}|"
                             f"{end['ENDPOINT_MISSING']}|{end['MATURE']}|")
    lines += ["", "均值、中位、胜率、ES05、误伤为百分数。Lift 为倍数。", "",
              "|族|窗|H|组|n|均值|中位|胜率|ES05|Lift|误伤|",
              "|-|-|-|-|-:|-:|-:|-:|-:|-:|-:|"]
    for window, name in (("discovery", "发"), ("validation", "验")):
        for family, panel in z["windows"][window].items():
            for h, data in panel["horizons"].items():
                for label, a in data["by_fee_bp"]["40"]["labels"].items():
                    lines.append(f"|{family}|{name}|{h}|{short_name(label)}|{a['n']}|{pct(a['mean'])}|"
                                 f"{pct(a['median'])}|{pct(a['win_rate'])}|{pct(a['ES05'])}|"
                                 f"{num(a['tail_lift'])}|{pct(a['top_injury'])}|")
    lines += ["", "## 验证窗 40bp 逐门裁决", "",
              "G1/G2/G3 须在同一 H 通过。ΔES 与同日差用百分点。", "",
              "|族|H|组|G0|G1|G2|G3|ΔES|同日差|日t|裁决|",
              "|-|-|-|-|-|-|-|-:|-:|-:|-|"]
    for family, results in z["risk_decisions"].items():
        for label, row in results.items():
            for h, g in row["validation_40bp"].items():
                marks = "|".join("过" if g[key] else "否" for key in ("G1", "G2", "G3"))
                verdict = "RISK_TAG_ELIGIBLE" if h in row["qualifying_horizons"] else "墓碑"
                lines.append(f"|{family}|{h}|{short_name(label)}|过|{marks}|{pct(g['ES05_minus_CLEAN'])}|"
                             f"{pct(g['paired_CLEAN_delta'])}|{num(g['day_cluster_t'])}|{verdict}|")
    lines += ["", "## 大盘 MA60 四温度档 40bp 左尾 Lift", "",
              "每格按 N1/N2/N3/ANY 排列，横线表示样本或基准不足。", "",
              "|族|窗|H|极寒|低温黄金|中温|高温|", "|-|-|-|-:|-:|-:|-:|"]
    for window, name in (("discovery", "发"), ("validation", "验")):
        for family, panel in z["windows"][window].items():
            for h, data in panel["horizons"].items():
                a = data["by_fee_bp"]["40"]["labels"]
                cells = ["/".join(num(a[label]["temperature"][temp]["tail_lift"]) for label in stats.NEGATIVES)
                         for temp in stats.TEMPERATURES]
                lines.append(f"|{family}|{name}|{h}|" + "|".join(cells) + "|")
    lines += ["", "GZ 另含双费率逐组分母、同日配对与 Newey–West、四温度档及逐股日复核行。",
              "", "RESEARCH_ONLY=true，S_FIT=0，B_FIT=0，PRODUCTION_ALLOWED=false，"
              "buy_gate_updated=false，orders_sent=false。", ""]
    return "\n".join(lines).encode()


def full(inputs, workers):
    start = time.monotonic()
    prep, _, _, dates, breadth, _, _, _, _, _, lineage, regimes, probes = inputs
    canary_data = json.loads(scope.local(scope.CANARY))
    recovery = prep["packaging_recovery"]
    canary_freeze = recovery["first_attempt_preoutcome_sha256"] if recovery else scope.file_sha(scope.PREP)
    scope.require(canary_data["status"] == "PASS"
                  and canary_data["preoutcome_freeze_sha256"] == canary_freeze
                  and canary_data["lineage"] == lineage, "missing matching run canary")
    audits, native_sha = collect(inputs, workers)
    cuts = stats.thresholds(audits, dates)
    cut_payload = dict(preoutcome_freeze_sha256=canary_freeze, discovery=cuts)
    if recovery:
        scope.require(sha256(scope.canonical(cut_payload) + b"\n").hexdigest() == recovery["discovery_checkpoint_sha256"],
                      "replay discovery threshold bytes changed")
        cuts = recovery["cuts"]
        cut_payload["discovery"] = cuts
    cut_sha = scope.write_json(scope.THRESHOLDS, cut_payload)
    scope.require(not recovery or cut_sha == recovery["discovery_checkpoint_sha256"],
                  "replayed discovery checkpoint differs from first pass")
    print("ACT105 discovery cuts sealed before validation statistics", flush=True)
    windows = {w: {f: stats.panels(audits[f], dates, regimes, cuts[f], w) for f in scope.FAMILIES}
               for w in scope.WINDOWS}
    for f, (_, count, _) in scope.FAMILIES.items():
        scope.require(sum(window[f]["family"]["raw"] for window in windows.values()) == count,
                      f + " two-window raw pool did not reconcile")
    decisions = stats.gates(windows["validation"])
    before = prep["v1_before"]
    after = scope.v1_hashes()
    scope.require(before == after and prep["control"] == scope.control(), "post-run V1 or method freeze changed")
    pins = {k: dict(path=str(p), bytes=n, sha256=h) for k, (p, n, h) in scope.PINS.items()}
    z = dict(
        task="ACT-105", status="WRITER_COMPUTED_REVIEW_PENDING", **scope.GUARDS,
        UNIVERSE_SCOPE="LOCKED_4451_HIST_PREFIX_LE_20231229",
        HISTORICAL_ST_PIT_STATUS="NOT_AVAILABLE_IN_4451_PREFIX_DISCLOSED", MAX_DATE_ALLOWED=scope.LIMIT,
        prohibited_2024_plus_bytes=0, market_data_20261203_bytes_read=0, synthetic_bars=0,
        original_consolidated_dot_BYTES_read=0, provisional_status_bytes_read=0,
        governance=dict(G0="PASS", v1_before=before, v1_after=after, sandbox=probes,
                        native_read=scope.PROOF, ordered_verified_stock_prefix_sha256=native_sha,
                        preoutcome_freeze_sha256=scope.file_sha(scope.PREP), canary_sha256=scope.file_sha(scope.CANARY),
                        discovery_threshold_checkpoint_sha256=cut_sha, packaging_recovery=recovery, **prep["control"]),
        signed_auxiliary_inputs=pins, signed_auxiliary_input_bytes=sum(p["bytes"] for p in pins.values()),
        method=scope.local(scope.METHOD).decode(), raw_D_identity=lineage, discovery_thresholds=cuts,
        trade_dates=dates.tolist(), temperature_by_trade_date=dict(codes=stats.TEMPERATURES, regime=regimes.tolist(),
                                                                  MA60_fraction=breadth.tolist()),
        windows=windows, risk_decisions=decisions, row_audit=dict(columns=stats.ROW_COLUMNS, rows=audits,
                                                                 entry_status=stats.ENTRY_STATUS,
                                                                 endpoint_status=stats.END_STATUS),
        resources=dict(runtime=sys.executable, python=sys.version.split()[0], numpy=np.__version__, workers=workers,
                       wall_seconds=round(time.monotonic()-start, 4),
                       max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
    md = report(z)
    gz = gzip.compress(scope.canonical(z), compresslevel=6, mtime=0)
    scope.require(len(md) <= 8000 and len(gz) <= 9000000,
                  f"deliverable bytes exceed freeze: MD={len(md)} GZ={len(gz)}")
    for path, data in ((scope.GZ, gz), (scope.MD, md)):
        with path.open("xb") as file:
            file.write(data)
        print(f"{path.name} {len(data)} B sha256={sha256(data).hexdigest()}", flush=True)
    print("ACT105 computed and self-checked; independent review pending", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("prepare-profile", "prepare", "canary", "full"))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--replay", action="store_true", help="prepare a packaging-only replay of failure evidence")
    args = parser.parse_args()
    scope.require(not args.replay or args.phase in ("prepare-profile", "prepare"), "replay is chosen only during freeze")
    if args.phase == "prepare-profile":
        print(scope.profile("prepare", replay=args.replay), end="")
    elif args.phase == "prepare":
        prepare(args.replay)
    else:
        scope.require(1 <= args.workers <= 14, "use only bounded worker counts")
        inputs = phase_inputs(args.phase)
        if args.phase == "canary":
            canary(inputs)
        else:
            full(inputs, args.workers)


if __name__ == "__main__":
    main()
