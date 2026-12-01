"""One-attempt native Mac execution and exact ACT-100 deliverables."""
from collections import Counter, defaultdict
import csv
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import resource
from statistics import median
import sys
import time
import traceback

import numpy as np
import pyarrow

import fixtures
from pipeline import ANCHOR, INFERENCE, LABELS, ROUTE, build_security, diagnose, freeze, sha, stable
from source_adapter import fixed_pool, observations, open_authorized, select_once

START_MONOTONIC = time.perf_counter()
HERE = Path(__file__).resolve().parent
BATCH = HERE.parents[2]
RUN = BATCH / "run"
ARTIFACT = BATCH / "deliverables"
CONTROLLER = BATCH / "controller"
CONTRACTS = BATCH / "contracts"
UPSTREAM = BATCH.parent / "ACT098_R2_20261201.iiEcBoAL" / "work"
NAMES = {
    "summary": "ACT100_QGQM_V2_1_SUMMARY_AND_TESTS_20261201.json",
    "csv": "ACT100_QGQM_V2_1_PORTRAIT_CARDS_2019_2023.csv",
    "report": "ACT100_QGQM_V2_1_DIAGNOSTIC_REPORT_20261201.md",
    "receipt": "ACT100_QGQM_V2_1_0FIT_RECEIPT_20261201.json",
}
PINNED = {
    "master.json": (1346936, "f29685e1538bd91c935ac05846a30de692b6d344465f1d4dde1e2ae0d39381ff"),
    "pool.json": (71038, "654fbb7079fce80abca6d8ca53d4fbff8a13d5f09008603d37850f232233400d"),
    "review.md": (16833, "ac2c379c1565741a199c4c5477ff0051da3a6b1a7def9ef526defcdcb9f92214"),
    "audit.json": (50207, "4db70a84a1680d1585fb7b97278d1ce92e015d29f65c4b79c8ae5da1702177cc"),
}
CARRIER = (12502, "df7efbd0907f1527cac0511586daf199dba548dfa552f790bac1713188de6c66")
FILE_IDS = {
    "SOP.txt": "1W61so1wfnDKYGd6czUhPSS4yxO4BpXMBAosyNJno3DY",
    "BASE.txt": "1Iea3-_snpqw2JayCMs09tB1JoJDCFXVIFGXhbE697o8",
    "R1.txt": "1cafbjsGyvgivQ_4-OnmWFp05fe6Yz26j3jORiCpKk8Y",
    "review.md": "15IzGIPW9vPbnPCPohaSF0luGKKeIy0Ju", "audit.json": "17f8NyxLCq7xOXTDUdVSN3llLCTJ0HCAA",
    "pool.json": "13fnWHrXuGEJdO90flx4vMRvRxozW5yU5", "master.json": "1Ll781pfi0XvXXZRcYVpLmIuJKOSutrG-",
}
REVISIONS = {
    "BASE.txt": "AHj4eMQ6-lJyXNPlmXwVNvJNqOmkJg9o-SxtwvlN8dA1YeZojvgFsvarX5Y6FkGDDYi-Ti6GcOIXdV54zlP9QXkZUjV_gbf5l24sJJtuvIE",
    "R1.txt": "AHj4eMSnvdvs2NerQg-4U4yVszqxswHdGzvk6txw9QdcudG5C-dVrzEBd2FTaoaa9LXzMFGTnYR2_t5LdNzxWxFdfVC3zHzldZf8EWd3ppg",
}
ZERO_GOVERNANCE = {
    "FIT": 0, "cumulative_FIT_frozen": 291, "model_fit_calls": 0,
    "parameter_search_runs": 0, "threshold_updates": 0, "pool_redraws": 0, "seed_trials": 0,
    "RESEARCH_ONLY": True, "action_permission": "NONE", "production_allowed": False,
    "buy_gate_updated": False, "orders_sent": False, "OOS_UNLOCK_ALLOWED": False,
    "later_market_rows_decoded": 0, "PFT_V4_ZERO_CONTACT": True, "PFT_V4_contacts": 0,
    "minute_payloads_read": 0, "holdout_or_sealed_payloads_read": 0, "TACTIC_ACT080_payloads_read": 0,
    "unselected_inner_members_semantically_decoded": 0,
}
IMPLEMENTATION_NAMES = ("pipeline.py", "fixtures.py", "source_adapter.py", "runner.py")


