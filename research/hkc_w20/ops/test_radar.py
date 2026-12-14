"""No network. Only a private temp outbox and HK fixture projections."""
from unittest import TestCase,main,mock
import os,json,tempfile
from pathlib import Path
import radar as r

class Radar(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = r.v5.window_for(r.date(2026,12,15))
        cls.t = cls.w.cutoff+r.timedelta(minutes=1)
        cls.picks = [(.6-i*.01,f'HK.{i:05d}',f'fixture{i}') for i in range(1,6)]
    def test_window(self):
        self.assertTrue(r.allowed(self.t))
        for t in (self.t-r.timedelta(days=1),self.w.deadline,self.w.cutoff,self.t.replace(year=2027)):
            self.assertFalse(r.allowed(t))
    def test_no_manual(self):
        with mock.patch.object(r,'now_hkt',return_value=self.t-r.timedelta(days=1)),mock.patch.object(r.v5,'_sse') as net:
            r.main()
            net.assert_not_called()
    def test_merger(self):
        blob = r.render(self.picks,self.t,self.w)
        self.assertEqual(len(r.read_radar(blob,self.w.deadline)),5)
        with self.assertRaises(ValueError):
            r.render(self.picks[:4],self.t,self.w)
    def test_exclusive(self):
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d)
            data=r.render(self.picks,self.t,self.w)
            with self.assertRaises(ValueError):
                r.publish(dest,self.w,data,lambda:self.w.deadline)
            self.assertFalse(list(dest.iterdir()))
            p=r.publish(dest,self.w,data,lambda:self.t)
            with self.assertRaises(FileExistsError):
                r.publish(dest,self.w,data,lambda:self.t)
            self.assertEqual(p.read_bytes(),data)
    def test_no_substitute(self):
        with tempfile.TemporaryDirectory() as d,mock.patch.object(r,'STATE',Path(d)):
            with self.assertRaises(ValueError):
                r.snapshot(self.w.previous,False,{})
    def test_wrong_exchange(self):
        with self.assertRaises(ValueError):
            r.exchange(b'DATE: 11 DEC 2026 (FRIDAY)',self.w.previous,{'00001'})
    def test_real_fixture(self):
        o=Path(os.environ['W'])/'ops'
        roster,proof,sf,dig=json.loads((o/'eligibility.json').read_bytes())
        w=r.v5.window_for(r.date(2026,12,14))
        pins={}
        p,active=r.panel(w,roster,sf,pins,(o/'d1.htm').read_bytes())
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'FULL_DEV_SURGE_17.lgb').write_bytes(b'bad')
            with self.assertRaisesRegex(ValueError,'weight SHA'):
                r.score(p,active,Path(d))
        picks=r.score(p,active,Path(os.environ.get('TEST_WEIGHTS',o/'weights')))
        self.assertTrue(all(k in active and k[3:] not in {n['code'] for n in sf['notices']} for _,k,_ in picks))
        blob=r.render(picks,w.cutoff,w)
        self.assertEqual(len(r.read_radar(blob,w.deadline)),5)
        print(json.dumps(dict(seals=pins,n_active=len(active),days=len(p.days),bytes=len(blob),sha256=r.sha(blob))))
if __name__=='__main__':
    main()
