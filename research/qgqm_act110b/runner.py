"""Run the two frozen D2 telescope gates on the signed local daily Reader."""
import argparse
import ctypes
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic
from zoneinfo import ZoneInfo

import numpy as np

from research.qgqm_act105.local_daily import (
    ARCHIVE_SHA, packed_day_index, raw_day_records, read_local_tape, rehab_prefix,
)
from research.qgqm_act105.source import FIRST, INPUTS, LAST, POOL_SHA, require
from research.qgqm_act107a.runner import AUTHORITY, CONFIG, FROZEN_LOCAL, REHAB_ROOT
from research.qgqm_act107a.engine import DERANGEMENTS, SEED
from research.qgqm_act107a.evaluate import RESAMPLES

from . import engine as d2
from . import evaluation as ev

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
DELIVERABLES = ROOT / "deliverables"
PROFILE = ROOT / "temp_cache/approved.sb"
SOP = CONTROLLER / "SOP.json"
READ_DIRS = (CONFIG.parent / "raw", REHAB_ROOT / "responses")
CONTRACTS = Path.home() / "Desktop/待删除文件夹/ACT107A_QGQM_D1_IDENTITY_DRIFT_20261202/contracts"
POOL, CALENDAR = (CONTRACTS / name for name in ("pool.json", "master.json"))
SOP_ID = "1jbIkVsWyFTtWYXHOmbUulmMraHacSIVaIaTnYv1zcsE"
SOP_REVISION = "AHj4eMRnKir-0Pr4_nuAwCvucvs3cC_GUQWj7i-YGDxfad3vAiBtNlkWiS-t59Jl_YHHpivHlYqdeYH6-YRjiCvTdWSVIzwEJYWktgEXztY"
KB10 = frozenset(("002865.SZ", "002242.SZ", "001219.SZ", "000547.SZ", "000058.SZ", "000948.SZ",
                  "002779.SZ", "002715.SZ", "300689.SZ", "300528.SZ"))
EVIDENCE = tuple(CONTROLLER / f"writer_{kind}.json" for kind in ("fixtures", "daily_authority", "artifacts"))
OUTPUTS = {kind: DELIVERABLES / f"ACT110B_QGQM_D2_TELESCOPE_{kind.upper()}_20261202.{extension}"
           for kind, extension in (("summary", "json"), ("report", "md"))}
