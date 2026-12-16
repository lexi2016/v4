"""Hub A-only DAG adapters. No publishing to a trading or model endpoint."""
from html import escape
import re
import sys
import datetime as dt
from a_daily_delta import HUB, TZ, FLAGS, publish, ref, require, wire, checked, load
import hub_receipts as receipts
import w8_morning as w8

POLICY = dict(FLAGS, NO_CUTOVER_POLICY="ACTIVE", market="A", execution_eligible=False)


def code6(code):
    require(isinstance(code, str) and re.fullmatch(r"(?:60[0135]|68[89]|00[0-3]|30[0-9]|920)[0-9]{3}", code),
            "invalid A code")
    return code


def read_sweep(day, prior, stamp, hub=HUB):
    folder = hub / "v5-216/runs" / prior.replace("-", "") / "1900"
    stem = "V5_EVENING_1900_RISK_SWEEP_" + day.replace("-", "")
    marker = folder / (stem + ".receipt.json")
    first = receipts.snapshot(marker, 1000000)
    receipt = receipts.parse(first[0])
    require(receipts.within(first[1], stamp), "future receipt")
    files = {f["file_name"]: f for f in receipt["files"]}
    require(len(files) == len(receipt["files"]) == 2, "sweep manifest")
    refs = {"receipt": ref(marker)}
    for ext, role in [("json", "artifact"), ("md", "summary")]:
        path = folder / (stem + "." + ext)
        raw, info = receipts.snapshot(path, 9000000)
        pin = files[path.name]
        require(info[3] <= first[1][3] and w8.desc(raw) == {k: pin[k] for k in ("bytes", "sha256")},
                "V5 file digest or order")
        refs[role] = dict(path=str(path), **w8.desc(raw))
        if role == "artifact":
            data = receipts.parse(raw)
    for doc, suffix in [(receipt, ".receipt.v1"), (data, ".v1")]:
        w8.check_flags(doc)
        require(doc["RESEARCH_ONLY"] is True and doc["FIT"] == 0 and
                doc["schema"] == "v5.evening_1900_risk_sweep" + suffix and
                doc["trade_date"] == day and doc["signal_date"] == prior and
                doc["slot"] == "1900" and doc["dag_phase"] == "EVENING_MAIN_1900" and
                doc["observed_at"] == receipt["observed_at"], "V5 identity")
    obs = dt.datetime.fromisoformat(data["observed_at"])
    end = dt.datetime.fromisoformat(receipt["completed_at"])
    start = dt.datetime.fromisoformat(prior + "T19:00:00+08:00")
    require(start <= obs <= start + dt.timedelta(minutes=30) and obs <= end <= stamp
            and data["panel_asof_date"] == prior, "V5 PIT drift")
    pool = data["pool_coverage"]
    codes = {code6(x["code"]) for x in data["notices_rows"]}
    reds = {code6(x["code"]) for x in data["red_list"]}
    require(receipt["status"] == data["notices_status"] == receipt["notices_status"] == "PASS"
            and len(codes) == len(data["notices_rows"]) == data["notices_count"]
            == receipt["pool_union_count"] == pool["union_count"] > 0
            and not data["notices_gap_codes"] and all(not x["gaps"] for x in data["notices_rows"])
            and receipt["red_list_count"] == data["red_list_count"] == len(data["red_list"])
            and set(pool["vetoed_pool_codes"]) == codes & reds, "V5 incomplete sweep")
    require(receipts.snapshot(marker, 1000000) == first, "replaced V5 marker")
    return refs, codes, reds, sorted(pool["missing"])


def board(directory, day, phase, fields):
    lines = ["TOP200    /    RESEARCH ONLY     " + day, phase, *fields, "NO ORDERS    /    PRODUCTION DISABLED"]
    labels = "".join(f'<text x="42" y="{50+52*i}" fill="{color}">{escape(text)}</text>'
                     for i, text in enumerate(lines)
                     for color in ["#92ebda" if i in (0,1) else "#f8fafc"])
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="1100" height="430" '
           'font-size="24" font-family="sans-serif"><rect width="100%" height="100%" '
           'fill="#102238"/>' + labels + '</svg>')
    path = directory / (day + "." + phase + ".svg")
    publish(path, svg.encode())
    return ref(path)


def sign_gate(directory, day, phase, facts, lines):
    file = directory / (day + "." + phase + ".json")
    marker = file.with_suffix(".receipt.json")
    publish(file, wire(dict(POLICY, trade_date=day, phase=phase, **facts)))
    chart = board(directory, day, phase, lines)
    publish(marker, wire(dict(POLICY, trade_date=day, audit=ref(file), board=chart)))
    for key in ["audit", "board"]:
        checked(load(marker)[key])
    return ref(marker)


def incremental(hub, day, stamp, codes):
    # Only pure validation and title categorisation. Never invoke the bridge CLI.
    sys.path.insert(0, str(HUB / "prescreen"))
    from hub_prescreen import v5_pair, risk, clock
    ann, pin = v5_pair(hub / "v5-209/primary", day, "0820", stamp, "ann")
    require(ann["market"] == "A" and ann["rows"] and ann["eastmoney"]["complete"] is True and "0820" == clock(ann["observed_at"], day, stamp).strftime("%H%M")
            and clock(ann["completed_at"], day, stamp) >= clock(ann["observed_at"], day, stamp),
            "announcement timing")
    hits = {}
    for item in ann["rows"]:
        if not item["available_0830"]:
            continue
        seen = clock(item["observed_at"], day, stamp)
        date = dt.datetime.fromisoformat(item["display_at"])
        require(date.tzinfo and date <= seen and seen.strftime("%H%M%S") <= "083000", "future news")
        for code in set(item["codes"]) & codes:
            flags = risk.categories(item["title"])
            if flags:
                hits.setdefault(code, set()).update(flags)
    for item in ann.get("cninfo_only", []):
        if item["code"] in codes and risk.categories(item["title"]):
            raise ValueError("unresolved announcement time")
    return pin, {k: sorted(v) for k, v in hits.items()}