def ensure(valid, message):
    if not valid:
        raise ValueError(message)


def save(path, payload):
    with path.open("xb") as fp:
        fp.write(payload)


def jwrite(path, value):
    save(path, stable(value) + b"\n")


def read_json(path):
    return json.loads(path.read_bytes())


def fingerprint(path):
    b = path.read_bytes()
    return {"size": len(b), "sha256": sha(b)}


def module(name, path, expected):
    b = path.read_bytes()
    ensure(sha(b) == expected, name + " frozen identifier mismatch")
    spec = spec_from_file_location(name, path)
    mod = module_from_spec(spec)
    sys.modules[name] = mod
    exec(compile(b, str(path), "exec"), mod.__dict__)
    return mod


def check_contracts():
    identities = {name: {**fingerprint(CONTRACTS/name), "file_id": fid} for name, fid in FILE_IDS.items()}
    for name, expected in PINNED.items():
        r = identities[name]
        ensure((r["size"], r["sha256"]) == expected, name + " exact file verification")
    for name, revision in REVISIONS.items():
        ensure(revision in (CONTRACTS/"SOP.txt").read_text(), name + " requested frozen revision")
        identities[name]["native_revision_id_verified_by_controller"] = revision
    return identities


def carrier_module(state):
    if state["status"] in ("UNAVAILABLE", "FROZEN_FORMULA_CARRIER_UNAVAILABLE"):
        return None
    path = BATCH/"archive"/"indicators.py"
    before = fingerprint(path)
    ensure((before["size"], before["sha256"]) == CARRIER and path.stat().st_mode & 0o222 == 0,
           "archived carrier identity or read-only status changed")
    ensure(state["status"] == "ARCHIVED_EXACT_SHA" and state["sha256"] == before["sha256"],
           "carrier receipt mismatch")
    return module("act100_exact_white_yellow", path, CARRIER[1])


def preseal(identity, upstream_receipt, carrier_receipt, source_receipt):
    names = [*IMPLEMENTATION_NAMES]
    seal = {
        "suite": "V21_CAUSAL_FIXTURES_V1",
        "code": {n: fingerprint(HERE/n) for n in names},
        "fixture_specs": [{"id": cid, "failure": fail, "inputs_intervention_assertions": spec}
                          for cid, fail, spec in fixtures.SPECS],
        "numpy": np.__version__, "pyarrow": pyarrow.__version__,
        "implementation_env": sys.executable,
        "native_contracts": identity,
        "upstream_code": upstream_receipt["real_file_hash_matches"],
        "C1_C3_peer_baseline_name": "B1 per R1 §1.3 and incremental freeze review. SOP B+1 is the peer comparator in those rows. "
                                   "Independent event B+1 is tested by C6.",
        "carrier": carrier_receipt,
        "opaque_source_receipt_sha256": fingerprint(CONTROLLER/"source_gate.json")["sha256"],
        "opaque_source_gate": source_receipt["status"],
    }
    jwrite(RUN/"fixture_input_and_implementation_seal.json", seal)
    return seal


def run_fixtures(parser, carrier, states):
    for (cid, fail, spec), fixture in zip(fixtures.SPECS, fixtures.TESTS, strict=True):
        started = time.perf_counter()
        checks = []
        try:
            evidence = fixture(parser, carrier, checks)
            state = {"status": "PASS", "assertions": checks, "evidence": evidence}
        except Exception as err:
            state = {"status": "FAIL", "failure": fail, "assertions": checks, "error_type": type(err).__name__,
                     "error": str(err), "traceback": traceback.format_exc()}
        state["seconds"] = time.perf_counter() - started
        state["sealed_input"] = spec
        states[cid] = state
        jwrite(RUN/f"{cid}_result.json", state)
        print(cid, state["status"], flush=True)
        if state["status"] != "PASS":
            return fail
    return None


