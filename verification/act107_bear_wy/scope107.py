"""ACT107 fixed authority and A-only read sandbox."""
from collections import Counter, defaultdict
import gzip
import json
import re
from pathlib import Path
import stat
import sys

HERE = Path(__file__).resolve().parent
RUN = HERE.parents[2]
OUT = RUN / "output"
SCOPE = RUN / "ACT107_SCOPE_FREEZE.json"
PROFILE = OUT / "ACT107_A_SCOPE.sb"
LOCK = OUT / "ACT107_PREOUTCOME_LOCK.json"
A_RESULT = OUT / "ACT107_A_EVIDENCE.json.gz"
CANARY = OUT / "ACT107_A_CANARY.json"
BASE = "af0c1bfbfb88895735f7a60d2427f1f88c97b0c3"
BRANCH = "codex/act107-full-a-bear-wy-f5"
PASS_SIGNAL = "ACT107_REVIEW_PASS"
ACT106 = (
    "19376e02159f44cb031c6bc3cbd770db56f41d79dd0106669845526bc41dbbfe",
    Path("/Users/lexi/Desktop/待删除文件夹/ACT106_FULL_A_BJ_ST_HKC_HIST_UNIVERSE_AUDIT_20261203/output/"
         "ACT106_FULL_A_BJ_ST_HKC_HIST_UNIVERSE_AUDIT_20261203.json.gz"),
)
ARCHIVE = Path("/Users/lexi/Desktop/待删除文件夹")
PRIOR = {
    "ACT099": ("ACT099_FOUR_FAMILY_AND_PULLBACK_20261202", ".json",
               "d0efbe02245c4f9be455055265a36f178f827e9a537112e69d1dd64014f5ebb2"),
    "ACT101": ("ACT101_F3_R2_REGIME_AND_HEAD_PURITY_20261203", ".json.gz",
               "31cc85f7dc254a571c4f149d1979d270d41b5753ad9bb622244cbb717c5e7629"),
    "ACT102": ("ACT102_B_LINE_D_DAY_PARTITION_V1_20261203", ".json.gz",
               "3430bb012256209a7edb6a08134de7909109cb430b73319c7d231213f61d375c"),
    "ACT103": ("ACT103_FROZEN_FLAG_COVERAGE_SUBSET_20261203", ".json.gz",
               "fd9f19a45ef831330dae649fcc79fde5f1de1c1e1f3e6a578cbd6cf839fd8e32"),
    "ACT104R1": ("ACT104R1_TYPE4_UNLABELED_HIST_PROTOTYPE_20261203", ".json.gz",
                 "0929143272c94d96b1825e80357156414b99178e829efa37b9b3388151d07c68"),
}
BOARD_COUNTS = dict(MAIN=3129, GEM=1321, STAR=566, BJ=239, A_BOARD_UNRESOLVED=1)
ST = "SNAPSHOT_ONLY_NOT_DAILY_PIT"
ANCESTORS = ("act106_historical_universe/sources.py", "act106_historical_universe/ecology.py",
             "act104r1_locked_type4/study104.py", "act105_f1f2_negative_tail/stats105.py",
             "act099_family_pullback/family099.py", "act102_b_line_partition/partition102.py")
FILES = ("scope107.py", "history107.py", "study107.py", "run107.py", "report107.py", "qa107.py", "METHOD_FREEZE.md")
sys.path.insert(1, str(HERE.parent / "act106_historical_universe"))
import sources as native


def source_paths():
    return {k: (ARCHIVE / stem / "output" / (stem + ext), sha)
            for k, (stem, ext, sha) in PRIOR.items()}


def pinned_json(path, expected):
    blob = native.pinned(path, expected)
    return json.loads(gzip.decompress(blob) if path.suffix == ".gz" else blob)


def contract():
    data = json.loads(SCOPE.read_bytes())
    given = data["A_source"]
    native.require((data["base"], data["branch"], data["pass_signal"]) == (BASE, BRANCH, PASS_SIGNAL)
                   and data["task"] == "ACT-107"
                   and (given["sha256"], Path(given["path"])) == ACT106
                   and (given["symbols"], given["bounded_records"], given["bounded_bytes"])
                   == (5256, 5132938, 164254016), "controller scope drift")
    native.pinned(OUT / "DISPATCH.txt", data["dispatch"]["sha256"])
    return data


