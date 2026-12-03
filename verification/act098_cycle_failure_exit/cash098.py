"""Joint causal H1 approvals and locked ACT095 exit-kernel integration for H2."""
from collections import Counter
from hashlib import sha256
from inspect import getsource
from textwrap import dedent

import numpy as np

from extension import CLOSE, OPEN, Exits, make_engine, patch_source
from routes098 import PAIRED_HORIZON
from rules_evo import LEGACY


class Scheduled(Exits):
    def __init__(self,prices,primary,flat):
        super().__init__({},prices)
        self.primary=primary
        self.flat=flat

    def at_close(self,code,position,day):
        s=position.d
        h=10 if self.flat else PAIRED_HORIZON[self.primary[s][code]]
        expiry=s+h
        self.target.setdefault((s,code),(expiry,CLOSE))
        return day>=expiry


class StopAtFailure(Exits):
    def __init__(self,facts,prices,flag):
        super().__init__(facts,prices)
        if flag not in ("FAIL_LOW","FAIL_Y_VOL"):
            raise ValueError("unknown H2 fixed condition")
        self.flag=flag
        self.observations={}

    def at_open(self,code,p,day):
        key=(p.d,code)
        target=self.target.get(key)
        if target is None or target[1]!=OPEN or not target[0]<=day<p.d+10:
            return False
        self.open_attempts["OPEN_EXIT_TRIES"]+=1
        executable=bool(self.prices[code]["sell"][day])
        self.open_attempts["OPEN_EXIT_BLOCKS"]+=not executable
        return executable

    def at_close(self,code,p,day):
        s=p.d
        key=(s,code)
        if day>=s+10:
            self.target.setdefault(key,(s+10,CLOSE))
            return True
        if not s+1<=day<=s+3 or key in self.first_loss:
            return False
        observed=self.prices[code]["good"][day]
        fact=self.features[code]
        c=self.prices[code]["close"][day]
        if self.flag=="FAIL_LOW":
            z=fact["low"][s]
            hit=bool(observed and np.isfinite(z) and c<z)
            known=bool(observed and np.isfinite(z))
        else:
            yy=fact["Y"][day]
            ret,vol=fact["day_ret"][day],fact["vr5"][day]
            left=observed and np.isfinite(yy)
            right=observed and np.isfinite(ret) and np.isfinite(vol)
            hit=bool((left and c<yy) or (right and ret<=-.04 and vol>=1.5))
            known=bool(hit or (left and right))
        self.observations.setdefault(key,[]).append((int(day-s),known,hit))
        if hit:
            self.first_loss[key]=day
            self.target[key]=(day+1,OPEN)
            self.checked[key]=True
        elif day==s+3:
            self.target[key]=(s+10,CLOSE)
            self.checked[key]=False
        return False


def joint_engine(exits):
    src=dedent(getsource(LEGACY.run_book))
    old='            if cash <= 1e-8:\n                attempts["NO_SPENDABLE_CASH"] += 1\n                continue'
    new='''            shared = yield ("open", d, signal, code, cash > 1e-8)
            if not shared:
                attempts["NO_COMMON_SPENDABLE_CASH"] += 1
                continue'''
    src=patch_source(src,old,new)
    src=patch_source(src,"            if d < p.d + HORIZON:","            if not exits.at_close(c,p,d):")
    src=patch_source(src,"            delay = d - p.d - HORIZON\n"
                           "            trade_days_deferred += delay\n"
                           '            attempts["CLOSED_DELAYED"] += int(delay > 0)',
                           '            delay, forced = exits.note(p.d,c,d,"close")\n'
                           "            trade_days_deferred += delay\n"
                           '            attempts["CLOSED_DELAYED"] += int(forced)')
    src=patch_source(src,'''        orders = []
        if d < n-1 and breadth[d] < R2_HIGH_THRESHOLD:
            orders = shortlist(candidates[d], d, positions, prices, mapping, last_selected, ind, qgqm, rejected)''',
                          '''        orders = yield ("close",d,tuple(sorted(positions)),cash)''')
    begin=src.index("    nominal = [[] for _ in days]")
    end=src.index('    if attempts["BOUGHT"] != sum(map(len, nominal))',begin)
    src=src[:begin]+"    nominal, endpoints, journal = exits.finish(fills,attempts,days,fees)\n"+src[end:]
    src=patch_source(src,"return dict(daily=daily, nominal=nominal,",
                    "return dict(fills=fills, endpoints=endpoints, journal=journal, daily=daily, nominal=nominal,")
    scope=dict(LEGACY.run_book.__globals__,exits=exits)
    exec(compile(src,"<signed cash kernel with joint H1 coordination>","exec"),scope)
    return scope["run_book"],sha256(src.encode()).hexdigest()


def joint_plan(batch,first,second,mapping,prior,day,cap):
    room=min(max(0,cap-len(first)),max(0,cap-len(second)))
    policy=Counter()
    class_a=Counter(mapping.get(c,LEGACY.UNKNOWN) for c in first)
    class_b=Counter(mapping.get(c,LEGACY.UNKNOWN) for c in second)
    owned=set(first)|set(second)
    plan=[]
    for order in batch:
        if len(plan)>=room:
            break
        d,c,_,_=order
        if d!=day:
            raise ValueError("joint decision mixed signal dates")
        label=mapping.get(c,LEGACY.UNKNOWN)
        if c in owned:
            policy["HELD_IN_AT_LEAST_ONE"]+=1
        elif day-prior.get(c,-100)<=5:
            policy["SHARED_CD5"]+=1
        elif max(class_a[label],class_b[label])>=3:
            policy["SHARED_L2_ROOM"]+=1
        else:
            class_a[label]+=1
            class_b[label]+=1
            plan.append(order)
            owned.add(c)
    return plan,dict(policy)


