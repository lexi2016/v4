"""One authorized research screenshot slot. Never invokes a business job."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import pwd
import stat
import signal
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from http.client import HTTPConnection

TZ = ZoneInfo("Asia/Shanghai")
BASE = Path(__file__).resolve().parent
HUB = Path.home() / "Library/Application Support/com.top200.hub.research"
ROOT = HUB / "visual-w8r05b"
CLI = Path.home() / ".local/bin/gws-mac35-0.22.5"
FOLDER = "1hFU0Vajdr6VgTScijhpz8NAamV-8LROc"
RELEASE = "9d04a7edf764"
FLAGS = dict(RESEARCH_ONLY=True, FIT=0, orders_sent=False, buy_gate_updated=False,
             production_allowed=False, hk_uploads_count=0, market="A", port_8873_accesses=0)
SLOTS = {
    "0836": (4, "盘前预选与排雷", ["pool"]),
    "0846": (5, "双 TXT 禁发与留痕", ["board"]),
    "0932": (5, "竞价过滤与早盘结果", ["board"]),
    "1136": (0, "午盘同分钟量比与行业轮动", ["board"]),
    "1525": (0, "收盘对账与漏选分桶", ["buckets", "board"]),
    "1805": (0, "盘后归因、航天对账与次日名单", ["board", "pool"]),
}

def need(ok, reason):
    if not ok:
        raise ValueError(reason)

def now():
    return datetime.now(TZ)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def describe(path):
    raw = path.read_bytes()
    need(0 < len(raw) <= 9_000_000, "FILE_SIZE")
    return dict(name=path.name, bytes=len(raw), sha256=sha(raw))

def save(path, data):
    raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)+"\n").encode()
    need(len(raw) <= 9_000_000, "JSON_SIZE")
    part = path.with_name(path.name+".part")
    with part.open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.link(part, path)
    part.unlink()

def clock_gate(stamp, slot, cal):
    if stamp.year != cal["year"]:
        return "CALENDAR_UNKNOWN"
    if stamp.weekday() >= 5 or stamp.strftime("%Y%m%d") in cal["known_non_trading_dates"]:
        return "CLOSED"
    return "DUE" if stamp.strftime("%H%M") == slot else "OUTSIDE"

def release():
    conn = HTTPConnection("127.0.0.1", 18874, timeout=4)
    try:
        conn.request("GET", "/api/v4/runtime-graph/frontend-build")
        r = conn.getresponse()
        obj = json.loads(r.read(8192))
        need(r.status == 200 and obj["status"] == "VERIFIED" and obj["api_release_id"] == RELEASE,
             "RELEASE_MISMATCH")
        return {k:obj[k] for k in ("api_release_id","bundle_sha256","api_manifest_sha256")}
    finally:
        conn.close()

def read_local(path):
    need(path.resolve() == path and path.is_file() and path.stat().st_size <= 2_000_000, "BAD_SOURCE")
    return path.read_bytes()


TABLES = ("01_selection_top200", "02_sector_rotation", "03_catalyst_notice",
          "04_backup_anomalies", "05_mistakes_pending")

def close_review(day):
    """Validate a separate late review. It cannot change a natural close or release a gate."""
    root = HUB / "review-w8r04" / "days" / day
    marker = root / "receipt.json"
    if not marker.exists():
        return None
    proof = json.loads(read_local(marker))
    if "late_review" not in proof:
        return None

    def bound(path, pin):
        raw = read_local(path)
        need(len(raw) == pin["bytes"] and sha(raw) == pin["sha256"], "REVIEW_DIGEST")
        obj = json.loads(raw)
        need(obj["trade_date"] == day and obj["market"] == "A"
             and obj["RESEARCH_ONLY"] is True and obj["orders_sent"] is False
             and obj["production_allowed"] is False and obj["buy_gate_updated"] is False
             and obj["FIT"] == 0 and obj["NO_CUTOVER_POLICY"] == "ACTIVE", "REVIEW_SCOPE")
        return obj

    need(proof["trade_date"] == day and proof["market"] == "A" and proof["natural"] is False
         and set(proof["outputs"]) == set(TABLES), "REVIEW_TABLES")
    for name in TABLES:
        table = bound(root / (name + ".json"), proof["outputs"][name])
        need(table["table"] == name, "REVIEW_NAME")
    pin = proof["late_review"]
    review = bound(root / "close_review.json", pin)
    stamp = datetime.fromisoformat(review["as_of"])
    need(stamp.date().isoformat() == day and stamp.utcoffset() == now().utcoffset()
         and stamp <= now() and review["natural"] is False
         and review["execution_eligible"] is False and review["tables"] == proof["outputs"],
         "REVIEW_CLOCK_OR_TABLES")
    d = day.replace("-", "")
    source = bound(HUB / "v5-209/archive" / d / "1730" /
                   ("MAC_POSTMARKET_MOVERS_DRIVERS_" + d + ".json"), review["source"])
    ranks = {r["code"]:r["rank"] for r in source["rows"] if "TOP200" in r["pools"]}
    actual = review["rows"]
    need(source["slot"] == "1730" and source["count"] == len(source["rows"])
         and sorted(ranks.values()) == list(range(1,201)) and len(actual) == 200
         and {r["code"]:r["rank"] for r in actual} == ranks, "REVIEW_ROSTER")
    return dict(name="close_review.json", sha256=pin["sha256"], bytes=pin["bytes"],
                status="LATE_RESEARCH_ONLY", source_status=source["status"], count=source["count"])

def evidence(slot, day, dry):
    """Show source states, not interpretations of missing data or formal authorization."""
    d = day.replace("-", "")
    lane = HUB / "one-shot" / (d+"-w8r01")
    fixed = {
        "0836":[("盘前备用排雷", HUB/"v5-209/archive"/d/"082930/result.json"),
                ("研究锁池", lane/"lock/research_lock.json")],
        "0846":[("Hub 禁发审计", lane/"0845_NO_PUBLISH_AUDIT_RECEIPT.json")],
        "0932":[("竞价与自动出件", lane/"092630.receipt.json")],
        "1136":[],
        "1525":[("五表回执", HUB/"review-w8r04/days"/day/"receipt.json"),
                ("观察账回执", HUB/"research-ledger-w8r02/days"/day/"closed.receipt.json")],
        "1805":[("异动主抓", HUB/"v5-209/archive"/d/"1630/result.json"),
                ("公告补全", HUB/"v5-209/archive"/d/"1730/result.json")],
    }
    rows, sources = [], []
    for label,path in fixed[slot]:
        # Dry mode cannot touch any same-day natural output.
        if dry:
            rows.append([label, "仅验截图流程，未读自然产物"])
            continue
        try:
            raw = read_local(path)
            obj = json.loads(raw)
            need(obj.get("trade_date",obj.get("day")) == day, "WRONG_DAY")
            status = obj.get("status","UNKNOWN")
            need(isinstance(status,str) and re.fullmatch("[A-Z0-9_]{1,60}",status), "BAD_STATE")
            if slot=="0846":
                need(read_local(path.with_suffix(".sha256")).decode().strip()==sha(raw) and
                     status=="FAIL_CLOSED_NO_PUBLISH" and obj["scope"]=="HUB_RESEARCH_EGRESS_ONLY"
                     and obj["published"] is False and obj["merge_invocations"]==obj["formal_txt_uploaded"]==0
                     and obj["checked_at_bjt"].startswith(day+"T08:45:") and obj["late_files_cannot_reopen"] is True,
                     "GATE_UNVERIFIED")
            rows.append([label, "本地记录 "+status+"  ·  SHA-256 "+sha(raw)[:16]])
            sources.append(dict(name=path.name,bytes=len(raw),sha256=sha(raw),reported_status=status))
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            rows.append([label,"缺件或身份校验未通过，不能确认"])
    if slot=="0846":
        rows.append(["正式双 TXT 签发端", "Hub 留痕仅覆盖研究出口，外部签发须另核，禁止据此放行"])
    if slot=="1805":
        rows.append(["HTFZ 对账及四池次日冻结", "以各线次日名单与原子回执为准，本页不代签"])
    try:
        if dry:
            raise ValueError("DRY")
        root=HUB/"outputs"/day/"readonly"
        raw=read_local(root/"hub_18874_readonly_view.json")
        proof=json.loads(read_local(root/"hub_18874_readonly_view.receipt.json"))
        obj=json.loads(raw)
        need(proof["trade_date"]==obj["trade_date"]==day and proof["sha256"]==sha(raw)
             and proof["bytes"]==len(raw) and proof["as_of"]==obj["as_of"],"UNBOUND")
        stamp=datetime.fromisoformat(proof["as_of"])
        need(stamp.date().isoformat()==day and stamp.utcoffset()==now().utcoffset() and stamp<=now(),"CLOCK")
        key={"0836":"lock","0846":"lock","0932":"read","1136":"sop4_midday",
             "1525":"sop5_close","1805":"close"}[slot]
        light=next(x for x in obj["daily_health_lights"] if x["node"]==key)
        status=light["business_status"]
        need(status in ("SUCCESS","FAIL_CLOSED","DATA_MISSING","NOT_RUN","WAITING_INPUT"),"STATUS")
        rows.append([key+"  ·  Hub 只读视图",status+"  ·  视图时刻 "+stamp.strftime("%H:%M:%S")])
        sources.append(dict(name="hub_18874_readonly_view.json",sha256=sha(raw),bytes=len(raw),node=key,status=status))
    except (OSError,ValueError,KeyError,TypeError,StopIteration):
        rows.append(["Hub 当日视图","演练未读业务文件" if dry else "当日节点未验签，不能确认"])
    if slot == "1805" and not dry:
        try:
            extra = close_review(day)
            if extra:
                sources.append(extra)
                rows.append(["盘后补跑 · 仅研究",
                             f"五表已核 · 200 股归因 · 异动 {extra['count']} 条 · 原门禁不变"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            rows.append(["盘后补跑", "补件未通过校验，不改变原门禁"])
    return rows,sources

def cache_binding(conf):
    # Single private OAuth cache per visual installation. No secret bytes are copied.
    cache=ROOT/"gws-cache"
    cache.mkdir(mode=0o700,exist_ok=True)
    st=cache.lstat()
    need(cache.resolve()==cache and stat.S_ISDIR(st.st_mode) and st.st_uid==os.getuid()
         and not st.st_mode&0o077,"GWS_CACHE")
    link=cache/"credentials.enc"
    if not link.is_symlink():
        link.symlink_to(conf/link.name)
    need(link.is_symlink() and link.resolve()==conf/link.name,"GWS_BINDING")
    for name in ("token_cache.json","sa_token_cache.json"):
        item=cache/name
        if os.path.lexists(item):
            t=item.lstat()
            need(stat.S_ISREG(t.st_mode) and t.st_uid==os.getuid() and t.st_nlink==1
                 and not t.st_mode&0o077,"GWS_CACHE_FILE")
    return cache

def gws_command():
    # MAC35B: gws 0.22.5 may unlink the live store on keyring lookup failure.
    account=pwd.getpwuid(os.getuid())
    home=Path(account.pw_dir)
    conf=home/".config/gws"
    need(os.geteuid()==os.getuid() and Path.home()==home and conf.resolve()==conf,"GWS_HOME")
    for path in (conf,conf/"credentials.enc"):
        st=path.lstat()
        regular=stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size>0
        need(st.st_uid==os.getuid() and not st.st_mode&0o077 and
             (stat.S_ISDIR(st.st_mode) if path==conf else regular),"GWS_STORE")
    need(CLI.resolve()==CLI and CLI.stat().st_uid==os.getuid() and not CLI.stat().st_mode&0o022
         and sha(CLI.read_bytes())=="0f27b8b0815bf09cdf95da48d3c604f05ceb8f16bf5c9f0ba355b1f957cdd47e",
         "GWS_BINARY")
    deny=" ".join("(literal "+json.dumps(str(conf/name))+")" for name in
                  ("credentials.enc","token_cache.json","sa_token_cache.json"))
    profile="(version 1) (allow default) (deny file-write-unlink "+deny+")"
    cache=cache_binding(conf)
    profile+=' (deny file-write* (subpath '+json.dumps(str(conf))+') (literal '+json.dumps(str(cache/"credentials.enc"))+'))'
    env=dict(HOME=str(home),USER=account.pw_name,LOGNAME=account.pw_name,
             PATH="/usr/bin:/bin:/usr/sbin:/sbin",GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND="keyring",
             GOOGLE_WORKSPACE_CLI_CONFIG_DIR=str(cache))
    return ["/usr/bin/sandbox-exec","-p",profile,str(CLI)],env

def gws(resource, op, params, args=(), cwd=None):
    cmd,env=gws_command()
    r=subprocess.run([*cmd,"drive",resource,op,"--params",json.dumps(params),*args],cwd=cwd,
                     env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=18)
    need(r.returncode==0,"GWS_"+op.upper()+"_FAILED")
    return json.loads(r.stdout)

def identity():
    email=gws("about","get",{"fields":"user(emailAddress)"})["user"]["emailAddress"]
    return sha(email.strip().lower().encode())

def drive_id(path):
    r=subprocess.run(["/usr/bin/xattr","-p","com.google.drivefs.item-id#S",str(path)],
                     capture_output=True,timeout=4)
    return r.stdout.decode().strip() if not r.returncode else ""

def desktop(config):
    homes=[p for p in (Path.home()/"Library/CloudStorage").glob("GoogleDrive-*")
           if sha(p.name.split("-",1)[1].strip().lower().encode())==config["account_sha256"]]
    need(len(homes)==1,"DRIVE_PROFILE")
    hub=homes[0]/"我的云端硬盘"/"QUANT_SHARED_HUB"
    dest=hub/"TOP200_MULTILINE_COLLECTION_20261210"/"01_ACTIVE_W7"
    need(dest.is_dir() and dest.resolve()==dest and drive_id(hub)=="13gJTshej9xD_HtDFRohpmLZlK_AHcDqU"
         and drive_id(dest)==FOLDER,"DRIVE_DESTINATION")
    return dest

RECOVERY_SLOTS={"0846","1136","1525"}

STAGING_ID="11zYu7oH7hXyBgXz9tSR4jEk4lTVE40We"

def staging_for(dest):
    stage=dest.parent/"03_ISOLATED_STAGING"
    need(stage.resolve()==stage and drive_id(stage)==STAGING_ID and
         stage.stat().st_dev==dest.stat().st_dev,"BAD_STAGING")
    return stage

def promote(source,dest,item):
    # Darwin RENAME_EXCL prevents replacing a concurrent writer, even after preflight.
    import ctypes
    need(drive_id(dest.parent)==FOLDER and drive_id(source)==item,"MOVE_ID_DRIFT")
    rename=ctypes.CDLL(None,use_errno=True).renamex_np
    rename.argtypes=[ctypes.c_char_p,ctypes.c_char_p,ctypes.c_uint]
    if rename(os.fsencode(source),os.fsencode(dest),4)!=0:
        raise OSError(ctypes.get_errno(),"PROMOTION_FAILED")
    need(drive_id(dest)==item,"PROMOTION_UNCERTAIN")

def resolve_timeout(path,pin,target,cfg):
    need(target.parent.name=="03_ISOLATED_STAGING" and drive_id(target.parent)==STAGING_ID,
         "BAD_STAGING")
    need(identity()==cfg["account_sha256"],"WRONG_ACCOUNT")
    need(re.fullmatch(r"[A-Za-z0-9_.-]+",path.name),"BAD_NAME")
    query=f"'{FOLDER}' in parents and trashed=false and name = '{path.name}'"
    for pause in (0,4):
        if pause:
            time.sleep(pause)
        page=gws("files","list",dict(q=query,pageSize=2,
                 fields="nextPageToken,incompleteSearch,files(id,name,parents,size,sha256Checksum)"))
        files=page["files"]
        need(not page.get("incompleteSearch") and not page.get("nextPageToken") and len(files)<=1,
             "REMOTE_COLLISION")
        need(describe(path)==pin and not target.is_symlink() and describe(target)==pin,"DRIFT")
        if files:
            item=files[0]
            need(item["name"]==path.name and item["parents"]==[FOLDER]
                 and item.get("sha256Checksum")==pin["sha256"] and int(item["size"])==pin["bytes"]
                 and re.fullmatch(r"[A-Za-z0-9_-]{10,}",item["id"]),"REMOTE_COLLISION")
            fsid=item["id"]
            save(path.with_name(path.name+".ack.json"),{**pin,"id":fsid,"via":"DriveFS_RECONCILED"})
            return fsid
    # Successful creates are never queried or retried. Preserve ambiguous failures.
    return upload(path,pin)

def sync_batch(entries,dest,recovery=None):
    # Queue every eligible image before waiting for slow File Provider acknowledgements.
    pending={}
    stage=staging_for(dest) if recovery is not None else dest
    for path,pin in entries:
        need(drive_id(dest)==FOLDER and dest.resolve()==dest,"DRIVE_DESTINATION")
        raw=path.read_bytes()
        need(0<len(raw)<=9_000_000 and pin==dict(name=path.name,bytes=len(raw),sha256=sha(raw)),"DRIFT")
        target=stage/path.name
        if recovery is not None:
            need(not os.path.lexists(dest/path.name),"REMOTE_COLLISION")
        with target.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        pending[path.name]=(path,pin,target)
    deadline=time.monotonic()+75
    ids={}
    delay=1
    while pending and time.monotonic()<deadline:
        for name,(path,pin,target) in list(pending.items()):
            item=drive_id(target)
            if re.fullmatch(r"1[A-Za-z0-9_-]{25,80}",item) and item!=FOLDER:
                need(item not in ids.values(),"DUPLICATE_ID")
                if recovery is not None:
                    promote(target,dest/name,item)
                save(path.with_name(name+".ack.json"),{**pin,"id":item,"via":"DriveFS"})
                ids[name]=item
                del pending[name]
        if pending:
            time.sleep(delay)
            if recovery is not None:
                delay=min(8,delay*2)
    if pending and recovery is not None:
        for name,(path,pin,target) in list(pending.items()):
            try:
                save(path.with_name(name+".staged.json"),dict(at=now().isoformat(),
                     staged=STAGING_ID,**pin,action="ISOLATED_DO_NOT_PROMOTE",review_after_days=3))
                result=resolve_timeout(path,pin,target,recovery)
                need(result not in ids.values(),"DUPLICATE_ID")
            except Exception as error:
                save(path.with_name(name+".pending.json"),dict(at=now().isoformat(),unconfirmed=list(pending),
                     acknowledged=ids,delivery="INCOMPLETE",transport="GWS_FALLBACK",reason=type(error).__name__))
                raise
            ids[name]=result
            del pending[name]
    if pending:
        path=next(iter(pending.values()))[0]
        save(path.with_name(path.name+".pending.json"),dict(at=now().isoformat(),unconfirmed=list(pending),
             acknowledged=ids,delivery="INCOMPLETE",transport="DriveFS"))
        raise ValueError("DRIVEFS_PENDING")
    return ids

def sync_upload(path,pin,dest):
    return sync_batch([(path,pin)],dest)[path.name]

def preflight(prefix, config):
    try:
        account=identity()
    except (ValueError, OSError, subprocess.TimeoutExpired):
        # No write has been attempted. Both transports bind the same account and folder.
        return desktop(config)
    need(account==config["account_sha256"],"WRONG_ACCOUNT")
    q=f"'{FOLDER}' in parents and trashed=false and name contains '{prefix}'"
    try:
        page=gws("files","list",dict(q=q,fields="nextPageToken,incompleteSearch,files(id,name)",pageSize=20))
    except (ValueError,OSError,subprocess.TimeoutExpired):
        return desktop(config)
    need(not page.get("incompleteSearch") and not page.get("nextPageToken") and page["files"]==[], "REMOTE_COLLISION")

def upload(path, pin):
    need(describe(path)==pin,"DRIFT")
    mime="image/png" if path.suffix==".png" else "application/json"
    args=["--json",json.dumps(dict(name=path.name,parents=[FOLDER])),"--upload",path.name,
          "--upload-content-type",mime]
    a=gws("files","create",dict(fields="id,name,size,sha256Checksum,parents"),args,path.parent)
    need(re.fullmatch(r"[\w-]{10,}",a.get("id","")) and a.get("name")==path.name
         and a.get("sha256Checksum")==pin["sha256"] and int(a.get("size",-1))==pin["bytes"]
         and a.get("parents")==[FOLDER],"UPLOAD_UNCERTAIN")
    save(path.with_name(path.name+".ack.json"),{**pin,"id":a["id"],"via":"GWS"})
    return a["id"]

def shot(folder, cfg, request):
    env={"HOME":str(Path.home()),"PATH":"/usr/bin:/bin","TZ":"Asia/Shanghai","LANG":"en_US.UTF-8",
         "NODE_PATH":str(Path(cfg["deps"])/"node_modules"),"PLAYWRIGHT_BROWSERS_PATH":cfg["deps"]}
    proc=subprocess.Popen([cfg["node"],BASE/"capture.cjs"],env=env,cwd=folder,start_new_session=True,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        out,err=proc.communicate(json.dumps(request).encode(),timeout=39)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        raise
    if proc.returncode:
        code=err.decode(errors="replace").splitlines()
        raise ValueError(code[0] if code and re.fullmatch("[A-Z_]+",code[0]) else "WEBKIT_FAILED")
    return json.loads(out)

def collect(folder, cfg, slot, instant, dry):
    day=instant.date().isoformat()
    prefix=("TOP200_VISUAL_" if dry else "TOP200_VISUAL_RUN_")+instant.strftime("%Y%m%d")+"_"+slot+("_DRY" if dry else "")
    build=release()
    rows,sources=evidence(slot,day,dry)
    _,title,kinds=SLOTS[slot]
    sheet=dict(title=title,when=instant.strftime("%Y-%m-%d   %H:%M:%S BJT")+
               ("    隔离干跑" if dry else "    当日只读检查"),rows=rows)
    pages,files=[],[]
    for i,kind in enumerate(kinds):
        name=prefix+"_"+kind+".png"
        extra=prefix+"_evidence.png"
        req=dict(day=day,kind=kind,slot=slot,file=name,extra=extra,summary=sheet if not i else None)
        meta=shot(folder,cfg,req)
        pages.append(meta)
        files.append(describe(folder/name))
        if not i:
            files.append(describe(folder/extra))
    need(release()==build,"RELEASE_DRIFT")
    report=dict(**FLAGS,task="W8-R05B",slot=slot,trade_date=day,observed_at=instant.isoformat(),
                finished_capture=now().isoformat(),dry_run=dry,build=build,pages=pages,checks=rows,
                source_metadata=sources,files=files,visual_quality="PASS",
                business="NOT_RUN" if dry else "CANNOT_CONFIRM",interpretation="人工复核原图与日期，截图合格不等于业务通过")
    report["destination"]={"name":"01_ACTIVE_W7","id":FOLDER}
    report["data_state"]="DRY" if dry else "REQUIRES_REVIEW"
    if any(not p.get("dateBound") for p in pages):
        report["data_state"]="UNBOUND_DATE"
    if not dry:
        # Preserve immutable evidence even when the first Drive request fails.
        save(folder/(prefix+".local.receipt.json"),dict(report,delivery="PENDING"))
        dest=preflight(prefix,cfg)
        recovery=cfg if slot in RECOVERY_SLOTS else None
        report["transport"]="GWS" if dest is None else ("DriveFS+GWS_FALLBACK" if recovery is not None else "DriveFS")
        excluded={p["localOnly"] for p in pages if "localOnly" in p}
        entries=[(folder/f["name"],f) for f in files if f["name"] not in excluded]
        report["uploads"]=({path.name:upload(path,pin) for path,pin in entries}
                           if dest is None else sync_batch(entries,dest,recovery))
    marker=folder/(prefix+".receipt.json")
    save(marker,report)
    if not dry:
        if dest is None:
            upload(marker,describe(marker))
        else:
            sync_batch([(marker,describe(marker))],dest,recovery)
    return dict(status="CAPTURED",receipt=describe(marker),business=report["business"])

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser()
    p.add_argument("slot",choices=SLOTS)
    p.add_argument("--dry",type=Path)
    args=p.parse_args()
    dry=args.dry is not None
    slot=args.slot
    t=now()
    home=args.dry.resolve() if dry else ROOT
    try:
        need(dry or BASE==ROOT/"app","NOT_INSTALLED")
        cfg=json.loads(read_local(home/"config.json"))
        cal=read_local(home/"calendar.json")
        need(sha(cal)==cfg["calendar_sha256"],"CALENDAR_CHANGED")
        state=clock_gate(t,slot,json.loads(cal))
        if not dry and state!="DUE":
            need(state!="CALENDAR_UNKNOWN",state)
            return skip(home,slot,state)
        if not dry:
            target=t.replace(second=SLOTS[slot][0],microsecond=0)
            time.sleep(max(0,(target-now()).total_seconds()))
            if now().strftime("%Y%m%d%H%M")!=target.strftime("%Y%m%d%H%M"):
                return skip(home,slot,"LATE")
        folder=home/("dry" if dry else "runs")/t.strftime("%Y%m%d")/slot
        try:
            folder.mkdir(parents=True,mode=0o700,exist_ok=False)
        except FileExistsError:
            return skip(home,slot,"ALREADY_CLAIMED")
        print(json.dumps(collect(folder,cfg,slot,now(),dry)),flush=True)
        return 0
    except Exception as exc:
        reason=str(exc) if isinstance(exc,ValueError) and re.fullmatch("[A-Z_]{1,64}",str(exc)) else type(exc).__name__
        error=dict(**FLAGS,status="FAILED",delivery="INCOMPLETE",slot=slot,reason=reason,at=now().isoformat(),dry_run=dry)
        print(json.dumps(error),file=sys.stderr,flush=True)
        out=home/"failures"
        out.mkdir(exist_ok=True)
        save(out/(t.strftime("%Y%m%dT%H%M%S%f")+"_"+slot+".receipt.json"),error)
        return 2

def skip(home,slot,reason):
    event=dict(**FLAGS,status="NOOP",reason=reason,slot=slot,at=now().isoformat())
    out=home/"skips"
    out.mkdir(exist_ok=True)
    save(out/(now().strftime("%Y%m%dT%H%M%S%f")+"_"+slot+".receipt.json"),event)
    print(json.dumps(event))
    return 0

if __name__=="__main__":
    sys.exit(main())
