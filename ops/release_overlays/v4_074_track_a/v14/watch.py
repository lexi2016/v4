"""One-shot, stdout-only evidence reader for the Monday watch. No broker SDK, API calls or replay."""
import ctypes
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

HERE = Path(__file__).absolute().parent
HOME = Path.home()
V = HOME/"Library/Application Support/com.lexi.v4.local"
T = V/"state"
D = T/"data"
N = V/"candidates/v4-core-act032p-09cf224049bf-live-20261203/home"
HUB = HERE.parents[1]/"TOP200_HUB/03_ISOLATED_STAGING/com.top200.hub.research/outputs"
PROBE = HOME/"Library/Application Support/com.top200.hub.research/probes/20261214-scheduled"
ZONE = timezone(timedelta(hours=8))
DAY = "2026-12-14"
YMD = DAY.replace("-","")
NEXT = "20261215"
PID = 92034
ALLOWED = (D,T/"main_dispatcher",T/"stage/receipts",N/"data/registered_hourly_archives",
           N/"logs",HUB,PROBE,HERE/"evidence",HERE.parent/"v13/evidence")
def now():return datetime.now(ZONE)
def stamp(s):return datetime.fromisoformat(DAY+"T"+s+"+08:00")
def emit(key,*args):
    print(key,*args,flush=True)

def policy():
    if Path.cwd()!=HERE or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise RuntimeError("CWD_OR_FLAGS")
    check=ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
    check.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
    check.restype=ctypes.c_int
    for path in (HOME/"Desktop/学习/v4_app",V.parent/"com.lexi.v35.local",T/"research_panel_daily/a_history_authority",
                 HOME/"Desktop/待删除文件夹",HERE/"deny-sentinel"):
        for op in ("file-read-data","file-read-metadata","file-write-data"):
            if check(os.getpid(),op.encode(),1,ctypes.c_char_p(os.fsencode(path)))!=1:
                raise RuntimeError("DENY_POLICY_UNBOUND")
    for path in (*ALLOWED,HERE/"watch.py"):
        if check(os.getpid(),b"file-write-data",1,ctypes.c_char_p(os.fsencode(path)))!=1:
            raise RuntimeError("WRITE_NOT_DENIED")
    emit("BJT",now().isoformat(),"deny=15/15","read_only")

def opened(path, folder=False):
    if ".." in path.parts or not any(path.is_relative_to(p) for p in ALLOWED):
        raise ValueError("SCOPE")
    fd=os.open("/",os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            nxt=os.open(part,os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY,dir_fd=fd)
            os.close(fd)
            fd=nxt
        return os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|(os.O_DIRECTORY if folder else 0),dir_fd=fd)
    finally:os.close(fd)

def snapshot(path,kind="json",tail=False):
    with os.fdopen(opened(path),"rb") as f:
        t=os.fstat(f.fileno())
        if not stat.S_ISREG(t.st_mode) or t.st_uid!=os.getuid() or t.st_nlink!=1 or not t.st_size:
            raise ValueError("UNOWNED_OR_EMPTY")
        if tail:f.seek(max(0,t.st_size-524288))
        elif t.st_size>64*1024**2:raise ValueError("LARGE")
        b=f.read(64*1024**2+1)
        z=os.fstat(f.fileno())
        if (t.st_mtime_ns,t.st_ctime_ns,t.st_size)!=(z.st_mtime_ns,z.st_ctime_ns,z.st_size) or (not tail and len(b)!=z.st_size):
            raise ValueError("CHANGING")
    digest=sha256(b).hexdigest()
    if kind=="json":item=json.loads(b)
    else:item=b
    return item,digest,len(b),datetime.fromtimestamp(t.st_mtime,ZONE)

def read(tag,path,expected=None,kind="json",size=None):
    try:
        item,digest,n,at=snapshot(path,kind)
        if size is not None and n!=size:raise ValueError("SIZE_MISMATCH")
        if expected is not None and expected!=digest:raise ValueError("SHA_MISMATCH")
        keys=("status","trade_date","slot","row_count","run_mode","market","dispatch_mode","observed_at","recorded_at","natural_slot","pit_certified")
        brief={k:item[k] for k in keys if isinstance(item,dict) and k in item and type(item[k]) in (int,str,bool)}
        emit(tag,n,digest,at.strftime("%m%dT%H%M%S"),str(brief)[:230])
        return item,digest
    except (OSError,ValueError,TypeError) as e:
        emit(tag,"FAIL_CLOSED",type(e).__name__,str(e)[:45] if isinstance(e,ValueError) else e.errno)
        return None,None

