"""Read-only V5 rules and additive announcement exclusions for a long market break."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo
from contracts.trading_calendar import load_market_calendar, resolve_market_states, previous_session, TradingDayState
from infrastructure.close_authority import check, verify, HUB, ROOT

BJT = ZoneInfo("Asia/Shanghai")
OWNER = "be266a52feefd8e4472ac79ac9c5c2da68b17828b6ccbe921b9c4c24f71e7ca1"
DIR = ROOT / "announcement_delta"


def next_pair(now):
    calendar = load_market_calendar()
    cursor = now.date()
    if now.hour >= 15:
        cursor += timedelta(days=1)
    for _ in range(16):
        day = cursor.strftime("%Y%m%d")
        state = resolve_market_states(calendar, day)["a_share"]
        check(state != TradingDayState.UNKNOWN, "NO_FUTURE_CALENDAR")
        if state != TradingDayState.NON_TRADING_DAY:
            prior = previous_session(calendar,day,market="a_share")
            return prior,day
        cursor += timedelta(days=1)
    raise ValueError("NO_NEXT_TRADE")


def window(signal):
    return datetime.strptime(signal,"%Y%m%d").replace(hour=15,tzinfo=BJT)


def long_break(signal,target):
    return (window(target)-window(signal)).days>1


def exclusions(day, signal, now, directory=None):
    if not long_break(signal,day):
        return set(),()
    path = (directory or DIR)/day
    codes, pins = set(), []
    check(path.resolve()==path,"UNSAFE_RISK_PATH")
    if path.is_dir():
        for p in sorted(path.glob("*.json")):
            check(re.fullmatch("[a-f0-9]{64}",p.stem),"RISK_NAME")
            r = verify(p,p.stem,data=True,sealed=True)
            ts = datetime.fromisoformat(r["observed_at"])
            check(r["target"]==day and r["signal"]==signal and r["owner"]==OWNER
                  and r["source"]=="V5_EM" and r["status"]=="READY" and r["FIT"]==0
                  and r["RESEARCH_ONLY"] is True and r["orders_sent"] is False
                  and r["production_allowed"] is False and r["buy_gate_updated"] is False
                  and window(signal)<=ts<window(day).replace(hour=9,minute=15), "RISK_DELTA")
            end = datetime.fromisoformat(r["completed_at"])
            check(ts <= end < window(day).replace(hour=9,minute=15),"RISK_COMPLETION")
            if end>now:
                continue
            for event in r["events"]:
                check(window(signal)<=datetime.fromisoformat(event["display_at"])<=ts
                      and re.fullmatch("AN[0-9]+",event["article_id"]) and event["light"]=="RED"
                      and all(re.fullmatch("[0-9]{6}",s) for s in event["codes"]), "RISK_EVENT")
                codes.update(event["codes"])
            pins.append(p.stem)
    return codes,tuple("V5_DELTA_SHA256="+s for s in pins) or ("V5_DELTA_CANNOT_CONFIRM",)


def produce(now, directory=None):
    import types
    from ops.minute_store import SAFETY, atomic, ensure, wire
    signal, day = next_pair(now)
    if not long_break(signal,day) or now >= window(day).replace(hour=9,minute=15):
        return {"status":"NOT_DUE"}
    script = HUB.parent/"night_prescan.py"
    data = script.read_bytes()
    check(script.resolve()==script and sha256(data).hexdigest()==OWNER, "V5_OWNER_MOVED")
    engine = types.ModuleType("v5_announcement")
    engine.__file__ = str(script)
    exec(compile(data,str(script),"exec"),engine.__dict__)
    rows, stats = engine.fetch_eastmoney_window(window(signal),now)
    check(stats["in_window_count"]==len(rows) and stats["total_hits_api"]>0 and rows,
          "V5_NOTICES_INCOMPLETE")
    events = []
    for row in rows:
        light, reason = engine.classify_announcement_light(row["title"])
        if light=="RED":
            events.append(dict(light=light,reason=reason,article_id=row["article_id"],
                               codes=row["codes"],display_at=row["display_at"],
                               title_sha256=sha256(row["title"].encode()).hexdigest()))
    completed = datetime.now(BJT)
    check(now <= completed < window(day).replace(hour=9,minute=15), "RISK_DEADLINE")
    record = dict(completed_at=completed.isoformat(),status="READY",source="V5_EM",owner=OWNER,signal=signal,target=day,
                  observed_at=now.isoformat(),stats=stats,events=events,**SAFETY)
    folder = (directory or DIR)/day
    ensure(folder)
    b=wire(record)
    pin=sha256(b).hexdigest()
    atomic(folder/(pin+".json"),b)
    codes,_=exclusions(day,signal,completed,directory)
    return dict(status="READY",target=day,sha256=pin,events=len(events),red=len(codes))
