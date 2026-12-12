"""Offline V4 published-data route replay. No service or legacy filesystem."""
import os,json,sys,time,subprocess,tracemalloc,traceback,hashlib,resource
from pathlib import Path
from fastapi.testclient import TestClient
from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.publication_index import PublicationIndex
from v4_core.read_models.same_source_replay import SameSourceReplay
def mem():
    import ctypes as c
    lib=c.CDLL(None)
    buf=(c.c_uint64*8)()
    count=c.c_uint32(12)
    assert lib.task_info(c.c_uint.in_dll(lib,"mach_task_self_").value,20,c.byref(buf),c.byref(count))==0
    rss=buf[1]//1024
    arrow=sys.modules.get('pyarrow')
    return [rss,resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1024,*[x//1024 for x in tracemalloc.get_traced_memory()],0 if arrow is None else arrow.total_allocated_bytes()//1024,bool(arrow)]
m=json.loads((Path(os.environ['B'])/'release_manifest_live_18874.json').read_bytes())
root=Path(m['inputs']['publication_root'])
cfg=V4Config.from_env(Path.cwd(),api_port=18874,enable_native_workflows=True)
idx=PublicationIndex(root,root.parent/'logs')
idx.verified_stage_root=Path(os.environ["H"])/"state/stage"
if os.getenv("MASTER_PATH"):
    idx.alias_master_root=Path(os.environ["MASTER_PATH"]).parent
    idx.alias_master=dict(path=os.environ["MASTER_PATH"],sha256=os.environ["MASTER_SHA"])
replay=SameSourceReplay(Path.cwd(),m['inputs']['publication_id'],m['inputs']['audit_sha256'],{},{},{})
dist=Path(m['frontend']['root'])
app=create_app(config=cfg,publication_index=idx,default_ui_compat=True,web_dist=Path(os.environ['WEB_DIST']) if os.getenv('WEB_DIST') else dist/'dist',research_panel_root=dist/'panel',read_only_replay=True,same_source_replay=replay)
routes=['/','/api/v1/runs/date-list','/api/v4/tasks/status?date=20261211','/api/v4/preselection-pools?date=20261211&limit=200&offset=0','/api/v4/workbench/stage?date=20261211&stage=STAGE_0930_0935&limit=50','/api/v4/review?date=20261211','/api/v4/research/lane?date=20261211','/api/v4/research/day?archive_date=20261211','/api/v4/research/a-share/top200-hit?date=20261210','/api/v4/tasks/status?date=20261214','/api/v4/manager-workbench/days/20261211','/api/v4/research/workbench/days/2026-12-10','/api/v4/research/workbench/days/2026-12-10/top200','/api/v4/research/workbench/days/2026-12-10/formula-daily-k/920670.BJ','/openapi.json']
if os.getenv("WIDE"):
 stages="0925 0930_0935 0935_0940 0940_0945 0945_1030 1300_1315 1445_1500 1545_1555".split()
 routes += ['/api/v4/workbench/stage?date=20261211&stage=STAGE_'+k+'&limit=50' for k in stages]
 routes += ['/api/v4/workbench/stage-batch?date=20261211','/api/v4/preselection-pools?date=20261211&limit=200&offset=200','/api/v4/preselection-pools?date=20261211&limit=200&offset=400','/api/v4/preselection-pools?date=20261214&limit=200&offset=0','/api/v4/research/a-share/top200-hit?date=20261211','/api/v4/research/a-share/top200-hit?date=20261214','/api/v4/operations/sop?id=overview','/api/v4/manager-workbench/reviews/20261211','/api/v4/research/workbench/days/2026-12-10/context','/research-panel/workbench.html?mode=current','/manager-selection/','/daily-research-command/','/preview/research-lane.html','/research-panel/legacy-daily.html','/v45/selection/','/v45/research/','/v45/review/']
if os.getenv('TRACE'):tracemalloc.start()
if os.getenv('ONLY'):routes=[routes[int(os.environ['ONLY'])]]
with TestClient(app) as c:
 for i in range(int(sys.argv[1])):
  for path in routes:
   t=time.perf_counter();tracemalloc.reset_peak();before=mem()
   try:
    resp=c.get(path);b=resp.content;code=resp.status_code;size=len(b);sha=hashlib.sha256(b).hexdigest()
    del resp,b
   except Exception as e:
    traceback.print_exc(limit=8);code=0;size=0;sha=str(e)[:160]
   print(json.dumps(dict(pid=os.getpid(),i=i+1,path=path,status=code,size=size,sha=sha,ms=round((time.perf_counter()-t)*1000),before=before,after=mem())),flush=True)
