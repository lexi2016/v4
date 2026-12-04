"""A single physical pass with unchanged and adaptive D-close projections."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

import numpy as np

import source110 as src
import market109r as base
from stage_a import Weekly, emastep, relation
from rules import lane_grammar, rank_bucket
from inputs import FROZEN_DTYPE

CANARY_CODES = ("000001.SZ", "300001.SZ", "688001.SH", "920000.BJ")
SESSIONS = base.CTX


class AdaptiveWeekly(Weekly):
    def close_week(self):
        if np.isfinite(self.last):
            self.ema1 = emastep(self.ema1, self.last)
            self.ema2 = emastep(self.ema2, self.ema1)
        self.closes.append(self.last)
        yellow = sum(np.mean(self.closes[-n:]) for n in (14, 28, 57, 114)) / 4.
        self.r = relation(self.ema2, yellow) if self.ema2 is not None else 0
        self.committed = True


def limit(board, dates):
    return {"MAIN": lambda: np.full(len(dates), .10), "GEM": lambda: np.where(dates >= 20200824, .20, .10),
            "STAR": lambda: np.full(len(dates), .20), "BJ": lambda: np.full(len(dates), .30),
            "A_BOARD_UNRESOLVED": lambda: np.full(len(dates), np.nan)}[board]()


def lag(a, n):
    return base.shift(a, n)


def project(n, idx, values, out_type=float, missing=np.nan):
    x = np.full(n, missing, dtype=out_type)
    x[idx] = values
    return x


def median_amount(amt):
    a = np.full(len(amt), np.nan)
    if len(amt) >= 20:
        blocks = base.windows(amt, 20)
        good = np.isfinite(blocks).all(axis=1) & (blocks > 0).all(axis=1)
        a[19:][good] = np.median(blocks[good], axis=1)
    return a


def usable_age(e, idx):
    # The first eligible board-era row can be the first listed row or a
    # materialized-source boundary; the status is kept alongside observed age.
    left = e["start_row_inclusive"] > 0 and e["board"] != "BJ"
    removed = 0 if left else 5
    return np.maximum(0, np.arange(1,len(idx)+1)-removed), removed, left


def adaptive_tape(b, idx, ordinals, active, removed):
    weekly=AdaptiveWeekly()
    order=np.zeros(len(idx),np.uint16)
    for k in range(removed,len(idx)):
        order[k]=weekly.advance(ordinals[idx[k]],b["c"][k])
    selected=np.flatnonzero(active)
    tape=np.empty(len(selected),dtype=FROZEN_DTYPE)
    for j,k in enumerate(selected):
        if k>=25 and b["pct"][k]>=3.5 and b["vr5"][k]>=1.3:
            peak=np.maximum.accumulate(b["h"][k-25:k-1])
            b["prior25_pit"][k]=np.any(1.-b["l"][k-24:k]/peak>=.15)
        seq=b["c"][max(removed,k-749):k+1]
        ct=b["c"][k]
        score=((seq<ct).sum()+.5*(seq==ct).sum())/len(seq) if np.isfinite(seq).all() else np.nan
        week=int(order[k])
        tape[j]=(idx[k],rank_bucket(score),relation(b["w"][k],b["y"][k]),week,lane_grammar(b,k,week))
    return tape


def execution(q, l, one):
    ret=q["ret"]
    available=np.isfinite(ret)&np.isfinite(l)
    above=available&(ret>=l-.005-1e-12)
    below=available&(ret<=-l+.005+1e-12)
    unknown=one&~available
    buy=q["good"]&~((one&above)|unknown)
    sell=q["good"]&~((one&below)|unknown)
    marginal=one&available&((abs(ret)>=.045-1e-12)&~(above|below))
    return buy,sell,unknown,marginal


def trend(q, y):
    close=q["close"]
    observed=np.isfinite(y)&np.isfinite(close)
    durable=observed&(close>=y)
    known=np.zeros(len(close),bool)
    count=np.zeros(len(close),np.uint8)
    if len(close)>20:
        known[20:]=base.windows(observed,20)[1:].all(axis=1)&np.isfinite(y[:-20])
        count[19:]=base.windows(durable,20).sum(axis=1)
    asc=(y>lag(y,20))
    return np.where(known,1+(asc&(count>=16)),0).astype(np.uint8),count


def symbol(e):
    code,board=e["code"],e["board"]
    blob=src.native.numeric(e)
    r,i,factor,breadth,actions=base.projected_rows(e,blob)
    b,ret,one,amp,amount=base.close_features(r,i,factor,SESSIONS["src"])
    q=base.initialize_daily(b,r,i,ret,one,amp,board)
    tape=base.tactic_tape(b,i,amount,SESSIONS["ordinals"])
    facts=base.facts_for(tape,b,r,i,q,amount)
    n=len(SESSIONS["dates"])
    shape=base.adjusted_shape(b,i,n)
    core=base.golden_rows(code,tape,b,i,amount,shape)
    age,removed,left=usable_age(e,i)
    age_dc=project(n,i,age,np.uint16,0)
    amt=median_amount(q["amt"])
    eligible=(age>=60)&(amt[i]>=(1e7 if board=="BJ" else 5e7))&(board!="A_BOARD_UNRESOLVED")
    # Reuse sealed tape/fact gates without adding a second amount cutoff.
    # This token is observed eligibility only, never a price, amount or rank.
    admitted=np.where(eligible,base.act092.MIN_AMOUNT_SUM,np.nan)
    tape2=adaptive_tape(b,i,SESSIONS["ordinals"],eligible,removed)
    l=limit(board,SESSIONS["dates"])
    l_obs=l[i]
    r_width=(r["high"].astype(float)-r["low"])*factor
    lim_width=lag(r["close"].astype(float)*factor,1)
    scaled=SESSIONS["src"].moving_mean_exact(r_width/(lim_width*l_obs),60)*.1
    if board=="MAIN":
        scaled=amp.copy()
    # Note whether the ST branch, if applicable, could reverse eligibility.
    at5=SESSIONS["src"].moving_mean_exact(r_width/lim_width,60)*2.
    signal_uncertain=np.isfinite(scaled)&(((scaled<.022)&(at5>=.022))|((scaled>=.022)&(scaled<=.065)&(at5>.065)))
    amplitude=project(n,i,scaled)
    alt={**q,"amplitude":amplitude}
    alt_facts=base.facts_for(tape2,b,r,i,alt,admitted)
    alt_core=base.golden_rows(code,tape2,b,i,admitted,shape)
    raw_one=project(n,i,one,bool,False)
    y=project(n,i,b["y"])
    cross=project(n,i,b["w"]<b["y"],bool,False)
    at_low=project(n,i,r["close"]==r["low"],bool,False)
    consecutive=q["close"]/lag(q["close"],1)-1.
    buy,sell,unknown,st_order_uncertain=execution(q,l,raw_one)
    t,count=trend(q,y)
    more=dict(k=code,board=board,breadth=breadth,actions=dict(actions),bits=facts["bits"],
        alt_facts=alt_facts,alt_core=alt_core,alt_amplitude=amplitude,core=core,facts=facts,px=q,
        limited=dict(buy=buy,sell=sell,unknown=unknown,st_order_uncertain=st_order_uncertain),
        age=age_dc,origin_left_censored=left,removed_first=removed,median_amt=amt,
        bear=cross,ret=consecutive,low_sealed=at_low,limit=l,trend=t,trend_days=count,
        st_signal_uncertain=project(n,i,signal_uncertain,bool,False),data_n=len(blob),tape_n=len(tape))
    return more


def rank_liquidity(rows):
    result={c:np.zeros(len(v["median_amt"]),bool) for c,v in rows.items()}
    boards=defaultdict(list)
    for code,value in sorted(rows.items()):
        if value["board"]!="A_BOARD_UNRESOLVED":
            boards[value["board"]].append(code)
    for board,codes in boards.items():
        value=np.stack([rows[c]["median_amt"] for c in codes])
        for t in range(value.shape[1]):
            valid=np.flatnonzero(np.isfinite(value[:,t]))
            n=(3*len(valid)+4)//5
            top=valid[np.argsort(-value[valid,t],kind="stable")[:n]]
            for k in top:
                if value[k,t]>=(1e7 if board=="BJ" else 5e7):
                    result[codes[k]][t]=True
    return result


def collection(entries, dates, daily, workers, *, sample):
    found={}
    actions=Counter()
    counts=0
    states=np.zeros((2,len(dates)),np.int32)
    def consume(v):
        nonlocal counts
        found[v["k"]]=v
        counts+=v["data_n"]
        actions.update(v["actions"])
        states[:]+=np.stack((v["breadth"]>0,v["breadth"]==2))
        if len(found)%500==0:
            print(f"ACT110 verified {len(found)} ranges; {counts} B",flush=True)
    if sample:
        base.init(dates)
        for e in entries:
            consume(symbol(e))
    else:
        with ProcessPoolExecutor(max_workers=workers,mp_context=get_context("spawn"),
                                 initializer=base.init,initargs=(dates,)) as p:
            for v in p.map(symbol,entries,chunksize=4,buffersize=workers*2):
                consume(v)
        src.native.require(len(found)==5256 and counts==164254016 and np.array_equal(states,np.array(
            [[a["breadth"]["known"],a["breadth"]["above"]] for a in daily]).T),"source totals/breadth")
    return found,dict(symbols=len(found),rows=counts//32,bytes=counts,action_events=dict(actions),
                      prohibited_2024_plus_bytes=0,market_data_20261203_bytes_read=0,
                      market_data_20261204_bytes_read=0,native_write_count=0)


def deck(rows, mode, mask):
    prices={}; facts={}; core=[]
    for c,r in rows.items():
        # Capacity/day-shape/temperature are inherited. Q is a shallow
        # projection, so the three book modes share each loaded price array.
        prices[c]={**r["px"],"buy":r["limited"]["buy"],"sell":r["limited"]["sell"]}
        if mode=="original":
            facts[c]=r["facts"]
            core.extend(r["core"])
            continue
        f=r["alt_facts"]
        allowed=mask[c]
        facts[c]={**f,"bits":np.where(allowed,f["bits"],0),
                  **{k:tuple(t for t in f[k] if allowed[t[0]]) for k in ("T10","raw_T03")}}
        prices[c]["amplitude"]=np.where(allowed,r["alt_amplitude"],np.nan)
        core.extend(t for t in r["alt_core"] if allowed[t[0]])
    return prices,facts,core
