from datetime import date,datetime
import json
from pathlib import Path
import sys
from unittest.mock import patch
import pytest

from ops.w7_mac import morning as m, w7_channel as c, agents
from ops.w7_mac.drive import digest,save,Fault

DAY=date(2026,12,16)
CODES=['600156']
TARGET={'file_id':'target','sha256':'a'*64}


def at(h,minute,second=0):
    return datetime(2026,12,16,h,minute,second,tzinfo=m.TZ)


def test_slots():
    assert m.slot_at(at(8,24))=='0824'
    assert m.slot_at(at(8,15))=='0815' and m.slot_at(at(8,28))=='0828'
    assert m.slot_at(at(8,25))==m.slot_at(at(8,26,59))=='0825'
    assert m.slot_at(at(8,29))==m.slot_at(at(8,32,59))=='0829'
    assert m.slot_at(at(8,33))==m.slot_at(at(8,43,59))=='FAIL_CLOSED'
    for t in [at(8,45),at(9,10),at(9,35),at(8,25).replace(day=15),at(8,29).replace(day=19)]:
        assert m.slot_at(t)=='OFF'


def test_calendar():
    job=agents.config('am','a'*12,sys.executable)
    daily=[x for x in job['StartCalendarInterval'] if 'Weekday' not in x]
    assert daily==[dict(Hour=21,Minute=30),dict(Hour=23,Minute=30)]
    assert sorted((x['Weekday'],x['Hour'],x['Minute']) for x in job['StartCalendarInterval'] if 'Weekday' in x)==[
        (w,8,k) for w in range(1,6) for k in [25,29]]
    pm=agents.config('pm','b'*12,sys.executable)['StartCalendarInterval']
    assert sorted((x['Weekday'],x['Hour'],x['Minute']) for x in pm)==[
        (w,h,k) for w in range(1,6) for h,k in [(8,0),(8,15),(8,20),(8,24),(8,27),(8,28),(16,30),(17,30)]]
    assert job['ProgramArguments'][-1].endswith('ops.w7_mac.morning')
    assert agents.config('pm','b'*12,sys.executable)['ProgramArguments'][-1].endswith('ops.w7_mac.run pm')


@pytest.fixture
def storage(tmp_path,monkeypatch):
    root=tmp_path/'mock'
    root.mkdir()
    monkeypatch.setattr(c,'validate',lambda p:None)
    monkeypatch.setattr(c,'drive_running',lambda:True)
    monkeypatch.setattr(c,'item_id',lambda p:'1'+digest(p.name.encode())[:32])
    channel=c.Channel.__new__(c.Channel)
    channel.root=root
    channel.fs_required=True
    monkeypatch.setattr(c,'output_channel',lambda:channel)
    monkeypatch.setattr(c,'now',lambda:at(8,25,5))
    monkeypatch.setattr(m,'now',lambda:at(8,29,3))
    return channel,tmp_path/'out'


def pair(channel,folder):
    data=dict(trade_date=str(DAY),producer=m.OWNER,slot='0825',mode=m.MODE,
              count=1,status='PASS',target_sha256=TARGET['sha256'],target_id='target',
              rows=[dict(code=CODES[0],gaps=[],em_rows_checked=2)])
    return c.publish(channel,folder,m.stem(DAY,'0825'),data)


def test_fresh_skip_and_no_rewrite(storage):
    channel,folder=storage
    pair(channel,folder)
    assert m.fresh(channel,DAY,CODES,TARGET)
    assert not m.fresh(channel,DAY,CODES,{**TARGET,'sha256':'b'*64})
    assert not m.fresh(channel,DAY,['300977'],TARGET)
    with patch.object(m,'Channel',return_value=channel),patch.object(channel,'targets',return_value=(CODES,TARGET)),patch('ops.w7_mac.notices.collect') as collect:
        assert m.execute(folder,DAY,'0829')==0
        collect.assert_not_called()
    assert list(folder.glob('SKIP_ALREADY_FRESH*'))
    with pytest.raises(Fault,match='DEST_EXISTS'):
        channel.send(folder/(m.stem(DAY,'0825')+'.json'))


@pytest.mark.parametrize('fault',['partial','wrong_date','bad_hash','altered','no_receipt'])
def test_stale(storage,fault):
    channel,folder=storage
    pair(channel,folder)
    mark=next(channel.root.glob('*.receipt.json'))
    r=json.loads(mark.read_text())
    if fault=='partial':
        r['status']='PARTIAL'
    elif fault=='wrong_date':
        r['trade_date']='2026-12-15'
    elif fault=='bad_hash':
        r['files'][0]['sha256']='b'*64
    elif fault=='altered':
        (channel.root/(m.stem(DAY,'0825')+'.json')).write_text('{}')
    mark.write_text(json.dumps(r))
    if fault=='no_receipt':
        mark.unlink()
    assert not m.fresh(channel,DAY,CODES,TARGET)


