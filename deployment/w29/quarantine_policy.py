from datetime import datetime, timedelta
import re

ALLOWED = {("TARGET_DATE_MISSING","target_date_missing"): "TARGET_DATE_MISSING",
           ("INVALID_BAR","invalid_bar:non_positive_ohlc"): "INVALID_BAR:non_positive_ohlc",
           ("SUSPENSION_SOURCE_STALE_REVERIFY_REQUIRED",None): "SUSPENSION_SOURCE_STALE_REVERIFY_REQUIRED"}
OBSOLETE = {"VERIFIED_BSE_OLD_CODE_REPLACED","VERIFIED_DELISTED_NO_CURRENT_BARS"}

def check(ok, reason):
    if not ok:
        raise ValueError("FAIL_CLOSED:"+reason)

def scope_events(sync):
    scope=sync["scope_eligibility"]
    def descriptor(r):
        return (r["market"],r["symbol"],r["path"],r["reason_code"])
    def keyset(name):
        rows=scope[name]
        keys={descriptor(r) for r in rows}
        check(len(keys)==len(rows)==scope[name+"_count"],"SCOPE_COUNT")
        return keys
    unresolved,obsolete=keyset("unresolved_eligible"),keyset("verified_obsolete")
    rows=[r for r in sync["authority"]["symbol_reconciliation"] if r["quarantine"] is True]
    check(len(rows)==len(unresolved)+len(obsolete)==sync["quarantine_count"] and
          {descriptor(r) for r in rows} == unresolved|obsolete and not unresolved & obsolete,"QUARANTINE_SCOPE")
    result=[]
    for r in rows:
        if descriptor(r) in obsolete:
            check(r["reason_code"] in OBSOLETE,"OBSOLETE")
            continue
        reason=ALLOWED.get((r["reason_code"],r.get("failure_type")))
        check(reason is not None,"NON_WHITELISTED_"+str(r["reason_code"]))
        check(r["target_date_ready"] is False and re.fullmatch("[0-9]{6}",r["symbol"])
              and type(r["market"]) is int and r["market"] in (0,1,2),"QUARANTINE_ROW")
        symbol=r["symbol"]+"."+("SZ","SH","BJ")[r["market"]]
        result.append(dict(symbol=symbol,reason=reason))
    check(len(result)==len({r["symbol"] for r in result})<=10,"LIMIT")
    return sorted(result,key=lambda r:r["symbol"])

def partition_candidates(candidates, quarantined):
    raw,bad=set(candidates),set(quarantined)
    for symbol in raw|bad:
        check(re.fullmatch(r"[0-9]{6}[.](SH|SZ|BJ)",symbol),"SYMBOL")
    denied={s[:6] for s in bad}
    dropped={s for s in raw if s[:6] in denied}
    kept=raw-dropped
    check(not kept & bad and not {s[:6] for s in kept} & denied and len(raw)==len(kept)+len(dropped),"QUARANTINE_LEAK")
    return sorted(kept),dict(reason="QUARANTINED_AUTHORITY",symbols=sorted(dropped),
                              raw_count=len(raw),kept_count=len(kept))

def degradation(days):
    # Caller binds every preceding decision to the exchange calendar, descending from target.
    recent=days[:5]
    three=len(recent)>=3 and all(d["source_status"]=="PASS_WITH_QUARANTINE" for d in recent[:3])
    repeated=set.intersection(*(set(d["unexplained_symbols"]) for d in recent)) if len(recent)==5 else set()
    return dict(status="FAIL_SOURCE_DEGRADATION" if three or repeated else recent[0]["source_status"],
                three_sessions=three, five_session_symbols=sorted(repeated))

def sessions(descriptor,calendar):
    day=datetime.strptime(str(descriptor["target_date"]),"%Y%m%d")
    check(calendar["timezone"]=="Asia/Shanghai" and calendar["year"]==day.year,"CALENDAR")
    periods=calendar["markets"]["a_share"]["holiday_periods"]
    days=[]
    for _ in range(40):
        text=day.strftime("%Y%m%d")
        if day.year!=calendar["year"]:
            break
        if day.weekday()<5 and not any(p["start"]<=text<=p["end"] for p in periods):
            days.append(text)
        if len(days)==5:
            break
        day-=timedelta(days=1)
    check(len(days)==5 and days[0]==str(descriptor["target_date"])
          and days[1]==str(descriptor["previous_session"]),"SESSION_GAP")
    return days

def validate_pit(formula,owner,good):
    check(owner.get("pit_certified") is True and formula.get("pit_certified") is True,"PIT_REQUIRED")
    check(owner["factor_cache_sha256"]==formula["factor_cache_sha256"]
          and re.fullmatch("[0-9a-f]{64}",owner["factor_cache_sha256"])
          and owner["adjustment_snapshot"]==formula["adjustment_snapshot"]
          and formula["snapshot_file_sha256"]==owner["adjustment_snapshot"]["sha256"],"FACTOR_BINDING")
    for symbol in good:
        cert=owner["qfq_prefixes"][symbol]
        check(cert["pit_certified"] is True and cert["complete"] is True
              and cert["generation_id"]==owner["generation_id"]
              and cert["asof"]==datetime.strptime(str(formula["asof_date"]),"%Y%m%d").date().isoformat()
              and re.fullmatch("[0-9a-f]{64}",cert["prefix_sha256"]),"PREFIX_REQUIRED")


def factor_table(snapshot,good,date):
    check(str(snapshot["asof_date"])==str(date) and snapshot["historical_PIT"] is True,"FACTOR_DATE_OR_PIT")
    factors=snapshot["research_factor_receipts"]
    check(str(factors["asof_date"])==str(date) and factors["historical_PIT"] is True,"FACTOR_RECEIPT")
    for symbol in good:
        row=snapshot["symbols"][symbol]
        check(row["event_coverage_complete"] is True and isinstance(row["events"],list)
              and row["accepted_evidence"] and factors["symbols"][symbol],"MISSING_FACTOR_TABLE")