GOVERNANCE = {
    "FIT": 0, "cumulative_FIT_frozen": 291, "2024+_decoded": "0B", "2024_plus_decoded_bytes": 0,
    "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
    "orders_sent": False, "OOS_UNLOCK_ALLOWED": False, "PFT_V4_ZERO_CONTACT": True,
    "minute_read": 0, "ventoy_mounted": False, "ACT086_V1_accessed": False,
    "tactics_accessed": False, "Dot_accessed": False,
}
METHOD = {
    "dates": "2018-06-01..2023-12-29 trusted HFQ only; test triggers and anchors 2020 onward.",
    "reader_fence": "Kernel denies network, writes outside evidence, and unrelated daily roots. Two signed reference "
                    "parent folders use a second exact CPython open audit fence because the macOS sandbox compiler "
                    "cannot serialize the full literal filter set. Path authorization is derived only from hashed "
                    "allowlist/config/checkpoint. Reader verifies native/factor hashes and decodes only admitted dates.",
    "profiling": "ACT-107A 12x21, support 15/8/168 for D2A; 15 gap observations and n/(n+20) for D2B. "
                 "Calendar [d-271,d-20], high>low, previous close requires the immediately prior exchange row.",
    "groups": "ACT-107A complete lag60 H-L/previous exchange close and lag20 amount; regime-specific lexicographic "
              "terciles on each trait's eligible profile universe, >=21, amount then amp fallback. Regime is a code/date "
              "proxy; PIT ST/special-limit state not evidenced. Slice = pre-fallback amp top and amount bottom/middle.",
    "quarter_targets": "2020Q2..2023Q4, 15 full targets. Target thresholds 42 trusted valid D2A days or "
                       "3 trusted valid D2B gap days. Matched B/P/X score each stock, then equal weight quarters.",
    "permutations": "Uniform rejection of full permutations with any fixed point, 199 per qualifying group, "
                    "PCG64(107) separate streams by stage and trait. Only residuals move. All donor groups are "
                    "frozen from lagged profiles before event/maturity filters. Stage 2 shares draws across cell views.",
    "events": "First qualifying trigger in evaluation window, skip next four exchange sessions for same event and stock. "
              "Dedup before ex-post buyability screen. E_SURGE requires prior exchange-session trigger and 20 prior "
              "trusted volume rows. Each horizon uses a common complete event mask for P/X; no imputation. "
              "H_d>L_d is a retrospective entry screen. It is unavailable at entry and does not certify tradability.",
    "quintiles": "Descending s and ascending stock ID tie-break, numpy.array_split into 5 (Q5 to Q1). "
                  "Means for Q5-Q1 and X weight days equally. Quintile median, win and ES05 are pooled across trades.",
    "inference": "Non-circular moving calendar blocks, 2 quarters or 3 natural months, 1999 PCG64(107) draws. "
                 "Stage 2 resamples within-day sums/counts for day equal weighting. Stage 1 stock bootstrap reweights "
                 "whole histories within each quarter. Stage 2 stock sensitivity holds ranks, quintile and day denominators "
                 "fixed and resamples all paired stock contributions as one unit.",
    "gates": "Stage 1 support on both time lower bounds >0, reject when at least one upper <=0, otherwise inconclusive. "
             "Stage 2 requires at least one FULL event/outcome with both time lower bounds >0 and both stock "
             "interval lower bounds >=0; small/high slice descriptive only. No multiplicity adjustment in frozen SOP.",
}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read_signed(path, expected_size, expected_sha):
    raw = path.read_bytes()
    require((len(raw), sha256(raw).hexdigest()) == (expected_size, expected_sha), f"signed input mismatch {path.name}")
    return json.loads(raw)


def write(path, payload):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True, allow_nan=False)
        handle.write("\n")


def source_pins():
    for path, expected in FROZEN_LOCAL.items():
        require(digest(path) == expected, f"frozen local metadata SHA mismatch {path.name}")
    return {path.name: sha for path, sha in FROZEN_LOCAL.items()}


def roster():
    file_id, size, sha = INPUTS["pool.json"]
    proof = read_signed(POOL, size, sha)
    ids = tuple(proof["allowed_security_ids"])
    attestations = proof["excluded_sets_attested"]
    require(len(ids) == len(set(ids)) == proof["allowed_pool_count"] == 3875
            and ids == tuple(sorted(ids))
            and all(re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code) for code in ids)
            and sha256("\n".join(ids).encode()).hexdigest() == proof["allowed_pool_sha256"] == POOL_SHA
            and proof["all_intersections_zero"] is True and len(attestations) == 6
            and all(item["intersection_with_allowed_pool"] == 0 for item in attestations.values())
            and attestations["junda_display_anchor"]["security_id"] not in ids and not KB10.intersection(ids),
            "frozen allowlist or exclusion attestation failure")
    return ids, {"file_id": file_id, "bytes": size, "sha256": sha, "pool_id_sha256": POOL_SHA,
                 "count": len(ids), "KB10_intersection": 0, "attestation_id": proof["attestation_id"],
                 "custodian_all_intersections_zero": True}


def calendar():
    _, size, sha = INPUTS["master.json"]
    days = tuple(read_signed(CALENDAR, size, sha)["unified_source"]["calendar_common"])
    require((len(days), days[0], days[-1]) == (1358, FIRST, LAST) and days == tuple(sorted(set(days)))
            and days.index(d2.FIRST_EVAL) >= 272, "signed exchange calendar range or warmup")
    return days


def quote(path):
    return json.dumps(str(path), ensure_ascii=False)


