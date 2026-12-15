from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
from ops.w7_mac import watchdog as w, model_reuse as m

DAY=datetime(2026,12,16,8,30,30,tzinfo=w.TZ)
CODES=['600000','000001']

def put(p,obj):
    return w.save(p,obj)

class Fake:
    def __init__(self):
        self.items={}
        self.sent=[]
        self.pending=False
    def fetch(self,name,day):
        if name.startswith('TOP200_DOT_TARGETS_'):
            obj=dict(trade_date=str(day),target_trade_date=str(day),market='A',producer='TOP200_HUB',codes=CODES,count=2,target_count=2,targets=[dict(code=c,market='A',target_trade_date=str(day)) for c in CODES])
            raw=json.dumps(obj).encode()
            return obj,raw,dict(file_id='1'+'a'*30,file_name=name,bytes=len(raw),sha256=w.digest(raw),parent=w.W7)
        return self.lookup(name,day)
    def confirm_absent(self,name,day):
        if name in self.items:
            raise w.Fault('DELIVERY_PENDING')
    def lookup(self,name,day):
        return self.items.get(name)
    def send(self,p):
        self.sent.append(p.name)
        if self.pending:
            raise w.Fault('DRIVEFS_PENDING')
        raw=p.read_bytes()
        ref=dict(file_id='1'+str(len(self.sent)).zfill(30),file_name=p.name,bytes=len(raw),
                 sha256=w.digest(raw),parent=w.W7)
        self.items[p.name]=(json.loads(raw),raw,ref)
        return ref

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.base=Path(self.tmp.name).resolve()
        self.fake=Fake()
        self.clock=patch.object(w,'now',return_value=DAY)
        self.clock.start()
    def tearDown(self):
        self.clock.stop()
        self.tmp.cleanup()
    def originals(self):
        root=self.base/'primary'/DAY.strftime('%Y%m%d')
        ann={**w.POLICY,'trade_date':str(DAY.date()),'slot':'0827','status':'OBSERVED',
             'observed_at':DAY.replace(minute=27,second=0).isoformat(),'completed_at':DAY.replace(minute=27,second=5).isoformat(),'cninfo_mode':'LIVE',
             'rows':[{'article_id':'a','codes':CODES,'cninfo_matches':[]}], 'cninfo_only':[]}
        morning={**w.POLICY,'trade_date':str(DAY.date()),'slot':'0828','observed_at':DAY.replace(minute=28,second=0).isoformat(),
                 'master':{'master_run_id':'m','count':5000},'errors':[],
                 'news':{'articles':[{'url':'https://www.jiuyangongshe.com/a','body_text':'private'}],
                         'stock_mentions':[{'stock_code':'600000'}]}}
        put(root/'0827'/'ann_research.json',ann)
        put(root/'0828'/'morning_research.json',morning)
    def collect(self,day,codes):
        return dict(status='PASS',count=len(codes),rows=[dict(code=c,gaps=[],em_rows_checked=1) for c in codes])
    def test_recovery_and_receipts(self):
        self.originals()
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,self.collect)
        self.assertEqual(set(e),{'directional','ANN','MORNING','lock_audit','slot_errors','transport_events'})
        self.assertEqual(len(self.fake.sent),6)
        for name,(body,_,_) in self.fake.items.items():
            self.assertIn('20261216',name)
            if name.endswith('.receipt.json'):
                ref=body['files'][0]
                self.assertEqual(ref,self.fake.items[ref['file_name']][2])
        self.assertFalse(any(b'private' in raw for _,raw,_ in self.fake.items.values()))
    def test_missing_original_never_collects_research(self):
        with self.assertRaisesRegex(w.Fault,'MISSING_LOCAL_ANN'):
            w.run_checks(DAY.date(),DAY,self.base,self.fake,self.collect)
    def test_corrupt_natural_receipt_cannot_be_rewrapped(self):
        folder=self.base/'primary'/DAY.strftime('%Y%m%d')/'0825'
        from ops.w7_mac import morning
        stem=morning.stem(DAY.date(),'0825')
        put(folder/(stem+'.json'),{'bad':True})
        put(folder/(stem+'.receipt.json'),{'bad':True})
        self.originals()
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,self.collect)
        self.assertEqual(e['slot_errors']['DIRECTIONAL_0825'],'NATURAL_RECEIPT_INVALID')
        self.assertEqual(e['directional']['source'],'RECOVERY_DELIVERED')
    def natural_fixture(self,slot,remote=False):
        from ops.w7_mac import morning
        day=DAY.date()
        name=morning.stem(day,slot)
        _,_,target=self.fake.fetch('TOP200_DOT_TARGETS_20261216.json',day)
        observed=DAY.replace(minute=int(slot[-2:]),second=5)
        body={**w.POLICY,'trade_date':str(day),'producer':'MAC_PRIMARY','slot':slot,'status':'PASS',
              'mode':'NATURAL_RESEARCH_ONLY','count':len(CODES),'target_id':target['file_id'],
              'target_sha256':target['sha256'],'observed_until':observed.isoformat(),
              'rows':[dict(code=c,gaps=[],em_rows_checked=1) for c in CODES]}
        folder=self.base/'primary'/day.strftime('%Y%m%d')/slot
        bp=put(folder/(name+'.json'),body)
        br=self.fake.send(bp)
        put(bp.with_name(bp.name+'.ack.json'),br)
        rec={**w.POLICY,'schema':'mac.top200.morning.atomic_receipt.v2','trade_date':str(day),
             'producer':'MAC_PRIMARY','slot':slot,'status':'PASS','mode':'NATURAL_RESEARCH_ONLY',
             'count':len(CODES),'target_sha256':target['sha256'],'files':[br],
             'generated_at':observed.replace(second=15).isoformat()}
        rp=put(folder/(name+'.receipt.json'),rec)
        rr=self.fake.send(rp)
        put(rp.with_name(rp.name+'.ack.json'),rr)
        if remote:
            import shutil
            shutil.rmtree(folder)
        return bp,rp
    def test_bad_0825_good_0829(self):
        self.originals()
        bp,rp=self.natural_fixture('0825')
        rp.write_text('{}')
        self.natural_fixture('0829')
        def forbidden(*args):
            self.fail('must reuse the valid 0829')
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,forbidden)
        self.assertEqual(e['directional']['source'],'NATURAL_DELIVERED')
        self.assertIn('DIRECTIONAL_0825',e['slot_errors'])
    def test_remote_natural_before_collection(self):
        self.originals()
        self.natural_fixture('0829',remote=True)
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('recollect'))
        self.assertEqual(e['directional']['source'],'REMOTE_NATURAL_DELIVERED')
    def test_unknown_id_does_not_recollect(self):
        self.originals()
        from ops.w7_mac import morning
        stem=morning.stem(DAY.date(),'0825')
        put(self.base/'primary'/'20261216'/'0825'/(stem+'.json'),{})
        with patch.object(w,'natural_pair',side_effect=w.Fault('INPUT_ID_CHANGED')):
            with self.assertRaisesRegex(w.Fault,'DIRECTIONAL_DELIVERY_UNRESOLVED'):
                w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('recollect'))
    def test_research_timing(self):
        from ops.w7_mac.w7_channel import research_summary
        self.originals()
        p=self.base/'primary'/'20261216'/'0827'/'ann_research.json'
        original,raw=w.read(p)
        summary={**w.POLICY,'schema':'w7.research.summary.v1','trade_date':'2026-12-16',
                 'slot':'0827','kind':'ANN','status':'PASS','original_sha256':w.digest(raw),
                 'original_bytes':len(raw),'evidence':research_summary('ANN',original)}
        sr=json.dumps(summary).encode()
        name='MAC_RESEARCH_ANN_20261216_0827.json'
        ref=dict(file_id='1'+'a'*30,file_name=name,parent=w.W7,bytes=len(sr),sha256=w.digest(sr))
        receipt={k:v for k,v in summary.items() if k not in ('evidence','schema')}
        receipt.update(schema='w7.research.atomic_receipt.v1',files=[ref],
                       generated_at=DAY.replace(minute=27,second=20).isoformat())
        self.assertTrue(w.research(original,summary,receipt,raw,sr,DAY.date(),'0827','ANN',DAY))
        receipt['generated_at']=DAY.replace(minute=27,second=46).isoformat()
        self.assertFalse(w.research(original,summary,receipt,raw,sr,DAY.date(),'0827','ANN',DAY))
        receipt['generated_at']=DAY.replace(minute=28,second=0).isoformat()
        self.assertFalse(w.research(original,summary,receipt,raw,sr,DAY.date(),'0827','ANN',DAY))
    def test_preflight_fallback_only_before_write(self):
        from types import SimpleNamespace
        from ops.w7_mac import w7_channel as c, drive
        class Channel:
            root=Path('/fake')
            via='DriveFS'
            switched=0
            def switch(self):
                self.switched+=1
                self.root=None
                self.via='GWS'
            def send(self,path,wait):
                return {'ok':True}
        ch=Channel()
        backend=w.Backend.__new__(w.Backend);backend.channel=ch;backend.events=[]
        p=put(self.base/'a.json',{'a':1})
        with patch.object(c,'validate'), patch.object(c,'require_new_names'), \
             patch.object(c,'drive_running',return_value=False), \
             patch.object(drive,'call',return_value={'id':w.W7,'capabilities':{'canAddChildren':True}}):
            self.assertEqual(backend.send(p),{'ok':True})
        self.assertEqual(ch.switched,1)
        self.assertEqual(w.read(p.with_name(p.name+'.transport.json'))[0]['via'],'GWS')
        ch=Channel();backend.channel=ch;backend.events=[]
        with patch.object(c,'validate'), patch.object(c,'require_new_names'), \
             patch.object(c,'drive_running',return_value=True), \
             patch.object(ch,'send',side_effect=w.Fault('DRIVEFS_PENDING')):
            with self.assertRaisesRegex(w.Fault,'DRIVEFS_PENDING'):
                backend.send(p)
        self.assertEqual(ch.switched,0)
    def test_confirmed_research_body_only_gets_new_receipt(self):
        from ops.w7_mac.w7_channel import research_summary
        self.originals()
        self.natural_fixture('0829')
        for kind,slot,filename in [('ANN','0827','ann_research.json'),
                                    ('MORNING','0828','morning_research.json')]:
            folder=self.base/'primary'/'20261216'/slot
            original,raw=w.read(folder/filename)
            summary={**w.POLICY,'schema':'w7.research.summary.v1','trade_date':'2026-12-16',
                     'slot':slot,'kind':kind,'status':'PASS','original_sha256':w.digest(raw),
                     'original_bytes':len(raw),'evidence':research_summary(kind,original)}
            p=put(folder/f'MAC_RESEARCH_{kind}_20261216_{slot}.json',summary)
            ref=self.fake.send(p)
            put(p.with_name(p.name+'.ack.json'),ref)
        before=len(self.fake.sent)
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(e['ANN']['source'],'RECOVERED_RECEIPT_DELIVERED')
        self.assertEqual(e['MORNING']['source'],'RECOVERED_RECEIPT_DELIVERED')
        self.assertEqual(len(self.fake.sent)-before,2)
        self.assertTrue(all(n.endswith('.receipt.json') for n in self.fake.sent[before:]))
    def test_remote_research_summary_not_resent(self):
        from ops.w7_mac.w7_channel import research_summary
        self.originals()
        self.natural_fixture('0829')
        folder=self.base/'primary'/'20261216'/'0827'
        original,raw=w.read(folder/'ann_research.json')
        summary={**w.POLICY,'schema':'w7.research.summary.v1','trade_date':'2026-12-16',
                 'slot':'0827','kind':'ANN','status':'PASS','original_sha256':w.digest(raw),
                 'original_bytes':len(raw),'evidence':research_summary('ANN',original)}
        p=put(folder/'MAC_RESEARCH_ANN_20261216_0827.json',summary)
        self.fake.send(p);p.unlink()
        before=len(self.fake.sent)
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(e['ANN']['source'],'RECOVERED_RECEIPT_DELIVERED')
        self.assertNotIn(p.name,self.fake.sent[before:])
    def test_send_stopped_before_write_can_switch_once(self):
        from ops.w7_mac import w7_channel as c, drive
        class Channel:
            root=Path('/fake')
            via='DriveFS'
            calls=0
            def switch(self):
                self.root=None;self.via='GWS'
            def send(self,path,wait):
                self.calls+=1
                if self.calls==1:
                    raise w.Fault('DRIVEFS_STOPPED_BEFORE_WRITE')
                return {'ok':True}
        ch=Channel()
        backend=w.Backend.__new__(w.Backend);backend.channel=ch;backend.events=[]
        p=put(self.base/'b.json',{'a':1})
        with patch.object(c,'validate'), patch.object(c,'require_new_names'), \
             patch.object(c,'drive_running',return_value=True), \
             patch.object(drive,'call',return_value={'id':w.W7,'capabilities':{'canAddChildren':True}}):
            self.assertEqual(backend.send(p),{'ok':True})
        self.assertEqual(ch.calls,2)
        self.assertEqual(ch.via,'GWS')
        self.assertEqual(backend.events,['DRIVEFS_STOPPED_BEFORE_WRITE_TRANSPORT_GWS'])
    def test_directional_confirmed_body_only_receipt(self):
        self.originals()
        bp,rp=self.natural_fixture('0829')
        rp.unlink()
        rp.with_name(rp.name+'.ack.json').unlink()
        self.fake.items.pop(rp.name)
        before=len(self.fake.sent)
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(e['directional']['source'],'RECOVERED_RECEIPT_DELIVERED')
        self.assertNotIn(bp.name,self.fake.sent[before:])
        self.assertTrue(self.fake.sent[before].endswith('.receipt.json'))
    def test_remote_directional_body_only_receipt(self):
        self.originals()
        bp,rp=self.natural_fixture('0829',remote=True)
        self.fake.items.pop(rp.name)
        before=len(self.fake.sent)
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(e['directional']['source'],'RECOVERED_RECEIPT_DELIVERED')
        self.assertNotIn(bp.name,self.fake.sent[before:])
    def test_local_unsubmitted_summary_confirmed_absent(self):
        from ops.w7_mac.w7_channel import research_summary
        self.originals()
        self.natural_fixture('0829')
        folder=self.base/'primary'/'20261216'/'0827'
        original,raw=w.read(folder/'ann_research.json')
        summary={**w.POLICY,'schema':'w7.research.summary.v1','trade_date':'2026-12-16',
                 'slot':'0827','kind':'ANN','status':'PASS','original_sha256':w.digest(raw),
                 'original_bytes':len(raw),'evidence':research_summary('ANN',original)}
        p=put(folder/'MAC_RESEARCH_ANN_20261216_0827.json',summary)
        before=len(self.fake.sent)
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(self.fake.sent[before:].count(p.name),1)
        self.assertEqual(e['ANN']['source'],'RECOVERED_RECEIPT_DELIVERED')
    def test_orphan_research_blocks_other_candidate(self):
        self.originals()
        self.natural_fixture('0829')
        folder=self.base/'primary'/'20261216'/'0827'
        original,raw=w.read(folder/'ann_research.json')
        (folder/'ann_research.json').unlink()
        orphan=put(folder/'MAC_RESEARCH_ANN_20261216_0827.json',{'orphan':True})
        self.fake.send(orphan);orphan.unlink()
        other=dict(original,slot='0820',observed_at=DAY.replace(minute=20,second=0).isoformat(),
                   completed_at=DAY.replace(minute=20,second=5).isoformat())
        put(folder.parent/'0820'/'ann_research.json',other)
        before=len(self.fake.sent)
        with self.assertRaisesRegex(w.Fault,'RESEARCH_DELIVERY_UNRESOLVED'):
            w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(len(self.fake.sent),before)
    def test_valid_local_natural_receipt_only_is_supplemented(self):
        from ops.w7_mac.w7_channel import research_summary
        self.originals()
        self.natural_fixture('0829')
        folder=self.base/'primary'/'20261216'/'0827'
        original,raw=w.read(folder/'ann_research.json')
        summary={**w.POLICY,'schema':'w7.research.summary.v1','trade_date':'2026-12-16',
                 'slot':'0827','kind':'ANN','status':'PASS','original_sha256':w.digest(raw),
                 'original_bytes':len(raw),'evidence':research_summary('ANN',original)}
        bp=put(folder/'MAC_RESEARCH_ANN_20261216_0827.json',summary)
        br=self.fake.send(bp)
        put(bp.with_name(bp.name+'.ack.json'),br)
        rec={**w.POLICY,'schema':'w7.research.atomic_receipt.v1','trade_date':'2026-12-16',
             'slot':'0827','kind':'ANN','status':'PASS','original_sha256':w.digest(raw),
             'original_bytes':len(raw),'files':[br],'generated_at':DAY.replace(minute=27,second=20).isoformat()}
        rp=put(folder/'MAC_RESEARCH_ANN_20261216_0827.receipt.json',rec)
        before=len(self.fake.sent)
        e=w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(e['ANN']['source'],'NATURAL_DELIVERED')
        self.assertIn(rp.name,self.fake.sent[before:])
        self.assertNotIn(bp.name,self.fake.sent[before:])
    def test_bad_research_receipt_blocks_other_candidate(self):
        from ops.w7_mac.w7_channel import research_summary
        self.originals()
        self.natural_fixture('0829')
        folder=self.base/'primary'/'20261216'/'0827'
        original,raw=w.read(folder/'ann_research.json')
        summary={**w.POLICY,'schema':'w7.research.summary.v1','trade_date':'2026-12-16',
                 'slot':'0827','kind':'ANN','status':'PASS','original_sha256':w.digest(raw),
                 'original_bytes':len(raw),'evidence':research_summary('ANN',original)}
        bp=put(folder/'MAC_RESEARCH_ANN_20261216_0827.json',summary)
        br=self.fake.send(bp);put(bp.with_name(bp.name+'.ack.json'),br)
        put(folder/'MAC_RESEARCH_ANN_20261216_0827.receipt.json',{'bad':True})
        other=dict(original,slot='0820',observed_at=DAY.replace(minute=20,second=0).isoformat(),
                   completed_at=DAY.replace(minute=20,second=5).isoformat())
        put(folder.parent/'0820'/'ann_research.json',other)
        before=len(self.fake.sent)
        with self.assertRaisesRegex(w.Fault,'RESEARCH_DELIVERY_UNRESOLVED'):
            w.run_checks(DAY.date(),DAY,self.base,self.fake,lambda *a:self.fail('collect'))
        self.assertEqual(len(self.fake.sent),before)
    def test_delayed_drivefs_id_within_original_channel_wait(self):
        from ops.w7_mac import w7_channel as c
        class Channel:
            root=Path('/fake')
            via='DriveFS'
            calls=0
            def send(self,path,wait):
                self.calls+=1
                self.elapsed=9.2
                if self.elapsed>wait:
                    raise w.Fault('DRIVEFS_PENDING')
                return dict(file_id='1'+'a'*30,file_name=path.name,parent=w.W7,
                            bytes=path.stat().st_size,sha256=w.digest(path.read_bytes()))
        ch=Channel()
        backend=w.Backend.__new__(w.Backend);backend.channel=ch;backend.events=[]
        p=put(self.base/'delayed.json',{'a':1})
        with patch.object(c,'validate'), patch.object(c,'require_new_names'), \
             patch.object(c,'drive_running',return_value=True):
            ref=backend.send(p)
        self.assertTrue(w.ref_ok(ref,p.name,p.read_bytes()))
        self.assertEqual(ch.calls,1)
        self.assertEqual(ch.elapsed,9.2)
        self.assertEqual(w.read(p.with_name(p.name+'.transport.json'))[0]['via'],'DriveFS')
    def test_total_budget_reserves_sixteen_seconds(self):
        calls=[]
        def child(args,seconds):
            calls.append(seconds)
            if args[0]=='--work':
                put(w.slot_folder(DAY.date(),self.base)/'decision.json',dict(status='PASS',evidence={}))
            return None,[]
        with patch.object(w.monotime,'monotonic',return_value=1000), patch.object(w,'bounded',side_effect=child):
            self.assertEqual(w.main([],clock=lambda:DAY,base=self.base),0)
        self.assertEqual(calls[0],74)
        self.assertAlmostEqual(calls[1],89.7)
        self.assertEqual((w.deadline(DAY)-DAY).total_seconds(),90)
    def test_pending_no_retry(self):
        p=put(self.base/'a.json',{'a':1})
        self.fake.pending=True
        with self.assertRaisesRegex(w.Fault,'DRIVEFS_PENDING'):
            w.send_once(p,self.fake,DAY.date())
        with self.assertRaisesRegex(w.Fault,'DELIVERY_PENDING'):
            w.send_once(p,self.fake,DAY.date())
        self.assertEqual(len(self.fake.sent),1)
    def test_existing_ack_and_via(self):
        p=put(self.base/'a.json',{'a':1})
        ref=w.send_once(p,self.fake,DAY.date())
        ack=p.with_name(p.name+'.ack.json')
        ack.write_text(json.dumps(dict(**ref,via='DriveFS')))
        self.assertEqual(w.send_once(p,self.fake,DAY.date()),ref)
        self.assertEqual(len(self.fake.sent),1)
    def test_corrupt_ack(self):
        p=put(self.base/'a.json',{'a':1})
        ref=w.send_once(p,self.fake,DAY.date())
        p.write_text('{}')
        with self.assertRaisesRegex(w.Fault,'ACK_MISMATCH'):
            w.send_once(p,self.fake,DAY.date())
    def test_stale_and_active_lock(self):
        p=self.base/'lock';p.mkdir()
        t=DAY.timestamp()-200;os.utime(p,(t,t))
        fd,a=w.lock_slot(p,DAY)
        try:
            self.assertEqual(a,'STALE_EMPTY_REMOVED')
            with self.assertRaisesRegex(w.Fault,'LOCK_ACTIVE'):
                w.lock_slot(p,DAY)
        finally:
            os.close(fd)
        (p/'evidence').write_text('keep')
        os.utime(p,(t,t))
        with self.assertRaisesRegex(w.Fault,'LOCK_NONEMPTY'):
            w.lock_slot(p,DAY)
    def test_gate_and_cross_day(self):
        self.assertTrue(w.gate(DAY))
        self.assertFalse(w.gate(DAY.replace(day=15)))
        self.assertFalse(w.gate(DAY.replace(second=31)))
        with self.assertRaisesRegex(w.Fault,'OUTSIDE_SLOT'):
            w.run_checks(DAY.date(),DAY+timedelta(days=1),self.base,self.fake,self.collect)
        self.assertEqual(w.main(['--work','2026-12-16'],clock=lambda:DAY,base=self.base),1)
    def test_main_pass_and_timeout(self):
        def child(args,seconds):
            if args[0]=='--work':
                put(w.slot_folder(DAY.date(),self.base)/'decision.json',dict(status='PASS',evidence={'ok':True}))
            return None,[]
        with patch.object(w,'bounded',side_effect=child):
            self.assertEqual(w.main([],clock=lambda:DAY,base=self.base),0)
        with tempfile.TemporaryDirectory() as d:
            with patch.object(w,'bounded',return_value=('TIMEOUT',[])):
                self.assertEqual(w.main([],clock=lambda:DAY,base=Path(d).resolve()),1)
            self.assertTrue(list(Path(d).rglob('*FAIL_CLOSED.receipt.json')))
    def test_plist_and_model_guard(self):
        p=plistlib.loads(plistlib.dumps(w.config('012345abcdef',str(Path.home()/'bin/python'))))
        self.assertEqual(len(p['StartCalendarInterval']),5)
        with self.assertRaisesRegex(ValueError,'LARGE_MODEL_UNKNOWN'):
            m.guard_large(1_000_000_001,'unknown','unknown')
        self.assertIsNone(m.guard_large(1_000_000_000,'unknown','unknown'))
        with self.assertRaisesRegex(ValueError,'SHARED_MODEL_UNAVAILABLE'):
            m.verify(self.base/'missing')
