"""Run at close with bounded retries. Never write into an upstream owner's tree."""
from datetime import datetime
import json
import sys
from ops.minute_store import ROOT, BJ, collect, locked, raw, check, stamp, wire, atomic, session
from ops.minute_report import publish, projections_current, STATIC


def refresh(day, now, root=ROOT, static=STATIC, acquire=collect):
    check(day == now.strftime("%Y%m%d"),"WRONG_BUSINESS_DAY")
    open_lanes = [lane for lane in ("A","HK") if session(day,lane)[0]]
    if not open_lanes:
        return {"status":"SKIP_NON_TRADING_DAY"}
    hm=now.hour*100+now.minute
    if hm<1635:
        return {"status":"NOT_DUE"}
    with locked(root):
        p=root/"manifest.json"
        current=json.loads(raw(p)) if p.exists() else None
        latest=current["markets"] if current else {}
        results, errors = [], {}
        for lane in open_lanes:
            if lane=="HK" and hm<1725:
                continue
            prev=latest.get(lane,{})
            if prev.get("day")==day:
                if prev.get("status")=="READY" or hm not in (1755,1855,2025,2215):
                    continue
            try:
                results.append(acquire(root,day,lane))
            except Exception as exc:
                errors[lane]=type(exc).__name__+":"+str(exc)[:140]
        repair = not results and current is not None and not projections_current(static,current)
        if results or repair:
            publish(root,results,static)
        status = "UPDATED" if results else "REPAIRED" if repair else "NO_CHANGE"
        outcome=dict(status="DEFERRED" if errors else status,
                     observed_at=stamp(),day=day,errors=errors,results=results)
        atomic(root/("attempt-"+day+".json"),wire(outcome))
        return outcome


def main(day, mode):
    now=datetime.now(BJ)
    check(day==now.strftime("%Y%m%d"),"WRONG_DAY")
    if mode=="risk":
        from infrastructure.weekend_risk import produce
        result=produce(now)
    else:
        check(mode=="minutes","BAD_MODE")
        result=refresh(day,now)
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return int(result["status"]=="DEFERRED")*2


if __name__=="__main__":
    sys.exit(main(*sys.argv[1:]))