def service():
    p=subprocess.run(["/usr/sbin/lsof","-nP","-a","-iTCP:18874","-sTCP:LISTEN","-t"],
                     capture_output=True,timeout=5,text=True)
    if p.returncode or p.stdout.split()!=[str(PID)]:raise ValueError("LISTENER_MISMATCH")
    lib=ctypes.CDLL("/usr/lib/libproc.dylib",use_errno=True)
    samples=[]
    for i in range(3):
        b=ctypes.create_string_buffer(96)
        if lib.proc_pidinfo(PID,4,0,b,96)!=96:raise ValueError("RSS_UNKNOWN")
        samples.append(int.from_bytes(b[8:16],"little")/1048576)
        if i<2:time.sleep(0.15)
    emit("18874",PID,"RSS_MiB",samples,"sample_max",max(samples),"steady_limit",max(samples)<=220,"lifetime_peak=CANNOT_CONFIRM")
    evidence=HERE/"evidence/quota-final.json"
    try:snapshot(evidence)
    except FileNotFoundError:evidence=HERE.parent/"v13/evidence/quota-final.json"
    old,dig=read("quota_last_record",evidence)
    if old:emit("Futu",old.get("at"),old.get("final",{}).get("free"),old.get("final",{}).get("total"),"then_history",old.get("history_calls"),"live=CANNOT_CONFIRM")

def pointer(root,day,role):
    cur,h=read(role+day,root/"current"/day/role/"current.json")
    if not cur:return
    run=cur["run_id"]
    if (cur.get("trade_date")!=day or cur["role"]!=role or not re.fullmatch(day+r"-[a-z0-9_]+-[0-9a-f]{12}",run)
            or cur["artifact_relative"]!=f"runs/{day}/{role}/{run}/artifact.json"):raise ValueError("POINTER")
    for name in ("artifact","manifest","receipt"):
        expected=cur.get(name+"_bytes_sha256",cur.get(name+"_sha256"))
        if not expected:raise ValueError("UNPINNED")
        obj,_=read(name,root/"runs"/day/role/run/(name+".json"),expected)
        if not obj:raise ValueError("POINTER_UNCONFIRMED")
        if name=="artifact":emit("source",obj.get("signal_date"),obj.get("target_date"),obj.get("stage_selection_eligible"))
    if snapshot(root/"current"/day/role/"current.json")[1]!=h:raise ValueError("POINTER_CHANGED")

def dispatch(slot):
    # Only V4 Main's physical ledger is eligible, never a legacy or US ledger.
    for folder,suffix in (("scheduler_observations","observation"),("receipts","dispatch-receipt")):
        p=T/"main_dispatcher"/folder/"live"/YMD/slot
        try:fd=opened(p,True)
        except FileNotFoundError:
            emit(slot,folder,"ABSENT")
            continue
        try:files=[name for name in os.listdir(fd) if re.fullmatch(r"[a-f0-9]{32}\."+suffix+r"\.json",name)]
        finally:os.close(fd)
        if not files:emit(slot,folder,"FAIL_CLOSED")
        for name in sorted(files)[:6]:
            record,h=read(folder,p/name)
            if record and record.get("business_date")==YMD and record.get("slot")==slot:
                emit("dispatch_scope",record.get("mode"),record.get("return_code"),record.get("result_status"),
                     record.get("finished_at"),"not_signer_proof")
        if len(files)>6:emit("additional_records",len(files)-6)


