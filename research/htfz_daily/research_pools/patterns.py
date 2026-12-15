"""Strict 038 replication, separated from two descriptive observation pools."""
import ast
import io
import json
import math
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from binding import (CASES, DATES, PACK, RECEIPT, ROOT, S, checked, definitions,
                     frozen, quotes, read, save)


def original(day):
    assert day in DATES
    ns = dict(globals(), asof=day)
    source = frozen("screen_method.txt").decode()
    # Historical pins replace the mutable live pointer check.
    a = source.index(" if date=='20261214':")
    b = source.index(" m=json.loads(checked(r['selector']",a)
    source = source[:a] + """ pin=RECEIPT['source'][date]
 assert d['generation_id']==pin['generation_id'] and date<=asof
 assert all(r[k]==pin[k] for k in ('selector_sha256','backtest_sha256'))
""" + source[b:]
    source = source.replace("end='2026-12-14',periods=30", "end=asof,periods=30")
    ns["cols"] = next(z.split("'")[1].split() for z in source.splitlines() if z.startswith("cols="))
    definitions(source, "source volmerge prev10 regime enrich base bscreen".split(), ns)
    return ns


def panel(day, ns):
    a,_,m = ns["source"](DATES[0])
    a = ns["regime"](ns["prev10"](m), ns["volmerge"](a,DATES[0]))
    if day == DATES[1]:
        b,_,m = ns["source"](day)
        a = ns["regime"](a, ns["volmerge"](b,day))
    return a.loc[a.A & a.live & (a.avgamt>=5e7)].copy(),m


def previous_white(manifest, dates, pool):
    frames=[]
    for block in manifest["blocks"]:
        if not any("_to_"+d in block["path"] for d in dates) or not pool.intersection(block["symbols"]):
            continue
        pf = pq.ParquetFile(block["path"])
        assert pf.num_row_groups == 1
        st=pf.metadata.row_group(0).column(pf.schema_arrow.names.index("trade_date")).statistics
        if str(st.min)<"20260101" or str(st.max)>dates[-1]:
            continue
        checked(block["path"],block["sha256"])
        a=pf.read(columns=["trade_date","ts_code","close","zge_white_line"]).to_pandas()
        frames.append(a.loc[a.ts_code.isin(pool)&a.trade_date.isin(dates)])
    if not frames:
        return {}
    s=pd.concat(frames).set_index(["ts_code","trade_date"])
    assert s.index.is_unique
    return s.to_dict("index")


def reference():
    html=checked(ROOT["O"]/"HTFZ_039_000547_FULL_HISTORY_SIGNALS.html",
        "6b3cf7bb7e589413d0e50531e8738e4e22a69b3fcbb9916bdf70cb865f90b552").decode()
    data=json.loads(html.split('<script id="payload" type="application/json">')[1].split("</script>")[0])
    dates=[row[0] for row in data["data"]]
    assert data["anchors"]=="20190103 20190704 20191216 20200701 20251022 20251104 20251114 20251128".split()
    refs={}
    for d in data["anchors"]:
        i=dates.index(d)
        rows=data["data"][i-20:i]
        assert len(rows)==20 and max(r[0] for r in rows)<d
        refs[d]=np.array([r[1:6] for r in rows],float)
    return refs


def corr(a,b):
    x=np.log(a.flatten())
    y=np.log(b.flatten())
    x-=x.mean()
    y-=y.mean()
    n=np.linalg.norm(x)*np.linalg.norm(y)
    return float((x@y)/n) if n>1e-10 else np.nan


def match(g, refs):
    scores=[]
    for date,r in refs.items():
        p=corr(g[:,:4],r[:,:4])
        v=corr(g[:,4],r[:,4])
        if np.isfinite(p+v):
            scores.append((2 if p>=.8 and v>=.5 else int(p>=.8),p,v,date))
    return max(scores,default=(-1,np.nan,np.nan,""))


def repair(r, x, white, dates):
    if not np.isfinite(r.r20+r.W+r.Y):
        return None, "", np.nan,"缺均线或20日收益"
    a=x.tail(20)
    atr=np.maximum.reduce([a.h-a.l,(a.h-a.prev).abs(),(a.l-a.prev).abs()]).mean()
    distance=(r.Y-r.close)/atr if atr>0 else np.nan
    reasons=[]
    if r.r20>=0:
        reasons.append("20日未跌")
    if not r.W<=r.close<r.Y:
        reasons.append("未在白黄之间")
    if distance>1:
        reasons.append("离黄线超1ATR")
    if x.day.tail(30).tolist()!=dates[-30:] or x.breaks.tail(29).any():
        return (False if reasons else None),"",distance,"/".join(reasons+["日线不连续"])
    old=[]
    for row in x.iloc[-6:-1].itertuples():
        h=white.get((row.code,row.day))
        old.append(h["zge_white_line"] if h and abs(h["close"]-row.c)<1e-5 else np.nan)
    unknown=[]
    if not np.isfinite(old[-1]):
        unknown.append("缺昨日白线")
    elif r.W<=old[-1]:
        reasons.append("白线没上拐")
    if not (x.c.iloc[-6:-1].to_numpy()<np.array(old)).any():
        (reasons if np.isfinite(old).all() else unknown).append("前5日未见破白")
    u=x.iloc[-6:-1]
    keys=u[(u.c>u.o)&(u.ret>=4-1e-8)&(2*u.c>=u.h+u.l-1e-8)&(u.h>u.l)]
    key=""
    if keys.empty:
        reasons.append("5日无合格阳线")
    else:
        t=keys.iloc[-1]
        key=t.day
        if x.c.loc[t.name:].min()<t.l:
            reasons.append("失守关键K低点")
        if x.s1.loc[t.name:].any():
            reasons.append("期间S1")
    if not np.isfinite(distance):
        unknown.append("缺ATR")
    return (False if reasons else None if unknown else True),key,distance,"/".join(reasons+unknown)