def approved_assets(ids):
    authority = json.loads(AUTHORITY.read_bytes())
    package = authority["approved_package"]
    archive = Path(package["path"])
    require(archive.resolve() == archive and package["sha256"] == ARCHIVE_SHA, "archive binding drift")
    config = json.loads(CONFIG.read_bytes())
    checkpoint = json.loads((REHAB_ROOT / "checkpoint.json").read_bytes())["symbols"]
    native = tuple(Path(asset["path"]) for record in config["stocks"] if record["code"] in ids
                   for asset in record["sources"] if asset["name"] == "native")
    factors = tuple(Path(checkpoint[code]["response"]["path"]) for code in ids
                    if checkpoint.get(code, {}).get("status") in {"OK", "EMPTY"})
    for paths, parent in zip((native, factors), READ_DIRS, strict=True):
        require(all(path.parent == parent and path.resolve() == path for path in paths), "signed asset path drift")
    return archive, native, factors


def profile_text():
    source_pins()
    books, _ = roster()
    archive, _, _ = approved_assets(frozenset(books))
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    read_dirs = (MODULE, SOURCE / "research/qgqm_act105", SOURCE / "research/qgqm_act107a", runtime, DELIVERABLES, PROFILE.parent, *READ_DIRS)
    allow_dirs = " ".join(f"(subpath {quote(p)})" for p in read_dirs)
    read_files = (SOURCE, SOURCE / "research", SOP, POOL, CALENDAR, archive, *FROZEN_LOCAL, *EVIDENCE)
    allow_refs = " ".join(f"(literal {quote(p)})" for p in dict.fromkeys(read_files))
    evidence = " ".join(f"(literal {quote(p)})" for p in EVIDENCE)
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        '(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp"))',
        f"(allow file-read-data {allow_dirs} {allow_refs})",
        f"(allow file-write* (subpath {quote(DELIVERABLES)}) {evidence})",
    ))


def sandbox_denied(operation, path=None):
    check = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    check.restype = ctypes.c_int
    if path is None:
        return check(os.getpid(), operation.encode(), 0, ctypes.c_void_p()) == 1
    return check(os.getpid(), operation.encode(), 1, str(path).encode(), ctypes.c_void_p()) == 1


class DailyAssetFence:
    """Audit exact native/HFQ opens inside the two OS-scoped reference folders."""

    def __init__(self, ids):
        _, native, factors = approved_assets(frozenset(ids))
        self.allowed = {str(path) for path in (*native, *factors)}
        self.parents = tuple(str(path) + os.sep for path in READ_DIRS)
        self.opened = set()
        self.denied = 0
        sys.addaudithook(self.audit)

    def audit(self, event, args):
        if event != "open" or not isinstance(args[0], (str, bytes, os.PathLike)):
            return
        path = os.path.abspath(os.fsdecode(args[0]))
        canonical = os.path.realpath(path)
        if not path.startswith(self.parents) and not canonical.startswith(self.parents):
            return
        if path != canonical or path not in self.allowed:
            self.denied += 1
            raise PermissionError("ACT110B_DAILY_ASSET_NOT_ALLOWLISTED")
        self.opened.add(path)

    def test(self):
        for directory in READ_DIRS:
            try:
                (directory / "outside_ACT110B_members.day").open("rb")
            except PermissionError as exc:
                require(str(exc) == "ACT110B_DAILY_ASSET_NOT_ALLOWLISTED", "wrong denial layer")
            else:
                raise RuntimeError("off-pool market open not intercepted by exact fence")
        require(self.denied == len(READ_DIRS) and not self.opened, "T3 off-pool probe or premature daily read")
        return True

    def identity(self):
        return {"allowed_path_count": len(self.allowed), "opened_path_count": len(self.opened),
                "opened_paths_sha256": sha256("\n".join(sorted(self.opened)).encode()).hexdigest(),
                "denied_probe_count": self.denied,
                "outside_roster_daily_payload_opens": len(self.opened - self.allowed)}