def dual():
    day=D/"preselection_pools"/YMD
    orig=day/"dualcore"
    pin,_=read("intake",HERE/"evidence/intake.json","068009b4052fc164665a1458e20d9dee62170fbb56037cc2b896523b6f2d6c8b")
    if not pin:return
    seal,_=read("seal",orig/"originals.receipt.json",pin["originals"]["sha256"],size=pin["originals"]["bytes"])
    research,_=read("research",orig/"research.receipt.json",pin["sha256"],size=pin["bytes"])
    valid_seal=bool(seal and research and seal["research_receipt_sha256"]==pin["sha256"]
            and len(seal["originals"])==6 and research["pit_certified"] is False
            and research["target_trade_date"]==DAY and research["signal_date"]==pin["signal_date"])
    if valid_seal:
        for name in ("2026-12-10.json","2026-12-11.json","B1-60.csv","B1-60.receipt.json","OLD28_R1.csv","OLD28_R1.receipt.json"):
            ref=seal["originals"][name]
            x,h=read("research/"+name,orig/name,ref["sha256"],"raw" if name.endswith(".csv") else "json",size=ref["bytes"])
            valid_seal &= bool(h)
            if h and name.endswith(".csv"):emit("research_rows",len(x.splitlines())-1,"bytes_ok",len(x)==ref["bytes"])
    emit("seal_matches",valid_seal,"research_only")
    if now()<stamp("08:00"):
        emit("0800","NOT_DUE")
        return
    for name in ("claim","missing"):
        read("main/"+name,D/"dualcore_freeze"/YMD/(name+".json"))
    for key in ("B1-60","OLD28_R1"):
        rc,_=read("natural?/"+key,day/(key+".receipt.json"))
        body,h=read("artifact/"+key,day/(key+".csv"),rc.get("artifact_sha256") if rc else None,"raw")
        if rc and h:
            at=datetime.fromisoformat(rc["observed_at"])
            valid=(valid_seal and rc["schema"]=="v4.dualcore.freeze.v1" and rc["owner"]=="V4_MAIN_0800"
                and rc["sha256"]==rc["artifact_sha256"]==h and rc["bytes"]==len(body)
                and rc["market_regime"]==research["market_regime"] and rc["signal_date"]==pin["signal_date"]
                and all(rc.get(k) is False for k in ("production_allowed","buy_gate_updated","orders_sent"))
                and rc["trade_date"]==DAY and rc["market"]=="A" and rc["contract_id"]==key
                and rc.get("natural_slot") is True and rc.get("run_mode")=="NATURAL"
                and rc["pit_certified"] is False and rc["artifact_bytes"]==len(body)
                and stamp("08:00")<=at<stamp("08:30") and at<=now()
                and ((body==b"ts_code\n" and rc["status"]=="BLOCKED_NON_R1" and rc["row_count"]==0)
                     if key=="OLD28_R1" else rc["status"]=="FROZEN"
                      and rc["row_count"]==5 and len(set(body.splitlines()[1:]))==5 and len(body.splitlines())==6
                      and h==research["legs"][key]["artifact"]["sha256"]))
            emit("natural_metadata",key,valid,"dispatch_unverified")

