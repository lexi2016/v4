"""Research-only Hong Kong premarket merger. All evidence is supplied locally."""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
from zoneinfo import ZoneInfo


HK_TZ = ZoneInfo("Asia/Hong_Kong")
HK_FOLDER = "1PGHZI5g3a1bEWCxNCnQU85U6RS9MUnkN"
RADAR_HEADER = ("ts_code", "stock_name", "line_id", "sub_strategy", "score_or_rank", "frozen_ts")
MERGED_HEADER = (
    "merge_rank", "priority_tier", "ts_code", "stock_name", "source_line",
    "sub_strategy_or_catalyst", "pv_score", "catalyst_summary", "connect_buy_status",
    "sweep_status", "risk_boundary", "frozen_ts",
)
TIER1 = "TIER1_HARD_CATALYST_PINNED"
TIER2 = "TIER2_HK032_PV_RADAR"
RISK_VETO_LOCKUP = "RISK_VETO_LOCKUP"
IPO_SOURCE_HEADER = ("code", "ipo_list_date", "known_asof_date", "source_ref", "evidence_grade")
LOCKUP_COLUMNS = ("ipo_list_date", "days_since_ipo", "lockup_cliff_flag", "lockup_veto_action")
LOCKUP_WINDOWS = ((150, 210, "6M_WINDOW"), (335, 395, "12M_WINDOW"))
LOCKUP_SOURCE_FORMAT = "HK059_IPO_LIST_DATES_V1"
HARD_EVENTS = {
    "TIER1_BD_LICENSE_OUT": "TIER1_BD_LICENSE_OUT",
    "BD_LICENSE_OUT": "TIER1_BD_LICENSE_OUT",
    "TIER1_PHASE3_CLINICAL": "TIER1_PHASE3_CLINICAL",
    "PHASE3_CLINICAL": "TIER1_PHASE3_CLINICAL",
    "TIER1_PHASE3_READOUT": "TIER1_PHASE3_CLINICAL",
    "TIER1_TAKE_PRIVATE": "TIER1_TAKE_PRIVATE",
    "TAKE_PRIVATE": "TIER1_TAKE_PRIVATE",
    "TIER1_FULL_OFFER": "TIER1_TAKE_PRIVATE",
    "FULL_OFFER": "TIER1_TAKE_PRIVATE",
    "TIER1_PRIVATIZATION": "TIER1_TAKE_PRIVATE",
    "PRIVATIZATION": "TIER1_TAKE_PRIVATE",
}
REPLAY_DATE = date(2026, 12, 10)
REPLAY_HASH = "b5190af71a82e88a849e7697f42149c5a8b953e927d2e7d844e5e7b8ca6ab80e"
REPLAY_TIER1 = ("06938", "06990")
CODE = re.compile(r"(?:HK\.([0-9]{5})|([0-9]{5})(?:\.HK)?)\Z")
LOCKS = {
    "RESEARCH_ONLY": True, "WATCH_ONLY": True, "NO_GO": True, "FIT": 0,
    "orders_sent": False, "production_allowed": False, "buy_gate_updated": False,
    "VAL12_reads": 0, "VAULT_reads": 0, "8873_touches": 0, "18874_touches": 0,
    "P5.15": "0/0/0/0", "ashare_hub_uploads_count": 0, "ashare_cross_join_count": 0,
}


class EvidenceError(ValueError):
    """Incomplete, contradictory or malformed evidence."""


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def iso_date(value):
    parsed = date.fromisoformat(value)
    require(parsed.isoformat() == value, "date must be YYYY-MM-DD")
    return parsed


def hk_code(value):
    match = CODE.fullmatch(value.strip().upper())
    require(match is not None, "expected a five-digit HK security code")
    return match.group(1) or match.group(2)


def timed_value(value, cutoff):
    parsed = datetime.fromisoformat(value)
    require(parsed.utcoffset() is not None and parsed <= cutoff, "invalid or post-cutoff timestamp")
    return parsed.astimezone(HK_TZ)


