"""Independent arithmetic replay of every ledger day plus sampled event decisions."""
from decimal import Decimal
from math import isfinite

from acct_inputs import INITIAL,SLOTS

EPS=Decimal("0.000001")
B=Decimal("0.0005")
S=Decimal("0.0015")


def D(x):
    return Decimal(str(x))


def permitted(q,i,side,phase):
    """Use a different predicate order from production book."""
    if not (q["active"][i] and not q["corporate"][i] and isfinite(q[phase][i]) and q[phase][i]>0):
        return False
    if not q["one"][i]:
        return True
    previous=q["prior_close"][i]
    if not isfinite(previous) or previous<=0:
        return False
    return q[phase][i]<=previous if side=="buy" else q[phase][i]>=previous


def dynamic(book,pos,q,d):
    days=d-pos["signal"]
    if days>book.horizon or not (q["active"][d] and isfinite(q["close"][d])):
        return None
    if book.kind==2:
        if q["facts"]["s1"][d]==1:
            return "S1_ESCAPE"
        if d>pos["bought"] and all(q["facts"]["yellow_below"][k]==1 and q["active"][k] for k in (d-1,d)):
            return "YELLOW_TWO_CLOSES"
    if book.kind==3:
        if q["close"][d]<q["prior_low"][d]:
            return "R4_BREAK_PREV_LOW"
        if days==3 and q["close"][d]<=pos["price"]:
            return "R4_DAY3_NONPROFIT"
    return None


def op_tuple(e):
    return e["op"],e["code"],e["phase"],e.get("reason"),e.get("due")


def expected_closes(book,live,d):
    """Independent sampled nominal/risk decision expectation."""
    result=[]
    for code,pos in sorted(live.items()):
        pend=pos.get("pending")
        q=book.quotes[code]
        if pend is not None:
            reason,due,phase,_=pend
            if phase=="close" and due<=d:
                result.append(("SELL" if permitted(q,d,"sell","close") else "DEFER_SELL",code,"close",reason,due if permitted(q,d,"sell","close") else None))
            continue
        reason=dynamic(book,pos,q,d)
        if reason is not None:
            result.append(("QUEUE",code,"open",reason,d+1))
        elif d==pos["signal"]+book.horizon:
            reason="NOMINAL_EXPIRY_CLOSE"
            result.append(("QUEUE",code,"close",reason,d))
            result.append(("SELL" if permitted(q,d,"sell","close") else "DEFER_SELL",code,"close",reason,d if permitted(q,d,"sell","close") else None))
    return result