def advance_pair(gen,values):
    events=[]
    for cursor,value in zip(gen,values,strict=True):
        try:
            item=cursor.send(value)
        except StopIteration as stop:
            item=("end",stop.value)
        events.append(item)
    phase=events[0][0]
    if events[1][0]!=phase or (phase=="open" and events[0][1:4]!=events[1][1:4]):
        raise ValueError("joint account clocks or target lot order diverged")
    return events


def simulate_joint(bp,dates,breadth,planned,primary,temperature,prices,mapping):
    kernels=[joint_engine(Scheduled(prices,primary,flat)) for flat in (False,True)]
    cursors=[fun("V4.2-IND",bp,dates,breadth,planned,prices,mapping) for fun,_ in kernels]
    events=advance_pair(cursors,[None,None])
    pending={}
    decisions=[]
    blocked=[]
    for d,D in enumerate(dates):
        if [(e[0],e[1]) for e in events]!=[("close",d)]*2:
            raise ValueError("missing joint D-close checkpoint")
        a,b=events[0][2],events[1][2]
        cap=5 if temperature[d]==5 else 10
        approved,why=joint_plan(planned[d],a,b,mapping,pending,d,cap) if d+1<len(dates) else ([],{})
        pending.update((q[1],d) for q in approved)
        decisions.append([D,cap,list(a),list(b),[[q[1],int(q[2]),primary[d][q[1]]] for q in approved],why])
        events=advance_pair(cursors,[approved,approved])
        while events[0][0]=="open":
            same=events[0][4] and events[1][4]
            if not same:
                _,opening,signal,code,_=events[0]
                blocked.append([dates[opening],dates[signal],code,bool(events[0][4]),bool(events[1][4])])
            events=advance_pair(cursors,[same,same])
    if [x[0] for x in events]!=["end","end"]:
        raise ValueError("joint account did not finish together")
    left,right=events[0][1],events[1][1]
    if left["fills"]!=right["fills"] or left["shortlist_sha256"]!=right["shortlist_sha256"]:
        raise ValueError("H1 actual buy identities or preopen approvals differ")
    return left,right,dict(approved_all_D=decisions,common_cash_blocks=blocked,
                           engine_sha256=[h for _,h in kernels],
                           same_approved_orders_and_filled_D1="EXACT_EQUAL",
                           matched_orders=len(left["fills"]),
                           entries=[[dates[s],c,dates[s+1],p,primary[s][c]] for s,c,p in left["fills"]])


def lock_plan(signed,dates,orders):
    out=[[] for _ in dates]
    ref={d:xs for d,_,xs in signed["decision_trace"]}
    if len(ref)!=len(signed["decision_trace"]):
        raise ValueError("duplicate signed approval dates")
    for d,D in enumerate(dates):
        available={r[1]:r for r in orders[d]}
        for c,mask in ref.get(D,[]):
            if c not in available or available[c][2]!=mask:
                raise ValueError("signed H2 approved code/mask not in exact parent candidate plan")
            out[d].append(available[c])
    return out


def simulate_locked(bp,dates,breadth,prices,facts,mapping,base,orders,signed,flag,brakes=None):
    frozen=lock_plan(signed,dates,orders)
    stop=StopAtFailure(facts,prices,flag)
    decisions=[]
    previous={}
    def choose(batch,d,held,px,mp,last,ind,qgqm,rejected):
        names=Counter(mapping.get(c,LEGACY.UNKNOWN) for c in held)
        if brakes is not None and brakes[d] and len(batch)>max(0,5-len(held)):
            raise ValueError("H2 signed K5 approvals violate live residual capacity")
        if len(held)+len(batch)>10:
            raise ValueError("H2 frozen approvals exceeded live capacity")
        for s,c,mask,_ in batch:
            if s!=d or c in held or d-previous.get(c,-100)<=5:
                raise ValueError("same-entry H2 approval/cooldown violation")
            previous[c]=d
            names[mapping.get(c,LEGACY.UNKNOWN)]+=1
        if max(names.values(),default=0)>3:
            raise ValueError("H2 signed approvals exceeded live L2 capacity")
        if held or batch:
            decisions.append([dates[d],sorted(held),[[c,m] for _,c,m,_ in batch]])
        return batch
    engine,h=make_engine(choose,stop)
    activation=np.minimum(breadth,np.nextafter(LEGACY.R2_HIGH_THRESHOLD,0.))
    book=engine("V4.2-IND",bp,dates,activation,frozen,prices,mapping)
    if book["fills"]!=base["fills"] or book["shortlist_sha256"]!=base["shortlist_sha256"]:
        raise ValueError("H2 failed actual signed-entry or approval digest parity")
    return book,stop,dict(engine_sha256=h,exact_base_entries="EXACT_EQUAL",
                          approved_or_held=decisions,entry_count=len(book["fills"]),
                          exact_base_approval_sha256=book["shortlist_sha256"])
