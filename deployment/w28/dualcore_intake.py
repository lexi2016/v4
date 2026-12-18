"""Verify the existing Main 08:00 owner sidecar independently of the six pool trios."""
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import os
import csv
import io
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

CODE = re.compile(r"[0-9]{6}[.](SH|SZ|BJ)")
DIGEST = re.compile("[0-9a-f]{64}")
ZONE = ZoneInfo("Asia/Shanghai")
LEGS = ("B1-60", "OLD28_R1")
FLAGS = dict(market="A", FIT=0, RESEARCH_ONLY=True, production_allowed=False,
             buy_gate_updated=False, orders_sent=False, owner="V4_MAIN_0800")
CONFIG = "d3ea07d0e6f3c32e30d2023adf8550c1ef90ab1aaaaf456e9f31ce7e2165366c"
SIGNED = Path.home() / "Library/Application Support/com.top200.hub.research/dualcore/signed_inputs"


def require(value, reason):
    if not value:
        raise ValueError(reason)


def read(path, pin=None, limit=4 << 20):
    require(path.is_absolute() and path.resolve() == path and path.is_file()
            and path.stat().st_size <= limit, "UNSAFE_OR_MISSING")
    data = path.read_bytes()
    if pin is not None:
        require(sha256(data).hexdigest() == pin, "DIGEST_MISMATCH")
    return data


def safe(doc):
    return all(type(doc.get(k)) is type(v) and doc[k] == v for k, v in FLAGS.items())


REGISTRY = Path.home() / "Library/Application Support/com.lexi.v4.local/state/research_panel_daily/receipts"


def registered_panel(ref, day):
    # Trust the independent V4 publication registry and active selector binding,
    # never an increment-supplied JSON file in isolation.
    pin = ref["sha256"]
    require(DIGEST.fullmatch(pin), "SOURCE_PIN")
    key = "V4_STAGE_A_MEMBERSHIP_SELECTOR_POINTER" if "V4_STAGE_A_MEMBERSHIP_SELECTOR_POINTER" in os.environ else "V4_SELECTOR_POINTER"
    pointer = Path(os.environ[key])
    binding = json.loads(read(pointer.with_suffix(".json")))
    require(binding["schema_version"] == "review_core.selector_pointer.v1"
            and binding["producer"] == "ops.research_panel_qfq.publish_pair"
            and binding["source_date"] == day and binding["temporal_cutoff_safe"] is True
            and binding["source_manifest_path"] == ref["path"]
            and binding["source_manifest_sha256"] == pin
            and read(pointer).decode().strip() == binding["selector_path"], "SELECTOR_REGISTRATION")
    selector = read(Path(binding["selector_path"]), binding["selector_sha256"], 32 << 20)
    require(selector.startswith(b"V4_LOGICAL_PANEL_V1\n"), "LOGICAL_SELECTOR_REQUIRED")
    published = read(REGISTRY / (pin + ".json"), pin)
    require(published == read(Path(ref["path"]), pin), "UNREGISTERED_SOURCE")
    panel = json.loads(published)
    require(panel["schema"] == "a_share_qfq_panel_v1"
            and panel["candidate_sha256"]["selector"] == binding["selector_sha256"]
            and panel["generation_id"] == binding["generation_id"], "PANEL_REGISTRATION")
    return panel


def authority(increment, signal, symbols):
    """Only explicit, complete, symbol-scoped as-of certificates grant stage eligibility."""
    inc = json.loads(increment)
    require(inc["date"] == signal and inc["market"] == "A" and inc["source_verified"] is True
            and inc["FIT"] == 0, "UNBOUND_INCREMENT")
    ref = inc["source"]
    day = signal.replace("-", "")
    panel = registered_panel(ref, day)
    basis = panel["market_basis"]["A"]
    require(panel["generation_id"] == inc["source_generation"] and str(panel["asof_date"]) == day
            and str(basis["asof_date"]) == day and basis["price_basis"] == "QFQ_ASOF", "PANEL_MISMATCH")
    coverage = panel["daily_symbol_coverage"]
    excluded = set(coverage["raw_quarantined_target_codes"]) | set(coverage["factor_excluded_target_codes"])
    quarantine = panel["quarantine_manifest"]
    detail = json.loads(read(Path(quarantine["path"]), quarantine["sha256"]))
    require(detail["generation_id"] == inc["source_generation"], "QUARANTINE_GENERATION")
    excluded.update(detail["reasons"])
    for event in panel.get("quarantine_events", []):
        excluded.add(event["symbol"] if isinstance(event, dict) else event)
    require(not {str(c).split(".")[0] for c in symbols} &
            {re.sub("[^0-9]", "", c) for c in excluded}, "CANDIDATE_QUARANTINED")
    require(set(symbols) <= set(coverage["accepted_target_codes"]), "CANDIDATE_NOT_ACCEPTED")
    for symbol in symbols:
        cert = panel.get("qfq_prefixes", {}).get(symbol, {})
        require(cert.get("pit_certified") is True and cert.get("complete") is True
                and cert.get("asof") == signal and cert.get("generation_id") == panel["generation_id"]
                and DIGEST.fullmatch(cert.get("prefix_sha256", "")), "PIT_QFQ_PREFIX_UNPROVEN")
    return ref["sha256"]


