"""A-share Hub intake only. One immutable result per day/slot, no trade or pool writes."""
import argparse
import csv
import datetime as dt
import io
import json
import math
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
HUB = Path.home() / "Library/Application Support/com.top200.hub.research"
RT = HUB / "runtime"
sys.path[:0] = [str(HERE), str(RT), str(HUB / "visual-w8r05b/app")]
from w8_morning import FLAGS, check_code, check_flags, desc, dual, emit, parse, require, sha, snapshot
import risk_backup as risk

TZ = ZoneInfo("Asia/Shanghai")
CAL = "097ff7a35e55dc41a8bc205d4da64b91cd4bfc529c40e5459ce67c1871f4c54e"
MODEL = "a3c7d1e66b3674ceda81f70bd5724c30ace6c0a40e29eda931932734b76adaa1"
W7 = "1hFU0Vajdr6VgTScijhpz8NAamV-8LROc"
GAPS = (OSError, ValueError, TypeError, KeyError, IndexError, csv.Error, AttributeError)
SAFE = dict(FLAGS, execution_eligible=False, pit_certified=False)
SLOTS = {"0815":"targets", "0825":"initial", "0832":"final"}


def read(path):
    require(not re.search("hkc|hkconnect|港股通|vault|val12", str(path), re.I), "denied scope")
    return snapshot(path, 9_000_000)[0]


def dates(calendar, arg, today):
    require(sha(calendar)==CAL, "calendar drift")
    axis = parse(calendar)["sessions"]
    require(axis == sorted(set(axis)) and axis[0] <= today <= axis[-1], "calendar coverage")
    if arg is not None:
        require(re.fullmatch("[0-9]{8}",arg), "trade-date YYYYMMDD")
        day = dt.datetime.strptime(arg,"%Y%m%d").date().isoformat()
    else:
        day = max(d for d in axis if d<=today)
    require(day in axis and day<=today and axis.index(day)>0, "invalid trading session")
    return day, axis[axis.index(day)-1]


def htfz(folder, day, prior):
    name = "HTFZ_LIVE_WATCHLIST_"+day.replace("-","")+".csv"
    data = read(folder/name)
    pins = []
    for path in sorted(folder.glob("HTFZ_[0-9][0-9][0-9]_RECEIPT.json"), reverse=True):
        try:
            raw = read(path)
            obj = parse(raw)
            ref = obj["deliverables"][name]
            check_flags(obj)
            require(obj["owner"]=="HTFZ" and obj["RESEARCH_ONLY"] is True and obj["FIT"]==0
                    and desc(data)=={k:ref[k] for k in ("bytes","sha256")}, "watchlist pin")
            pins.append(dict(name=path.name,**desc(raw)))
            break
        except GAPS:
            continue
    require(pins,"missing owner receipt")
    rows=list(csv.DictReader(io.StringIO(data.decode("utf-8-sig")),strict=True))
    names={}
    for row in rows:
        require(row["观察日"]==day and row["信号日"]==prior and row["RESEARCH_ONLY"]=="True"
                and row["FIT"]=="0" and row["orders_sent"]==row["production_allowed"]==
                row["buy_gate_updated"]=="False" and row["名称"].strip(), "watchlist identity")
        names[check_code(row["代码"])]=row["名称"]
    require(0<len(rows)==len(names),"watchlist duplicate")
    return names, dict(payload=desc(data),receipt=pins[0])


def ranked(root, prior):
    binding=read(root/"signed_inputs"/(prior+".v193.json"))
    obj=parse(binding)
    require(obj["date"]==prior and obj["market"]=="A" and type(obj["FIT"]) is int
            and obj["FIT"]==0 and obj["model_sha256"]==MODEL,"193 identity")
    def file(role):
        ref=obj[role]
        path=(root/Path(ref["path"]).expanduser()).resolve()
        require(path.is_relative_to(root) and path.suffix in (".json",".csv"),"193 path")
        data=read(path)
        require(sha(data)==ref["sha256"],"193 digest")
        return data
    bridge=parse(file("bridge"))
    require(bridge["bridge_date"]=="2026-10-15" and bridge["common_domain_candidate_keys_exact"] is True
            and bridge["top5_overlap"]==5 and .999<=float(bridge["spearman"])<=1,"193 bridge")
    rows=csv.DictReader(io.StringIO(file("ranks").decode("utf-8-sig")),strict=True)
    names={}
    for rank,row in zip(range(1,6),rows):
        require(int(row["rank"])==rank and row["signal_date"]==prior and math.isfinite(float(row["score"])),
                "193 rank")
        names[check_code(row["ts_code"])]=row.get("stock_name","")
    require(len(names)==5,"193 top5")
    return names,desc(binding)