def source_seal(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def source_bytes(path):
    require(not path.is_symlink(), "source must be a regular staged file")
    return path.read_bytes()


def csv_rows(data, expected=None):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), strict=True)
    header = tuple(reader.fieldnames or ())
    require(header and all(header) and len(set(header)) == len(header), "invalid CSV header")
    if expected is not None:
        require(header == expected, "unexpected CSV columns")
    rows = []
    for raw in reader:
        require(None not in raw and all(v is not None and "\x00" not in v for v in raw.values()),
                "invalid CSV row")
        rows.append({k: v.strip() for k, v in raw.items()})
    return header, rows


def field(row, names, *, required=True):
    values = {row[name] for name in names if row.get(name)}
    require(len(values) <= 1, f"conflicting aliases for {names[0]}")
    result = next(iter(values), "")
    require(not required or result, f"missing {names[0]}")
    return result


def need_columns(header, *columns):
    for aliases in columns:
        require(set(aliases).intersection(header), f"missing CSV column {aliases[0]}")


def one_code_per_row(rows, parse):
    normalized = {}
    for row in rows:
        code, record = parse(row)
        require(code not in normalized, f"duplicate upstream code {code}")
        normalized[code] = record
    return normalized


def read_radar(data, cutoff):
    _, rows = csv_rows(data, RADAR_HEADER)

    def parse(row):
        require(row["line_id"] == "HK_PFT_V4" and row["sub_strategy"] == "HK032_MONSTER_RADAR",
                "unexpected source line or radar strategy")
        require(all(row.values()), "empty radar cell")
        freeze = timed_value(row["frozen_ts"], cutoff).isoformat()
        raw_score = row["score_or_rank"]
        if re.fullmatch(r"R[1-9][0-9]*", raw_score):
            order = (1, int(raw_score[1:]))
        else:
            require(re.fullmatch(r"[0-9]+\.[0-9]{6}", raw_score), "unexpected radar score format")
            try:
                score = Decimal(raw_score)
            except InvalidOperation as exc:
                raise EvidenceError("invalid HK032 score") from exc
            require(0 <= score <= 1, "radar score outside [0, 1]")
            order = (0, -score)
        return hk_code(row["ts_code"]), {
            "stock_name": row["stock_name"], "source_line": row["line_id"],
            "sub_strategy_or_catalyst": row["sub_strategy"], "pv_score": raw_score,
            "frozen_ts": freeze, "order": order,
        }

    radar = one_code_per_row(rows, parse)
    require(len({entry["order"][0] for entry in radar.values()}) <= 1,
            "mixed radar rank and score modes")
    if any(entry["order"][0] == 1 for entry in radar.values()):
        require(len({entry["order"] for entry in radar.values()}) == len(radar), "duplicate radar ranks")
    return radar


CATALYST_CODE = ("ts_code", "code")
CATALYST_TIER = ("priority_tier", "tier", "catalyst_tier")
CATALYST_TYPE = ("catalyst_type", "sub_strategy_or_catalyst", "sub_strategy", "event_type")
CATALYST_SUMMARY = ("catalyst_summary", "event_summary", "summary")
SWEEP_STATUS = ("sweep_status", "status", "risk_status", "verdict")


def read_catalysts(data, cutoff):
    header, rows = csv_rows(data)
    need_columns(header, CATALYST_CODE, ("stock_name",), CATALYST_TIER,
                 CATALYST_TYPE, CATALYST_SUMMARY, ("frozen_ts",))

    def parse(row):
        code = hk_code(field(row, CATALYST_CODE))
        freeze = timed_value(field(row, ("frozen_ts",)), cutoff).isoformat()
        tier = field(row, CATALYST_TIER).upper()
        if tier not in {"TIER1", TIER1, "TIER_1", "T1", "1"}:
            require(tier in {
                "TIER2", "TIER3", "TIER_2", "TIER_3", "T2", "T3", "2", "3",
            }, "unknown catalyst priority tier")
            return code, None
        category = HARD_EVENTS.get(field(row, CATALYST_TYPE).upper())
        require(category is not None, "unsupported Tier1 hard catalyst category")
        return code, {
            "stock_name": field(row, ("stock_name",)),
            "source_line": "V5_HK_CATALYST",
            "sub_strategy_or_catalyst": category,
            "catalyst_summary": field(row, CATALYST_SUMMARY),
            "risk_boundary": field(row, ("risk_boundary",), required=False) or "RESEARCH_ONLY; WATCH_ONLY",
            "frozen_ts": freeze,
        }

    by_code = one_code_per_row(rows, parse)
    return {code: row for code, row in by_code.items() if row is not None}


