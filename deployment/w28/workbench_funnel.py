"""Read the sealed A universe and reconcile the observed research roster without changing it."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
HUB = Path.home() / "Library/Application Support/com.top200.hub.research"
ROLE = "A_SHARE_STAGE_ACQUISITION_UNIVERSE_V3"
REASONS = ("QUARANTINED_AUTHORITY", "V5_RED_OR_S1_UNKNOWN", "BACKTEST_GROUP_ONLY",
           "SUBPOOL_TRIO_MISSING", "LATE_POST_SEAL")
SYMBOL = re.compile(r"[0-9]{6}[.](SH|SZ|BJ)")


def require(value, reason):
    if not value:
        raise ValueError(reason)


def checked(path, digest=None):
    require(path.is_absolute() and path.resolve() == path and path.is_file()
            and path.stat().st_size < 16 << 20, "UNSAFE_FILE")
    raw = path.read_bytes()
    pin = sha256(raw).hexdigest()
    require(digest is None or digest == pin, "DIGEST_MISMATCH")
    return json.loads(raw), pin


def code6(value):
    match = re.fullmatch(r"(?:(?:A|SH|SZ|BJ)[.])?([0-9]{6})(?:[.](?:SH|SZ|BJ))?", value)
    require(match is not None, "MALFORMED_AUTHORITY_SYMBOL")
    return match[1]


def risk(day, seal):
    runs = HUB / "v5-216/runs"
    paths = sorted(runs.glob(f"*/1900/V5_EVENING_1900_RISK_SWEEP_{day}.json"), reverse=True)
    for path in paths:
        doc, pin = checked(path)
        if path.stat().st_mtime > seal or datetime.fromisoformat(doc["observed_at"]).timestamp() > seal:
            continue
        require(doc["schema"] == "v5.evening_1900_risk_sweep.v1"
                and doc["trade_date"].replace("-", "") == day
                and len(doc["red_list"]) == doc["red_list_count"], "INVALID_V5")
        red = {row["code"] for row in doc["red_list"]}
        require(all(re.fullmatch("[0-9]{6}", c) for c in red), "INVALID_V5_CODE")
        return red, pin
    return set(), None


def build(root, source, day):
    require(re.fullmatch("[0-9]{8}", day), "INVALID_DAY")
    current = root / "current" / day / ROLE / "current.json"
    head, current_sha = checked(current)
    seal = current.stat().st_mtime
    require(head["trade_date"] == day and head["status"] == "READY" and head["role"] == ROLE, "CURRENT")
    run = root / "runs" / day / ROLE / head["run_id"]
    require(run.parent == root / "runs" / day / ROLE, "RUN")
    for part in ("commit_marker", "receipt", "manifest", "artifact"):
        file = run / (("commit" if part == "commit_marker" else part) + ".json")
        require(head[part+"_relative"] == str(file.relative_to(root)), "RUN_PATH")
        artifact, stage_sha = checked(file, head[part+"_bytes_sha256"])
        require(artifact["trade_date"] == day and all(artifact[k] is False for k in
                ("orders_sent","production_allowed","buy_gate_updated")), "STAGE_IDENTITY")
    stage = {c[2:] for c in artifact["codes"] if re.fullmatch(r"A[.][0-9]{6}",c)}
    require(len(stage) == head["row_count"] == len(artifact["codes"])
            and set(artifact["codes"]) == set(artifact["code_sources"]), "STAGE_MEMBERSHIP")
    pins = {"current":current_sha, "stage":stage_sha}
    roster, gaps, quarantine = {}, [], set()
    def add(symbol, lane, late, study):
        require(SYMBOL.fullmatch(symbol), "NON_A_SYMBOL")
        roster.setdefault(symbol, []).append(dict(lane=lane, late=late, study_only=study))
    folder = source / "preselection_pools" / day
    pool_id = "a_d1_premarket_pool"
    proof = next(x for x in artifact["source_pool_provenance"] if x["pool_id"] == pool_id)
    if proof.get("available", True):
        pool, pins[pool_id] = checked(folder / (pool_id+".json"), proof["pool_sha256"])
        require(pool["trade_date"] == day and pool["market"] == "A" and pool["pool_id"] == pool_id, "POOL")
        for row in pool["rows"]:
            sym = row["symbol"]
            if sym.startswith("A."):
                sym = sym[2:] + (".BJ" if sym[2:].startswith(("4","8","92")) else
                                 ".SH" if sym[2:].startswith("6") else ".SZ")
            add(sym, "192", False, False)
    else:
        gaps.append(pool_id)
    model = root.parent / "research/a_model_observation"
    for kind in ("dual", "htfz", "qgqm"):
        pointer = model / f"{day}.{kind}.sha256"
        if not pointer.exists():
            gaps.append(kind)
            continue
        digest = pointer.read_text().strip()
        require(pointer.resolve() == pointer and re.fullmatch("[0-9a-f]{64}",digest), "PIN")
        file = model / f"{day}.{kind}.{digest}.json"
        group, pins[kind] = checked(file, digest)
        require(group["schema"] == "research.group.v1" and group["target"] == day
                and group["kind"] == kind and group["market"] == "A"
                and group["source"] < day and group["stage_selection_eligible"] is False
                and group["RESEARCH_ONLY"] is True, "GROUP")
        late = max(file.stat().st_mtime,pointer.stat().st_mtime) > seal
        for row in group["rows"]:
            add(row["symbol"], row["lane"], late, kind != "dual")
        if kind == "htfz":
            pin = group["hashes"]["receipt"]
            require(re.fullmatch("[0-9a-f]{64}",pin), "AUTHORITY_PIN")
            panel, pins["panel"] = checked(root.parent/"research_panel_daily/receipts"/(pin+".json"),pin)
            require(str(panel["asof_date"]) == group["source"] and panel["generation_id"] == group["generation"],
                    "PANEL_DATE_OR_GENERATION")
            cover = panel["daily_symbol_coverage"]
            quarantine.update(cover["raw_quarantined_target_codes"])
            quarantine.update(cover["factor_excluded_target_codes"])
            ref = panel["quarantine_manifest"]
            detail, pins["quarantine"] = checked(Path(ref["path"]), ref["sha256"])
            require(detail["generation_id"] == group["generation"], "QUARANTINE_GENERATION")
            quarantine.update(detail["reasons"])
            for event in panel.get("quarantine_events", []):
                quarantine.add(event["symbol"] if isinstance(event,dict) else event)
    quarantine = {code6(value) for value in quarantine}
    red, pins["v5"] = risk(day, seal)
    if not pins["v5"]:
        gaps.append("V5")
    risks = {s for s in roster if s[:6] in quarantine or s[:6] in red}
    rows, counts, admitted, unresolved = [], Counter(), [], []
    for symbol, groups in sorted(roster.items()):
        present = symbol[:6] in stage
        reason = None
        if symbol[:6] in quarantine:
            reason = REASONS[0]
        elif symbol[:6] in red:
            reason = REASONS[1]
        elif present:
            admitted.append(symbol)
        elif all(g["late"] for g in groups):
            reason = REASONS[4]
        elif all(g["study_only"] for g in groups):
            reason = REASONS[2]
        elif "a_d1_premarket_pool" not in artifact["code_sources"].get("A."+symbol[:6], []) and any(
                g["lane"] in ("B1-60","OLD28_R1") and g["lane"] not in artifact["known_pool_ids"]
                for g in groups):
            reason = REASONS[3]
        else:
            unresolved.append(symbol)
        if reason:
            counts[reason] += 1
        rows.append(dict(symbol=symbol, groups=groups, frozen=present, reason=reason,
                         sources=artifact["code_sources"].get("A."+symbol[:6], [])))
    require(len(admitted)+sum(counts.values())+len(unresolved)==len(roster) and not risks.intersection(admitted),
            "CONSERVATION")
    require(checked(current)[1] == current_sha, "CURRENT_CHANGED")
    return dict(day=day, market="A", source_sha256=pins, rows=rows, workbench_count=len(rows),
                frozen_count=len(stage), raw_admitted=sum(x["frozen"] for x in rows),
                raw_risk_intersection=sorted(x for x in risks if x[:6] in stage),
                stage_admitted=admitted, excluded_by_reason={k:counts[k] for k in REASONS},
                unexplained_drop_count=len(unresolved), unresolved=unresolved, gaps=gaps,
                status="PARTIAL" if unresolved or gaps else "RECONCILED",
                RESEARCH_ONLY=True, production_allowed=False, orders_sent=False, buy_gate_updated=False)


def reconcile(root, source, day, out=None):
    try:
        doc = build(root, source, day)
        raw = (json.dumps(doc,ensure_ascii=False,sort_keys=True)+"\n").encode()
        digest = sha256(raw).hexdigest()
        folder = out or root.parent / "research/workbench_funnel" / day / digest
        require(folder.resolve() == folder, "OUTPUT_SYMLINK")
        folder.mkdir(parents=True,exist_ok=True)
        final = folder / "workbench_to_stage_funnel.receipt.json"
        with tempfile.NamedTemporaryFile(dir=folder) as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(),0o400)
            os.fsync(stream.fileno())
            try:
                os.link(stream.name, final)
            except FileExistsError:
                checked(final,digest)
        return dict(status=doc["status"], path=str(final), sha256=digest, gaps=doc["gaps"],
                    unexplained_drop_count=doc["unexplained_drop_count"])
    except (ValueError, KeyError, TypeError, OSError, StopIteration, AttributeError, IndexError) as error:
        return dict(status="CANNOT_CONFIRM",reason=str(error)[:128])