def intake(cfg,day,prior):
    pools,refs,issues,names={},{},{},{}
    for role,fn in (("HTFZ",lambda:htfz(Path(cfg["watch"]),day,prior)),
                    ("193",lambda:ranked(Path(cfg["ranking"]),prior))):
        try:
            values,ref=fn()
            pools[role]=list(values)
            refs[role]=ref
            names.update({k:v for k,v in values.items() if v and k not in names})
        except GAPS as e:
            issues[role]=type(e).__name__
    try:
        roles,info=dual(Path(cfg["pools"])/day.replace("-",""),day,prior)
        require(len(roles["B1-60"])==5,"dual count")
        pools["B1-60"]=roles["B1-60"]
        refs["dual"]=info["index"]
        if info["gap"] or len(roles.get("OLD28_R1",[])) not in (0,5):
            issues["OLD28_R1"]="LEG_GAP"
        else:
            pools["OLD28_R1"]=roles["OLD28_R1"]
            refs["regime"]=info["regime"]
    except GAPS as e:
        issues["B1-60"]=issues["OLD28_R1"]=type(e).__name__
    symbols=sorted(set().union(*pools.values()))
    require(symbols,"no verified candidate")
    return dict(pools=pools,refs=refs,issues=issues,rows=[
        dict(code=k[:6],ts_code=k,name=names.get(k,""),market="A",target_trade_date=day,
             sources=[s for s in pools if k in pools[s]]) for k in symbols])


def targets(merged,day,prior):
    rows=merged["rows"]
    return dict(**SAFE,trade_date=day,target_trade_date=day,signal_date=prior,producer="TOP200_HUB",
                schema_version="top200.dot.targets.v1",scope="V5_207_DOT_ANNOUNCEMENT_CHECK_ONLY",
                codes=[r["code"] for r in rows],targets=rows,count=len(rows),target_count=len(rows),
                receipts=merged["refs"],unavailable=merged["issues"])


def distribute(folder,obj):
    import visual
    require(visual.FOLDER==W7,"destination")
    dtkey=obj["trade_date"].replace("-","")
    p=folder/("TOP200_DOT_TARGETS_"+dtkey+".json")
    pin=emit(p,obj)
    cfg=parse(read(visual.ROOT/"config.json"))
    require(visual.identity()==cfg["account_sha256"],"profile")
    page=visual.gws("files","list",dict(q=f"'{W7}' in parents and name = '{p.name}' and trashed=false",
                     pageSize=2,fields="nextPageToken,incompleteSearch,files(id,name,parents,size,sha256Checksum)"))
    require(not page.get("nextPageToken") and not page.get("incompleteSearch"),"incomplete query")
    if page["files"]:
        item,=page["files"]
        require(item["parents"]==[W7] and item["name"]==p.name and item["sha256Checksum"]==pin["sha256"]
                and int(item["size"])==pin["bytes"],"existing targets differ")
        fid=item["id"]
    else:
        fid=visual.upload(p,visual.describe(p))
    require(re.fullmatch(r"[a-zA-Z0-9_-]{15,100}",fid),"target id")
    emit(folder/"published.json",dict(file_id=fid,**pin))
    return fid


def clock(text,day,now):
    stamp=dt.datetime.fromisoformat(text)
    require(stamp.tzinfo and stamp.astimezone(TZ).date().isoformat()==day and stamp<=now,"date or clock")
    return stamp.astimezone(TZ)


def v5_pair(folder,day,slot,now,kind):
    stamp=day.replace("-","")
    stem=("MAC_PRIMARY_TOP200_" if kind=="risk" else "MAC_RESEARCH_ANN_")+stamp+"_"+slot
    base=folder/stamp/slot
    first=read(base/(stem+".receipt.json"))
    ack=parse(first)
    raw=read(base/(stem+".json"))
    data=parse(raw)
    require(read(base/(stem+".receipt.json"))==first,"receipt drift")
    ref,=ack["files"]
    require(ref["file_name"]==stem+".json" and ref["parent"]==W7 and ref["file_id"]
            and all(ref[k]==v for k,v in desc(raw).items()),"V5 pin")
    for obj in (ack,data):
        check_flags(obj)
        require(all(obj.get(k)==v for k,v in SAFE.items() if k!="hk_uploads_count")
                and obj["trade_date"]==day and obj["slot"]==slot and obj["status"]=="PASS","V5 identity")
    when=clock(ack["generated_at"],day,now).strftime("%H%M")
    require(slot<=when<{"0800":"0815","0820":"0824","0825":"0829","0827":"0828","0829":"0833"}[slot],
            "V5 slot")
    if kind=="ann":
        source=read(base/"ann_research.json")
        for obj in (ack,data):
            require(obj["kind"]=="ANN" and obj["original_sha256"]==sha(source)
                    and obj["original_bytes"]==len(source),"ANN original")
        require(ack["schema"]=="w7.research.atomic_receipt.v1" and data["schema"]=="w7.research.summary.v1","ANN receipt")
        data=parse(source)
        check_flags(data)
        require(data["status"]=="OBSERVED" and data["trade_date"]==day and data["slot"]==slot,"ANN date")
    else:
        require(ack["schema"]=="mac.top200.morning.atomic_receipt.v2","risk receipt")
        for obj in (ack,data):
            require(obj["producer"]=="MAC_PRIMARY" and obj["mode"]=="NATURAL_RESEARCH_ONLY"
                    and obj["count"]==len(data["rows"]) and obj["target_sha256"]==data["target_sha256"],"risk owner")
    return data,desc(first)


