"""Offline by default. Only the frozen sixteen labels can change. Never runs a job."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
from zoneinfo import ZoneInfo

HOME=Path.home()
BUNDLE=Path(__file__).resolve().parent
DOMAIN="gui/"+str(os.getuid())
TZ=ZoneInfo("Asia/Shanghai")
BRIDGE="com.top200.hub.research.prescreen-bridge"


def check(ok,message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ctl(*args):
    return subprocess.run(["/bin/launchctl",*args],capture_output=True,text=True,timeout=10)


def active():
    p=ctl("list")
    check(p.returncode==0,"launchctl list unavailable")
    return {s.split()[-1] for s in p.stdout.splitlines() if s.split() and s.split()[-1].startswith("com.top200.")}


def registration(job,expected,quiet=True):
    label=job["label"]
    p=ctl("print",DOMAIN+"/"+label)
    check(p.returncode==0,label+" unloaded")
    path=HOME/job["original"]
    agent=HOME/job["agent"]
    check(path.resolve()==path and agent.resolve()==path and agent.is_symlink()==job["link"]
          and digest(path)==expected and plistlib.loads(path.read_bytes())["Label"]==label,label+" drift")
    check("path = "+str(path)+"\n" in p.stdout,label+" registration path")
    if quiet:
        check("state = not running" in p.stdout and not re.search(r"(?m)^\s*pid = ",p.stdout),label+" busy")


def inventory(manifest):
    rows=manifest["jobs"]
    retire=[v for v in rows if v["role"]=="retire_after_acceptance"]
    keep=[v for v in rows if v["role"]=="retain_rebind"]
    check(len(rows)==len({v["label"] for v in rows})==19 and len(retire)==16
          and sorted(j["slot"] for j in keep)==["0845","1630","1930"],"scope")
    base=HOME/manifest["backup"]
    check(base.resolve()==base and base.stat().st_mode&0o222==0 and
          base.stat().st_uid==os.getuid(),"backup permissions")
    for job in rows:
        label=job["label"]
        check(re.fullmatch(r"com\.top200\.[A-Za-z0-9_.-]+",label) and
              job["agent"]=="Library/LaunchAgents/"+label+".plist","foreign label")
        saved=base/(label+".plist")
        check(saved.is_file() and not saved.is_symlink() and saved.stat().st_mode&0o222==0
              and saved.stat().st_uid==os.getuid() and digest(saved)==job["sha256"],"backup drift")
        cfg=plistlib.loads(saved.read_bytes())
        check(cfg["Label"]==label and not cfg.get("RunAtLoad") and not cfg.get("KeepAlive"),"unsafe bootstrap")
    return base,retire,keep


def completion(key,proof,now):
    stamp=dt.datetime.fromisoformat(proof.get("completed_at",""))
    check(stamp.tzinfo is not None and stamp<=now,"missing timezone or future completion")
    if key=="natural_accepted":
        local=stamp.astimezone(TZ)
        check(local.date().isoformat()==proof["trade_date"] and
              local>=dt.datetime(2026,12,16,15,25,tzinfo=TZ),"natural proof before final slot")


def gate(approval,manifest,retire,keep,now):
    check(now>=dt.datetime(2026,12,16,15,25,tzinfo=TZ),
          "wait for natural trading sessions")
    check(approval["scope"]=="TOP200_W8_R05E" and approval["owner_release"] is True
          and approval["v5_owner_release"] is True and approval["no_cutover_policy"]=="ACTIVE"
          and approval["date"]==now.date().isoformat(),"approval")
    check(active()=={x["label"] for x in manifest["jobs"]},"unexpected labels or bridge still active")
    for key in ("natural_accepted","replacement_accepted"):
        path=Path(approval[key]["path"])
        check(path.is_absolute() and path.resolve()==path and path.is_relative_to(HOME/"Library/Application Support/com.top200.hub.research")
              and not re.search("hkc|hkconnect|港股通",str(path),re.I) and path.suffix==".json" and
              path.is_file() and path.stat().st_size<1000000 and digest(path)==approval[key]["sha256"],"evidence")
        proof=json.loads(path.read_bytes())
        completion(key,proof,now)
        check(proof["status"]=="PASS" and proof["kind"]==key and proof["trade_date"]=="2026-12-16"
              and proof["RESEARCH_ONLY"] is True and proof["orders_sent"] is False and
              proof["production_allowed"] is False and proof["buy_gate_updated"] is False and
              proof["FIT"]==0 and proof["prescreen_0825_covered"] is True
              and set(proof["covered_labels"])=={j["label"] for j in manifest["jobs"]},"coverage")
    for job in keep:
        label=job["label"]
        pin=approval["new_sha256"][label]
        check(pin!=job["sha256"],"unchanged keeper")
        registration(job,pin)
        cfg=plistlib.loads((HOME/job["original"]).read_bytes())
        schedules=cfg["StartCalendarInterval"]
        if isinstance(schedules,dict):
            schedules=[schedules]
        check(not any(k in cfg for k in ("WatchPaths","StartInterval","QueueDirectories"))
              and not cfg.get("KeepAlive") and not cfg.get("RunAtLoad") and
              {f'{t["Hour"]:02}{t["Minute"]:02}' for t in schedules}=={job["slot"]},"replacement time")
    for job in retire:
        registration(job,job["sha256"])


def revive(job,park):
    label=job["label"]
    agent=HOME/job["agent"]
    held=park/agent.name
    if os.path.lexists(held):
        check(not os.path.lexists(agent) and held.is_symlink()==job["link"] and
              digest(held)==job["sha256"],"restore conflict")
        held.rename(agent)
    check(agent.resolve()==HOME/job["original"] and digest(agent)==job["sha256"],"restore source")
    if label not in active():
        check(ctl("bootstrap",DOMAIN,str(HOME/job["original"])).returncode==0,"bootstrap "+label)
    registration(job,job["sha256"],False)


def switch(command,manifest,apply):
    base,retire,keep=inventory(manifest)
    park=base.parent/("parked-"+base.name)
    if not apply:
        for j in manifest["jobs"]:
            registration(j,j["sha256"],False)
        return dict(mode="CHECK_ONLY",command=command,registered=19,backup_verified=19,
                    eligible_after_gate=16,bootout=0,bootstrap=0)
    # Mutable state is machine-local. No credentials, plists or user logs are uploaded by this script.
    lock=base.parent/"transition.lock"
    with lock.open("a") as held:
        fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
        check(park.resolve()==park and not park.is_symlink(),"unsafe parking")
        if command=="restore":
            check(park.is_dir() and park.stat().st_uid==os.getuid(),"no transition")
            park.chmod(0o700)
            try:
                for j in reversed(retire):
                    revive(j,park)
            finally:
                park.chmod(0o500)
            return dict(restored_or_verified=len(retire),scope="16 only")
        approval_path=base.parent/"owner-release.json"
        st=approval_path.lstat()
        check(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and not st.st_mode&0o077,"approval permissions")
        approval=json.loads(approval_path.read_bytes())
        gate(approval,manifest,retire,keep,dt.datetime.now(TZ))
        park.mkdir(mode=0o700)
        changed=[]
        try:
            for j in retire:
                registration(j,j["sha256"])
                label=j["label"]
                src=HOME/j["agent"]
                changed.append(j)
                check(ctl("bootout",DOMAIN+"/"+label).returncode==0 and label not in active(),"bootout "+label)
                check(not os.path.lexists(park/src.name) and digest(src)==j["sha256"],"parking conflict")
                src.rename(park/src.name)
            check(active()=={j["label"] for j in keep},"unexpected active jobs")
        except BaseException:
            for j in reversed(changed):
                revive(j,park)
            raise
        finally:
            park.chmod(0o500)
        return dict(retired=len(changed),retained=3)


if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("command",choices=("retire","restore"))
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    path=BUNDLE/"manifest.json"
    check(not path.is_symlink() and digest(path)=="f4b0fcec406cdb70600331a8095ec9a5f141864087569d09b0cdf3afac0d9923","manifest")
    print(json.dumps(switch(args.command,json.loads(path.read_bytes()),args.apply)))