def symbol_cards(episodes, events, locks, controls):
    by_security = defaultdict(list)
    by_ep = {ep.key: ep.security for ep in episodes}
    event_group = defaultdict(list)
    for ep in episodes:
        by_security[ep.security].append(ep)
    for ev in events:
        event_group[by_ep[ev["episode_id"]]].append(ev)
    out = {}
    for s in (*controls, ANCHOR):
        es = by_security[s]
        cards = [locks[ep.key]["snapshot"] for ep in es if ep.eligible]
        event_list = event_group[s]
        sources = Counter(ep.snapshot["dimension_4"]["L4_source_state"]["D_bar"] for ep in es)
        eligible = [ep for ep in es if ep.eligible]
        outcomes = Counter(ep.label or (ep.outcome_audit or {}).get("censor_reason") or "UNKNOWN" for ep in eligible)
        means = {"W": [], "Y": [], "deviation_from_W": [], "deviation_from_Y": [], "retrace_depth_at_D": [],
                 "J": [], "leg2_leg1_mean_volume_ratio": [], "leg1_peak_vol_share": [],
                 "MACD_DIF": [], "MACD_DEA": [], "MACD_HIST": []}
        peers = defaultdict(list)
        selves = defaultdict(list)
        for c in cards:
            fields = c["dimension_2"] | c["dimension_3"]
            if fields["MACD"] is not None:
                fields |= {"MACD_" + k: v for k, v in fields["MACD"].items()}
            for key in means:
                value = fields.get(key)
                if value is not None:
                    means[key].append(value)
            for axis, q in c["dimension_5"].items():
                if q["other_securities"] is not None:
                    peers[axis].append(q["other_securities"]["midrank"])
                if q["same_security"] is not None:
                    selves[axis].append(q["same_security"]["midrank"])
        out[s] = {
            "role": "EXPOSED_JUNDA_DISPLAY_ONLY" if s == ANCHOR else "CONTROL",
            "attempts": len(es), "eligible": len(cards), "outcomes": dict(outcomes),
            "dimension_1": dict(Counter(c["dimension_1"]["W_POS_AT_D"] for c in cards)),
            "dimension_2": {"wick_waves": sum(bool(c["dimension_2"]["known_wick"]) for c in cards),
                            "levels_deviations_depth": {key: {"median": median(means[key]) if means[key] else None,
                                                               "present": len(means[key])}
                                                       for key in ("W", "Y", "deviation_from_W", "deviation_from_Y", "retrace_depth_at_D")}},
            "dimension_3": {key: {"median": median(means[key]) if means[key] else None, "present": len(means[key])}
                           for key in ("J", "leg2_leg1_mean_volume_ratio", "leg1_peak_vol_share", "MACD_DIF", "MACD_DEA", "MACD_HIST")},
            "dimension_4": {"attempt_eligibility": dict(Counter(ep.snapshot["dimension_4"]["L4_source_state"]["eligibility"]
                                                               for ep in es)),
                            "L4_D_bar_source_states": dict(sources),
                            "B_plus_1_timeline_only": dict(Counter(e["vol_ratio_bin"] for e in event_list if e["type"] == "B_PLUS_1"))},
            "dimension_5": {"peer": {k: {"median": median(v), "present": len(v)} for k, v in sorted(peers.items())},
                            "same_security": {k: {"median": median(v), "present": len(v)} for k, v in sorted(selves.items())}},
        }
    return out


