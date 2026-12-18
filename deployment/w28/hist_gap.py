"""A daily history-gap gate. Never creates or substitutes a natural dispatch claim."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

GAP = "HISTORICAL_GAP_NOT_COVERED_BY_DAILY_PACKAGE"
REASON = "HIST_GAP_UNCOVERED_BY_DAILY_PACK"
OUT = Path.home() / "Library/Application Support/com.lexi.v4.local/state/research_panel_daily/quarantine_events"
MARKETS = {0:"SZ", 1:"SH", 2:"BJ"}


def require(ok, reason):
    if not ok:
        raise ValueError("FAIL_CLOSED:" + reason)


def classify(count):
    require(type(count) is int and count >= 0, "COUNT")
    return "FAIL_CLOSED" if count > 10 else ("PASS_WITH_QUARANTINE" if count else "PASS")


def events(raw):
    from ops.macos_research_panel_daily_authority import _row_classification
    failures = [f for f in raw.get("failures", []) if GAP in (f.get("reason_code"), f.get("failure_type"))]
    rows = raw.get("symbol_reconciliation", [])
    gaps = [r for r in rows if GAP in (r.get("reason_code"), r.get("failure_type"))]
    if not gaps and not failures:
        return []
    codes = {r["symbol"] for r in gaps}
    require(len(codes) == len(gaps) == len(failures)
            and {f["symbol"] for f in failures} == codes
            and sum(r["symbol"] in codes for r in rows) == len(codes), "GAP_SCOPE")
    require(classify(len(codes)) != "FAIL_CLOSED", "HIST_GAP_LIMIT")
    for item in gaps + failures:
        require(item["reason_code"] == item["failure_type"] == GAP
                and item["host"] == "TDX_OFFICIAL_G4DAY", "GAP_REASON")
    result = []
    for row in gaps:
        code, market = row["symbol"], row["market"]
        require(type(market) is int and market in MARKETS and re.fullmatch("[0-9]{6}", code)
                and _row_classification(row) == "QUARANTINED" and row["quarantine"] is True
                and row["target_date_ready"] is False and row["run_id"] == raw["run_id"]
                and row["source_sha256_before"] == row["source_sha256_after"]
                and re.fullmatch("[0-9a-f]{64}", row["source_sha256_after"])
                and Path(row["path"]).name == MARKETS[market].lower() + code + ".day", "GAP_IDENTITY")
        result.append(dict(symbol=code+"."+MARKETS[market], reason=REASON,
                           last_date=row["last_date_after"], source_sha256=row["source_sha256_after"]))
    return sorted(result, key=lambda e:e["symbol"])


def partition(sync):
    from ops.macos_research_panel_daily_authority import _row_classification
    parts = {"QUARANTINED":set(),"ACCEPTED":set()}
    for row in sync["authority"]["symbol_reconciliation"]:
        label = _row_classification(row)
        market, symbol = row["market"], row["symbol"]
        require(label in parts and type(market) is int and market in MARKETS
                and re.fullmatch("[0-9]{6}",symbol)
                and row["quarantine"] is (label == "QUARANTINED"), "UNBOUND_ROW")
        parts[label].add(symbol+"."+MARKETS[market])
    good, bad = parts["ACCEPTED"], parts["QUARANTINED"]
    require(len(good) == sync["accepted_count"] and len(bad) == sync["quarantine_count"]
            and len(good|bad) == len(sync["authority"]["symbol_reconciliation"]) == sync["target_count"],
            "PARTITION_CONFLICT")
    return good, bad


def inputs(sync):
    selected = events(sync["authority"])
    if not selected:
        return []
    source = Path(sync["formula_input_manifest"])
    require(source.resolve() == source and source.is_file() and source.stat().st_size <= 64 << 20
            and sync["formula_input_mode"] == "ACCEPTED_ONLY", "FORMULA_SCOPE")
    doc = json.loads(source.read_bytes())
    good, bad = partition(sync)
    stems = [Path(row["relative_path"]).stem for row in doc["files"]]
    allowed = {s[2:]+"."+s[:2].upper() for s in stems}
    require(str(doc["target_date"]) == str(sync["target_date"])
            and len(allowed) == len(doc["files"]) == sync["accepted_count"]
            and allowed == good and {e["symbol"] for e in selected} <= bad, "FORMULA_LEAK")
    return selected


def bound(ref):
    path = Path(ref["path"])
    require(path.resolve() == path and path.is_file() and path.stat().st_size <= 32 << 20, "PATH")
    data = path.read_bytes()
    require(sha256(data).hexdigest() == ref["sha256"], "DIGEST")
    return data


def panel_gate(sync, formula, target, data_root):
    from ops.research_a_daily_physical import pair_reference, ready_receipts
    target = int(target)
    selected = inputs(sync)
    decision = dict(status=classify(len(selected)), gap_count=len(selected), quarantine_events=selected)
    if not selected:
        return decision
    good, bad = partition(sync)
    auth = formula["authority"]
    generation = auth["generation_id"]
    require(formula["status"] == "READY" and auth["final_status"] == "PASS_QFQ_FULL_HISTORY"
            and formula["generation_id"] == generation and re.fullmatch("[0-9a-f]{64}",generation)
            and formula["input_sha256"] == auth["source_sha256"]
            and formula["market_basis"]["A"]["price_basis"] == "QFQ_ASOF"
            and formula["market_basis"]["A"]["asof_date"] == target == sync["target_date"], "AUTHORITY")
    paths = {k:formula[k] for k in ("selector","backtest")}
    refs = ready_receipts(os.environ["V4_RESEARCH_PANEL_A_RETURN_ROOT"],formula["run_dir"],
                          generation,target,auth["source_sha256"],paths)
    owner = json.loads(bound(refs["candidate_receipt"]))
    for key in ("daily_symbol_coverage","generation_id","quarantine_manifest","candidate_sha256"):
        require(owner[key] == formula[key], "OWNER_MISMATCH")
    coverage = owner["daily_symbol_coverage"]
    official = sync["authority"]["official_daily_source"]
    require(coverage["target_date"] == target and coverage["official_daily_input"] == official["input_ref"]
            and coverage["official_daily_package"] == official["package"]
            and coverage["raw_accepted_count"] == sync["accepted_count"]
            and bad == set(coverage["raw_quarantined_target_codes"])
            and not coverage["factor_excluded_target_codes"]
            and good == set(coverage["accepted_target_codes"]), "PANEL_LEAK")
    quarantine = json.loads(bound(owner["quarantine_manifest"]))
    require(quarantine["generation_id"] == generation, "QUARANTINE_GENERATION")
    for event in selected:
        record = quarantine["reasons"][event["symbol"]]["original_status"]
        require(record["classification"] == "QUARANTINED" and record["reason_code"] == GAP
                and record["quarantine"] is True and record["target_date_ready"] is False
                and record["source_sha256_after"] == event["source_sha256"], "QUARANTINE_RECORD")
    for role,path in paths.items():
        pin = owner["candidate_sha256"][role]
        data = bound(dict(path=path,sha256=pin))
        require(pin == formula[role+"_sha256"] and data.startswith(b"V4_LOGICAL_PANEL_V1\n")
                and bad <= set(json.loads(data.split(b"\n",1)[1])["excluded_symbols"]), "PAIR_LEAK")
    pair = pair_reference(data_root,target,auth,paths)
    require(pair == formula["paired_publication"], "PAIR_CHANGED")
    return dict(decision, generation=generation, target_date=str(target), pair_sha256=pair["sha256"],
                owner_sha256=refs["candidate_receipt"]["sha256"], market="A", RESEARCH_ONLY=True,
                production_allowed=False, orders_sent=False, buy_gate_updated=False)


def queue(decision, *, verify=False):
    if not decision["quarantine_events"]:
        return None
    day, gen = decision["target_date"], decision["generation"]
    require(re.fullmatch("[0-9]{8}",day) and re.fullmatch("[0-9a-f]{64}",gen), "PARTITION")
    folder = OUT / day / gen
    require(folder.resolve() == folder, "QUEUE_LINK")
    data = (json.dumps(decision,sort_keys=True,separators=(",",":"))+"\n").encode()
    for name in ("quarantine_events.json","hist_gap_dlq.json"):
        path = folder/name
        if not verify and not os.path.lexists(path):
            folder.mkdir(parents=True,exist_ok=True,mode=0o700)
            with tempfile.NamedTemporaryFile(dir=folder,delete=False) as f:
                f.write(data)
                f.flush()
                os.fchmod(f.fileno(),0o400)
                os.fsync(f.fileno())
            try:
                os.link(f.name,path)
            except FileExistsError:
                pass
            finally:
                os.unlink(f.name)
        require(path.resolve() == path and path.is_file() and path.stat().st_size == len(data)
                and not path.stat().st_mode & 0o222 and path.read_bytes() == data, "QUEUE_CONFLICT")
    return dict(path=str(path),sha256=sha256(data).hexdigest())


def allow_partial(gate, provider):
    """This exception cannot promote a pre-existing unrelated partial outcome."""
    count = gate.get("gap_count")
    events = gate.get("quarantine_events")
    return (gate.get("status") == "PASS_WITH_QUARANTINE" and type(count) is int
            and 1 <= count <= 10 and isinstance(events, list) and len(events) == count
            and provider.get("schema") == "v4.natural_source_provider_partial_invocation.v1"
            and provider.get("accepted_partial", {}).get("quarantine_events") == events)
