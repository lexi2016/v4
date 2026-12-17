"""Exercise staged source and existing authority loader; no provider or live write."""
import io,json,os,sys,hashlib,struct,zipfile,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime,timezone
root=Path(os.environ['M'])
stage=Path(os.environ.get('STAGE_ROOT',root))
sys.path.insert(0,str(root))
import ops,ops._a_share_daily_sync_parts as parts
ops.__path__=[str(stage/'ops'),*ops.__path__]
parts.__path__=[str(stage/'ops/_a_share_daily_sync_parts'),*parts.__path__]
from ops import research_panel_daily_source as src
from ops._a_share_daily_sync_parts import official_daily_package as pkg
from ops.a_share_daily_sync import pack_hq_bar
assert Path(src.__file__).is_relative_to(stage) and Path(pkg.__file__).is_relative_to(stage)
DAY=20261217
keys=[(0,'000001'),(1,'600000'),(2,'920627')]
class Clock(datetime):
    @classmethod
    def now(cls,tz=None):
        return cls(2026,12,17,7,40,30,tzinfo=timezone.utc)
def makebar():
    return dict(year=2026,month=12,day=17,hour=15,minute=0,open=10.01,high=11.,low=9.,close=10.22,vol=90.,amount=89000.)
class Api:
    def connect(self,*a,**kw):return True
    def disconnect(self):pass
    def get_security_bars(self,cat,market,code,start,n):
        assert (cat,start,n)==(9,0,1)
        return [makebar()]
def synthetic():
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w')as z:
        for (_,code),m in zip(keys,['sz','sh','bj']):
            rec=bytearray(150);rec[:6]=code.encode();rec[40:44]=b'test'
            bar=bytearray(512);struct.pack_into('<5d',bar,4,10.,10.01,11.,9.,10.22)
            struct.pack_into('<Q',bar,56,9031);struct.pack_into('<d',bar,72,89003.)
            z.writestr(m+'261217.cod',rec);z.writestr(m+'261217.md1',bar)
    return buf.getvalue()
class Response(io.BytesIO):
    def geturl(self):return pkg.SOURCE_URL.format(date=DAY)