def fixtures(pool, source, asset_fence):
    day = 271
    values = np.full((300, 4), np.nan)
    values[:168, 0] = .1
    for i in range(11):
        values[i * 21:i * 21 + 15, 1] = .2
    values[:147, 2] = .3
    values[252:272] = 999
    raw, weight, support = d2.raw_profile(values, day, "D2A")
    require(np.isclose(raw[0], .1) and weight[0] == 8 / 20 and support.tolist() == [168, 165, 147, 0]
            and np.isnan(raw[1:]).all(), "T1 unsupported block or near-20 breach")
    fade = np.full((300, 2), np.nan)
    fade[:14] = 0
    fade[251, 0] = 1
    fade[252:272] = 1
    raw, weight, support = d2.raw_profile(fade, day, "D2B")
    require(raw[0] == 1 / 15 and weight[0] == 15 / 35 and support.tolist() == [15, 14]
            and np.isnan(raw[1]), "T1 gap support or near-20 breach")
    require(d2.lag_mean(np.arange(21., dtype=float).reshape(-1, 1), 20)[20, 0] == 9.5
            and np.flatnonzero(d2.first_within_five(np.ones((11, 1), bool))).tolist() == [0, 5, 10],
            "T1 lag volume or trigger dedup")

    ids = np.arange(21)
    perm = d2.deranged(len(ids), ev.rng())
    require(perm.shape == (199, len(ids)) and (perm != ids).all()
            and (np.sort(perm, axis=1) == ids).all() and np.array_equal(perm, d2.deranged(len(ids), ev.rng())),
            "T2 derangement scope or reproducibility")
    baseline, residual = np.linspace(.25, .75, len(ids)), np.linspace(-.05, .05, len(ids))
    prediction = d2.predict(baseline, residual[perm], "D2B")
    require(np.allclose(prediction - residual[perm], baseline) and not np.allclose(prediction - residual[perm], baseline[perm]),
            "T2 recipient cohort mean must not move")
    table = ev.EventCell(len(ids))
    table.add(0, ids, np.arange(21.) / 100, np.arange(21.), perm.astype(float))
    require(len(table.days) == 1 and sum(len(q[0]) for q in table.quintiles) == 21
            and np.isclose(table.spread[0], .165), "T2 paired event denominator or ranking")

    packed = packed_day_index((FIRST, LAST))
    counts = {"predecode_noncalendar_records_skipped": 0, "daily_numeric_records_decoded": 0,
              "rehab_later_rows_skipped_before_value_decode": 0}
    admissible = next(iter(packed)) + bytes(28)
    future = (20240102).to_bytes(4, "little") + bytes([255] * 28)
    market = raw_day_records(admissible + future, packed, counts)
    no_factor = rehab_prefix(b'{"code":"SZ.002242","events":[{"ex_div_date":"2024-01-02"}]}', "002242.SZ", 1, counts)
    probes = {
        "network_denied": sandbox_denied("network-outbound"),
        "nonmarket_read_denied": sandbox_denied("file-read-data", SOURCE / "AGENTS.md"),
        "other_source_denied": sandbox_denied("file-read-data", ROOT.parent / "outside_ACT110B"),
        "ventoy_denied": sandbox_denied("file-read-data", Path("/Volumes/Ventoy")),
        "daily_authority_write_denied": sandbox_denied("file-write-data", AUTHORITY),
        "module_write_denied": sandbox_denied("file-write-data", MODULE),
        "off_pool_daily_open_intercepted_before_syscall": asset_fence.test(),
    }
    require(set(market) == {0} and not no_factor and all(v == 1 for v in counts.values()) and all(probes.values())
            and pool["count"] == 3875 and pool["KB10_intersection"] == 0 and pool["custodian_all_intersections_zero"],
            "T3 isolation or source fence")
    return {"T1": "PASS", "T2": "PASS", "T3": "PASS", "pool": pool, "pins": source,
            "sandbox_probes": probes, "synthetic_cutoff_counts": counts, "governance": GOVERNANCE}


def fmt(value, percent=False):
    if value is None:
        return "缺证"
    return f"{value:+.2%}" if percent else f"{value:+.3e}"