def hourly(slot):
    handoff,_=read(slot+"/native",N/"data/registered_hourly_archives"/DAY/(slot+".json"))
    if not handoff:
        # Never infer a handoff from a loose original. Report each surviving item.
        dispatch(slot)
        for rel in (f"research/hourly/publication/live/{YMD}/{slot}.json",f"receipts/research/hourly/live/{YMD}/{slot}.json",
                    f"research/hourly/live/{YMD}/{slot}.json",f"research/incoming/{YMD}/{slot}.json.publication.json",
                    f"research/incoming/{YMD}/{slot}.json"):
            read(slot+"/unbound/"+rel,D/rel)
        emit(slot,"FAIL_CLOSED","no registered handoff")
        return
    pub=handoff["shared_publication"]
    completion=pub["completion_witness"]
    run=completion["run_id"]
    if not re.fullmatch(r"[a-f0-9]{32}",run):raise ValueError("RUN_ID")
    start=stamp(slot[:2]+":"+slot[2:])
    cutoff=datetime.fromisoformat(handoff["source_cutoff_at"])
    times=[datetime.fromisoformat(t) for t in (pub["input_available_at"],pub["available_at"],completion["finished_at"],handoff["handoff_at"])]
    if not (start<=cutoff<=start+timedelta(seconds=59) and start<=times[0]<=times[1]<=times[2]<=times[3]<start+timedelta(minutes=2)
            and times[3]<=now() and handoff["trade_date"]==DAY and handoff["slot"]==slot and pub["mode"]=="LIVE"):
        emit(slot,"FAIL_CLOSED","TIME_OR_IDENTITY")
    canonical=lambda v:(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()
    owner={k:v for k,v in pub.items() if k!="completion_witness"}
    paths=[
        (T/"main_dispatcher"/f"receipts/live/{YMD}/{slot}/{run}.dispatch-receipt.json",completion["receipt_sha256"]),
        (D/f"research/hourly/publication/live/{YMD}/{slot}.json",sha256(canonical(owner)).hexdigest()),
        (D/f"receipts/research/hourly/live/{YMD}/{slot}.json",pub["receipt_sha256"]),
        (D/f"research/hourly/live/{YMD}/{slot}.json",pub["artifact_sha256"]),
        (D/f"research/incoming/{YMD}/{slot}.json.publication.json",pub["input_publication_sha256"]),
        (D/f"research/incoming/{YMD}/{slot}.json",pub["source_input_sha256"])]
    if (completion["receipt_ref"]!=paths[0][0].relative_to(T/"main_dispatcher").as_posix()
            or pub["receipt_ref"]!=paths[2][0].relative_to(D).as_posix()
            or pub["artifact_ref"]!=paths[3][0].relative_to(D).as_posix()
            or pub["trade_date"]!=YMD or pub["slot"]!=slot):
        raise ValueError("UNBOUND_PUBLICATION")
    verified=0
    for i,(path,expected) in enumerate(paths,1):
        if not re.fullmatch("[a-f0-9]{64}",expected):raise ValueError("PIN")
        doc,seen=read(slot+"/"+str(i),path,expected)
        verified+=seen==expected
        if i==6 and doc:
            m=doc["source_manifest"]
            emit("source_witness",m.get("trade_date"),m.get("hourly_slot"),m.get("pit_cutoff"),m.get("capture_origin"),m.get("original_time_capture"),m.get("natural_execution_verified"))
    emit(slot,"byte_matches",verified,"/6","no_automatic_certification")

def opening():
    data,h=read("probe",PROBE/"observations.jsonl",kind="raw")
    if data:
        counts={}
        late=errors=0
        for line in data.splitlines():
            row=json.loads(line)
            phase=row["phase"]
            scheduled=datetime.fromisoformat(row["scheduled"])
            deadline=scheduled+timedelta(seconds={"virtual":10,"match":3,"depth":3}[phase])
            if scheduled.date().isoformat()!=DAY or scheduled>now():raise ValueError("PROBE_CLOCK")
            counts[phase]=counts.get(phase,0)+1
            late+=bool(row.get("overrun"))
            for pkt in row.get("packets",[]):
                errors+=bool(pkt.get("error") or not (scheduled<=datetime.fromisoformat(pkt["received_at"])<deadline))
        emit("observations",counts,"overruns",late,"packet_faults",errors,"provider_finality=UNVERIFIED")
    if now()>=stamp("09:31"):
        doc,_=read("summary",PROBE/"summary.json")
        if doc:emit("probe_sha_match",bool(h) and doc.get("raw_jsonl_sha256")==h)
    if now()>=stamp("09:25"):
        read("auction",T/"stage/receipts"/YMD/"STAGE_0925/receipt.json")
        p=D/"stage_inputs/native_opening"/YMD/"STAGE_0925/attempts"
        fd=opened(p,True)
        try:files=[name for name in os.listdir(fd) if re.fullmatch("[0-9a-f]{32}[.]json",name)]
        finally:os.close(fd)
        if not files:emit("attempt","FAIL_CLOSED")
        for name in sorted(files)[:8]:
            item,_=read("capture",p/name)
            if item:emit("attempt",item.get("invoked_at"),item.get("finished_at"),item.get("authorizes_selection"))
        if len(files)>8:emit("additional_attempts",len(files)-8)

def plan(slot):
    # The polling stream can stop at WAITING_INPUT. Only the plan ledger
    # records expiry even when no child was ever started.
    path=N/"logs/plan_ledger"/DAY/"plan.json"
    doc,h=read("native_plan",path)
    if not doc or doc.get("origin")!="NATURAL_ADMITTED_OWNER" or doc.get("execution_date")!=DAY:
        raise ValueError("PLAN_SCOPE")
    windows={"check":("00:00","08:00"),"0730":("00:00","07:30"),"0800":("07:00","08:00"),
             "0845":("08:00","08:45"),"0914":("08:45","09:31"),"1030":("09:30","10:30"),
             "1130":("10:30","11:30"),"1400":("11:30","14:00"),"1502":("14:00","15:02"),
             "1535":("15:00","15:35"),"1630":("15:35","16:30")}
    begin,end=map(stamp,windows[slot])
    rows=[]
    for key,v in doc["events"].items():
        spec=v["spec"]
        start=datetime.fromisoformat(spec["scheduled_for"])
        close=datetime.fromisoformat(spec["claim_before"])
        if not begin<=start<=end:continue
        if start>=close or start.astimezone(ZONE).date().isoformat()!=DAY:
            raise ValueError("PLAN_WINDOW")
        changes=v["transitions"] if "transitions" in v else v["history"]
        latest=changes[-1]
        if latest["state"]!=v["state"]:raise ValueError("PLAN_STATE")
        at=datetime.fromisoformat(latest["at"])
        if at>now():raise ValueError("PLAN_CLOCK")
        why=next((x.get("reason") for x in reversed(changes) if x["state"]=="WAITING_INPUT"),None)
        timing=("NOT_DUE" if now()<start else "WINDOW_CLOSED" if now()>=close else "WINDOW_OPEN")
        rows.append((key,v["state"],len(v["attempts"]),timing,start.strftime("%H%M%S"),close.strftime("%H%M%S"),
                     at.astimezone(ZONE).strftime("%H%M%S"),str(latest.get("reason"))[:100],str(why)[:85]))
    if snapshot(path)[1]!=h:raise ValueError("PLAN_CHANGED")
    emit("native_events",len(rows),"state_attempts_window_open_close_last_reason_wait")
    for row in rows:emit("plan",*row)

def inspect(fn,*args):
    try:fn(*args)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError) as exc:
        emit(fn.__name__,"FAIL_CLOSED",type(exc).__name__,str(exc)[:85])