def b_diagnosis(r, x, why):
    errors=[]
    if r.ydev<0:
        errors.append("低于黄线")
    if not r.r60<50:
        errors.append("60日超限或缺数")
    if not (r.vr5<=.85 or r.vr20<=.75):
        errors.append("量未缩足")
    if r.amplitude_pct>(8 if r.wide else 6):
        errors.append("振幅超限")
    if abs(r.body)>2.5:
        errors.append("实体超限")
    if not x.key.iloc[-6:-1].any():
        errors.append("5日无放量关键K")
    return "/".join(errors+[e for e in why if e!="no_key"])


def run(day, sample=False):
    ns=original(day)
    b,m=panel(day,ns)
    if sample:
        b=b.reindex(CASES)
    dates=sorted(d for d in PACK if d<=day)
    assert dates[-1]==day and len(dates)>=30
    pool=set(b.index)
    white=previous_white(m,dates[-6:-1],pool)
    refs=reference()
    raw=pd.concat([quotes(d,pool).drop(columns="name") for d in dates],ignore_index=True)
    ns["packages"]=lambda universe: raw.loc[raw.code.isin(universe)].itertuples(index=False,name=None)
    stock=ns["enrich"](pool)
    assert set(stock)==pool
    sel,reasons=ns["bscreen"](b,stock)
    rank={c:i+1 for i,c in enumerate(sel.get("code",[]))}
    scores={r.code:r.score for r in sel.itertuples()}
    if day==DATES[1] and not sample:
        original_sel=pd.read_csv(io.BytesIO(frozen("rank_evidence.csv")))
        old=pd.read_csv(io.BytesIO(frozen("HTFZ_LIVE_WATCHLIST_20261215.csv")))
        assert len(sel)==27 and original_sel.code.tolist()==sel.code.tolist()
        assert np.allclose(sel.score,original_sel.score,rtol=1e-11,atol=1e-11)
        assert old["代码"].tolist()==sel.code.head(10).tolist()
    result=[]
    for code,r in b.iterrows():
        x=stock[code]
        assert x.day.iloc[-1]==day and np.isclose(x.c.iloc[-1],r.close,atol=1e-5)
        a=x.tail(20)
        level,p,v,ref=-1,np.nan,np.nan,""
        if a.day.tolist()==dates[-20:] and (a.prev-a.c.shift()).abs().iloc[1:].le(1e-5).all():
            level,p,v,ref=match(a[["o","h","l","c","v"]].to_numpy(float),refs)
        d,key,gap,diag=repair(r,x,white,dates)
        why=reasons.get(code,[])
        valid=np.isfinite(r.r60) and not set(why).intersection(["gap_or_action","panel_check"])
        row=dict(code=code,name=r["name"],B_valid=valid,B=code in rank,B10=rank.get(code,99)<=10,
                 B_rank=rank.get(code),B_score=scores.get(code),C_valid=level>=0,C=level==2,price_only=level==1,
                 D_valid=d is not None,D=d is True,D_key=key,dist=gap,ref=ref,p=p,v=v)
        if code in rank or level>0 or d or code in CASES:
            keybars=x.iloc[-6:-1]
            t0=keybars.loc[keybars.key]
            last=white.get((code,dates[-2]),{})
            row.update(close=r.close,W=r.W,Y=r.Y,oldW=last.get("zge_white_line"),
                r20=r.r20,r60=r.r60,vr5=r.vr5,vr20=r.vr20,amp=r.amplitude_pct,body=r.body,
                risk_S1=bool(x.s1.tail(10).any()),risk_steps=bool(x.ladder.tail(10).any()),
                B_key=t0.day.iloc[-1] if len(t0) else "",B_why=b_diagnosis(r,x,why),D_why=diag)
        result.append(row)
    out=pd.DataFrame(result)
    assert not (out.B & ~out.B_valid).any()
    audit={k:int(out[k].sum()) for k in "B B10 C D price_only B_valid C_valid D_valid".split()}
    audit.update(day=day,pool=len(b),generation=RECEIPT["source"][day],start=dates[0],white=len(white))
    print(audit,flush=True)
    print(out.loc[out.code.isin(CASES),["code","B","C","D","p","v","ref","D_key","B_why","D_why","oldW","W","dist"]].to_string(index=False),flush=True)
    if not sample:
        out.to_csv(ROOT["X"]/f"BCD-{day}.csv",mode="x",index=False)
        save(ROOT["X"]/f"BCD-{day}.json",audit)


if __name__=="__main__":
    run(sys.argv[1],"--sample" in sys.argv)