def read_sweep(data, cutoff):
    header, rows = csv_rows(data)
    need_columns(header, CATALYST_CODE, SWEEP_STATUS)

    def parse(row):
        code = hk_code(field(row, CATALYST_CODE))
        if row.get("frozen_ts"):
            timed_value(row["frozen_ts"], cutoff)
        status = field(row, SWEEP_STATUS).upper()
        require(status in {"PASS", "CLEAR", "VETO", "WARN", "WATCH", "UNKNOWN", "CANNOT_CONFIRM"}
                or re.fullmatch(r"(?:WARN|VETO)_[A-Z0-9_]+", status) is not None, "unknown sweep status")
        return code, {
            "status": status,
            "reason": field(row, ("risk_boundary", "risk_reason", "reason", "sweep_reason"), required=False),
        }

    return one_code_per_row(rows, parse)


def official_items(data, trade_date):
    payload = json.loads(data)
    require(iso_date(payload["as_of_date"]) == trade_date, "official proof has wrong applicability date")
    source_date = iso_date(payload["source_as_of_date"])
    require(source_date <= trade_date and bool(payload["source_ref"]), "invalid official proof provenance")
    require(isinstance(payload["items"], dict), "invalid official proof items")
    items = {}
    for raw_code, raw in payload["items"].items():
        code = hk_code(raw_code)
        require(code not in items, "duplicate normalized official code")
        status = raw["buy_status"]
        require(status in {"VERIFIED_BUY", "SELL_ONLY", "NOT_IN_LIST", "UNKNOWN"}, "unknown official status")
        sh_buy, sz_buy, tradable = raw["sh_buy"], raw["sz_buy"], raw["tradable"]
        require(type(sh_buy) is bool and type(sz_buy) is bool
                and (tradable is None or type(tradable) is bool), "invalid official evidence state")
        require((status == "VERIFIED_BUY") == (sh_buy or sz_buy), "inconsistent official channel evidence")
        items[code] = {"buy_status": status, "tradable": tradable, "sh_buy": sh_buy, "sz_buy": sz_buy}
    provenance = {
        "as_of_date": trade_date.isoformat(), "source_as_of_date": source_date.isoformat(),
        "source_ref": payload["source_ref"],
        "session_evidence": payload.get("session_evidence", "DECLARED_APPLICABILITY"),
        "tradability_basis": payload.get("tradability_basis", "DECLARED_SOURCE"),
    }
    return items, provenance


def sfc_blacklist(data, trade_date):
    payload = json.loads(data)
    require(iso_date(payload["as_of_date"]) == trade_date
            and iso_date(payload["coverage_through"]) == trade_date
            and bool(payload["source_ref"]), "SFC coverage must reach the target session")
    require(isinstance(payload["notices"], list), "invalid SFC notices")
    blacklist = {}
    for notice in payload["notices"]:
        notice_date = iso_date(notice["announcement_date"])
        elapsed = (trade_date - notice_date).days
        require(elapsed >= 0, "post-cutoff SFC announcement date")
        if elapsed < 365:
            blacklist.setdefault(hk_code(notice["code"]), set()).add(notice_date.isoformat())
    dates = {code: sorted(values) for code, values in blacklist.items()}
    return dates, {"coverage_through": trade_date.isoformat(), "source_ref": payload["source_ref"],
                   "notice_count_rolling_365d": sum(map(len, dates.values()))}


def replay_tier1(data, trade_date, cutoff):
    require(trade_date == REPLAY_DATE and source_seal(data)["sha256"] == REPLAY_HASH,
            "replay fallback requires the signed 2026-12-10 cloud baseline")
    _, rows = csv_rows(data, MERGED_HEADER)
    selected = [r for r in rows if r["priority_tier"] == TIER1]
    require(tuple(hk_code(r["ts_code"]) for r in selected) == REPLAY_TIER1, "unexpected replay Tier1 codes")
    result = {}
    for row in selected:
        require(row["sub_strategy_or_catalyst"] in HARD_EVENTS, "unexpected replay category")
        code = hk_code(row["ts_code"])
        result[code] = {
            "stock_name": row["stock_name"], "source_line": "HKEXNEWS_BASELINE_REPLAY_FIXTURE",
            "sub_strategy_or_catalyst": row["sub_strategy_or_catalyst"],
            "catalyst_summary": row["catalyst_summary"], "risk_boundary": row["risk_boundary"],
            "frozen_ts": timed_value(row["frozen_ts"], cutoff).isoformat(),
        }
    return result