def csv_output(episodes, events, locked, cards, status, reason):
    cols = ("record_type", "status", "security_id", "role", "episode_id", "D", "event_date", "t_D", "w_D",
            "eligibility", "representative_at_D", "post_D_label", "dimension_1", "dimension_2",
            "dimension_3", "dimension_4", "dimension_5", "evidence")
    with (ARTIFACT/NAMES["csv"]).open("x", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=cols, lineterminator="\n")
        writer.writeheader()
        if status == "FAIL_CLOSED":
            writer.writerow({"record_type": "RUN_STATUS", "status": "NOT_RUN", "evidence": reason})
            return

        def add(payload, details, dimensions):
            writer.writerow({**payload, "evidence": stable(details).decode(),
                             **{f"dimension_{i}": stable(dimensions.get(f"dimension_{i}")).decode() for i in range(1, 6)}})

        for s, card in cards.items():
            add({"record_type": "SECURITY_SUMMARY", "status": "OBSERVED" if card["attempts"] else "NO_STRUCTURE",
                 "security_id": s, "role": card["role"]},
                {k: v for k, v in card.items() if not k.startswith("dimension_")}, card)
        by_key = {n.key: n for n in episodes}
        for n in sorted(episodes, key=lambda e: (e.security, e.day, e.key)):
            lock = locked[n.key]
            snap = lock["snapshot"]
            add({"record_type": "D_ATTEMPT_CARD", "status": "FROZEN_D", "security_id": n.security,
                 "role": cards[n.security]["role"], "episode_id": n.key, "D": n.day,
                 "event_date": n.day, "t_D": snap["t_D"], "w_D": snap["w_D"],
                 "eligibility": snap["dimension_4"]["L4_source_state"]["eligibility"],
                 "representative_at_D": lock["cluster_asof_D"]["representative"],
                 "post_D_label": n.label or "UNKNOWN_OR_UNSCORABLE"},
                {"post_D_label_audit": n.outcome_audit, "D_snapshot_stable_sha256": sha(stable(snap)),
                 "D_input_source_version": snap["source_version"], "primary_E": lock["membership"]["primary_E"],
                 "B_plus_1_state_asof_D": lock["B_plus_1_state_asof_D"]}, snap)
        for event in events:
            n = by_key[event["episode_id"]]
            add({"record_type": "POST_D_" + event["type"], "status": event.get("status", "OBSERVED"),
                 "security_id": n.security, "role": cards[n.security]["role"],
                 "episode_id": n.key, "D": n.day, "event_date": event["event_date"]}, event, {})


def number(value, digits=6):
    return "UNKNOWN" if value is None else f"{value:.{digits}f}"


