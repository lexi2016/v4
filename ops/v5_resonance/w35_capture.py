"""W8-R07A adapter: keep only completed bars and headers known at the cutoff."""
import csv
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from math import isfinite
from global_resonance import BJT, GAP, STRONG, overseas, label_catalyst, require, stamp, sector_map

PINS = {"fetch_market_data.py":"387fbf93565a9cd7098f63f81ac418420b116f5f080e11543b4e1c070a0f4bc0",
        "config.py":"1de0fe15f0b914ec4da4b58944d465be32f0c94b44b498542d5faf25d7d627dd",
        "catalyst_classifier.py":"d60366d0e4f252ffcd0bc9bff6812a30c986618b405a43001a2e95b3075ad390",
        "resonance_engine.py":"f7ad620028f96c0b52759b49d62d92dfb9ca4ed44c74f419d889cda733c827d4"}
TDX_SHA = "bbde8f6befdf293b9446a0eb8570f5b7b53532804760e7b09180995d25629983"

def sig(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def now():
    return datetime.now(BJT)

def frozen(src):
    for f,sha in PINS.items():
        require(sig(src/f)==sha,"W8 source changed: "+f)
    sys.path.insert(0,str(src))
    import config
    require(Path(config.__file__).resolve()==(src/"config.py").resolve() and len(config.INDUSTRIES)==11,"wrong config")
    return config.INDUSTRIES

def mappings(tdx, baskets, codes):
    require(sig(tdx)==TDX_SHA,"TDX snapshot mismatch")
    selected=set(codes).union(s.replace(".SS",".SH") for b in baskets.values() for s in b["a_stocks"])
    with tdx.open(encoding="utf-8-sig") as f:
        kinds={r["ts_code"]:r["sector_name"] for r in csv.DictReader(f) if r["ts_code"] in selected and r["status"] in {"LEVEL3","LEVEL2_DIRECT"}}
    return sector_map(baskets,kinds,codes)

def read_pair(rows, market, cut, retrieved):
    day=cut.date()
    prior=(day-timedelta(days=1)).isoformat()
    today=day.isoformat()
    if market=="us":
        bars={r["date_bjt"]:r for r in rows if r["ts"]+23400<=min(cut.replace(hour=8,minute=0),retrieved).timestamp()}
        prev=bars[(day-timedelta(days=2)).isoformat()]
        last=bars[prior]
        field="adjclose"
    elif market=="a":
        bars={r["time_bjt"]:r for r in rows if r["date_bjt"]==today and r["ts"]+300<=cut.timestamp()}
        first,last=bars["09:30:00"],bars["11:25:00"]
        return ratio(last["close"],first["open"],first["dt_bjt"],last["dt_bjt"])
    else:
        prev=[r for r in rows if r["date_bjt"]==prior and r["time_bjt"]=="14:25:00"][-1]
        last=[r for r in rows if r["date_bjt"]==today and r["time_bjt"] in ("08:15:00","08:20:00")
              and r["ts"]+300<=min(cut,retrieved).timestamp()][-1]
        field="close"
    return ratio(last[field],prev[field],prev["dt_bjt"],last["dt_bjt"])

def ratio(close, base, first, last):
    require(all(isfinite(x) and x>0 for x in (close,base)),"invalid price")
    return dict(value=close/base-1,base=base,price=close,start_bar=first,end_bar=last)

def sample(reader, market, ticker, cut):
    if market=="tw" and cut.hour<9:
        return {"gap":"NOT_OPEN_0900_BJT"}
    if market!="a" and now()>cut:
        return {"gap":"CUTOFF_PASSED"}
    interval="1d" if market=="us" else "5m"
    df,info=reader(ticker,"5d",interval,retries=1)
    t=now()
    entry={"observed":t.isoformat(),"interval":interval}
    if df is None or df.empty or (market!="a" and t>cut):
        return dict(entry,gap=info.get("status","NO_DATA") if t<=cut or market=="a" else "TOO_LATE")
    try:
        return dict(entry,**read_pair(df.to_dict("records"),market,cut,t))
    except (KeyError,IndexError,ValueError,TypeError) as exc:
        return dict(entry,gap="MISSING_REQUIRED_BAR:"+str(exc)[:60])

def media_keywords(rules):
    """W8 uses media sentiment as its fallback class, with no keyword rule."""
    return rules.get("MEDIA_SENTIMENT_SPILLOVER", ())

def capture(src,cut,folder,midday):
    baskets=frozen(src)
    import fetch_market_data as fm
    import catalyst_classifier as cc
    require(all(Path(m.__file__).resolve().parent==src.resolve() for m in (cc,fm)),"wrong W8 module")
    require(cut.date()==now().date() and
            ((midday and cut.hour==11 and cut.minute==30 and now()>=cut) or
             (not midday and cut.hour==8 and cut.minute==25 and now().hour==8 and now()<=cut)), "slot unavailable")
    folder.mkdir(parents=True,exist_ok=True)
    cc.NEWS_CACHE_DIR=folder/"headlines"
    result,quotes,stories={},{},{}
    if not midday:
        for sector in baskets:
            if now()>cut:
                break
            rss=cc.fetch_google_news_rss(sector,cut.date().isoformat())
            seen=now()
            stories[sector]=[i for i in rss.get("items",[]) if
                cut.replace(hour=14,minute=0)-timedelta(days=1)<=datetime.strptime(i["pub_bjt"],"%Y-%m-%d %H:%M:%S").replace(tzinfo=BJT)<=seen<=cut]
        for b in baskets.values():
            for t in b["us"]:
                if t not in quotes:
                    quotes[t]=sample(fm._yahoo_fetch,"us",t,cut)
        time.sleep(max(0,(cut-timedelta(minutes=5)-now()).total_seconds()))
    for sector,b in baskets.items():
        means,coverage={},{}
        markets=("a",) if midday else ("us","jp","kr","tw")
        required=[]
        for m in markets:
            tickers=b["a_stocks" if m=="a" else m]
            if not tickers:
                continue
            required.append(m)
            for t in tickers:
                if t not in quotes:
                    quotes[t]=sample(fm._yahoo_fetch,m,t,cut)
            vals=[quotes[t]["value"] for t in tickers if "value" in quotes[t]]
            means[m]=mean(vals) if vals else None
            coverage[m]=[len(vals),len(tickers)]
        entry={"coverage":coverage,"markets":means,"cutoff":cut.isoformat()}
        if midday:
            entry["am_drift"]=means["a"]
        else:
            entry["tag"]=overseas(means,required)
        result[sector]=entry
    if not midday:
        strong=sum(r["tag"]==STRONG for r in result.values())
        for k,e in result.items():
            items=stories.get(k,[])
            cat=cc.classify_event_catalyst(k,cut.date().isoformat(),
                   {"items":items,"kept_pit_count":len(items),"status":"OK" if items else GAP},{},strong)
            e.update(catalyst=label_catalyst(cat,items,media_keywords(cc.CATALYST_RULES)),
                     news=cat,observed=now().isoformat())
    payload=dict(captured=now().isoformat(),cutoff=cut.isoformat(),source_pins=PINS,quotes=quotes,sectors=result,stories=stories)
    with (folder/"snapshot.json").open("x") as f:
        json.dump(payload,f,ensure_ascii=False,indent=2,allow_nan=False)
    with (folder/"receipt.json").open("x") as receipt:
        json.dump(dict(sha256=sig(folder/"snapshot.json"),cutoff=cut.isoformat(),source_pins=PINS),receipt)
    print(payload["captured"],len(quotes),sum("value" in q for q in quotes.values()))

def check_snapshot(path, cut, baskets, midday=False):
    receipt=json.loads(path.with_name("receipt.json").read_bytes())
    content=path.read_bytes()
    require(receipt["sha256"]==hashlib.sha256(content).hexdigest() and receipt["source_pins"]==PINS
            and stamp(receipt["cutoff"])==cut, "snapshot receipt mismatch")
    data=json.loads(content)
    require(data["source_pins"]==PINS and stamp(data["cutoff"])==cut and set(data["sectors"])==set(baskets),"wrong feed")
    captured=stamp(data["captured"])
    require(captured.date()==cut.date() and captured<=now() and
            (captured>=cut if midday else cut.replace(minute=0)<=captured<=cut),"wrong capture time")
    for key, cfg in baskets.items():
        entry=data["sectors"][key]
        means={}
        for m in (["a"] if midday else ["us","jp","kr","tw"]):
            symbols=cfg["a_stocks" if midday else m]
            if not symbols:
                continue
            values=[]
            for t in symbols:
                q=data["quotes"][t]
                if "gap" in q:
                    require("value" not in q,"ambiguous quote")
                    continue
                observed=stamp(q["observed"])
                require(m!="tw" and observed<=captured and observed.date()==cut.date(),"late quote")
                start,end=(datetime.strptime(q[k],"%Y-%m-%d %H:%M:%S").replace(tzinfo=BJT)
                           for k in ("start_bar","end_bar"))
                if m=="a":
                    require(start==cut.replace(hour=9,minute=30) and end==cut-timedelta(minutes=5)
                            and observed>=cut,"AM endpoint")
                elif m=="us":
                    require(start.date()==cut.date()-timedelta(days=2) and end.date()==cut.date()-timedelta(days=1)
                            and end+timedelta(seconds=23400)<=min(observed,cut.replace(minute=0)),"US endpoint")
                else:
                    require(start==cut.replace(hour=14,minute=25)-timedelta(days=1) and
                            end in (cut-timedelta(minutes=5),cut-timedelta(minutes=10)) and end+timedelta(minutes=5)<=observed,"Asia endpoint")
                value=ratio(q["price"],q["base"],start,end)["value"]
                require(value==q["value"],"return drift")
                values.append(value)
            means[m]=mean(values) if values else None
            require(entry["coverage"][m]==[len(values),len(symbols)],"bad coverage")
        require(entry["markets"]==means and stamp(entry["cutoff"])==cut,"bad mean")
        if midday:
            require(entry["am_drift"]==means["a"],"am drift mismatch")
        else:
            require(entry["tag"]==overseas(means,list(means)),"overseas tag mismatch")
    if not midday:
        import catalyst_classifier as cc
        strong=sum(e["tag"]==STRONG for e in data["sectors"].values())
        for key,e in data["sectors"].items():
            items=data["stories"].get(key,[])
            for i in items:
                pub=datetime.strptime(i["pub_bjt"],"%Y-%m-%d %H:%M:%S").replace(tzinfo=BJT)
                require(cut.replace(hour=14,minute=0)-timedelta(days=1)<=pub<=captured,"news outside window")
            cat=cc.classify_event_catalyst(key,cut.date().isoformat(),
                {"items":items,"kept_pit_count":len(items),"status":"OK" if items else GAP},{},strong)
            require(e["news"]==cat and e["catalyst"]==label_catalyst(cat,items,media_keywords(cc.CATALYST_RULES)),
                    "wrong catalyst")
    return data

if __name__=="__main__":
    import argparse
    ap=argparse.ArgumentParser()
    ap.add_argument("source",type=Path)
    ap.add_argument("cutoff",type=stamp)
    ap.add_argument("out",type=Path)
    ap.add_argument("--midday",action="store_true")
    args=ap.parse_args()
    try:
        capture(args.source,args.cutoff,args.out,args.midday)
    except Exception as error:
        print(json.dumps(dict(stage="capture",status="FAIL",reason=str(error)[:200])),file=sys.stderr)
        raise