def frozen(root, date):
    target = datetime.strptime(date, "%Y%m%d").date().isoformat()
    folder = root / "preselection_pools" / date
    raw = read(folder / (target + ".v2_sources.json"))
    index = json.loads(raw)
    signal = index["signal_date"]
    require(safe(index) and index["config_sha256"] == CONFIG and index["target_trade_date"] == target and signal < target
            and datetime.strptime(signal, "%Y-%m-%d").date().isoformat() == signal, "OWNER_OR_DATE")
    run = root / "dualcore_freeze" / date
    require(read(run / "index.pending") == raw, "OWNER_LINK")
    claim = json.loads(read(run / "claim.json"))
    require(safe(claim) and claim["target_trade_date"] == target and claim["signal_date"] == signal
            and claim["config_sha256"] == CONFIG, "CLAIM_UNBOUND")
    manifest = read(run / "inputs.json")
    inputs = json.loads(manifest)
    last = inputs["increments"][-1]
    signed = json.loads(read(SIGNED / (signal + ".json")))
    ref = last["files"]["receipt"]
    require(inputs["signal_date"] == last["date"] == signed["date"] == signal
            and all(ref[k] == signed["files"]["receipt"][k] for k in ("path","sha256")), "SIGNAL_UNBOUND")
    require(Path(ref["path"]).is_relative_to(SIGNED), "INCREMENT_ROOT")
    increment = read(Path(ref["path"]), ref["sha256"])
    pools = index["frozen_sources"]["pools"]
    require(set(pools) in (set(LEGS), {LEGS[0]}), "UNEXPECTED_LEG")
    result = {}
    for role in LEGS:
        if role not in pools:
            continue
        pair = pools[role]
        def exact(key, file):
            item = pair[key]
            data = read(file, item["sha256"])
            require(item["path"] == str(file) and len(data) == item["bytes"], "REF_MISMATCH")
            return data
        data = exact("artifact", folder / (role + ".csv"))
        receipt = json.loads(exact("receipt", folder / "receipts" / (role + ".json")))
        seen = datetime.fromisoformat(receipt["observed_at"])
        require(seen.tzinfo and seen.astimezone(ZONE).strftime("%Y%m%d%H%M")[:10] == date+"08"
                and seen.astimezone(ZONE).minute < 30, "LATE_OR_WRONG_DAY")
        require(safe(receipt) and receipt["contract_id"] == role and receipt["row_count"] == 5
                and receipt["target_trade_date"] == target and receipt["signal_date"] == signal
                and receipt["run_mode"] == "NATURAL" and receipt["stage_selection_eligible"] is True
                and receipt["config_sha256"] == index["config_sha256"]
                and receipt["inputs_sha256"] == sha256(manifest).hexdigest()
                and receipt["artifact_bytes"] == len(data)
                and receipt["artifact_sha256"] == pair["artifact"]["sha256"]
                and (role != LEGS[1] or receipt["market_regime"] == "R1"), "RECEIPT_UNBOUND")
        header, *symbols = data.decode().splitlines()
        require(header == "ts_code" and len(symbols) == len({s[:6] for s in symbols}) == 5
                and all(CODE.fullmatch(s) for s in symbols), "INVALID_LEG")
        score_file, date_col, gate, score = (
            ("b1_60_scores.csv","signal_date","edge20_pass","final_score") if role == LEGS[0]
            else ("old28_r1_scores.csv","trade_date","stock_guard_pass","raw_score"))
        scores = read(run / score_file, receipt["scores_sha256"], 16 << 20)
        reader = csv.DictReader(io.StringIO(scores.decode("utf-8-sig")))
        import math
        top = [row for _,row in zip(range(5),reader)]
        require([r["ts_code"] for r in top] == symbols and all(
            r[date_col] == signal and r[gate] == "True" and math.isfinite(float(r[score]))
            and (role == LEGS[0] or r["market_regime"] == "R1") for r in top), "SCORES_UNBOUND")
        pin = authority(increment, signal, symbols)
        require(receipt["qfq_authority_sha256"] == pin, "AUTHORITY_MOVED")
        result[role] = {"codes":["A."+s[:6] for s in symbols], "index_sha256":sha256(raw).hexdigest(),
                        "receipt_sha256":pair["receipt"]["sha256"], "panel_sha256":pin}
    return result