def run(slot):
    policy()
    if now().date().isoformat()!=DAY:raise SystemExit("EXPIRED")
    if slot not in "0730 0800 0845 0914 1030 1130 1400 1502 1535 1630 check".split():raise SystemExit("SCOPE")
    if slot!="check" and now()<stamp(slot[:2]+":"+slot[2:]):raise SystemExit("NOT_DUE")
    inspect(service)
    inspect(plan,slot)
    if slot in ("0730","check"):
        states,_=read("admission",HERE/"evidence/admission.json")
        emit("gate",states)
    if slot in ("0800","check"):
        inspect(dual)
        if now()>=stamp("08:00"):inspect(dispatch,"0800")
    if slot in ("0730","0800","0845","0914","check") and now()<stamp("09:15"):
        emit("PREP_0915","NOT_DUE")
    elif slot in ("0730","0800","0845","0914","check"):
        inspect(pointer,D,YMD,"A_SHARE_STAGE_ACQUISITION_UNIVERSE_V3")
    if slot=="0845":
        for key in ("sop12_check","premarket_check"):
            if key=="premarket_check" and now()<stamp("08:48"):emit(key,"NOT_DUE")
            else:read(key,HUB/DAY/key/"receipt.json")
    if slot=="0914":inspect(opening)
    if slot in ("1030","1130","1400","1502","1535","1630"):
        for hour in {"1030":[9,10],"1130":[11],"1400":[12,13,14],"1502":[15],"1535":[15],"1630":[16]}[slot]:
            inspect(hourly,f"{hour:02d}00")
    if slot in ("1502","1535","1630","check"):
        inspect(pointer,D/"stage7_store",NEXT if slot!="check" else YMD,"D1_STAGE7_REPLAY_POOL_V1")
    if slot=="1630":emit("native_workflow_1630","DEFERRED_USER","do_not_run")
    if slot in ("1535","1630"):
        inspect(pointer,D/"fupan_store",NEXT,"D1_FUPAN_REVIEW_POOL_V1")
        read("close_review",D/"close_reviews"/(YMD+".json"))
        if now()>=stamp("15:55"):read("stage_close",T/"stage/receipts"/YMD/"STAGE_1545_1555/receipt.json")

if __name__=="__main__":run(sys.argv[1])