def load_lockup_sources(source_config, trade_date, candidate_codes=None):
    """Project the pinned sources to point-in-time IPO dates, preferring verified HK058 rows."""
    if source_config is None:
        return {}, {"status": "CONFIG_UNSUPPLIED", "sources": {}, "dual_source_date_conflicts": []}

    source_config = Path(source_config)
    require(source_config.suffix == ".json" and not source_config.is_symlink() and source_config.is_file(),
            "HK059 IPO source config must be a regular local JSON file")
    config_blob = source_bytes(source_config)
    config = json.loads(config_blob)
    require(set(config) <= {"format", "hk058", "local_authoritative", "identity_names"}
            and config.get("format") == LOCKUP_SOURCE_FORMAT and "hk058" in config,
            "invalid HK059 IPO source configuration")
    names = {}
    for raw_code, aliases in config.get("identity_names", {}).items():
        code = hk_code(raw_code)
        require(isinstance(aliases, list) and bool(aliases) and code not in names,
                f"invalid HK059 issuer guard for {code}")
        normalized = {normalize_issuer_name(alias) for alias in aliases}
        require(all(normalized), f"empty HK059 issuer guard for {code}")
        names[code] = sorted(normalized)
    lookup = {}
    provenance = {}
    conflicts = []
    for role, grades in (("hk058", {"OFFICIAL_VERIFIED"}),
                         ("local_authoritative", {"OFFICIAL_VERIFIED", "AUTHORITATIVE_LOCAL"})):
        if role not in config:
            continue
        pin = config[role]
        require(set(pin) == {"path", "sha256"}, f"invalid HK059 {role} source pin")
        name = pin["path"]
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.csv", name) is not None,
                f"HK059 {role} source must be a colocated CSV basename")
        path = source_config.parent / name
        require(not path.is_symlink() and path.is_file(), f"HK059 {role} source must be a regular local CSV")
        blob = source_bytes(path)
        seal = source_seal(blob)
        require(seal["sha256"] == pin["sha256"], f"HK059 {role} source SHA-256 mismatch")
        _, records = csv_rows(blob, IPO_SOURCE_HEADER)
        seen = set()
        admissible = 0
        for record in records:
            code = hk_code(record["code"])
            require(code not in seen, f"duplicate HK059 {role} metadata code {code}")
            seen.add(code)
            require(record["source_ref"] and record["evidence_grade"] in grades,
                    f"unqualified HK059 {role} metadata provenance for {code}")
            ipo_date = iso_date(record["ipo_list_date"])
            known = iso_date(record["known_asof_date"])
            if max(ipo_date, known) > trade_date:
                continue
            admissible += 1
            if candidate_codes is not None and code not in candidate_codes:
                continue
            if code in lookup:
                if lookup[code]["ipo_list_date"] != record["ipo_list_date"]:
                    conflicts.append({"code": code, "hk058_date": lookup[code]["ipo_list_date"],
                                      "fallback_date": record["ipo_list_date"]})
                continue
            lookup[code] = {key: record[key] for key in IPO_SOURCE_HEADER if key != "code"}
            lookup[code]["source_role"] = role
            if code in names:
                lookup[code]["normalized_issuer_names"] = names[code]
        provenance[role] = {"name": path.name, **seal, "rows": len(records), "asof_rows": admissible}
    return lookup, {"status": "SEALED_SOURCES_OK", "config": source_seal(config_blob),
                    "sources": provenance, "identity_guarded_codes": len(names),
                    "dual_source_date_conflicts": sorted(conflicts, key=lambda row: row["code"])}


def normalize_issuer_name(value):
    require(isinstance(value, str), "invalid issuer alias")
    key = "".join(unicodedata.normalize("NFKC", value).casefold().split())
    return re.sub(r"(?:(?:-sw|-w|-b|-s|\(新\)))+$", "", key)


