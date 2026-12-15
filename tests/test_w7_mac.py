import json
import sys
from datetime import date,datetime,time,timedelta
from pathlib import Path
from unittest.mock import patch
import pytest

from ops.w7_mac import drive, notices, run, movers, agents

DAY=date(2026,12,14)
def at(h,m,s=0):
    return datetime(2026,12,14,h,m,s,tzinfo=drive.TZ)


def test_calendars_portable():
    for job,n in [('am',12),('pm',40)]:
        config=agents.config(job,'ab0123456789',Path.home()/'other dir/python')
        assert len(config['StartCalendarInterval'])==n
        assert not config['RunAtLoad'] and not config['KeepAlive']
        assert str(Path.home()) not in str(config)
        assert set(x['Weekday'] for x in config['StartCalendarInterval'] if 'Weekday' in x)==set(range(1,6))


def test_guard():
    assert run.window('am',at(8,29))[1:]==(at(8,29,30),at(8,33))
    assert run.window('am',at(8,32,59))
    for t in (at(8,33),at(8,45),at(9,10),at(9,35),at(8,29)-timedelta(days=1)):
        assert not run.window('am',t) and not run.window('pm',t)
    assert run.window('pm',at(16,30))[0]=='1630'
    assert run.window('pm',at(17,30))[0]=='1730'
    assert not run.window('pm',at(17,38))


def test_clock():
    for tm in [time(8),time(8,30)]:
        stamp=datetime.combine(DAY,tm,drive.TZ)
        assert notices.within(stamp,DAY,tm,at(18,0))
        assert not notices.within(stamp+timedelta(milliseconds=1),DAY,tm,at(18,0))
        assert not notices.within(None,DAY,tm,at(18,0))
    assert not notices.within(at(8,29,59),DAY,time(8,30),at(8,29,31))
    assert not notices.within(at(8,4),DAY,time(8),at(18,0))


def test_plans():
    assert notices.ranges('减持期间 2026 年 11月2日～2027年2月1日',DAY)[0]['original_window_includes_day']
    assert not notices.ranges('回购期间2026年9月10日至2027年2月1日',DAY)
    assert not notices.ranges('减持期间 2026年8月1日—2026年10月30日',DAY)[0]['original_window_includes_day']
    assert not notices.ranges('减持期间为公告后十五个交易日之后六个月',DAY)


def dot():
    f={'id':'ref','size':'12','sha256Checksum':'a'*64,'name':'DOT_TOP200_20261214.json'}
    r={'schema':'dot.top200.precise_check.atomic_receipt.v1','status':'PASS','trade_date':str(DAY),
       'files':[dict(file_id='ref',file_name=f['name'],bytes=12,sha256='a'*64)]}
    return r,{'ref':f,'receipt':dict(name='DOT_TOP200_20261214.receipt.json',id='receipt',size='500',mimeType='application/json')}


def test_noop_and_faults():
    r,items=dot()
    with patch.object(drive,'inventory',return_value=items),patch.object(drive,'read',return_value=r):
        assert drive.preflight(DAY)['status']=='NOOP_DOT_OK'
    for change in [dict(status='PARTIAL'),dict(mode='DRILL'),dict(trade_date='2026-12-13'),
                   dict(target_trade_date='2026-12-15'),dict(files=[]),dict(market='HK')]:
        assert not drive.valid_dot({**r,**change},str(DAY),items)
    items['ref']['sha256Checksum']='b'*64
    assert not drive.valid_dot(r,str(DAY),items)
    with patch.object(drive,'inventory',return_value={'x':dict(name='TOP200_DOT_TARGETS_20261213.json')}):
        with pytest.raises(drive.Fault,match='MISSING_TODAY'):
            drive.preflight(DAY)


def test_target_rejects_stale_wrong_market():
    t=dict(producer='TOP200_HUB',market='A',trade_date=str(DAY),target_trade_date=str(DAY),
           codes=['600156'],targets=[dict(code='600156',market='A',target_trade_date=str(DAY))],
           count=1,target_count=1)
    assert drive.targets(t,str(DAY))==['600156']
    for d in [dict(market='HK'),dict(count=2),dict(target_trade_date='2026-12-15')]:
        with pytest.raises(drive.Fault):
            drive.targets({**t,**d},str(DAY))


def test_backup():
    x=dict(title='notice',source_url='em',notice_date=str(DAY),time=at(8,4))
    with patch.object(notices,'cn_list',side_effect=TimeoutError),patch.object(notices,'em_list',return_value=[x]):
        r=notices.check('600156',{},DAY,False,at(8,29,30))
        assert r['route']=='EASTMONEY_TimeoutError'
        assert not r['events'][0]['before_0800'] and r['events'][0]['before_0830']


def test_publish_and_401(tmp_path):
    obj=dict(slot='1630',status='PARTIAL',producer='MAC_POSTMARKET',trade_date=str(DAY),count=1)
    with patch.object(drive,'call',side_effect=drive.Fault('GWS_create_401')):
        with pytest.raises(drive.Fault,match='401'):
            drive.publish(tmp_path,'fail',obj)
    assert (tmp_path/'fail.json').is_file() and not (tmp_path/'fail.receipt.json').exists()
    with patch.object(drive,'call',side_effect=[{'id':'abcdefghijk1'},{'id':'abcdefghijk2'}]) as calls:
        drive.publish(tmp_path,'ok',obj)
    assert calls.call_count==2
    r=json.loads((tmp_path/'ok.receipt.json').read_text())
    assert r['files'][0]['sha256']==drive.digest((tmp_path/'ok.json').read_bytes())
    assert r['status']=='PARTIAL' and not r['orders_sent']
    with pytest.raises(drive.Fault):
        drive.save(tmp_path/'unsafe.json',{'password':'dummy'})