def audit(book,sampled):
    cash=D(INITIAL)
    live={}
    last=[]
    max_error=Decimal("0")
    days_act=0
    decisions=0
    arithmetic_transactions=0

    def same(x,y,msg):
        nonlocal max_error
        err=abs(x-y)
        max_error=max(err,max_error)
        if err>=EPS:
            raise ValueError(msg+f" on {day} error {err}")

    def transaction(e):
        nonlocal cash
        nonlocal arithmetic_transactions
        c=e["code"]; op=e["op"]
        q=book.quotes[c]
        phase=e["phase"]
        if op=="QUEUE":
            if c not in live:
                raise ValueError("independent queue targets absent holding")
            current=live[c].get("pending")
            if e["previous_reason"]!=(current[0] if current else None):
                raise ValueError("independently reconstructed exit override differs")
            live[c]["pending"]=(e["reason"],e["due"],phase,day)
            return
        if op=="DEFER_SELL":
            pend=live[c]["pending"]
            if pend is None or pend[1]>day or pend[2]!=phase or permitted(q,day,"sell",phase):
                raise ValueError("independent deferred sell status differs")
            return
        if op=="SKIP_BUY":
            if permitted(q,day,"buy","open") and cash>Decimal("0.00000001"):
                raise ValueError("independent nominal buy should have been taken")
            return
        if not permitted(q,day,op.lower(),phase) or D(q[phase][day])!=D(e["price"]):
            raise ValueError("independent ledger execution price/one-price rule differs")
        qty,price=D(e["qty"]),D(e["price"])
        economic=qty*price
        fee=economic*(B if op=="BUY" else S)
        same(economic,D(e["gross"]),"gross ledger")
        same(fee,D(e["fee"]),"fee ledger")
        if op=="BUY":
            if c in live or phase!="open" or e["signal"]!=day-1 or len(live)>=SLOTS:
                raise ValueError("independent entry identity, T+1, or slots breached")
            cash-=economic+fee
            live[c]=dict(qty=qty,price=float(price),mark=price,signal=e["signal"],bought=day,basis=economic+fee,pending=None)
        elif op=="SELL":
            pos=live[c]
            pend=pos["pending"]
            if pend is None or pend!=(e["reason"],e["due"],phase,e["observed"]) or pend[1]>day or pos["qty"]!=qty:
                raise ValueError("independent first due phase/quantity mismatch")
            cash+=economic-fee
            del live[c]
        else:
            raise ValueError("unknown ledger action")
        arithmetic_transactions+=1
        same(cash,D(e["cash_after"]),"trade cash ledger")
        if cash<-EPS:
            raise ValueError("independent account implied leverage")

    for row in book.daily:
        day=row["idx"]
        raw=book.events[row["events_begin"]:row["events_end"]]
        opens=[]; buys=[]; closes=[]; forces=[]
        for e in raw:
            if e["op"] in {"BUY","SKIP_BUY"}:
                buys.append(e)
            elif e["op"] in {"SELL","DEFER_SELL"} and e["phase"]=="open":
                opens.append(e)
            elif e["op"]=="QUEUE" and e["reason"]=="R2_HIGH_FORCE_EXIT":
                forces.append(e)
            else:
                closes.append(e)
        if [*opens,*buys,*closes,*forces]!=raw or any(e["day"]!=day for e in raw):
            raise ValueError("independent event chronology/phase order mismatch")
        if day in sampled:
            exp=[c for c,p in sorted(live.items()) if p["pending"] and p["pending"][1]<=day and p["pending"][2]=="open"]
            if [e["code"] for e in opens]!=exp:
                raise ValueError("independent first exact next/open retry missing")
            decisions+=len(exp)
        for e in opens:
            transaction(e)
        val_open=Decimal("0")
        for c,p in live.items():
            q=book.quotes[c]
            mark=D(q["open"][day]) if q["active"][day] and isfinite(q["open"][day]) and q["open"][day]>0 else p["mark"]
            val_open+=p["qty"]*mark
        nav_open=cash+val_open
        same(nav_open,D(row["target_opening_NAV"]),"opening net assets")
        if [e["code"] for e in buys]!=[z[1] for z in last]:
            raise ValueError("opening candidate identities differ from independently frozen D list")
        for e,candidate in zip(buys,last,strict=True):
            if e["op"]=="BUY":
                if e["mask"]!=candidate[2]:
                    raise ValueError("priority after tactic mask reclassification differs")
                if day in sampled:
                    same(D(e["gross"]),min(nav_open/10,cash/(1+B)),"sampled order sizing")
            transaction(e)
        if day in sampled:
            expected=expected_closes(book,live,day)
            got=[op_tuple(e) for e in closes]
            if expected!=got:
                raise ValueError(f"independent sampled close/R4/S1/yellow decisions differ at {day}")
            decisions+=len(expected)
        for e in closes:
            transaction(e)
        high=book.breadth[day]>=.554590
        if day in sampled:
            want={c for c,p in live.items() if high and (not p["pending"] or p["pending"][0]!="R2_HIGH_FORCE_EXIT")}
            if {x["code"] for x in forces}!=want or any(e["due"]!=day+1 or e["phase"]!="open" for e in forces):
                raise ValueError("independent R2 trigger or next-session date mismatch")
            decisions+=len(want)
        for e in forces:
            transaction(e)
        blocked=any(p["pending"] and p["pending"][0]=="R2_HIGH_FORCE_EXIT" for p in live.values())
        def priority(x):
            return (len(bin(x[2] & -x[2]))-3,x[3],x[1])
        last=[] if high or blocked else sorted((x for x in book.candidates[day] if x[1] not in live),key=priority)[:SLOTS-len(live)]
        if last!=row["orders_for_next_open"] or bool(blocked)!=row["portfolio_upper_limit_locks"]:
            raise ValueError("independent D-close slot/frozen H2 order mismatch")
        total=Decimal("0")
        if set(row["positions"])!=set(live):
            raise ValueError("independent held identities differ")
        for c,p in live.items():
            q=book.quotes[c]
            if q["active"][day] and isfinite(q["close"][day]) and q["close"][day]>0:
                p["mark"]=D(q["close"][day])
            total+=p["mark"]*p["qty"]
            actual=row["positions"][c]
            same(p["mark"],D(actual["mark"]),"closed mark vs retained mark")
            same(p["qty"],D(actual["qty"]),"holding units")
            if bool(p["pending"])!=bool(actual["pending"]):
                raise ValueError("independent pending exit state differs")
        same(total,D(row["position_value"]),"closing mark total")
        same(cash,D(row["cash"]),"closing cash")
        same(cash+total,D(row["NAV"]),"closing NAV")
        if day in sampled:
            days_act+=1
    if days_act!=len(sampled):
        raise ValueError("missing sampled day count")
    return dict(dates_reconstructed=len(book.daily),sampled_decision_dates=days_act,decision_rows_checked=decisions,
                arithmetic_executions=arithmetic_transactions,max_error_cny=float(max_error),mismatches=0)