class Run(unittest.TestCase):
    def test_three(self):
        q=src._hq_close(DAY,keys,['127.0.0.1'],factory=Api)
        self.assertEqual(len(q['prices']),3)
        rows,_=pkg.parse_package(synthetic(),DAY)
        before={k:pack_hq_bar(row[0])for k,row in rows.items()}
        q['prices']['1:600000'][1]+=1
        out=pkg._use_confirmed_prices(rows,q,{'sha256':'a'*64})
        self.assertEqual(out['matched'],2)
        self.assertEqual(out['price_conflicts'],['1:600000'])
        self.assertNotIn('price_source',rows[1,'600000'][1])
        self.assertEqual(rows[2,'920627'][1]['price_source'],'PYTDX_HQ_DAILY')
        self.assertEqual({k:pack_hq_bar(v[0])for k,v in rows.items()},before)
    def test_wrong_date_id_bar(self):
        for bad in [dict(day=16),dict(hour=14),dict(market=3),dict(code='000002'),dict(open=13.),dict(vol=0),dict(amount=float('nan')),dict(high=11.001)]:
            with patch.object(Api,'get_security_bars',return_value=[dict(makebar(),**bad)]):
                self.assertFalse(src._hq_close(DAY,[keys[0]],['127.0.0.1'],factory=Api)['prices'])
    def test_connection(self):
        from pytdx.errors import TdxConnectionError
        with patch.object(Api,'connect',side_effect=TdxConnectionError('drop')):
            q=src._hq_close(DAY,keys,['127.0.0.1'],factory=Api)
            self.assertEqual((q['unfilled'],q['reconnects']),(3,2))
        with patch.object(Api,'get_security_bars',side_effect=[[makebar()],OSError(),[makebar()],[makebar()]])as call:
            q=src._hq_close(DAY,keys,['127.0.0.1'],factory=Api)
            self.assertEqual(q['unfilled'],0)
            self.assertEqual([x.args[2] for x in call.call_args_list],['000001','600000','600000','920627'])
        self.assertTrue(src._hq_close(DAY,keys,['127.0.0.1'],factory=Api,seconds=0)['deadline_reached'])
    def test_entry(self):
        with tempfile.TemporaryDirectory()as t:
            folder=Path(t).resolve()
            for (_,code),m in zip(keys,['sz','sh','bj']):
                day=folder/'vipdoc'/m/'lday'/(m+code+'.day')
                day.parent.mkdir(parents=True);day.touch()
            with patch.dict(os.environ,V4_RESEARCH_PANEL_A_TDX_ROOT=str(folder)),patch.object(src,'datetime',Clock),patch.object(src,'POLICY_PATH',root/'contracts/a_share_daily_source_policy.json'),patch('pytdx.hq.TdxHq_API',return_value=Api())as api,patch('urllib.request.urlopen',side_effect=[OSError('wait'),OSError('wait'),Response(synthetic())])as net:
                with self.assertRaisesRegex(src.QfqGateError,'SOURCE_NOT_READY'):
                    src.acquire_daily_input(DAY,folder,sleep=lambda n:None)
                self.assertEqual(api.call_count,1)
                ref=src.acquire_daily_input(DAY,folder)
                cached=src.acquire_daily_input(DAY,folder)
                self.assertEqual((ref,api.call_count,net.call_count),(cached,1,3))
                p=pkg.OfficialDailyPackage(ref,DAY)
                self.assertEqual(p.summary['pytdx_close']['matched'],3)
                self.assertEqual(p.lookup(0,'000001',20261216)[0][0]['amount'],89003.)
                self.assertEqual(p.lineage(2,'920627')['record']['price_source'],'PYTDX_HQ_DAILY')
                h=p.input_path.parent/'pytdx-close.json'
                h.write_bytes(h.read_bytes()+b' ')
                with self.assertRaisesRegex(ValueError,'SHA_MISMATCH'):pkg.OfficialDailyPackage(ref,DAY)
                with self.assertRaisesRegex(src.QfqGateError,'WAIT_WINDOW'):src.acquire_daily_input(20261218,folder)
    def test_official_not_blocked(self):
        import threading
        barrier = threading.Barrier(2, timeout=3)
        owner = threading.get_ident()
        def blocked_quotes(*args,**kwargs):
            self.assertEqual(threading.get_ident(),owner)
            barrier.wait()
        def serve(*args,**kwargs):
            self.assertNotEqual(threading.get_ident(),owner)
            barrier.wait()
            return Response(synthetic())
        with tempfile.TemporaryDirectory()as t,patch.object(src,'datetime',Clock),patch.object(src,'POLICY_PATH',root/'contracts/a_share_daily_source_policy.json'),patch('urllib.request.urlopen',side_effect=serve),patch.object(src,'_prefetch_close',side_effect=blocked_quotes):
            ref=src.acquire_daily_input(DAY,Path(t).resolve())
            self.assertEqual(pkg.OfficialDailyPackage(ref,DAY).target,DAY)
        with patch.object(Api,'connect',side_effect=AssertionError('unexpected late request')):
            q=src._hq_close(DAY,keys,['127.0.0.1'],factory=Api,stop=lambda:True)
            self.assertEqual(q['unfilled'],3)
    def test_unavailable(self):
        with tempfile.TemporaryDirectory()as t,patch.object(src,'datetime',Clock),patch.object(src,'POLICY_PATH',root/'contracts/a_share_daily_source_policy.json'),patch('urllib.request.urlopen',return_value=Response(synthetic())),patch.object(src,'_prefetch_close',side_effect=OSError('offline')):
            ref=src.acquire_daily_input(DAY,Path(t).resolve())
            p=pkg.OfficialDailyPackage(ref,DAY)
            self.assertEqual(p.summary['pytdx_close']['status'],'G4DAY_ONLY')
            self.assertEqual(p.lookup(0,'000001',20261216)[0][0]['amount'],89003.)
    def test_different_exchange(self):
        q=src._hq_close(DAY,[(0,'000001'),(1,'000001')],['127.0.0.1'],factory=Api)
        self.assertEqual(sorted(q['prices']),['0:000001','1:000001'])
    def test_legacy(self):
        with tempfile.TemporaryDirectory()as t,patch.object(src,'POLICY_PATH',root/'contracts/a_share_daily_source_policy.json'):
            ref=src.acquire_daily_input(DAY,Path(t).resolve(),fetch=synthetic,now=Clock.now())
            self.assertNotIn('pytdx_close',pkg.OfficialDailyPackage(ref,DAY).summary)
if __name__=='__main__':unittest.main(verbosity=2)
