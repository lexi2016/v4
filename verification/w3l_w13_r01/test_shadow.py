import ctypes, os, unittest, contextlib
from unittest.mock import patch
from shadow import *
from core import factors, read
from snapshot import daily
day='2026-12-14'
def sample(leg='B'):
    return [dict(leg=leg,rank=i+1,date=day,code='60000%d.SH'%i,phase='潜伏',wave='建仓波守低',position='缩量平衡K',S=int(i<2),W=int(i==0),K=0) for i in range(5)]
class Shadow(unittest.TestCase):
    def test_sandbox(self):
        fun=ctypes.CDLL('/usr/lib/libsandbox.dylib').sandbox_check
        fun.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
        for path in [daily.DATA/'preselection_pools',daily.DATA/'dualcore_freeze',daily.SRC/'signed_inputs',daily.scheduler()[1],daily.HUB/'runtime',P.home()/'Library/LaunchAgents']:
            for op in ('file-write-create','file-write-data','file-write-unlink'):
                self.assertEqual(fun(os.getpid(),op.encode(),1,ctypes.c_char_p(os.fsencode(path/'probe'))),1)
        self.assertEqual(fun(os.getpid(),b'network-outbound',0),1)
    def test_empty(self):
        self.assertEqual(pair([],day,'R2'),[])
        with patch('snapshot.slate',return_value=({'d1':day,'regime':'R2'},[],{})),patch('shadow.publish') as f:
            self.assertEqual(run(P('unused')),'NOOP_EMPTY')
            f.assert_not_called()
    def test_missing_cards(self):
        for k in ('phase','wave','position'):
            for bad in (None,' ',''):
                s=sample();s[0][k]=bad
                with self.assertRaises(ValueError):pair(s,day,'R2')
    def test_invalid(self):
        for s in [sample()[:4],sample()+sample()[:1],sample()[1:]+sample()[1:2],sample()+sample('O')]:
            with self.assertRaises(ValueError):pair(s,day,'R2')
        for k,v in [('code','00700.HK'),('date','2026-12-15'),('S',2)]:
            s=sample();s[0][k]=v
            with self.assertRaises(ValueError):pair(s,day,'R2')
        with self.assertRaises(ValueError):pair(sample(),day,'R1')
    def test_ties_and_old(self):
        rows=pair(sample()+sample('O'),day,'R1')
        self.assertEqual([r['shadow'] for r in rows],[1.4,1.2,.8,.8,.8]+[1.]*5)
    def test_joint(self):
        f=pd.DataFrame(sample()+sample('O'))
        f['false_floor']=f['no_shrink']=f['rank'].eq(1)
        self.assertTrue(factors(f,'A').equals(factors(f,'U')))
        self.assertAlmostEqual(factors(f,'U').sum(),10)
        self.assertTrue(factors(f,'U').gt(0).all())
    def test_snapshot(self):
        doc=read(next((HERE/'drill').glob('*/shadow.json')))
        self.assertEqual(doc['mode'],'RECOVERY')
        self.assertEqual(len(doc['rows']),5)
        self.assertEqual(pair(doc['rows'],doc['d1'],doc['regime']),doc['rows'])
        self.assertEqual(publish(doc),'NOOP_SAME')
    def test_unsafe(self):
        with self.assertRaises(ValueError):publish(dict(day='../x',mode='RECOVERY'))
    def test_failure(self):
        with patch('shadow.run',side_effect=ValueError('bad hash')),patch('sys.argv',['shadow.py']),contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(),2)
            self.assertEqual(json.loads(err.getvalue())['state'],'BLOCKED')
if __name__=='__main__':unittest.main(verbosity=2)
