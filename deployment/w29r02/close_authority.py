"""Read reviewed, next-session-only research evidence. Never attest a daily run."""
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

ROOT = Path.home() / "Library/Application Support/com.lexi.v4.local/state/research_panel_daily"
HUB = Path.home() / "Library/Application Support/com.top200.hub.research/v5-216/runs"
STATUS = "ASOF_PREFIX_VERIFIED"
# A release-reviewed enrollment, independent of the increment and ranking inputs.
# Other generations must satisfy their own authority chain.
ENROLLED = {
    "20261221": ("bbca42bb20e36df5b098e0e9a5c71986ee4c3007e82404a720232b156ddafdfe",
                 "66bbd630b39899134516ec69a8f49dc273a201e021d3deeac17a7c7e6c700182"),
}


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify(path, pin, *, data=False, sealed=False):
    p = Path(path)
    check(p.is_absolute() and p.resolve() == p and p.is_file(), "EVIDENCE_PATH")
    with p.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if sealed:
            check(before.st_nlink == 1 and before.st_uid == os.getuid()
                  and stat.S_IMODE(before.st_mode) == 0o400, "UNSEALED_EVIDENCE")
        if data:
            check(before.st_size <= 16 << 20, "EVIDENCE_SIZE")
            raw = stream.read()
            digest = sha256(raw)
        else:
            digest = sha256()
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        after = p.lstat()
        check(os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns
              and digest.hexdigest() == pin, "EVIDENCE_DRIFT")
    if data:
        return json.loads(raw)


def register_close(panel, increment, pointer, signal):
    """The owner stays non-historical. An observed close is valid for ONE next session."""
    inc = json.loads(increment)
    binding = json.loads(pointer.read_bytes())
    day = signal.replace("-", "")
    target = binding["target_trade_date"]
    check(re.fullmatch("[0-9]{8}", target) and target > day, "PIT_QFQ_PREFIX_UNPROVEN")
    path = ROOT / ("asof_prefixes-" + target + ".json")
    if not path.exists():
        raise FileNotFoundError("NO_ENROLLMENT")
    pin, status = (ENROLLED[target][0], STATUS) if target in ENROLLED else daily_enrollment(path, day, pointer)
    proof = verify(path, pin, data=True, sealed=True)
    verify(pointer, proof["pointer_sha256"])
    generation = panel["generation_id"]
    check(proof["schema"] == "v4.qfq_observed_close_prefix.v1"
          and proof["scope"] == "REGISTERED_SELECTOR_AS_OF_SIGNAL_CLOSE"
          and proof["source_status"] == status and not proof["failed"]
          and proof["natural_execution"] is False and proof["historical_PIT"] is False
          and proof["RESEARCH_ONLY"] is True and proof["FIT"] == 0
          and proof["target_trade_date"] == target and proof["signal"] == day
          and proof["increment_sha256"] == sha256(increment).hexdigest()
          and proof["generation_id"] == generation == inc["source_generation"]
          and inc["source"]["sha256"] == proof["owner_sha256"] == binding["source_manifest_sha256"]
          and inc["raw_key_failures_in_signed_set"] == 0 and inc["mode"] == "DAILY_SIGNED"
          and binding["pit_safe"] is True and binding["selector_max_trade_date"] == day
          and datetime.fromisoformat(binding["published_at"]) <= datetime.fromisoformat(binding["cutoff"])
          and datetime.fromisoformat(inc["observed_at"]) <= datetime.fromisoformat(binding["cutoff"]),
          "ASOF_SCOPE")
    check(inc["paired"] == proof["pair"] and inc["snapshot"] == panel["adjustment_snapshot"]
          and inc["snapshot"]["sha256"] == proof["snapshot_sha256"]
          and panel["quarantine_manifest"]["sha256"] == proof["quarantine_sha256"], "ASOF_INPUTS")
    verify(inc["snapshot"]["path"], proof["snapshot_sha256"])
    pair = verify(inc["paired"]["path"], proof["pair_sha256"], data=True)
    check(pair["identity"]["generation_id"] == generation and pair["identity"]["adjustment_snapshot"]
          == inc["snapshot"] and pair["id"] == inc["paired"]["id"], "ASOF_PAIR")
    for role in ("backtest", "selector"):
        check(panel["candidate_sha256"][role] == proof[role + "_sha256"]
              and pair["roles"][role]["path"] == panel["candidates"][role], "ASOF_ROLE")
        verify(panel["candidates"][role], proof[role + "_sha256"])
    cov = panel["daily_symbol_coverage"]
    bad = set(cov["raw_quarantined_target_codes"]) | set(cov["factor_excluded_target_codes"])
    certs = proof["prefixes"]
    check(set(certs) == set(cov["accepted_target_codes"]) and not bad.intersection(certs)
          and set(proof["quarantined_symbols"]) == bad, "ASOF_PARTITION")
    return dict(panel, source_status=status, source_history_sha256=pin,
                observed_prefixes=certs, observed_target=target)


