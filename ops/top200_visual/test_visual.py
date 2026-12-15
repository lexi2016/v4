import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr
import visual as v
from provision import manifest

class Tests(unittest.TestCase):
    def test_plists(self):
        for slot in v.SLOTS:
            d=manifest(slot,"python",Path("elsewhere"))
            self.assertFalse(d["RunAtLoad"] or d["KeepAlive"])
            self.assertEqual([x['Weekday'] for x in d['StartCalendarInterval']],list(range(1,6)))
            self.assertEqual(d["ProgramArguments"][-1],slot)
            self.assertTrue(all(f"{x['Hour']:02}{x['Minute']:02}"==slot for x in d['StartCalendarInterval']))
    def test_clock(self):
        t=datetime(2030,1,7,8,36,tzinfo=v.TZ)
        cal={"year":2030,"known_non_trading_dates":[]}
        self.assertEqual(v.clock_gate(t,"0836",cal),"DUE")
        self.assertEqual(v.clock_gate(t,"0846",cal),"OUTSIDE")
        self.assertEqual(v.clock_gate(t.replace(day=6),"0836",cal),"CLOSED")
        self.assertEqual(v.clock_gate(t.replace(year=2031),"0836",cal),"CALENDAR_UNKNOWN")
    def test_claim_and_exit(self):
        with tempfile.TemporaryDirectory() as folder,patch('sys.argv',['visual','0836','--dry',folder]), \
             patch.object(v,'collect',side_effect=[ValueError("TEST_FAILURE")]) as run, \
             redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            home=Path(folder)
            v.save(home/'calendar.json',{'year':v.now().year,'known_non_trading_dates':[]})
            v.save(home/'config.json',{'calendar_sha256':v.sha((home/'calendar.json').read_bytes())})
            self.assertEqual(v.main(),2)
            self.assertEqual(v.main(),0)
            self.assertEqual(run.call_count,1)
            for sub,status in [('failures','FAILED'),('skips','NOOP')]:
                self.assertEqual(json.loads(next((home/sub).glob('*.json')).read_text())['status'],status)
    def test_drive_collision(self):
        with patch.object(v,'identity',return_value='a'),patch.object(v,'gws',return_value={'files':[{'id':'x'}]}):
            with self.assertRaisesRegex(ValueError,'REMOTE_COLLISION'):
                v.preflight('TEST',dict(account_sha256='a'))
    def test_receipt_last(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(v,'release',return_value={}), \
                patch.object(v,'preflight',return_value=None),patch.object(v,'upload',return_value='test') as push:
            def shot(root,cfg,req):
                (root/req['file']).write_bytes(b'raw')
                (root/req['extra']).write_bytes(b'sheet')
                return {}
            root=Path(folder)
            with patch.object(v,'shot',side_effect=shot),patch.object(v,'evidence',return_value=([],[])):
                report=v.collect(root,{},'0846',v.now(),False)
            self.assertEqual(push.call_count,3)
            self.assertEqual(push.call_args.args[0].name,report['receipt']['name'])
            with self.assertRaises(FileExistsError):
                v.save(push.call_args.args[0],{})
    def test_auth_failure_keeps_capture(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(v,'release',return_value={}), \
                patch.object(v,'preflight',side_effect=ValueError("GWS_GET_FAILED")),patch.object(v,'upload') as send:
            root=Path(folder)
            def shot(root,cfg,req):
                (root/req['file']).write_bytes(b'raw')
                (root/req['extra']).write_bytes(b'sheet')
                return {'localOnly':req['file'],'dateBound':False}
            with patch.object(v,'shot',side_effect=shot),patch.object(v,'evidence',return_value=([],[])):
                with self.assertRaisesRegex(ValueError,'GWS_GET_FAILED'):
                    v.collect(root,{},'0846',v.now(),False)
            send.assert_not_called()
            data=json.loads(next(root.glob('*.local.receipt.json')).read_bytes())
            self.assertEqual(data['data_state'],'UNBOUND_DATE')
            self.assertEqual(data['files'][0]['sha256'],v.sha(b'raw'))
    def test_desktop_preflight(self):
        with patch.object(v,'identity',side_effect=ValueError("GWS_GET_FAILED")),patch.object(v,'desktop',return_value='fs'):
            self.assertEqual(v.preflight('x',{}),'fs')
        with patch.object(v,'identity',return_value='unexpected'),patch.object(v,'desktop') as fallback:
            with self.assertRaisesRegex(ValueError,'WRONG_ACCOUNT'):
                v.preflight('x',dict(account_sha256='valid'))
            fallback.assert_not_called()
    def test_sync_ack(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            dest=root/'dest'
            dest.mkdir()
            p=root/'test.png'
            p.write_bytes(b'raw')
            pin=v.describe(p)
            with patch.object(v,'drive_id',return_value='other'):
                with self.assertRaisesRegex(ValueError,'DRIVE_DESTINATION'):
                    v.sync_upload(p,pin,dest)
            with patch.object(v,'drive_id',side_effect=[v.FOLDER,'1'+'a'*32,v.FOLDER]):
                self.assertEqual(v.sync_upload(p,pin,dest),'1'+'a'*32)
                with self.assertRaises(FileExistsError):
                    v.sync_upload(p,pin,dest)
            self.assertEqual(json.loads((root/'test.png.ack.json').read_bytes())['sha256'],pin['sha256'])
    def test_batch_handles_late_id(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            dest=root/'dest'
            dest.mkdir()
            images=[root/'first.png',root/'second.png']
            for i,path in enumerate(images):
                path.write_bytes(bytes([i]))
            ids=[v.FOLDER,v.FOLDER,'','1'+'b'*32,'1'+'a'*32]
            with patch.object(v,'drive_id',side_effect=ids) as check,patch.object(v.time,'sleep'), \
                    patch.object(v.time,'monotonic',side_effect=[1,2,40]):
                acks=v.sync_batch([(p,v.describe(p)) for p in images],dest)
            self.assertEqual(acks,{'first.png':'1'+'a'*32,'second.png':'1'+'b'*32})
            self.assertEqual(check.call_count,5)
    def test_pending_retains_both(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            dest=root/'dest'
            dest.mkdir()
            images=[root/'first.png',root/'second.png']
            for i,path in enumerate(images):
                path.write_bytes(bytes([i]))
            with patch.object(v,'drive_id',side_effect=[v.FOLDER,v.FOLDER,'','1'+'b'*32]), \
                    patch.object(v.time,'sleep'),patch.object(v.time,'monotonic',side_effect=[1,2,90]):
                with self.assertRaisesRegex(ValueError,'DRIVEFS_PENDING'):
                    v.sync_batch([(p,v.describe(p)) for p in images],dest)
            self.assertEqual(len(list(dest.iterdir())),2)
            pending=json.loads((root/'first.png.pending.json').read_bytes())
            self.assertEqual(pending['unconfirmed'],['first.png'])
            self.assertEqual(pending['acknowledged'],{'second.png':'1'+'b'*32})
    def test_protected_cli(self):
        with patch.object(v,'gws_command',return_value=(['sandbox','-p','guard','cli'],{'USER':'fixture'})), \
                patch.object(v.subprocess,'run',return_value=v.subprocess.CompletedProcess([],0,b'{}')) as run:
            self.assertEqual(v.gws('files','list',{}),{})
            self.assertEqual(run.call_args.args[0][:4],['sandbox','-p','guard','cli'])
            self.assertEqual(run.call_args.kwargs['env'],{'USER':'fixture'})
            self.assertEqual(run.call_args.kwargs['stdin'],v.subprocess.DEVNULL)
    def test_ambiguous_accepted_id_never_resends(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(v,'gws',return_value={'id':'1'+'x'*32}) as send, \
                patch.object(v,'desktop') as fallback:
            img=Path(folder)/'test.png'
            img.write_bytes(b'raw')
            with self.assertRaisesRegex(ValueError,'UPLOAD_UNCERTAIN'):
                v.upload(img,v.describe(img))
            self.assertEqual(send.call_count,1)
            fallback.assert_not_called()
            self.assertFalse(list(Path(folder).glob('*.ack.json')))
    def test_bad_gate(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(v,'HUB',Path(folder)):
            day="2030-01-07"
            p=Path(folder)/"one-shot/20300107-w8r01/0845_NO_PUBLISH_AUDIT_RECEIPT.json"
            p.parent.mkdir(parents=True)
            v.save(p,dict(trade_date=day,status='FAIL_CLOSED_NO_PUBLISH'))
            p.with_suffix('.sha256').write_text('corrupt')
            self.assertFalse(v.evidence('0846',day,False)[1])

if __name__=='__main__':
    unittest.main()