def a_manifest():
    source = pinned_json(ACT106[1], ACT106[0])
    pack = source["act107_source_candidate"]
    entries = pack["price_sources"]
    dates = source["calendar"]["A"]
    daily = source["ecology"]["A"]["effective_date_adjusted"]["by_session"]
    prior = source["physical_read"]["A_bounded_run"]
    native.require(pack["price_native_root"] == str(native.NATIVE)
                   and pack["proof_root"] == str(native.STEP) and pack["evidence_sha256"] == native.PINS
                   and pack["record_bytes"] == native.RECORD_BYTES
                   and pack["date_bounds_inclusive"] == [native.START, native.END]
                   and (prior["admitted_rows"], prior["numeric_bytes"], prior["numeric_containers"])
                   == (5132938, 164254016, 5256)
                   and not any(prior[k] for k in ("post_cutoff_date_only_probes", "post_cutoff_price_rows_read",
                                                   "post_cutoff_price_rows_used", "today_material_reads")),
                   "ACT106 A authority differs")
    native.require(len(dates) == 1214 and dates == sorted(set(dates)) and dates[0] == native.START
                   and dates[-1] == native.END and [r["date"] for r in daily] == dates, "A-session identity")
    native.require(len(entries) == len({r["code"] for r in entries}) == 5256
                   and Counter(e["board"] for e in entries) == BOARD_COUNTS
                   and sum(e["admitted_rows"] for e in entries) == 5132938, "A inventory drift")
    for e in entries:
        lower, upper = e["start_row_inclusive"], e["end_row_exclusive"]
        native.require(e["board"] == native.board_for(e["code"])
                       and e["relative_path"] == e["code"] + ".day"
                       and 0 <= lower < upper <= e["full_container_rows"]
                       and upper - lower == e["admitted_rows"]
                       and e["identity"][2] == native.RECORD_BYTES * e["full_container_rows"]
                       and native.START <= e["first_admitted_date"] <= e["last_signed_date"] <= native.END,
                       f"invalid signed range: {e['code']}")
    return entries, dates, daily


def code_pins():
    paths = [HERE / name for name in FILES] + [HERE.parent / name for name in ANCESTORS]
    return {str(p.relative_to(HERE.parent)): native.digest(p.read_bytes()) for p in paths}


def compact_regex(words):
    if words == [""]:
        return ""
    branches = defaultdict(list)
    for word in words:
        branches[word[0]].append(word[1:])
    suffix_groups = defaultdict(list)
    for ch, tails in sorted(branches.items()):
        suffix_groups[compact_regex(tails)].append(ch)
    alternatives = [(chars[0] if len(chars) == 1 else "[" + "".join(chars) + "]") + suffix
                    for suffix, chars in suffix_groups.items()]
    return alternatives[0] if len(alternatives) == 1 else "(" + "|".join(alternatives) + ")"


def sandbox_profile(entries, conf):
    # Reads outside the exact data-file allowlist are denied, including HK and sibling native symbols.
    roots = ("/usr", "/System", "/Library/Apple", "/private/etc", "/private/var/db/dyld",
             "/private/var/db/timezone", "/dev", "/bin", sys.prefix, sys.base_prefix)
    kernel_inputs = [native.STEP / name for name in native.PINS if name != "NATIVE_PREFIX_INDEX.json"]
    package_dirs = [HERE, HERE.parent, HERE.parents[1], HERE.parent / "act106_historical_universe", RUN, OUT]
    inputs = package_dirs + [SCOPE, PROFILE, LOCK, OUT / "DISPATCH.txt", ACT106[1], *kernel_inputs]
    inputs += [Path(p) for p in conf["v1_paths"].values()]
    inputs += [path for path, _ in source_paths().values()]
    inputs += [HERE / name for name in FILES] + [HERE.parent / name for name in ANCESTORS]
    write_paths = (LOCK, CANARY, A_RESULT)
    lines = ["(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)", "(deny file-read-data)",
             '(allow file-read-data (literal "/"))']
    quoted = lambda path: json.dumps(str(path), ensure_ascii=False)
    lines.extend(f"(allow file-read-data (subpath {quoted(path)}))" for path in roots)
    lines.extend(f"(allow file-read-data (literal {quoted(path)}))" for path in inputs + list(write_paths))
    lines.extend(f"(allow file-write* (literal {quoted(path)}))" for path in write_paths)
    code_sets = defaultdict(list)
    for row in entries:
        digits, market = row["code"].split(".")
        code_sets[market, digits[:4]].append(digits[4:])
    for (market, prefix), tails in sorted(code_sets.items()):
        tail = compact_regex(sorted(tails))
        probe = re.compile(tail)
        native.require({f"{i:02}" for i in range(100) if probe.fullmatch(f"{i:02}")} == set(tails),
                       f"sandbox allowlist projection drift: {market} {prefix}")
        pattern = f"/{prefix}{tail}[.]{market}[.]day$"
        lines.append(f"(allow file-read-data (require-all (subpath {quoted(native.NATIVE)}) "
                     f"(regex #{quoted(pattern)})))")
    return ("\n".join(lines) + "\n").encode()


def sandbox_guard():
    import errno
    import os
    import socket

    # The repo's .git pointer is an existing, unrelated file. No HK source open is attempted.
    try:
        fd = os.open(HERE.parents[1] / ".git", os.O_RDONLY)
    except OSError as exc:
        native.require(exc.errno in (errno.EACCES, errno.EPERM), "unrelated local file probe was not denied")
    else:
        os.close(fd)
        raise ValueError("sandbox is missing; unrelated file was readable")
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", 0))
        except OSError as exc:
            native.require(exc.errno in (errno.EACCES, errno.EPERM), "loopback probe was not denied")
        else:
            raise ValueError("sandbox is missing; loopback bind allowed")
    native.require(stat.S_ISREG(PROFILE.stat().st_mode), "missing sandbox profile")
    return dict(unrelated_file_read_denied=True, local_bind_denied=True,
                native_rule="exact A filenames only; bounded reads enforced by signed ranges and SHA")