def risk_rows(data, published, codes, day, now):
    require(data["target_id"]==published["file_id"] and data["target_sha256"]==published["sha256"]
            and [x["code"] for x in data["rows"]]==codes,"risk roster")
    states={}
    for row in data["rows"]:
        require(not row["gaps"] and row["em_rows_checked"]>0,"incomplete risk row")
        flags=set()
        for item in row["events"]:
            require(clock(item["publish_time"],day,now).strftime("%H%M%S")<="083000","late title")
            flags.update(risk.categories(item["title"]))
        for item in row["prior_notices"]:
            stamp=dt.datetime.fromisoformat(item["publish_time"])
            require(stamp.tzinfo and stamp<=now and stamp.astimezone(TZ).date().isoformat()<day,"prior clock")
            flags.update(risk.categories(item["title"]))
        windows=[w for plan in row["original_plans"] for w in plan["windows"] if w["start"]<=day<=w["end"]]
        states[row["code"]]=dict(flags=sorted(flags),windows=windows,state="VETO" if flags else
                                    "WATCH" if windows else "NO_TITLE_HIT",source="V5_VERIFIED")
    return states


def validate_targets(signed,merged,day):
    require(signed["trade_date"]==signed["target_trade_date"]==day and signed["producer"]=="TOP200_HUB"
            and signed["targets"]==merged["rows"] and signed["receipts"]==merged["refs"]
            and signed["codes"]==[x["code"] for x in merged["rows"]],"roster changed")


def combine(v5,folder,merged,day,now):
    codes=[x["code"] for x in merged["rows"]]
    states={c:dict(state="UNKNOWN",flags=[],windows=[],source="NO_VERIFIED_RISK_ROW") for c in codes}
    refs={}
    errors={}
    for slot in ("0829","0825"):
        try:
            obj,ref=v5_pair(v5,day,slot,now,"risk")
            published=parse(read(folder/"targets/published.json"))
            file=folder/"targets"/("TOP200_DOT_TARGETS_"+day.replace("-","")+".json")
            payload=read(file)
            require(all(published[k]==v for k,v in desc(payload).items()),"target pin")
            signed=parse(payload)
            validate_targets(signed,merged,day)
            accepted=risk_rows(obj,published,signed["codes"],day,now)
            states.update({k:v for k,v in accepted.items() if k in states})
            refs["risk"]=dict(slot=slot,**ref)
            break
        except GAPS as e:
            errors[slot]=type(e).__name__
    for slot in ("0827","0820","0800"):
        try:
            obj,ref=v5_pair(v5,day,slot,now,"ann")
            hits=[]
            for row in obj["rows"]:
                if not row["available_0830"]:
                    continue
                seen=clock(row["observed_at"],day,now)
                stamp=dt.datetime.fromisoformat(row["display_at"])
                require(stamp.tzinfo and stamp<=seen and seen.strftime("%H%M%S")<="083000","late announcement")
                for c in set(row["codes"]) & states.keys():
                    hits.append((c,risk.categories(row["title"])))
            for c,flags in hits:
                if flags:
                    state=states[c]
                    state.update(state="VETO",flags=sorted(set(state["flags"]+flags)),source="V5_ANN")
            refs["ann"]=dict(slot=slot,**ref)
            break
        except GAPS as e:
            errors[slot]=type(e).__name__
    return dict(day=day,rows=states,sources=refs,unavailable=errors)


