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
        for t in (self.t-r.timedelta(days=1),self.w.deadline,self.w.cutoff,self.t.replace(year=2028)):
            self.assertFalse(r.allowed(t))
    def test_calendar_2027(self):
        d=r.date
        dt=r.timedelta
        self.assertEqual(r.window(d(2026,12,15)).previous,d(2026,12,14))
        self.assertEqual(r.window(d(2027,1,4)).previous,d(2026,12,31))
        self.assertTrue(r.allowed(self.t.replace(year=2027)))
        self.assertEqual(r.window(d(2027,12,31)).previous,d(2027,12,30))
        holidays=set("0101 0208 0209 0326 0329 0405 0513 0609 0701 0916 1001 1008 1227".split())
        prior=d(2026,12,31)
        count=0
        for i in range(365):
            day=d(2027,1,1)+dt(days=i)
            w=r.window(day)
            if day.weekday()>=5 or day.strftime('%m%d') in holidays:
                self.assertIsNone(w)
            else:
                self.assertEqual(w.previous,prior)
                self.assertEqual(w.deadline.hour*60+w.deadline.minute,519)
                prior=day
                count+=1
        self.assertEqual(count,248)
        with self.assertRaises(ValueError):r.window(d(2028,1,1))
    def test_connect_2027(self):
        import hk057_official_evidence as module
        day=r.date(2027,2,10)
        evidence=dict(status='VERIFIED',target_date=str(day),source_sha256='0'*64,
                      events=[dict(name='Southbound - Trading is Closed')])
        with mock.patch.object(module,'official_event_calendar',return_value=evidence):
            self.assertEqual(r.southbound_event(day)[0],'CLOSED')
            evidence['events']=[]
            self.assertEqual(r.southbound_event(day)[0],'CHECK_DATED_ROSTERS')
            evidence['status']='UNAVAILABLE'
            with self.assertRaises(ValueError):r.southbound_event(day)
    def test_stale_calendar(self):
        with mock.patch.object(r,'CAL_SHA','different'):
            with self.assertRaises(ValueError):r.window(r.date(2027,12,31))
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
