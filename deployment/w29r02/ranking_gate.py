"""Remove verified red alerts before A ranking. S1 alone does not veto."""
import os
import re
from infrastructure.close_authority import ROOT, HUB, ENROLLED, verify, check


def equity_code(value):
    text = str(value).strip().upper()
    match = re.fullmatch(r"(?:(?:A|SH|SZ|BJ)[.]?)?([0-9]{6})(?:[.](?:SH|SZ|BJ))?", text)
    check(match, "INVALID_A_RANK_CODE")
    return match.group(1)


def eligible(rows, trade_date, evidence):
    day = str(trade_date).replace("-", "")
    members = None
    if day not in ENROLLED:
        if day < min(ENROLLED):
            return rows, evidence
        sweep, digest, members = current_sweep(day)
        proof = dict(out_of_scope={}, s1={row["code"]: {"count": row.get("s1_12d_count")}
                      for row in sweep["pool_dual_light_rows"] if row["s1_data_status"] == "OK"})
    else:
        digest = ENROLLED[day][1]
        proof = verify(ROOT / ("V5_RED_EXCLUDED-" + day + ".json"), digest, data=True, sealed=True)
        check(proof["trade_date"] == day and proof["reason"] == "V5_RED_EXCLUDED", "RISK_DATE")
        p = HUB / proof["signal"] / "1900" / ("V5_EVENING_1900_RISK_SWEEP_" + day + ".json")
        sweep = verify(p, proof["risk_sha256"], data=True)
        observed = verify(ROOT / ("asof_prefixes-" + day + ".json"),
                          ENROLLED[day][0], data=True, sealed=True)
        check(observed["owner_sha256"] == proof["owner_sha256"]
              and observed["selector_sha256"] == proof["selector_sha256"], "RISK_GENERATION")
        members = {s[:6] for s in observed["prefixes"]}
        if "V4_STAGE_A_MEMBERSHIP_SELECTOR_POINTER" in os.environ:
            from pathlib import Path
            pointer = Path(os.environ["V4_STAGE_A_MEMBERSHIP_SELECTOR_POINTER"])
            verify(pointer.with_suffix(".json"), observed["pointer_sha256"])
    red = {r["code"] for k in ("pool_dual_light_rows", "yellow_anomaly_list", "red_list")
           for r in sweep[k] if "RED" in (r["announcement_light"], r["composite_gate_light"])}
    check(len(sweep["red_list"]) == sweep["red_list_count"]
          and all(re.fullmatch("[0-9]{6}", code) for code in red), "RISK_CODES")
    check((day not in ENROLLED or red == set(proof["red"])) and sweep["trade_date"].replace("-", "") == day, "RISK_DRIFT")
    denied = red | set(proof["out_of_scope"])
    kept, notes = [], ["V5_RED_EXCLUDED_SHA256=" + digest]
    for row in rows:
        code = equity_code(row["code"])
        if code in denied or (members is not None and code not in members):
            notes.append(("V5_RED_EXCLUDED:" if code in red else "N/A_BY_SCOPE:") + code)
            continue
        if proof["s1"].get(code, {}).get("count", 0):
            notes.append("S1_RISK_WARNING:" + code)
        kept.append(row)
    check(not denied.intersection(equity_code(r["code"]) for r in kept), "RED_LEAK")
    return kept, (*evidence, *notes)


def current_sweep(day):
    """For later live dates bind the evening sweep to the registered prior close."""
    from infrastructure.dualcore_intake import registered_panel, read
    import os
    import json
    from datetime import datetime
    from pathlib import Path
    from zoneinfo import ZoneInfo
    pointer = Path(os.environ["V4_STAGE_A_MEMBERSHIP_SELECTOR_POINTER"])
    binding = json.loads(read(pointer.with_suffix(".json")))
    signal = binding["source_date"]
    check(re.fullmatch("[0-9]{8}", signal) and signal < day and day == binding["target_trade_date"],
          "RISK_SELECTOR_DATE")
    panel = registered_panel(dict(path=binding["source_manifest_path"],
                                  sha256=binding["source_manifest_sha256"]), signal)
    p = HUB / signal / "1900" / ("V5_EVENING_1900_RISK_SWEEP_" + day + ".json")
    receipt = json.loads(read(p.with_suffix(".receipt.json")))
    meta, = [i for i in receipt["files"] if i["file_name"] == p.name]
    sweep = verify(p, meta["sha256"], data=True)
    check(receipt["status"] == "PASS" and p.stat().st_size == meta["bytes"]
          and sweep["schema"] == "v5.evening_1900_risk_sweep.v1"
          and sweep["panel_asof_date"].replace("-", "") == signal
          and all(a["trade_date"].replace("-", "") == day and a["signal_date"].replace("-", "") == signal
                  and a["FIT"] == 0 and a["RESEARCH_ONLY"] is True
                  and all(a[k] is False for k in ("buy_gate_updated", "orders_sent", "production_allowed"))
                  for a in (receipt, sweep)), "RISK_EVIDENCE")
    seen = datetime.fromisoformat(receipt["completed_at"])
    check(seen.tzinfo and seen <= datetime.now(ZoneInfo("Asia/Shanghai"))
          and seen.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d") == signal, "RISK_TIME")
    members = {s[:6] for s in panel["daily_symbol_coverage"]["accepted_target_codes"]}
    return sweep, meta["sha256"], members