def fmt_ci(key, percent=False):
    ci = key["ci95"]
    brackets = "缺证" if ci is None else f"[{fmt(ci[0], percent)}, {fmt(ci[1], percent)}]"
    return f"{fmt(key['estimate'], percent)} {brackets}"


def report(summary):
    s1, s2 = summary["stage_1"], summary["stage_2"]
    trusted = summary["provenance"]["local_daily"]["coverage"]["symbols_hfq_eligible"]
    lines = ["# ACT-110B D2 行为身份与开盘事件盲测", "",
             f"允许池预先验签 3,875 只，其中 {trusted:,} 只具备可信后复权因子历史。"
             "高开与放量阳线次日开盘分别评分。"
             "交易结果采用 2020–2023 年可信后复权日线，2024+ 解码 0B。", "",
             "**第一关**。15 个完整目标季度，按股、按季度等权比较均方误差。"
             "正值表示真实画像 P 的误差较小。括号内为连续两季度块的 95% 区间。", "",
             "| DNA | 通过规则 | B−P | X−P | 可评分股·季 |",
             "|---|---|---:|---:|---:|"]
    for trait in d2.TRAITS:
        result = s1[trait]
        effects = result["contrasts"]
        lines.append(f"| {trait} | {result['verdict']} | {fmt_ci(effects['Delta_L1'])} | "
                     f"{fmt_ci(effects['Delta_L_XP'])} | {effects['Delta_L_XP']['scored_stock_periods']:,} |")
    lines.extend(["", "**第二关**。日等权收益差。日内为毛收益，T+5 与 T+10 扣 40bp。"
                  "X 为 199 次同组无固定点置换均值。括号内为连续三月块的 95% 区间。", "",
                  "| 事件 / 收益 | DNA | P Q5−Q1 | X | P−X | 日数 | 小盘高弹性 P−X / 日数 |",
                  "|---|---|---:|---:|---:|---:|---:|"])
    for event in d2.EVENTS:
        for horizon in d2.HORIZONS:
            name = ev.keyed_horizon(horizon)
            for trait in d2.TRAITS:
                cells = s2["traits"][trait]["events"][event][name]
                full, sliced = cells["FULL"], cells["SMALL_HIGH_ELASTIC"]
                effects = full["contrasts"]
                lines.append(f"| {event} / {name} | {trait} | {fmt_ci(effects['Q5_minus_Q1'], True)} | "
                             f"{fmt(full['X_Q5_minus_Q1'], True)} | {fmt_ci(effects['Delta_Spread_XP'], True)} | "
                             f"{full['coverage']['scored_days']} | "
                             f"{fmt(sliced['contrasts']['Delta_Spread_XP']['estimate'], True)} / {sliced['coverage']['scored_days']} |")
    reasons = []
    for trait in d2.TRAITS:
        contrasts = s1[trait]["contrasts"]
        for name, label in (("Delta_L1", "B−P"), ("Delta_L_XP", "X−P")):
            ci = contrasts[name]["ci95"]
            if ci is None:
                reasons.append(f"{trait} 的 {label} 区间缺证。")
            elif ci[1] <= 0:
                reasons.append(f"{trait} 的 {label} 区间上界不高于零。")
            elif ci[0] <= 0:
                reasons.append(f"{trait} 的 {label} 区间跨零。")
    lines.extend(["", "**裁决**。" + "，".join(
        f"{trait} 为 {summary['final_verdict'][trait]['verdict']}" for trait in d2.TRAITS) + "。"
        + "".join(reasons), "",
        "主账用同日同收益窗口的共同可评分事件股。缺证、尾窗右删失和少于五股的日期单列。"
        "小盘高弹性切片采用成交额低或中档且振幅高档，按当日各制度内的有效滞后数据分档。"
        "五分档均值、中位数、胜率、逐笔 ES05 和按股重抽样区间见 JSON。", "",
        "H>L 是收盘后可核实的回顾性入场筛选。样本包含重叠持有期，按股核查固定原排名和日内权重。"
        "分事件与期限的多项检验未调整多重比较，所有裁决仅供研究。FIT=0/291，分钟读取 0，订单 0。", ""])
    return "\n".join(lines)


