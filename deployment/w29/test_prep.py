from pathlib import Path
from typing import Mapping
import hashlib,os,sys,tempfile,json,http.client
from unittest.mock import patch
c=Path(os.environ['C'])
sys.path[:0]=[str(c),str(c/'upstreams')]
from ops._run_stage_center_nodes_parts.node_entry import _materialize_candidate_body
w=Path.cwd()
root=Path(tempfile.mkdtemp(dir=w/'cases'))
scope=dict(_calendar_gate=lambda *a,**kw:dict(status="ELIGIBLE"),PREP_NODE_ID="PREP",Path=Path,
           Mapping=Mapping,_safe_flags=lambda:{},_candidate_current_is_verified=lambda *a:None)
def notready(r,d):return dict(status="NOT_READY",trade_date=d)
def manifest():
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}
for date in ["20261218","20261221"]:
    path=root/"current"/date/"A_SHARE_STAGE_ACQUISITION_UNIVERSE_V3"/"current.json"
    path.parent.mkdir(parents=True)
    if date=="20261218":
        source=Path(os.environ['V'])/"state/data"/path.relative_to(root)
        path.write_bytes(source.read_bytes())
    before=manifest()
    response=_materialize_candidate_body(scope,dict(candidate_acquisition_root=str(root)),date,materializer=notready)
    assert response["status"]=="CANNOT_CONFIRM" and "NOT_READY" in response["error"] and manifest()==before
    print("PREP",date,response["status"],"unchanged",before)
    iso=f"{date[:4]}-{date[4:6]}-{date[6:]}"
    conn=http.client.HTTPConnection("127.0.0.1",18874,timeout=8)
    conn.request("GET","/api/v4/research/workbench/days/"+iso)
    r=conn.getresponse();data=r.read();doc=json.loads(data);conn.close()
    print("GET",r.status,hashlib.sha256(data).hexdigest(),[(k,str(v)[:70]) for k,v in doc.items() if k in ("status","date","trade_date","source_date","data_date","payload")])
    assert r.status==200 and doc["status"]=="CANNOT_CONFIRM" and iso in str(doc)
