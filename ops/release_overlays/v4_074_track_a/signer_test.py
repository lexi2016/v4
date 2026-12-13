from pathlib import Path
import os,sys,json,hashlib,datetime,tempfile,shutil,io,csv
sys.path.insert(0,os.environ['M'])
import ops
ops.__path__=[str(Path.cwd()/'backend/main/ops'),*ops.__path__]
from ops import dualcore_freeze as d
assert Path(d.__file__)==Path.cwd()/'backend/main/ops/dualcore_freeze.py'
from unittest.mock import patch
day=datetime.date(2026,12,14)
clock=datetime.datetime(2026,12,14,8,0,10,tzinfo=d.ZONE)
pin=json.loads(Path('evidence/intake-pin.json').read_bytes())
data=Path.cwd()/'box/data'
assert d._session(day)=='2026-12-11'
for fault in ('valid','bad_hash','missing','bad_day','foreign','cross_day','non_session','symlink','out_of_hours'):
 with tempfile.TemporaryDirectory(dir=Path.cwd()/'box') as tmp:
  root=Path(tmp)/'data';shutil.copytree(data,root)
  other=Path(tmp)/'other';other.mkdir()
  sub=root/'preselection_pools/20261214'
  p={**pin}
  if fault=='bad_hash':p['sha256']='1'*64
  if fault=='bad_day':p['signal_date']='2026-12-10'
  if fault=='missing':(sub/'dualcore/OLD28_R1.csv').unlink()
  if fault=='symlink':
   q=sub/'dualcore/OLD28_R1.csv'
   q.rename(other/q.name);q.symlink_to(other/q.name)
  use=clock.replace(hour=9) if fault=='out_of_hours' else clock
  with patch.object(d,'DATA',root),patch.object(d,'SOURCE',root/'dualcore'),patch.object(d,'now',return_value=use),patch.dict(os.environ,{'V4_DUALCORE_INTAKE_PIN':json.dumps(p),'V4_DUALCORE_CONFIG_PIN':''}),patch.object(d.subprocess,'run',side_effect=AssertionError):
   if fault=='non_session':
    assert d.inputs(day-datetime.timedelta(days=1))['status']=='NOOP_NON_TRADING_DAY';print(fault,'NOOP');continue
   try:r=d.issue(other if fault=='foreign' else root,'20261211' if fault=='cross_day' else '20261214')
   except (ValueError,OSError,KeyError) as exc:
    assert fault in ('bad_hash','bad_day','foreign','symlink','missing')
    assert not (root/'dualcore_freeze').exists() and not list(other.glob('dualcore_freeze'))
    print(fault,type(exc).__name__,str(exc)[:50]);continue
   if fault in ('cross_day','out_of_hours'):
    assert r['status']=='NOT_DUE' and not (root/'dualcore_freeze').exists();print(fault,'NOT_DUE');continue
   assert fault=='valid' and r['status']=='PIT_UNCERTIFIED' and r['legs']=={'OLD28_R1':'BLOCKED_NON_R1'}
   rc=json.loads((sub/'OLD28_R1.receipt.json').read_bytes())
   raw=(sub/'OLD28_R1.csv').read_bytes()
   assert raw==b'ts_code\n' and rc['trade_date']=='2026-12-14' and rc['signal_date']=='2026-12-11' and rc['market']=='A'
   assert rc['bytes']==8 and rc['row_count']==0 and rc['status']=='BLOCKED_NON_R1' and rc['sha256']==hashlib.sha256(raw).hexdigest() and rc['pit_certified'] is False
   assert not (sub/'B1-60.csv').exists() and d.issue(root,'20261214')['status']=='ALREADY_CLAIMED'
   assert d.readonly_d1_trend(day)['status']=='CANNOT_CONFIRM'
   print('OFFLINE_ONLY simulated 08:00',rc['status'],rc['bytes'],rc['sha256'],'B1 remains research only')
for name in ['/invalid', '../parent','target/../../foo','nested/VAULT/example']:
 try:d._file(name,{'bytes':2})
 except ValueError:pass
 else:raise AssertionError
print('invalid managed inputs 4/4 denied')
base=dict(target_trade_date='2026-12-14',asof_trade_date='2026-12-11',market='A')
info=dict(signal_date='2026-12-11',regime='R3')
row=dict(ts_code='600000.SH',market='A',signal_date='2026-12-11',white_line=3,yellow_line=3,
         yellow_line_lag5=2,ma20=1,ma60=1,amount_cny=4250,data_available_at='2026-12-11T17:15:00+08:00')
for fault in ('positive','missing','mixed','foreign','time','future','nan','duplicate','unknown_amount','blank'):
    j=dict(row)
    if fault=='missing': del j['yellow_line_lag5']
    if fault=='mixed': j.update(trade_date='2026-12-10')
    if fault=='foreign': j.update(ts_code='00700.HK')
    if fault=='time':j.update(data_available_at='2026-12-11T17:15:00')
    if fault=='future':j.update(data_available_at='2026-12-14T08:31:00+08:00')
    if fault=='nan':j.update(white_line='NaN')
    if fault=='unknown_amount':j['amount']=j.pop('amount_cny')
    if fault=='blank':j.update(data_available_at='')
    s=io.StringIO()
    writer=csv.DictWriter(s,fieldnames=list(j));writer.writeheader();writer.writerow(j)
    if fault=='duplicate':writer.writerow(j)
    try: r=d._project_trend(base,s.getvalue().encode(),info,dict(files={}))
    except ValueError:
        assert fault in ('mixed','foreign','time','future','nan','duplicate'),fault
    else:
        assert fault in ('positive','missing','unknown_amount','blank')
        assert r["status"]=="CANNOT_CONFIRM" and r["provider_available_at"] is None
        assert r["clock_scope"]=="CANNOT_CONFIRM" and r["data_available_at"] is None
        assert r['rows'][0]["data_available_at"] is None and r['rows'][0]["status"]=="CANNOT_CONFIRM"
        assert r["source_data_available_at"]== (None if fault=="blank" else row["data_available_at"])
        assert "data_available_at" in r["rows"][0]["missing"]
        if fault=='blank':assert r['data_available_at'] is None
print('10 D1 fixture cases pass')