def fallback(result,merged,day):
    # Positive evidence only. An incomplete V5 file cannot be turned into a clean decision.
    missing={x["code"]:x["name"] for x in merged["rows"] if
             result["rows"][x["code"]]["state"]=="UNKNOWN" and not x["ts_code"].endswith(".BJ")}
    if not missing:
        return
    try:
        registry=risk.registry(missing,allow_code_only=True)
        result["unmatched_issuers"]=sorted(set(missing)-registry["issuers"].keys())
        missing=registry["issuers"]
        result["registry"]=registry["source"]
        for n in range(0,len(missing),14):
            chunk={c:registry["issuers"][c] for c in list(missing)[n:n+14]}
            scan=risk.screen(chunk,day)
            for code,row in scan["rows"].items():
                state=result["rows"][code]
                state["backup"]=row
                state["registry_name"]=chunk[code]["name"]
                if row["state"] in ("VETO","WATCH"):
                    state.update(state=row["state"],flags=row["flags"],source="PUBLIC_TITLE_BACKUP")
    except (risk.requests.RequestException,*GAPS) as e:
        result["unavailable"]["public_titles"]=type(e).__name__


def execute(cfg,day,prior,mode,now):
    root=Path(cfg["output"])/day
    folder=root/mode
    if mode!="ready":
        require(day==now.date().isoformat() and SLOTS.get(now.strftime("%H%M"))==mode,"outside slot")
        if folder.exists():
            outcome=parse(read(folder/"outcome.json"))
            require(outcome["trade_date"]==day and outcome["slot"]==mode,"previous claim")
            if mode=="targets":
                marker=parse(read(folder/"published.json"))
                file=folder/("TOP200_DOT_TARGETS_"+day.replace("-","")+".json")
                require(marker["file_id"]==outcome["id"] and marker["sha256"]==sha(read(file)),"target drift")
            else:
                require(outcome["sha256"]==sha(read(folder/"risk_screen.json")),"screen drift")
            return dict(status="NOOP",reason="ALREADY_CLAIMED",previous=outcome["status"])
    merged=intake(cfg,day,prior)
    obj=targets(merged,day,prior)
    if mode=="ready":
        return dict(**SAFE,trade_date=day,prior=prior,status="READY_TO_SCREEN",**merged,
                    count=obj["count"],v5="WAITING_NATURAL_SLOT",screen_executed=False)
    folder.mkdir(mode=0o700,exist_ok=False,parents=True)
    emit(folder/"research_seed.json",dict(**SAFE,trade_date=day,prior=prior,**merged))
    seed=sha(read(folder/"research_seed.json"))
    if mode=="targets":
        fid=distribute(folder,obj)
        outcome=dict(status="TARGETS_WRITTEN",id=fid)
    else:
        result=combine(Path(cfg["v5"]),root,merged,day,now)
        if mode=="initial":
            fallback(result,merged,day)
        unresolved=[k for k,v in result["rows"].items() if v["state"]=="UNKNOWN"]
        status="PARTIAL" if unresolved or merged["issues"] or "risk" not in result["sources"] else "VERIFIED"
        finished=dt.datetime.now(TZ)
        if finished.strftime("%Y%m%d%H%M")!=now.strftime("%Y%m%d%H%M"):
            emit(folder/"late.json",dict(**SAFE,trade_date=day,status="LATE",screen=result,
                 completed_at=finished.isoformat()))
            raise ValueError("screen missed cutoff")
        doc=dict(**SAFE,trade_date=day,observed=now.isoformat(),completed_at=finished.isoformat(),
                 seed=seed,screen=result,status=status)
        pin=emit(folder/"risk_screen.json",doc)
        emit(folder/"risk_screen.receipt.json",dict(**SAFE,trade_date=day,**pin))
        require(desc(read(folder/"risk_screen.json"))==pin,"screen digest")
        outcome=dict(status=status,unresolved=unresolved,**pin)
    outcome.update(**SAFE,trade_date=day,count=obj["count"],slot=mode,issues=merged["issues"])
    emit(folder/"outcome.json",outcome)
    return outcome


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--trade-date")
    parser.add_argument("--scheduled",action="store_true")
    args=parser.parse_args()
    now=dt.datetime.now(TZ)
    today=now.date().isoformat()
    day,prior=dates(read(RT/"dualcore_hub_calendar_2026.json"),args.trade_date,today)
    cfg=parse(read(HERE/"paths.json"))
    if args.scheduled:
        mode=SLOTS.get(now.strftime("%H%M"))
        if not mode or day!=today:
            return dict(status="NOOP",reason="NOT_DUE")
    else:
        mode="ready"
    return execute(cfg,day,prior,mode,now)


if __name__=="__main__":
    os.umask(0o077)
    try:
        outcome=main()
        print(json.dumps(outcome,ensure_ascii=False))
        sys.exit(2 if outcome["status"]=="PARTIAL" else 0)
    except Exception as exc:
        print(json.dumps(dict(status="FAILED",error=type(exc).__name__)),file=sys.stderr)
        sys.exit(1)