def valid_prefix(panel, symbol, signal):
    item = panel["observed_prefixes"].get(symbol, {})
    return (item.get("symbol") == symbol and item["asof"] == signal.replace("-", "")
            and item["generation_id"] == panel["generation_id"]
            and item["asof_cutoff_certified"] is True and item["complete"] is True
            and item["rows"] > 0 and item["first"] <= item["asof"]
            and all(re.fullmatch("[a-f0-9]{64}", item[k]) for k in ("factor_sha256", "prefix_sha256")))


def daily_enrollment(path, day, pointer):
    """Only subsequent successful closes with their own non-degraded history and real claim."""
    check(path.resolve() == path and path.stat().st_size <= 4 << 20, "ENROLLMENT_PATH")
    raw = path.read_bytes()
    proof = json.loads(raw)
    status = proof["source_status"]
    history = proof["source_history"]
    check(Path(history["path"]) == ROOT / "quarantine_events/source_history" / (day + ".json"), "HISTORY_ROOT")
    source = verify(history["path"], history["sha256"], data=True, sealed=True)
    check(status in {"PASS", "PASS_WITH_QUARANTINE"}
          and source["target_date"] == day and source["source_status"] == source["alarm"]["status"] == status
          and source["generation"] == proof["generation_id"] and source["owner_sha256"] == proof["owner_sha256"]
          and source["pair_sha256"] == proof["pair_sha256"], "HISTORY_STATUS")
    ref = proof["numeric_close"]
    core = verify(ref["path"], ref["sha256"], data=True, sealed=True)
    key = core["workload_claim_sha256"]
    check(re.fullmatch("[0-9a-f]{64}", key) and Path(ref["path"]) == ROOT / "numeric_close" / day / (key + ".json")
          and core["source_status"] == status and core["generation"] == proof["generation_id"]
          and core["source_manifest_sha256"] == proof["owner_sha256"]
          and core["dated_source_receipt"]["sha256"] == proof["source_receipt_sha256"], "CORE_STATUS")
    # Both issuers and the stage reader use the selector registered by V4.
    # The proof itself cannot choose the dispatch ledger or the source root.
    check(pointer.parent.name == "data_layer_interface_current" and pointer.parents[2].name == "workspace"
          and pointer.parents[3].name == "state", "SIGNAL_ROOT")
    state = pointer.parents[3]
    run, slot = core["run_id"], core["slot"]
    check(re.fullmatch("[a-f0-9]{32}", run) and re.fullmatch("[0-9]{4}", slot), "DISPATCH_ID")
    expected = state / "dispatcher/receipts/live" / day / slot / (run + ".dispatch-receipt.json")
    dated = state / "research_panel_daily/receipts" / ("a-" + day + ".json")
    check(Path(proof["dispatch_path"]) == expected and Path(core["dated_source_receipt"]["path"]) == dated,
          "DISPATCH_ROOT")
    verify(dated, proof["source_receipt_sha256"])
    dispatch = verify(expected, proof["dispatch_sha256"], data=True)
    check(dispatch["status"] == "SUCCEEDED" and dispatch["mode"] == "LIVE" and dispatch["business_date"] == day
          and dispatch["run_id"] == run and dispatch["slot"] == slot and dispatch["finished_at"]
          and any(w.get("numeric_close_receipt") == ref and w.get("source_status") == status
          and w.get("provider_invoked") is True and w.get("source_recomputed") is True
          and w.get("dated_source_receipt") == core["dated_source_receipt"]
          and w.get("workload_id") == "research_panel_daily_a" and w.get("status") == "SUCCEEDED"
          for w in dispatch["workload_results"]), "DISPATCH_PROOF")
    pin = sha256(raw).hexdigest()
    anchor = ROOT / "numeric_close" / day / (key + ".prefix.json")
    check(anchor.is_file() and anchor.stat().st_size <= 4096, "ENROLLMENT_ANCHOR")
    check(verify(anchor, sha256(anchor.read_bytes()).hexdigest(), data=True, sealed=True)
          == {"sha256": pin, "path": str(path), "numeric_close": ref, "dispatch_sha256": proof["dispatch_sha256"]},
          "ENROLLMENT_BINDING")
    return pin, status