def merge(snapshot, root):
    date = snapshot.trade_date
    index = root / "preselection_pools" / date / (date[:4]+"-"+date[4:6]+"-"+date[6:]+".v2_sources.json")
    if not index.exists():
        return snapshot
    try:
        legs = frozen(root, date)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as error:
        return replace(snapshot, policy_notes=(*snapshot.policy_notes,
                       "DUALCORE_REJECTED:"+str(error)[:96]))
    sources = dict(snapshot.code_sources)
    rows = [dict(r) for r in snapshot.a_all_pool_rows]
    for role, leg in legs.items():
        for code in leg["codes"]:
            if code not in sources:
                rows.append(dict(symbol=code, market="A", pool_id=role))
            sources[code] = (*sources.get(code, ()), role)
    return replace(snapshot, codes=tuple(sources), code_sources=sources, a_all_pool_rows=tuple(rows),
                   dualcore_json=json.dumps(legs, sort_keys=True), status="READY",
                   stage_selection_eligible=True, blocking_reasons=())


def bound_legs(payload, error):
    legs = payload.get("dualcore", {})
    if not isinstance(legs, dict) or set(legs) not in (set(), {LEGS[0]}, set(LEGS)):
        raise error("Invalid dualcore legs")
    for role, proof in legs.items():
        if (not isinstance(proof, dict) or not isinstance(proof.get("codes"), list)
                or not all(isinstance(c,str) for c in proof["codes"])
                or len(proof["codes"]) != 5 or len(set(proof["codes"])) != 5
                or any(not DIGEST.fullmatch(str(proof.get(k,""))) for k in
                       ("index_sha256", "receipt_sha256", "panel_sha256"))
                or set(proof["codes"]) != {k for k,v in payload["code_sources"].items() if role in v}):
            raise error("Dualcore source binding mismatch")
    return {k:dict(available=True, row_count=5) for k in legs}


def exclude_history_gaps(snapshot):
    """Apply the previous close's verified quarantine even to non-dualcore pools."""
    key = "V4_STAGE_A_MEMBERSHIP_SELECTOR_POINTER"
    if key not in os.environ:
        return snapshot
    pointer = Path(os.environ[key])
    binding = json.loads(read(pointer.with_suffix(".json")))
    day = binding["source_date"]
    require(re.fullmatch("[0-9]{8}",day) and day < snapshot.trade_date, "NOT_PRIOR_CLOSE")
    ref = dict(path=binding["source_manifest_path"],sha256=binding["source_manifest_sha256"])
    panel = registered_panel(ref, day)
    require(str(panel["asof_date"]) == day, "PANEL_DATE")
    quarantine = panel["quarantine_manifest"]
    records = json.loads(read(Path(quarantine["path"]), quarantine["sha256"]))
    require(records["generation_id"] == panel["generation_id"], "QUARANTINE_GENERATION")
    blocked = {"A."+s[:6] for s in panel["daily_symbol_coverage"]["raw_quarantined_target_codes"]}
    blocked.update("A."+s[:6] for s in panel["daily_symbol_coverage"]["factor_excluded_target_codes"])
    blocked.update("A."+s[:6] for s in records["reasons"] if CODE.fullmatch(s))
    denied = blocked.intersection(snapshot.codes)
    if not denied:
        return snapshot
    codes = tuple(c for c in snapshot.codes if c not in denied)
    notes = (*snapshot.policy_notes, *("QUARANTINED_AUTHORITY:"+c for c in sorted(denied)))
    return replace(snapshot, codes=codes, code_sources={c:snapshot.code_sources[c] for c in codes},
                   a_all_pool_rows=tuple(r for r in snapshot.a_all_pool_rows if r["symbol"] not in denied),
                   policy_notes=notes, stage_selection_eligible=bool(codes),
                   status="READY" if codes else "CANNOT_CONFIRM",
                   blocking_reasons=() if codes else ("A_POOL_AGGREGATE_NO_VALID_ROWS",))