def run():
    start = monotonic()
    doc = json.loads(SOP.read_bytes())
    require((doc["documentId"], doc["revisionId"]) == (SOP_ID, SOP_REVISION), "wrong ACT-110B contract")
    ids, pool = roster()
    pins = source_pins()
    asset_fence = DailyAssetFence(ids)
    qa = fixtures(pool, pins, asset_fence)
    write(EVIDENCE[0], qa)
    print("FIXTURES=3/3 PASS", flush=True)
    days = calendar()
    source = {}
    tape = read_local_tape(days, ids, (None,) * len(ids), AUTHORITY, CONFIG, (REHAB_ROOT,), source,
                           lambda n, total, _: print(f"AUTHORIZED_HFQ_SYMBOLS={n}/{total}", flush=True))
    bounds = source["market_source_boundary"]
    require(tape.ids == ids and tape.dates == days and source["archive_primary_members"] == 3875
            and (bounds["first"], bounds["last"], bounds["later_decoded_bytes"]) == (FIRST, LAST, 0),
            "daily projection or numeric boundary drift")
    source["daily_asset_fence"] = asset_fence.identity()
    require(asset_fence.denied == len(READ_DIRS) and asset_fence.opened <= asset_fence.allowed, "daily asset fence breach")
    write(EVIDENCE[1], source)
    signals = d2.prepare(tape)
    st1 = ev.stage1(tape, signals, lambda msg: print(msg, flush=True))
    st2 = ev.stage2(tape, signals, lambda msg: print(msg, flush=True))
    final = ev.verdicts(st1, st2)
    disposable = (PROFILE, *(PROFILE.parent / name for name in
                  ("literal_failed.sb", "chunk_probe.sb", "regex_probe.sb", "regex_short_probe.sb")))
    require(all(path.is_file() for path in disposable), "stage-owned sandbox proof missing")
    inventory = {path.name: {"bytes": path.stat().st_size, "sha256": digest(path)} for path in disposable}
    summary = {
        "task": "ACT-110B", "status": "SUCCESS", "fixtures": qa, "governance": GOVERNANCE,
        "sop": {"id": SOP_ID, "revision": SOP_REVISION, "sha256": digest(SOP)},
        "provenance": {"pool": pool, "source_pins": pins, "calendar_sha256": INPUTS["master.json"][2],
                       "local_daily": source}, "method": METHOD,
        "statistical_plan": {"seed": SEED, "permutations": DERANGEMENTS, "bootstrap_replicates": RESAMPLES},
        "stage_1": st1, "stage_2": st2, "final_verdict": final,
        "local_cleanup": {
            "status": "PENDING_CONTROLLER_VERIFICATION", "files": None, "bytes": None,
            "disposable_dir": "temp_cache", "disposable_names": sorted(inventory),
            "pre_upload_inventory": inventory,
        },
        "wall_seconds": monotonic() - start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss,
        "computed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    }
    write(OUTPUTS["summary"], summary)
    with OUTPUTS["report"].open("x", encoding="utf-8") as handle:
        handle.write(report(summary))
    require(report(json.loads(OUTPUTS["summary"].read_bytes())) == OUTPUTS["report"].read_text(encoding="utf-8"),
            "independent ordered report re-render differs")
    manifest = {path.name: {"bytes": path.stat().st_size, "sha256": digest(path)} for path in OUTPUTS.values()}
    write(EVIDENCE[2], manifest)
    print(json.dumps({"stage1": {key: v["verdict"] for key, v in st1.items()}, "final": final,
                      "seconds": summary["wall_seconds"], "peak_rss_bytes": summary["peak_rss_bytes"],
                      "artifacts": manifest}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    expected = Path.home() / "Desktop/学习/agents调试/_active_runs/ACT110B_QGQM_D2_TELESCOPE_20261202"
    require(ROOT == expected and sys.dont_write_bytecode, "run root or bytecode write scope")
    if args.profile:
        print(profile_text())
    else:
        run()


if __name__ == "__main__":
    main()
