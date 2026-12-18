"""Immutable A-share source observations, using the bound exchange calendar."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from infrastructure.quarantine_policy import check, degradation, sessions


def encode(doc):
    return (json.dumps(doc,sort_keys=True,separators=(",",":"))+"\n").encode()


def immutable(path,doc,verify=False):
    check(path.resolve()==path,"EVIDENCE_LINK")
    raw=encode(doc)
    if not verify and not os.path.lexists(path):
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as tmp:
            tmp.write(raw)
            tmp.flush()
            os.fchmod(tmp.fileno(),0o400)
            os.fsync(tmp.fileno())
        try:
            os.link(tmp.name,path)
        except FileExistsError:
            pass
        finally:
            os.unlink(tmp.name)
    check(readonly(path)==raw,"EVIDENCE_CONFLICT")
    return dict(path=str(path),sha256=hashlib.sha256(raw).hexdigest())


def readonly(path):
    st=path.lstat()
    check(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_nlink==1 and
          st.st_uid==os.getuid() and st.st_size<=4<<20 and not st.st_mode & 0o222,"EVIDENCE_MODE")
    return path.read_bytes()


def history(root,days,decision,verify=False):
    day=days[0]
    check(day==decision["target_date"],"SESSION")
    current=dict(target_date=day,source_status=decision["status"],generation=decision["generation"],
                 pair_sha256=decision["pair_sha256"],owner_sha256=decision["owner_sha256"],
                 unexplained_symbols=sorted(e["symbol"] for e in decision["quarantine_events"]))
    # A stale suspension source is not a suspension certificate.
    rows=[current]
    pins=[]
    for prev in days[1:]:
        path=root/(prev+".json")
        if not os.path.lexists(path):
            check(not root.exists() or not any(p.stem<prev for p in root.glob("????????.json")),"MISSING_SESSION")
            break
        raw=readonly(path)
        entry=json.loads(raw)
        check(entry["target_date"]==prev and entry["source_status"] in {"PASS","PASS_WITH_QUARANTINE"}
              and entry["unexplained_symbols"]==sorted(set(entry["unexplained_symbols"]))
              and bool(entry["unexplained_symbols"])==(entry["source_status"]=="PASS_WITH_QUARANTINE"),"HISTORY")
        rows.append(entry)
        pins.append(hashlib.sha256(raw).hexdigest())
    result=degradation(rows)
    doc=dict(current,prior_sha256=pins,alarm=result)
    ref=immutable(root/(day+".json"),doc,verify)
    if result["status"]=="FAIL_SOURCE_DEGRADATION":
        raise ValueError("FAIL_SOURCE_DEGRADATION:"+str(ref))
    return dict(decision,source_history=ref)


def observe(root,days,events):
    # One observation per official session before PIT validation. A changed
    # retry must be investigated, never silently overwrite the first observation.
    if not events:
        return
    symbols=sorted(e["symbol"] for e in events)
    day=days[0]
    immutable(root/(day+".json"),dict(day=day,symbols=symbols))
    repeated=set(symbols)
    for previous in days[1:]:
        path=root/(previous+".json")
        if not os.path.lexists(path):
            return
        prior=json.loads(readonly(path))
        check(prior["day"]==previous,"OBSERVATION_DAY")
        repeated.intersection_update(prior["symbols"])
    if repeated and len(days)==5:
        ref=immutable(root/(day+".alarm.json"),dict(status="FAIL_SOURCE_DEGRADATION",
                      days=days,symbols=sorted(repeated)))
        raise ValueError("FAIL_SOURCE_DEGRADATION:"+str(ref))
