import unittest,tempfile
from unittest.mock import patch
from pathlib import Path
from datetime import date,datetime,timedelta
import daily,card,funnel as f,numpy as np
from daily import dump,load,window,sha,HK
day=date(2026,12,15)
clock=datetime(2026,12,15,8,20,tzinfo=HK)
class Safety(unittest.TestCase):
    def test_routes(self):
        self.assertEqual(daily.stage.__module__,'hkc_stage')
        self.assertEqual(daily.card.__file__,str(Path(__file__).with_name('card.py')))
        self.assertEqual(window(day).cutoff,clock)
        self.assertEqual(window(date(2026,12,14)).start.isoformat(),'2026-12-11T16:00:00+08:00')
        for d in [date(2027,1,1),date(2026,1,1)]:
            with self.assertRaises(ValueError):window(d)
    def test_liquid(self):
        self.assertTrue(f.liquid(150,30000000,1))
        for vals in [(151,5e7,5),(1,29999999,1),(1,9e7,.99)]:self.assertFalse(f.liquid(*vals))
    def test_technical(self):
        b=np.ones((6,120))*10
        o,h,l,c,v,a=b
        h[:]=11;l[:]=9;h[0]=24
        o[-1]=10.2;v[-1]=40
        ok=np.ones(120,dtype=bool)
        self.assertTrue(f.pattern(b,ok)['s1'])
        l[-1]=6;o[-1]=9.9
        self.assertTrue(f.pattern(b,ok)['reversal'])
        l[-1]=9;o[-4:]=9.9;v[-5:]=14
        self.assertTrue(f.pattern(b,ok)['build'])
        v[-5:]=10
        self.assertFalse(f.pattern(b,ok)['build'])
        h[0]=11;c[-10:]=10.3;o[-10:]=10.3;l[-10:]=10;v[-10]=18;v[-1]=6
        self.assertTrue(f.pattern(b,ok)['trend'])
    def test_card(self):
        s=dict(day=str(day),universe_date='2026-12-14',rows=[],selected=[])
        facts=dict(cards={});ipo={}
        for i in range(1,36):
            c='%05d'%i;k='HK.'+c
            s['selected'].append(k)
            s['rows'].append(dict(code=k,rank=i,signal='LOW' if i%2 else 'TREND',liquid=True,reasons=[]))
            ipo[c]=dict(conflict=i==1,lockup_cliff_flag='CLEAR' if i!=2 else 'UNKNOWN')
            facts['cards'][c]=dict(reasons=['VETO'] if i==3 else [],earnings=dict.fromkeys(
                ['url','page','value','basis','unit','sha','publish_time'],'1'),
                events=[dict(publish_time='2026-12-14T17:00:00+08:00',topic='positive',hybrid_score=i)] if i<=12 else [],
                catalysts=['buyback'] if i<=12 else [])
        run=lambda:card.build(s,facts,clock.isoformat(),'TEST',ipo)['watch']
        rows=run()
        self.assertEqual([len(rows),sum(r['tier']=='A' for r in rows),min(r['rank'] for r in rows)],[18,8,5])
        facts['cards']['00005']['events'][0]['publish_time']=clock.isoformat()
        with self.assertRaises(AssertionError):run()
    def test_seal(self):
        with tempfile.TemporaryDirectory() as t:
            home=Path(t).resolve();d=home/'20261215';p=d/'0820';p.mkdir(parents=True)
            pin=dump(home/'freeze.json',{})
            for name in ['universe','technical','titles','staged','facts','ipo','card']:key=dump(p/(name+'.json'),{})
            dump(p/'seal.json',dict(sha=key,bindings=daily.bindings(p),source=pin))
            dump(p/'result.json',dict(sha=key))
            daily.validate(d)
            (p/'technical.json').write_bytes(b'[]')
            with self.assertRaises(AssertionError):daily.validate(d)
    def test_atomic(self):
        with tempfile.TemporaryDirectory() as t:
            home=Path(t).resolve()
            for k in ['config','verified_income']:dump(home/(k+'.json'),{})
            with patch.object(daily,'now',return_value=clock-timedelta(hours=2)):key=daily.freeze(home)
            lock=load(home/'freeze.json')
            self.assertEqual(daily.policy(lock,clock+timedelta(days=6)),'BLIND')
            self.assertEqual(daily.policy(lock,clock+timedelta(days=7)),'MONITOR_ONLY')
            with self.assertRaises(ValueError):daily.policy(dict(lock,blind_days=6),clock)
            def fail(slot,w,cfg,d,out,h):
                dump(out/'ledger.json',{})
                raise RuntimeError('partial')
            with patch.object(daily,'now',return_value=clock),patch.object(daily,'process',side_effect=fail) as job:
                daily.main(home,'0842',key);job.assert_not_called()
                with self.assertRaises(ValueError):daily.main(home,'0820','bad')
                for _ in range(2):
                    with self.assertRaises(RuntimeError):daily.main(home,'0820',key)
                self.assertEqual(job.call_count,1)
                self.assertFalse((home/'20261215/0820').exists())
                self.assertTrue((home/'20261215/.0820-failed/ledger.json').exists())
            with patch.object(daily,'now',return_value=clock+timedelta(days=1)),patch.object(daily,'process',return_value={'status':'TEST'}) as job:
                for _ in range(2):daily.main(home,'0820',key)
                self.assertEqual(job.call_count,1)
if __name__=='__main__':unittest.main()
