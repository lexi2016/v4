import os,sys,hashlib,json,datetime,io,csv
from pathlib import Path
sys.path.insert(0,os.environ['M'])
import ops
ops.__path__=[str(Path.cwd()/'backend/main/ops'),*ops.__path__]
from ops import dualcore_freeze as d
assert 'backend/main/ops' in d.__file__
# The tested overlay is rooted at the pinned candidate's actual contracts directory.
d.__file__=str(Path(os.environ['M']).resolve()/'ops/dualcore_freeze.py')
day=datetime.date(2026,12,14)
out=d.readonly_d1_trend(day)
assert out['asof_trade_date']=='2026-12-11' and not out['rows']
assert out['missing_signed_increments']==['2026-12-10','2026-12-11']
print(json.dumps(out))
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
