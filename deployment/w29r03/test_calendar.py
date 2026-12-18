from datetime import datetime, timedelta
import tempfile,sys,json,os,io,contextlib,runpy,plistlib
from pathlib import Path
from unittest.mock import patch,Mock
from ops import run_scheduled_slot as s,dualcore_freeze as dc
from ops.minute_daily import refresh
from ops.minute_hook import due
from infrastructure.scheduling import executor_registry_research as research
from contracts.trading_calendar import previous_session,load_market_calendar
from infrastructure.weekend_risk import BJT,next_pair
from infrastructure.dualcore_intake import _certified_panel
w=Path.cwd()
base=Path(os.environ["V"])
job=plistlib.loads(Path(os.environ["P"]).read_bytes())
file=base/"ops/export_align.py" if os.getenv('POST_INSTALL') else w/"extra/ops/export_align.py"
export=runpy.run_path(str(file))
data=base/'state/data/preselection_pools/20261221'
from hashlib import sha256
def pins():
 return {str(f):sha256(f.read_bytes()).hexdigest() for p in [data,base/'state/data/current'] for f in p.rglob('*.json') if f.is_file()}
before=pins()
assert any('premarket_pool' in k for k in before)
rows=[]
for day in ('20261219','20261220'):
 d=datetime.strptime(day,'%Y%m%d').replace(tzinfo=BJT)
 assert next_pair(d)==('20261218','20261221')
 assert dc.inputs(d.date())=={'status':'NOOP_NON_TRADING_DAY'}
 with tempfile.TemporaryDirectory(dir=w/'cases') as tmp:
  root=Path(tmp)
  with patch.object(dc,'now',return_value=d.replace(hour=8)):
   assert dc.issue(root,day)['status']=='NOOP_NON_TRADING_DAY'
  for mins in range(1440):
   t=d+timedelta(minutes=mins)
   assert due(t)!='minutes'
  assert refresh(day,d.replace(hour=17,minute=25),root=root)['status']=='SKIP_NON_TRADING_DAY'
  for slot in job['StartCalendarInterval']:
   class Clock(datetime):
    @classmethod
    def now(cls,tz=None):return d.replace(hour=slot['Hour'],minute=slot['Minute'])
   out=io.StringIO()
   with patch.dict(os.environ,job['EnvironmentVariables']),patch.object(export['dt'],'datetime',Clock),patch.object(sys,'argv',['align',job['ProgramArguments'][-1]]),patch.object(os,'execv',side_effect=AssertionError()),contextlib.redirect_stdout(out):
    export["main"]()
   assert json.loads(out.getvalue())['status']=='SKIP_NON_TRADING_DAY'
  assert not list(root.iterdir())
  for slot in s.ALL_SLOTS:
   dates=s.compute_dates(business_date=day,slot=slot)
   q=s.DispatchRequest(**dates,slot=slot,mode=s.DispatchMode.LIVE)
   cat=s._catalog_for_slot(slot)
   r=s.dispatch_due(q,cat,s._noop_executor,dry_run=True)
   ids=r.selected_workload_ids
   assert r.status in s.ZERO_EXIT_STATUSES and set(ids)<={'us_market_digest','zsxq_0830','hourly_research'},(day,slot,r)
   if slot in ('0830','0900'):
    guard=Mock()
    result=research._refresh_opening_research_pool(guard,q,{'status':'SUCCEEDED'})
    assert result["preselection_refresh"]["status"]=="SKIP_NON_TRADING_DAY" and not guard.method_calls
   if slot=='1530':
    assert research._hourly_research(Mock(),q)["skip_reason"]=="SKIP_NON_TRADING_DAY"
   rows.append(dict(day=day,slot=slot,selected=ids,raw=r.status,skipped=[i.workload_id for i in cat.workloads if slot in i.slots and i.workload_id not in ids]))
print('PASS weekends',len(rows),'slots, 16 export triggers, 2880 ticks, zero claims')
assert s.next_trade_day("20261218")=="20261221"
cal=load_market_calendar()
for clock in ('0800','0925','1505','1700','1720'):
 t=datetime.strptime('20261221'+clock,'%Y%m%d%H%M').replace(tzinfo=BJT)
 for market in ('a_share','hk_connect'):
  assert previous_session(cal,t.strftime('%Y%m%d'),market=market)=='20261218'
 info=dc.inputs(t.date())
 assert info["signal_date"]=="2026-12-18"
 _,p=_certified_panel(info["increment"],info["signal_date"])
 assert p["source_status"]=="ASOF_PREFIX_VERIFIED" and len(p["observed_prefixes"])==5571
 print(clock,info["signal_date"],p["source_status"],'next target',next_pair(t))
assert pins()==before
Path('evidence/'+('weekend-live' if os.getenv('POST_INSTALL') else 'weekend')+'.json').write_text(json.dumps(rows,indent=2))
print('PASS T-1 both markets 5/5, preserved',len(before),'pool/current hashes')