def md_report(state, cards):
    if state["status"] == "FAIL_CLOSED":
        return ("# ACT-100 QGQM V2.1｜本机执行中止\n\n"
                f"冻结流程在 `{state['stopped_at']}` 成功触发熔断，代码为 `{state['failure']}`。\n\n"
                f"合成硬门禁通过 {state['fixture_pass_count']}/6，控制股选择及首跑状态见回执。"
                "本件仅保留失败证据和流程状态。\n\n"
                "FIT=0，累计冻结291。2024+行情解码、分钟载荷、封存载荷与PFT接触均为0。\n")
    test = state["diagnostics"]
    control_ids = state["pool"]["selected"]
    summary = ["# ACT-100 QGQM V2.1｜纯日线历史行为画像", "",
               "本轮画像基于2019-01-02至2023-12-29的冻结日线与已闭合周线。2018-06-01至2018-12-28仅供预热。"
               "时间口径为 FROZEN_BAR_CLOSE_CAUSAL_PROXY。真实供应商历史发布时间的 PIT 认证状态为 CANNOT_CONFIRM。", "",
               "## 执行边界", "",
               f"四端原字节核验通过，C1–C6合成门禁通过6/6。2018-06-01身份交集为{state['pool']['eligible_20180601_pool_count']}只，"
               f"按固定盐一次选定{len(control_ids)}只。钧达股份（002865.SZ）单列为已曝光展示锚。"
               "允许池交集由保管人证明，禁区名单一直隔离。", "",
               f"协议 `{ROUTE}`，推断状态 `{INFERENCE}`。柔性复权只在获准源上由 RAW×adj_factor 构造 HFQ。"
               "C1/C3 使用 R1 留一股 B1。C6 单独检查 B+1 事件变化及 D 快照隔离。", "",
               "## 钧达五维画像", ""]
    card = cards[ANCHOR]
    for k, name in enumerate(("位阶", "回撤与支撑", "量与辅助动量", "节奏与反证", "相对分位"), start=1):
        summary.append(f"{k}. {name} `{stable(card[f'dimension_{k}']).decode()}`")
    summary += ["", f"钧达共登记 {card['attempts']} 个候选、{card['eligible']} 个 eligible。"
                "CSV 保留逐候选 D 快照、L4 回踩事实和独立的 D 后事件。B+1 箱采用 <0.5、[0.5, 0.75)、≥0.75，含 UNKNOWN。", "",
                "## 控制股逐股对比", "",
                "| 证券 | 候选 | eligible | Δ1证券均值 | Δ2证券均值 | J可用 | 白/黄可用 |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for s in control_ids:
        c = cards[s]
        a, b = (test[e]["scores_by_security"].get(s) for e in ("delta1", "delta2"))
        levels = c["dimension_2"]["levels_deviations_depth"]
        summary.append(f"| {s} | {c['attempts']} | {c['eligible']} | {number(a)} | {number(b)}"
                       f" | {c['dimension_3']['J']['present']} | {levels['W']['present']}/{levels['Y']['present']} |")
    summary += ["", "## 双体检", "",
                f"控制股 eligible={test['eligible_total']}，E={test['E']}，A1∩A2={test['A1_intersect_A2']}，"
                f"交集占比={number(test['intersection_coverage'])}。", ""]
    for end in ("delta1", "delta2"):
        e = test[end]
        stab = e["conditional_stability"]
        coverage = number(e["coverage"])
        summary.append(f"- {end} 点估计={number(e['point'])}，支持股={e['support_securities']}，"
                       f"评分数={e['A_j']}，覆盖={coverage}，描述状态 `{e['diagnostic_support_status']}`。"
                       f"条件重抽样实际{stab['draw_calls']}次，q0.025={number(stab['q_0_025'])}。")
    summary += ["", "逐年、LOSO 与 LOYO 从冻结评分账删除相应当前贡献后重新归一化。"
                "两端点权重、H/J/Y、参照年龄、B0 弱参考及重抽样全量见 Summary。"
                "本轮统计结论仅为条件稳定性描述，OOS仍冻结。", ""]
    return "\n".join(summary)


def write_delivery(state, csv_args, wall_origin, pure_seconds):
    status = state["status"]
    episodes, events, locks, cards = csv_args
    jwrite(ARTIFACT/NAMES["summary"], state)
    csv_output(episodes, events, locks, cards, status, state.get("failure"))
    save(ARTIFACT/NAMES["report"], md_report(state, cards).encode())
    timing = {"run_wall_seconds": time.perf_counter() - START_MONOTONIC,
              "wall_seconds_to_local_receipt": time.time() - wall_origin,
              "pure_compute_seconds": pure_seconds,
              "peak_RSS_MB": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1_000_000,
              "numpy": np.__version__, "pyarrow": pyarrow.__version__, "timezone": "Asia/Shanghai"}
    delivered = {n: {"name": file_name, **fingerprint(ARTIFACT/file_name)}
                 for n, file_name in NAMES.items() if n != "receipt"}
    receipt = {
        "execution_platform": "CODEX_MAC", "status": status,
        "failure": state.get("failure"), "stopped_at": state.get("stopped_at"),
        "inference_status": INFERENCE,
        "fixture_pass_count": state["fixture_pass_count"], "C1_C6": {k: v["status"] for k, v in state["causal_fixtures"].items()},
        "fixture_seal": fingerprint(RUN/"fixture_input_and_implementation_seal.json") if
        (RUN/"fixture_input_and_implementation_seal.json").is_file() else None,
        "carrier": state.get("carrier"), "pool": state.get("pool"),
        "market_first_run_completed": status == ROUTE,
        "timing": timing, "cleanup": {"temporary_cache_files": 0, "temporary_cache_bytes": 0,
                                      "materialized_market_cache": False,
                                      "market_I_O": "approved in-process buffers; process exit releases memory"},
        "governance": state["governance"],
        "prior_cloud_fail_closed": state.get("prior_cloud_fail_closed"),
        "artifacts": {**delivered, "receipt": {"name": NAMES["receipt"], "exact_self_identity": "LOCAL_PREUPLOAD_MANIFEST"}},
    }
    jwrite(ARTIFACT/NAMES["receipt"], receipt)
    jwrite(RUN/"preupload_exact_manifest.json",
           {n: {"name": file_name, **fingerprint(ARTIFACT/file_name)} for n, file_name in NAMES.items()})
    print(json.dumps({"status": status, "failure": state.get("failure"), "tests": state["fixture_pass_count"],
                      "selection": (state.get("pool") or {}).get("selected_count", 0),
                      "pure_compute_seconds": pure_seconds}, ensure_ascii=False), flush=True)


def main():
    ensure(sys.dont_write_bytecode, "run with -B to keep the audit cache-free")
    scope = read_json(CONTROLLER/"scope.json")
    start_epoch = scope["local_start_epoch"]
    jwrite(RUN/"once_claim.json", {"recorded_at": datetime.now().astimezone().isoformat(), "pid": __import__("os").getpid(),
                                  "phase": "BEFORE_C1_C6_AND_BEFORE_MARKET", "research": ROUTE})
    state = {"task": "ACT100", "status": "FAIL_CLOSED", "protocol_mode": ROUTE, "inference_status": INFERENCE,
             "stage_log": [], "fixture_pass_count": 0, "causal_fixtures": {},
             "prior_cloud_fail_closed": None,
             "governance": dict(ZERO_GOVERNANCE), "pool": None, "diagnostics": None}
    stage = "SOURCE_AND_CARRIER"
    market_audit = {"signed_partition_physical_rows": Counter(), "selected_application_rows": Counter(),
                    "physical_note": "Predicate-pushed Arrow materializes only admitted identifiers. "
                                     "Shared encoded pages may be decompressed during scan. "
                                     "The universe listed here contains only row metadata totals, not any unadmitted price records."}
    pure = 0.0
    delivery_data = ([], [], {}, {})
    try:
        identity = check_contracts()
        source_receipt = read_json(CONTROLLER/"source_gate.json")
        ensure(source_receipt["status"] == "PASS" and source_receipt["master_sha256"] == PINNED["master.json"][1]
               and source_receipt["pool_sha256"] == PINNED["pool.json"][1], "controller four-end receipt")
        up = read_json(CONTROLLER/"upstream_identity.json")
        state["prior_cloud_fail_closed"] = up["prior_cloud_failure"]
        ensure(up["status"] == "PASS", "upstream source identity unavailable")
        parser = module("act100_exact_act098_parser", UPSTREAM/"parser.py", up["real_file_hash_matches"]["parser.py"])
        ingress = module("act100_exact_act098_ingress", UPSTREAM/"ingress.py", up["real_file_hash_matches"]["ingress.py"])
        state["carrier"] = read_json(CONTROLLER/"carrier_archive.json")
        carrier = carrier_module(state["carrier"])
        pool = read_json(CONTRACTS/"pool.json")
        allowed = fixed_pool(pool)
        state["custodian"] = {"file_id": FILE_IDS["pool.json"], "size": PINNED["pool.json"][0],
                              "sha256": PINNED["pool.json"][1], "allowed_count": len(allowed),
                              "attestation": pool["prohibited_sets_excluded_zero_disclosure"]}
        state["source_verification"] = source_receipt
        state["native_contracts"] = identity
        stage = "C1_C6"
        state["fixture_seal"] = preseal(identity, up, state["carrier"], source_receipt)
        fixture_start = time.perf_counter()
        failure = run_fixtures(parser, carrier, state["causal_fixtures"])
        pure += time.perf_counter() - fixture_start
        state["fixture_pass_count"] = sum(v["status"] == "PASS" for v in state["causal_fixtures"].values())
        if failure:
            raise RuntimeError(failure)
        state["stage_log"].append(stage)
        stage = "SIGNED_SOURCE_READ"
        cal, payloads, audit = open_authorized(ingress, read_json(CONTRACTS/"master.json"), source_receipt,
                                               state["causal_fixtures"])
        state["market_source_authentication"] = audit
        stage = "ONCE_CONTROL_SAMPLE"
        selected, state["pool"] = select_once(payloads, allowed, RUN)
        jwrite(RUN/"market_execution_claim.json", {"selection": selected, "pool": state["pool"]["pool_manifest_sha256"],
                                                  "calendar_bounds": [cal[0], cal[-1]],
                                                  "fixture_seal": fingerprint(RUN/"fixture_input_and_implementation_seal.json")["sha256"]})
        stage = "DAILY_DERIVATION"
        ids = (*selected, ANCHOR)
        series, state["source_bar_status"] = observations(parser, cal, payloads, ids, market_audit)
        del payloads
        state["stage_log"].append(stage)
        stage = "PORTRAIT_AND_SCORE"
        started = time.perf_counter()
        episodes, events = [], []
        try:
            for s in ids:
                new_attempts, new_events = build_security(parser, carrier, cal, series.pop(s), s)
                episodes.extend(new_attempts)
                events.extend(new_events)
            locked, final_graph = freeze(episodes, selected)
            state["diagnostics"], scores = diagnose(episodes, locked, selected, tuple(map(str, range(2019, 2024))))
            cards = symbol_cards(episodes, events, locked, selected)
        finally:
            pure += time.perf_counter() - started
        state["stage_log"].append(stage)
        stage = "IMMUTABLE_RESEARCH_LEDGER"
        ledger_set = {"D_freeze": locked, "final_graph_disclosure_only": final_graph,
                      "score_contributions": scores, "B_plus_1_and_D_post_events": events}
        jwrite(RUN/"frozen_d_and_post_d_ledgers.json", ledger_set)
        state["research_ledger"] = fingerprint(RUN/"frozen_d_and_post_d_ledgers.json")
        state["frozen_scoring_rows"] = scores
        state["frozen_D_ledgers_primary_E"] = {k: v for k, v in locked.items() if v["membership"]["primary_E"]}
        state["securities"] = cards
        state["status"] = ROUTE
        state["stage_log"].append(stage)
        delivery_data = (episodes, events, locked, cards)
    except Exception as err:
        state["stopped_at"] = stage
        state["failure"] = str(err) if stage == "C1_C6" else f"{stage}: {type(err).__name__}: {err}"
        jwrite(RUN/"failure.json", {"stage": stage, "error": str(err), "stack": traceback.format_exc()})
        for cid, _, _ in fixtures.SPECS:
            state["causal_fixtures"].setdefault(cid, {"status": "NOT_RUN"})
        if stage == "ONCE_CONTROL_SAMPLE" and (RUN/"pool_freeze.json").is_file():
            state["pool"] = read_json(RUN/"pool_freeze.json")
    state["market_projection"] = market_audit
    state["governance"]["market_rows_decoded"] = sum(market_audit["selected_application_rows"].values())
    state["cleanup"] = {"temporary_cache_files": 0, "temporary_cache_bytes": 0}
    state["pure_compute_seconds"] = pure
    write_delivery(state, delivery_data, start_epoch, pure)
    return 0 if state["status"] == ROUTE else 2


if __name__ == "__main__":
    raise SystemExit(main())