def test_no_blind_fallback(storage,monkeypatch):
    channel,folder=storage
    monkeypatch.setattr(c,'item_id',lambda p:'')
    with patch.object(c.drive,'upload') as upload,pytest.raises(Fault,match='PENDING'):
        channel.send(save(folder/'pending.json',{'ok':1}),0)
    upload.assert_not_called()


def test_wrong_folder(storage):
    with patch.object(c,'VISUAL') as v,patch.object(c,'desktop',side_effect=Fault('WRONG_DRIVEFS_FOLDER')),patch.object(c.Channel,'account') as account:
        v.read_text.return_value=json.dumps({'account_sha256':'a'*64})
        with pytest.raises(Fault,match='WRONG_DRIVEFS_FOLDER'):
            c.Channel()
        account.assert_not_called()


def test_fallback():
    with patch.object(c,'VISUAL') as v,patch.object(c,'desktop',return_value=None),patch.object(c.Channel,'account',return_value='fixture'):
        v.read_text.return_value=json.dumps({'account_sha256':digest(b'fixture')})
        assert c.Channel().via=='GWS'
        with pytest.raises(Fault,match='DRIVEFS_REQUIRED'):
            c.Channel(True)


def test_late_receipt(tmp_path,monkeypatch):
    monkeypatch.setattr(m,'BASE',tmp_path)
    monkeypatch.setattr(m,'now',lambda:at(8,41))
    assert m.main([])==1
    assert len(list(tmp_path.rglob('FAIL_CLOSED*.receipt.json')))==1


@pytest.mark.parametrize('status',['PASS','PARTIAL'])
def test_partial_never_publishes(storage,status):
    channel,folder=storage
    obj=dict(status=status,count=2,rows=[dict(code='600156',em_rows_checked=1,gaps=[]),
             dict(code='000721',gaps=['CLOCK_MISSING'])])
    with patch.object(m,'Channel',return_value=channel),patch.object(channel,'targets',return_value=(['600156','000721'],TARGET)),patch('ops.w7_mac.notices.collect',return_value=obj),patch.object(m,'publish') as pub:
        assert m.execute(folder,DAY,'0829')==1
        pub.assert_not_called()
        assert list(folder.glob('FAIL_CLOSED*.receipt.json'))
        assert (folder/'partial_evidence.json').exists()


def test_gws_os_identity_and_unlink_guard(tmp_path,monkeypatch):
    import os
    from types import SimpleNamespace
    h=tmp_path
    cfg=h/'.config/gws'
    cfg.mkdir(parents=True,mode=0o700)
    stub=cfg/'credentials.enc'
    stub.write_text('local-test-only')
    stub.chmod(0o600)
    cli=h/'.local/bin/gws-mac35-0.22.5'
    cli.parent.mkdir(parents=True)
    cli.write_text('test binary')
    cli.chmod(0o700)
    monkeypatch.setenv('HOME',str(h))
    monkeypatch.delenv('USER',raising=False)
    monkeypatch.delenv('LOGNAME',raising=False)
    monkeypatch.setattr(c.drive.pwd,'getpwuid',lambda uid:SimpleNamespace(pw_dir=str(h),pw_name='test-owner'))
    with pytest.raises(Fault,match='GWS_BINARY'):
        c.drive.protected_command('files','list',{})
    monkeypatch.setattr(c.drive,'digest',lambda b:'0f27b8b0815bf09cdf95da48d3c604f05ceb8f16bf5c9f0ba355b1f957cdd47e')
    for resource,method in [('files','list'),('files','create'),('about','get')]:
        args,env=c.drive.protected_command(resource,method,{})
        assert args[:2]==['/usr/bin/sandbox-exec','-p']
        assert 'deny file-write-unlink' in args[2]
        assert all(str(cfg/f) in args[2] for f in ['credentials.enc','token_cache.json','sa_token_cache.json'])
        assert env['USER']==env['LOGNAME']=='test-owner' and env['HOME']==str(h)
        assert env['GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND']=='keyring'
        assert env['GOOGLE_WORKSPACE_CLI_CONFIG_DIR']==str(cfg)
    stub.chmod(0o644)
    with pytest.raises(Fault,match='GWS_STORAGE'):
        c.drive.protected_command('files','list',{})
