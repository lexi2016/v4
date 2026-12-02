"""Single-batch ledgers and the four requested ACT-102 deliverables."""
from __future__ import annotations

import base64
from collections import Counter, defaultdict
import csv
import gzip
import json
import resource
import time
from statistics import mean
import zlib

from market import AXES, ELIGIBILITY, sha

NAMES = {
    "summary": "ACT102_QGQM_V2_2_SUMMARY_AND_TESTS_20261202.json",
    "csv": "ACT102_QGQM_V2_2_PORTRAIT_CARDS_2019_2023.csv",
    "report": "ACT102_QGQM_V2_2_DIAGNOSTIC_REPORT_20261202.md",
    "receipt": "ACT102_QGQM_V2_2_0FIT_RECEIPT_20261202.json",
}
CODEC = ("Collect PAYLOAD_BLOCK rows by payload_encoding=grouped-zlib+base64+utf8-json. Base64-decode, " 
         "zlib-decompress, parse UTF-8 JSON array. Each payload_record_id resolves to its zero-based record index " 
         "in the concatenation of those arrays in CSV order. D_card SHA excludes post_D_audit.")
LIMIT = 9_500_000
FIVE = tuple(f"dimension_{i}" for i in range(1, 6))


def stable(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def write_json(path, value):
    with path.open("xb") as f:
        f.write(stable(value) + b"\n")


def fingerprint(path):
    return {"name": path.name, "size": path.stat().st_size, "sha256": sha(path.read_bytes())}


def write_ledger(run, episodes, cards, scoring, events):
    keyed_scores = {r["episode"]: r for r in scoring}
    with (run / "frozen_causal_ledger_and_scores.jsonl.gz").open("xb") as fs:
        with gzip.GzipFile(filename="", mode="wb", fileobj=fs, mtime=0) as output:
            for ep in episodes:
                f = cards[ep.key]
                parts = {
                    "record_type": "D_LEDGER", "episode_id": ep.key, "D": ep.day, "security": ep.security,
                    "D_sha256": sha(stable(f["D_card"])), **f, "post_D_audit": ep.outcome,
                    "score_audit": keyed_scores.get(ep.key),
                }
                output.write(stable(parts) + b"\n")
            for event in events:
                output.write(stable({"record_type": "D_POST_EVENT", **event}) + b"\n")


def securities_overview(securities, episodes, cards, scores, events, bar_states, pivot_states):
    by_security, scores_by, event_by = defaultdict(list), defaultdict(list), defaultdict(list)
    id_to_s = {e.key: e.security for e in episodes}
    for e in episodes:
        by_security[e.security].append(e)
    for r in scores:
        scores_by[r["security"]].append(r)
    for ev in events:
        event_by[id_to_s[ev["episode_id"]]].append(ev)
    result = {}
    for s in securities:
        ea, rs, tape = by_security[s], scores_by[s], event_by[s]
        d = [cards[x.key]["D_card"] for x in ea]
        cc = Counter(x.eligibility for x in ea)
        vector_stats = {}
        for ix, axis in enumerate(AXES):
            value = [x.vector[ix] for x in ea if x.vector[ix] is not None]
            vector_stats[axis] = {"count": len(value), "mean": mean(value) if value else None}
        momentum, levels = {}, {}
        for key, col in (("W", 2), ("Y", 2), ("J", 3), ("MACD", 3)):
            available = [row[f"dimension_{col}"][key] for row in d if row[f"dimension_{col}"][key] is not None]
            if key == "MACD":
                momentum[key] = {"count": len(available),
                                 "means": {k: mean(x[k] for x in available) if available else None for k in ("DIF", "DEA", "HIST")}}
            elif key == "J":
                momentum[key] = {"count": len(available), "mean": mean(available) if available else None}
            else:
                levels[key] = {"count": len(available), "mean": mean(available) if available else None}
        ranks = {}
        for scope in ("peer", "self"):
            for axis in AXES:
                name = f"{scope}_rank_{axis}"
                vals = [row["dimension_5"][name] for row in d if row["dimension_5"][name] is not None]
                ranks[name] = {"count": len(vals), "mean": mean(vals) if vals else None}
        proportions = {k: cc[k] / len(ea) if ea else None for k in ELIGIBILITY}
        outcomes = Counter(x.label for x in ea if x.label is not None)
        by_state = dict(Counter(x.outcome["observation_status"] for x in ea))
        result[s] = {
            "attempts": len(ea), "eligible_at_D": sum(x.eligible for x in ea), "E_V22": len(rs),
            "A1": sum(x["A1"] for x in rs), "A2_pred": sum(x["A2_pred"] for x in rs), "A2": sum(x["A2"] for x in rs),
            "outcomes": dict(outcomes), "observation_statuses": by_state, "bar_statuses": bar_states[s],
            "pivot_diagnostics": pivot_states[s],
            "dimension_1": dict(Counter(x.weekly for x in ea)),
            "dimension_2": {"levels": levels, "D_prefix_WICK_count": sum(len(row["dimension_2"]["D_prefix_WICK"]) for row in d),
                            "retrace_depth": vector_stats["retrace_depth"]},
            "dimension_3": {**momentum, "vol_ratio_trans": vector_stats["vol_ratio_trans"],
                            "leg1_peak_vol_share": vector_stats["leg1_peak_vol_share"]},
            "dimension_4": {"N_attempt_self_asof_D": len(ea), "counts": {k: cc[k] for k in ELIGIBILITY},
                            "shares": proportions, "D_post_tape_types": dict(Counter(e["type"] for e in tape))},
            "dimension_5": ranks,
        }
    return result


def pack(value):
    return base64.b64encode(zlib.compress(stable(value), level=9)).decode("ascii")


def unpack(text):
    return zlib.decompress(base64.b64decode(text, validate=True))


FIELDS = (
    "record_type", "status", "security_id", "episode_id", "D", "event_date", "known_at", "w_D",
    "eligibility_status", "primary_E", "primary_outcome", "censor_reason", "W_POS_AT_D", "retrace_depth_at_D",
    "W", "Y", "W_deviation", "Y_deviation", "LEG2_VOL_SHRINK_AT_D", "vol_mean_ratio_leg2_to_leg1",
    "leg1_peak_vol_share", "J", "MACD_DIF", "MACD_DEA", "MACD_HIST", "N_attempt_self_asof_D",
    "peer_rank_retrace_depth", "peer_rank_vol_ratio_trans", "peer_rank_leg1_peak_vol_share",
    "self_rank_retrace_depth", "self_rank_vol_ratio_trans", "self_rank_leg1_peak_vol_share",
    "CTRL_POOL_MA60_BREADTH_PROXY_AT_D", "AMOUNT20_TIER_AT_D", "WY_TREND_REGIME_AT_D", "D_card_sha256",
    "B_plus_1_ratio_bin", "B_plus_1_body_sign", "B_plus_1_return_sign", "payload_record_id", "payload_encoding", "exact_payload",
)


def _payload(**parts):
    return {"payload_encoding": "zlib+base64+utf8-json", "exact_payload": pack(parts)}


def csv_output(path, status, note, episodes, cards, event_tape, securities):
    with path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        if status == "FAIL_CLOSED":
            writer.writerow({"record_type": "RUN_STATUS", "status": status, **_payload(reason=note)})
            return {"limit_bytes": LIMIT, "security_summary_rows": 0, "D_card_rows": 0, "D_post_event_rows": 0}
        # Keep useful scalar columns directly queryable. Blocks store the entire exact nested payload.
        blocks, payloads = [], []
        sequence = 0

        def write_row(fields, **payload):
            nonlocal sequence
            writer.writerow({**fields, "payload_record_id": sequence})
            sequence += 1
            payloads.append(payload)
            if len(payloads) == 64:
                blocks.append(pack(payloads))
                payloads.clear()

        for security, overview in securities.items():
            write_row({"record_type": "SECURITY_SUMMARY", "status": "CONTROL", "security_id": security,
                       "N_attempt_self_asof_D": overview["attempts"]}, security_overview=overview)
        for e in episodes:
            f = cards[e.key]
            d = f["D_card"]
            one, two, three, four, five = (d[x] for x in FIVE)
            condition = d["descriptive_strata"]
            write_row({
                "record_type": "D_ATTEMPT_CARD", "status": f["acceptance"]["state"], "security_id": e.security,
                "episode_id": e.key, "D": e.day, "event_date": e.day, "known_at": d["t_D"], "w_D": d["w_D"],
                "eligibility_status": e.eligibility, "primary_E": f["acceptance"]["primary_E"],
                "primary_outcome": e.label, "censor_reason": e.outcome["censor_reason"], **five,
                **{k: two[k] for k in ("retrace_depth_at_D", "W", "Y", "W_deviation", "Y_deviation")},
                **{k: three[k] for k in ("LEG2_VOL_SHRINK_AT_D", "vol_mean_ratio_leg2_to_leg1", "leg1_peak_vol_share", "J")},
                **{"MACD_" + key: value for key, value in (three["MACD"] or {}).items()},
                "W_POS_AT_D": one["W_POS_AT_D"], "N_attempt_self_asof_D": four["N_attempt_self_asof_D"],
                **{k: condition[k] for k in ("AMOUNT20_TIER_AT_D", "WY_TREND_REGIME_AT_D")},
                "CTRL_POOL_MA60_BREADTH_PROXY_AT_D": condition["CTRL_POOL_MA60_BREADTH_PROXY_AT_D"]["bucket"],
                "D_card_sha256": sha(stable(d)),
            }, D_card=d, causal_acceptance=f["acceptance"], post_D_audit=e.outcome)
        by_episode = {e.key: e for e in episodes}
        for ev in event_tape:
            episode = by_episode[ev["episode_id"]]
            write_row({
                "record_type": ev["type"], "status": "POST_D_AUDIT_ONLY", "security_id": episode.security,
                "episode_id": ev["episode_id"], "D": episode.day, "event_date": ev["event_date"], "known_at": ev["known_at"],
                "B_plus_1_ratio_bin": ev.get("vol_ratio_bin"), "B_plus_1_body_sign": ev.get("body_sign"),
                "B_plus_1_return_sign": ev.get("return_sign"),
            }, event=ev)
        if payloads:
            blocks.append(pack(payloads))
        for block in blocks:
            writer.writerow({"record_type": "PAYLOAD_BLOCK", "payload_encoding": "grouped-zlib+base64+utf8-json",
                             "exact_payload": block})
    if path.stat().st_size > LIMIT:
        raise ValueError("portrait CSV exceeds its 9,500,000-byte bound")
    return {"limit_bytes": LIMIT, "security_summary_rows": len(securities), "D_card_rows": len(episodes),
            "D_post_event_rows": len(event_tape), "payload_blocks": len(blocks), "exact_payload_decode": CODEC}


def verify_csv(path, state, episodes, cards, events, overview):
    csv.field_size_limit(LIMIT)
    with path.open("r", encoding="utf-8", newline="") as handle:
        rows = csv.DictReader(handle)
        if state == "FAIL_CLOSED":
            row = next(rows)
            if row["record_type"] != "RUN_STATUS" or next(rows, None) is not None:
                raise ValueError("failed-run CSV has an unexpected row")
            return {"status": "PASS", "row_count": 1}
        flat_rows = []
        payloads = []
        for row in rows:
            if row["record_type"] == "PAYLOAD_BLOCK":
                payloads.extend(json.loads(unpack(row["exact_payload"])))
            else:
                flat_rows.append(row)
        logical_count = len(episodes) + len(events) + len(overview)
        if not len(flat_rows) == len(payloads) == logical_count:
            raise ValueError("CSV payload and flat row counts disagree")
        pairs = iter(zip(flat_rows, payloads, strict=True))
        count = 0

        def next_payload(fields, expected):
            nonlocal count
            row, data = next(pairs)
            if int(row["payload_record_id"]) != count or any(row[k] != v for k, v in fields.items()):
                raise ValueError("CSV linked row identity or independent D hash mismatch")
            if stable(data) != stable(expected):
                raise ValueError("CSV canonical payload parity failure")
            count += 1

        for security, item in overview.items():
            next_payload({"security_id": security}, {"security_overview": item})
        for ep in episodes:
            f = cards[ep.key]
            next_payload({"episode_id": ep.key, "D_card_sha256": sha(stable(f["D_card"]))},
                         {"D_card": f["D_card"], "causal_acceptance": f["acceptance"], "post_D_audit": ep.outcome})
        for event in events:
            next_payload({"episode_id": event["episode_id"], "record_type": event["type"]}, {"event": event})
        return {"status": "PASS", "row_count": count, "full_reconstruction": "ALL_ROWS_CANONICAL_JSON_BYTE_PARITY"}


def _number(value, percent=False):
    if value is None:
        return "未定义"
    return f"{value:.4%}" if percent else f"{value:.8f}"


def report(state):
    header = "# ACT-102 QGQM V2.2 纯日线行为画像首跑\n"
    if state["status"] == "FAIL_CLOSED":
        cause = state["failure"]
        return header + (
            f"\n执行状态为 `FAIL_CLOSED`。{cause['stage']} 阶段停止，错误为 `{cause['error']}`。\n\n"
            f"C1–C8 实测通过 {state['fixture_pass_count']}/8。抽样与计算完成状态见回执。\n\n"
            "FIT=0，累计冻结 291。2024+ 行情解码及 PFT 接触均为 0。\n"
        )
    d = state["diagnostics"]
    pool = state["pool"]
    old = state["legacy_transitive_component_diagnostics"]["total"]
    intro = (
        f"\n控制股 {pool['selected_count']} 只，从 2018-06-01 当日获准分片的合资格交集 {pool['eligible_count']} 只一次锁定。"
        f"合格波段 {d['eligible_total']} 个，因果冷却接纳 {d['E_V22']} 个。"
        f"同证券域的旧传递图合格代表 {old.get('eligible_representatives', 0)} 个。\n\n"
        "源范围为 2018-06-01 至 2023-12-29，2018 年仅预热。日截点为 D 日收盘因果代理，周截点以官方已闭合周为准。"
        "供应商历史实际发布时间的 PIT 认证状态为 `CANNOT_CONFIRM`。\n\n"
        f"体检 1 入评 {d['A1']} 个，体检 2 的 D 时点预测可定义 {d['A2_pred']} 个、实际入评 {d['A2']} 个，两端入评交集 {d['A1_intersect_A2']} 个。\n\n"
        "| 体检 | 股均 | 日均 | 支持股 | 覆盖 | 描述状态 | E2 抽取次数 |\n"
        "| --- | ---: | ---: | ---: | ---: | --- | ---: |\n"
    )
    lines = [header + intro]
    for name in ("delta1", "delta2"):
        q = d[name]
        lines.append(f"| {name} | {_number(q['security_equal_weight_mean'])} | {_number(q['daily_equal_weight_mean'])} | "
                     f"{q['support_securities']} | {_number(q['coverage'], True)} | {q['diagnostic_support_status']} | {q['rng_calls']} |")
    lines.extend(["", "两端总体门槛分别按至少 20 只支持股和至少 30% 覆盖判定。逐年、留一股、留一年、龄期等权及固定衰减的结果见 Summary。",
                  "", "## 广度与趋势、流动性条件", "",
                  "下表是 W>Y 且 20 日有效成交额均值在 5,000 万至 2 亿元内的控制池三档广度对照，含 UNKNOWN。",
                  "", "| 广度 | E | δ1 股均/日均 | δ1 支持股/覆盖 | δ2 股均/日均 | δ2 支持股/覆盖 |",
                  "| --- | ---: | ---: | ---: | ---: | ---: |"])
    breadth1 = d["delta1"]["strata"]["trend_amount_breadth"]
    breadth2 = d["delta2"]["strata"]["trend_amount_breadth"]
    for bucket, a in breadth1.items():
        b = breadth2[bucket]
        def entry(k):
            return (f"{_number(k['security_equal_weight_mean'])} / {_number(k['daily_equal_weight_mean'])} | "
                    f"{k['support_securities']} / {_number(k['coverage'], True)}")
        lines.append(f"| {bucket} | {a['E_g']} | {entry(a)} | {entry(b)} |")
    lines.extend([
        "", "条件桶按上述点值和覆盖描述。冷却后的对象仍可能共享同股历史与横截面冲击。"
        "本次推断状态固定为 `INCONCLUSIVE_CONDITIONAL_STABILITY_ONLY`。",
        "", "画像 CSV 将 D 五维卡及后验注记分域记录，B+1 单独落在事件轴。"
        "可见列可直接分析。PAYLOAD_BLOCK 行含 UTF-8 JSON 数组，按 CSV 顺序连接后，payload_record_id 是从 0 起的索引。先 Base64 解码，再 zlib 解压，可无损还原原卡与事件。",
        "", "FIT=0，累计冻结 291。2024+ 行情解码及 PFT 接触均为 0。", "",
    ])
    return "\n".join(lines)


def write_four(artifact, run, state, portraits):
    episodes, cards, tape, overview = portraits
    p = {k: artifact / v for k, v in NAMES.items()}
    state["csv_format"] = csv_output(p["csv"], state["status"], state.get("failure"), episodes, cards, tape, overview)
    state["csv_parity"] = verify_csv(p["csv"], state["status"], episodes, cards, tape, overview)
    timing = state["timing"]
    timing["wall_seconds_to_local_receipt"] = time.time() - state["timing_local_dispatch_epoch"]
    timing["runner_peak_RSS_MB"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6
    timing["peak_RSS_MB"] = max(timing["runner_peak_RSS_MB"], timing["source_auth_peak_RSS_MB"])
    write_json(p["summary"], {**state, "securities": overview})
    with p["report"].open("x", encoding="utf-8") as f:
        f.write(report(state))
    manifest = {k: fingerprint(p[k]) for k in ("summary", "csv", "report")}
    receipt = {k: v for k, v in state.items() if k not in ("diagnostics", "legacy_transitive_component_diagnostics")}
    if state.get("diagnostics"):
        d = state["diagnostics"]
        receipt["E_V22"] = d["E_V22"]
        receipt["diagnostic_endpoints"] = {
            k: {f: d[k][f] for f in ("security_equal_weight_mean", "daily_equal_weight_mean", "objects_scored",
                                      "support_securities", "coverage", "diagnostic_support_status", "rng_calls", "q_0_025")}
            for k in ("delta1", "delta2")
        }
    receipt["artifacts"] = {**manifest, "receipt": {
        "name": NAMES["receipt"], "hash_binding": "SHA-256 computed after sealing the bytes in preupload_exact_manifest.json."
    }}
    write_json(p["receipt"], receipt)
    manifest["receipt"] = fingerprint(p["receipt"])
    write_json(run / "preupload_exact_manifest.json", manifest)
    return manifest