def lockup_decision(trade_date, listed, tier1):
    if listed is None:
        return {"ipo_list_date": "", "days_since_ipo": "", "lockup_cliff_flag": "UNKNOWN",
                "lockup_veto_action": "PASS_WITH_UNKNOWN_TAG"}
    ipo_date = iso_date(listed["ipo_list_date"])
    known = iso_date(listed["known_asof_date"])
    require(max(ipo_date, known) <= trade_date, "IPO metadata exceeds trade-date cutoff")
    age = (trade_date - ipo_date).days
    flag = next((window for lo, hi, window in LOCKUP_WINDOWS if lo <= age <= hi), "CLEAR")
    action = "PASS"
    if flag != "CLEAR":
        action = "TAG_ONLY_TIER1_KEEP" if tier1 else "VETO_DEMOTE_RISK_WATCH"
    return {"ipo_list_date": ipo_date.isoformat(), "days_since_ipo": age,
            "lockup_cliff_flag": flag, "lockup_veto_action": action}


def render_csv(rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, MERGED_HEADER + LOCKUP_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def output_bytes(path, data):
    require(not path.is_symlink(), "output may not replace a symlink")
    if path.exists() and path.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as f:
        pending = Path(f.name)
        try:
            f.write(data)
            f.flush()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def merge(trade_date, input_dir, official_proof, sfc_proof, out_dir, replay_baseline=None,
          lockup_config=None, hk059_replay=False, lockup_snapshot=None):
    """Generate deterministic CSV, FUTU and receipt bytes from one sealed session."""
    require(lockup_config is None or lockup_snapshot is None, "choose one IPO metadata input")
    require(not hk059_replay or (replay_baseline is not None and lockup_config is not None),
            "HK059 replay requires a signed baseline and pinned IPO metadata config")
    if isinstance(trade_date, str):
        trade_date = iso_date(trade_date)
    cutoff = datetime.combine(trade_date, time(8, 39), HK_TZ)
    key = trade_date.strftime("%Y%m%d")
    input_dir, official_proof, sfc_proof, out_dir = map(Path, (input_dir, official_proof, sfc_proof, out_dir))
    radar_name = f"LINE_HK_PREMARKET_{key}.csv"
    catalyst_name = f"LINE_HK_CATALYST_PREMARKET_{key}.csv"
    sweep_name = f"HK_SWEEP_{key}.csv"
    paths = {
        "radar": input_dir / radar_name, "catalyst": input_dir / catalyst_name, "sweep": input_dir / sweep_name,
        "official": official_proof, "sfc": sfc_proof,
    }
    inputs = {}
    missing = []
    for name, path in paths.items():
        if name in {"catalyst", "sweep"} and not (path.exists() or path.is_symlink()):
            missing.append(name)
        else:
            inputs[name] = source_bytes(path)
    radar = read_radar(inputs["radar"], cutoff)
    official, official_provenance = official_items(inputs["official"], trade_date)
    sfc, sfc_provenance = sfc_blacklist(inputs["sfc"], trade_date)
    catalysts = read_catalysts(inputs["catalyst"], cutoff) if "catalyst" in inputs else {}
    sweep = read_sweep(inputs["sweep"], cutoff) if "sweep" in inputs else {}
    if replay_baseline is not None:
        require(trade_date == REPLAY_DATE, "replay mode is restricted to 2026-12-10")
        paths["replay_baseline"] = Path(replay_baseline)
        inputs["replay_baseline"] = source_bytes(paths["replay_baseline"])
        require(source_seal(inputs["replay_baseline"])["sha256"] == REPLAY_HASH, "unsigned replay baseline")
    fixture_used = replay_baseline is not None and "catalyst" in missing
    if fixture_used:
        catalysts = replay_tier1(inputs["replay_baseline"], trade_date, cutoff)

    codes = sorted(set(radar) | set(catalysts))
    per_code = {}
    passed = set()
    for code in codes:
        evidence = official.get(code, {"buy_status": "UNKNOWN", "tradable": None, "sh_buy": False, "sz_buy": False})
        sweep_row = sweep.get(code)
        sweep_status = sweep_row["status"] if sweep_row else (
            "MISSING_SWEEP" if "sweep" in missing else "NO_SWEEP_RECORD")
        alerts = sfc.get(code, [])
        reasons = []
        if evidence["buy_status"] != "VERIFIED_BUY":
            reasons.append(evidence["buy_status"])
        if evidence["tradable"] is not True:
            reasons.append("NOT_TRADABLE" if evidence["tradable"] is False else "TRADABILITY_UNCONFIRMED")
        if sweep_status.startswith("VETO"):
            reasons.append("HK_SWEEP_VETO")
        if alerts:
            reasons.append("SFC_CONCENTRATION_365D")
        if not reasons:
            passed.add(code)
        per_code[code] = {
            **evidence, "sfc_active_notice_dates": alerts, "sweep_status": sweep_status,
            "sweep_reason": sweep_row["reason"] if sweep_row else "",
            "decision": "INCLUDED" if not reasons else "EXCLUDED", "exclusion_reasons": reasons,
        }

    if fixture_used:
        tier1_codes = [code for code in REPLAY_TIER1 if code in passed]
    else:
        tier1_codes = sorted(passed & catalysts.keys(), key=lambda code: (catalysts[code]["frozen_ts"], code))
    radar_order = sorted((passed & radar.keys()) - catalysts.keys(), key=lambda code: (radar[code]["order"], code))
    ipo_data, ipo_provenance = (
        load_lockup_sources(lockup_config, trade_date, set(codes)) if lockup_snapshot is None else lockup_snapshot
    )
    decisions = {}
    identity_mismatches = []
    for code in sorted(passed):
        listed = ipo_data.get(code)
        if listed and listed.get("normalized_issuer_names"):
            observed_issuers = {normalize_issuer_name(source[code]["stock_name"])
                                for source in (radar, catalysts) if code in source}
            if not observed_issuers.issubset(listed["normalized_issuer_names"]):
                identity_mismatches.append(code)
                listed = None
        decisions[code] = lockup_decision(trade_date, listed, code in catalysts)
    demoted = [code for code in radar_order if decisions[code]["lockup_veto_action"] == "VETO_DEMOTE_RISK_WATCH"]
    demoted_set = set(demoted)
    futu_codes = [*tier1_codes, *(code for code in radar_order if code not in demoted_set)]
    codes_ranked = [*futu_codes, *demoted]
    results = []
    for rank, code in enumerate(codes_ranked, 1):
        tier1 = code in catalysts
        radar_row = radar.get(code)
        if tier1:
            item = dict(catalysts[code])
            item["pv_score"] = radar_row["pv_score"] if radar_row else f"PINNED_TOP{rank}"
            if radar_row:
                item["source_line"] += "+HK_PFT_V4"
                summary = item["catalyst_summary"]
                item["catalyst_summary"] = f"{summary} | 双源共振 HK032 {radar_row['pv_score']}"
                item["frozen_ts"] = max(item["frozen_ts"], radar_row["frozen_ts"])
        else:
            item = {k: v for k, v in radar_row.items() if k != "order"}
            item["catalyst_summary"] = ""
            item["risk_boundary"] = "RESEARCH_ONLY; WATCH_ONLY"
        if per_code[code]["sweep_reason"]:
            item["risk_boundary"] += f" | {per_code[code]['sweep_reason']}"
        decision = decisions[code]
        action = decision["lockup_veto_action"]
        if action in {"TAG_ONLY_TIER1_KEEP", "VETO_DEMOTE_RISK_WATCH"}:
            item["risk_boundary"] += f" | [LOCKUP_CLIFF_WARNING: {decision['lockup_cliff_flag']}]"
        elif action == "PASS_WITH_UNKNOWN_TAG":
            item["risk_boundary"] += " | [LOCKUP_LIST_DATE_UNKNOWN]"
        priority = TIER1 if tier1 else (RISK_VETO_LOCKUP if code in demoted_set else TIER2)
        listed = ipo_data.get(code) if code not in identity_mismatches else None
        metadata_status = ("ISSUER_IDENTITY_MISMATCH" if code in identity_mismatches else
                           "DATED_SOURCE" if listed else "NO_DATED_SOURCE")
        per_code[code].update(lockup=decision, lockup_metadata=listed or {}, lockup_metadata_status=metadata_status,
                             included_in_futu=(code not in demoted_set), priority_tier=priority)
        results.append({
            **item, **decision, "merge_rank": rank, "priority_tier": priority,
            "ts_code": f"{code}.HK", "connect_buy_status": "VERIFIED_BUY_AND_TRADABLE",
            "sweep_status": per_code[code]["sweep_status"],
        })

    stem = f"HK059_TRACK_B_LOCKUP_REPLAY_{key}" if hk059_replay else f"HK_PREMARKET_MERGED_{key}"
    receipt_name = f"HK059_TRACK_B_RECEIPT_{key}.json" if hk059_replay else f"{stem}_SHA256_RECEIPT.json"
    outputs = {
        f"{stem}.csv": render_csv(results),
        f"{stem}_FUTU.txt": ("\n".join(futu_codes) + ("\n" if futu_codes else "")).encode("ascii"),
    }
    degraded = bool(missing)
    receipt = {
        **LOCKS, "task_id": "HK-059 v2" if hk059_replay else "HK-057 v1",
        "lockup_policy_version": "HK-059 v2", "trade_date": trade_date.isoformat(),
        "STRICT_PIT": True, "lockup_metadata_external_http": 0,
        "frozen_ts": cutoff.isoformat(), "destination_folder_id": HK_FOLDER,
        "mode": "REPLAY" if replay_baseline is not None else "SCHEDULED_INPUT",
        "upstream_status": "MISSING_V5_HK_CATALYST_OR_SWEEP_DEGRADED" if degraded else "ALL_UPSTREAM_PRESENT",
        "missing_upstream_files": [paths[name].name for name in missing],
        "replay_tier1_fixture_used": fixture_used,
        "source_proofs": {"official": official_provenance, "sfc": sfc_provenance},
        "source_files": {name: {"name": paths[name].name, **source_seal(blob)} for name, blob in inputs.items()},
        "candidates": per_code, "excluded_items": {c: per_code[c]["exclusion_reasons"] for c in codes if c not in passed},
        "ranked_codes": codes_ranked, "tier1_codes": tier1_codes, "futu_codes": futu_codes,
        "lockup_demoted_codes": demoted, "lockup_issuer_mismatch_codes": identity_mismatches,
        "lockup_data_gap_count": sum(item["lockup_cliff_flag"] == "UNKNOWN" for item in decisions.values()),
        "lockup_policy": {
            "calendar_day_formula": "days_since_ipo = (trade_date - ipo_list_date).days",
            "closed_windows": {label: [lo, hi] for lo, hi, label in LOCKUP_WINDOWS},
            "tier1_order_preserved": True,
            "lockup_source_provenance": ipo_provenance,
        },
        "files": {name: source_seal(blob) for name, blob in outputs.items()},
    }
    if hk059_replay:
        receipt["external_http"] = 0
    require(len(codes_ranked) == len(set(codes_ranked)) == len(passed), "merged population mismatch")
    require(codes_ranked[:len(tier1_codes)] == tier1_codes and futu_codes[:len(tier1_codes)] == tier1_codes,
            "Tier1 prefix mismatch")
    require(codes_ranked == futu_codes + demoted and not set(futu_codes).intersection(demoted_set),
            "lockup demotion or FUTU order mismatch")
    require(receipt["ashare_hub_uploads_count"] == receipt["ashare_cross_join_count"] == 0,
            "A-share isolation violation")
    outputs[receipt_name] = (
        json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, blob in outputs.items():
        output_bytes(out_dir / name, blob)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", required=True)
    for name in ("input-dir", "official-proof", "sfc-proof", "out-dir"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--replay-baseline", type=Path)
    parser.add_argument("--lockup-config", type=Path)
    parser.add_argument("--hk059-replay", action="store_true")
    args = parser.parse_args()
    try:
        receipt = merge(**vars(args))
    except (ValueError, OSError, KeyError, TypeError, csv.Error) as exc:
        print(json.dumps({"status": "FAILED", "stage": "merge", "error": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    print(json.dumps({"status": "OK", "count": len(receipt["ranked_codes"]),
                      "upstream_status": receipt["upstream_status"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