def test_failed_delivery_visible(tmp_path):
    with patch.object(run,'now',return_value=at(8,33)):
        assert run.guarded('am','082930',DAY,at(8,33),tmp_path)==1
    assert json.loads((tmp_path/'failure.json').read_text())['error']=='NO_BUDGET'


def test_supplement_no_downgrade():
    prior=dict(trade_date=str(DAY),slot='1630',producer='MAC_POSTMARKET',rows=[
        dict(code='600156',name='A',driver_source='JYGS_ACTION',driver_fact='one',source_url='x',evidence_type='SOURCE_ATTRIBUTION')])
    obj=dict(trade_date=str(DAY),rows=[dict(code='600156',name='A',driver_source='EM_BOARD')])
    run.merge_pm(obj,prior)
    assert obj['rows'][0]['driver_fact']=='one'
    assert obj['coverage']=={'JYGS_ACTION':1}


def test_duplicate_rank_rejected():
    page={'data':{'total':5000,'diff':[dict(f12='600156',f14='name',f3=1,f13=1,f297=20261214,
                                      f124=at(15,0).timestamp())]*100}}
    with patch.object(movers,'request') as request:
        request.return_value.json.return_value=page
        request.return_value.content=b'test'
        with pytest.raises(drive.Fault,match='RANK_DUP'):
            movers.ranking(DAY)


def test_watchdog_owns_process_group(tmp_path):
    from subprocess import Popen
    import time as clock
    def slow(*args, **kw):
        return Popen([sys.executable,'-B','-c','import time; time.sleep(8)'],**kw)
    start=clock.monotonic()
    with patch.object(run.subprocess,'Popen',side_effect=slow):
        rc=run.guarded('am','082930',DAY,drive.now()+timedelta(seconds=.65),tmp_path)
    assert rc==1 and clock.monotonic()-start<2
    assert 'HARD_STOP' in (tmp_path/'failure.json').read_text()


def test_noop_no_network_effects(tmp_path):
    with patch.object(run,'preflight',return_value=dict(status='NOOP_DOT_OK',receipt_id='id')),patch.object(run,'publish') as pub:
        assert run.work('am','082930',DAY,tmp_path)==0
        pub.assert_not_called()
    assert json.loads((tmp_path/'result.json').read_text())['status']=='NOOP_DOT_OK'


def test_result_exit_codes(tmp_path):
    for status,rc in [('PASS',0),('PARTIAL',2)]:
        with patch.object(movers,'collect_post',return_value={'status':status,'rows':[],'jygs':{}}),patch.object(run,'publish',return_value={'id':'ack'}):
            assert run.work('pm','1630',DAY,tmp_path/status)==rc
            assert json.loads((tmp_path/status/'result.json').read_text())['status']==status


def test_group_no_cross_issuer():
    raw={'announcements':[dict(secCode='600156',orgId='other')],'hasMore':False,'totalRecordNum':1}
    with patch.object(notices,'request') as query:
        query.return_value.json.return_value=raw
        with pytest.raises(drive.Fault,match='CN_ISSUER'):
            notices.cn_group(['600156'],{'600156':'issuer'},DAY,DAY)


def test_bad_list_nonreceipt():
    with patch.object(drive,'inventory',return_value={'s':dict(name='MAC_BACKUP_20261214.receipt.json')}),patch.object(drive,'read') as get:
        with pytest.raises(drive.Fault,match='MISSING_TODAY'):
            drive.preflight(DAY)
        get.assert_not_called()


def test_dot_must_be_atomic_and_bind_real_payload():
    r,items=dot()
    assert drive.valid_dot(r,str(DAY),items)
    for schema in ['dot.top200.generic.v1','dot.top200.v1','unknown']:
        assert not drive.valid_dot({**r,'producer':'DOT','schema':schema},str(DAY),items)
    for name in ['misc_20261214.json','TOP200_DOT_TARGETS_20261214.json',
                 'DOT_TOP200_SCHEDULE_20261214.json','DOT_TOP200_MANIFEST_20261214.json']:
        r['files'][0]['file_name']=items['ref']['name']=name
        assert not drive.valid_dot(r,str(DAY),items)


def test_history_separate_from_today_including_original_plans():
    old=at(15,0)-timedelta(days=1)
    assert not notices.within(old,DAY,time(8,30),at(18,0))
    rows=[dict(title='减持股份计划公告',source_url='em',notice_date=str(DAY),time=old),
          dict(title='new',source_url='em2',notice_date=str(DAY),time=at(8,4))]
    with patch.object(notices,'em_list',return_value=rows),patch.object(notices,'plan_pdf',return_value={'windows':[{}]}):
        data=notices.check('600156',{},DAY,True,at(8,29,30))
    assert [x['title'] for x in data['events']]==['new']
    assert not data['events'][0]['before_0800'] and data['events'][0]['before_0830']
    assert len(data['prior_notices'])==len(data['original_plans'])==1
    assert all('before_0830' not in row for row in data['prior_notices']+data['original_plans'])
