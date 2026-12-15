import datetime as dt
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import hub_prescreen as p

class Test(unittest.TestCase):
    def setUp(self):
        self.root=Path(os.environ["TEST_RUN_ROOT"]).resolve()/self._testMethodName
        self.root.mkdir(parents=True)
        self.cal=p.read(p.RT/'dualcore_hub_calendar_2026.json')
        self.day,self.prior="2026-12-16","2026-12-15"

    def test_day(self):
        self.assertEqual(p.dates(self.cal,'20261216',self.day),(self.day,self.prior))
        self.assertEqual(p.dates(self.cal,None,'2026-12-13')[0],'2026-12-11')
        for t in ['20261213','20261217','2026-12-16','20260230']:
            with self.assertRaises(ValueError):p.dates(self.cal,t,self.day)

    def test_wrong_calendar(self):
        with self.assertRaises(ValueError):p.dates(self.cal+b" ",None,self.day)

    def test_v5(self):
        tick=dt.datetime.fromisoformat(self.day+'T08:32:00+08:00')
        row=dict(code='600001',gaps=[],em_rows_checked=2,events=[
            dict(title='收到立案通知',publish_time=self.day+'T08:20:00+08:00')],prior_notices=[],original_plans=[])
        payload=dict(target_id='ref',target_sha256='a'*64,rows=[row])
        published=dict(file_id='ref',sha256='a'*64)
        def verdict():return p.risk_rows(payload,published,['600001'],self.day,tick)
        self.assertEqual(verdict()['600001']['state'],'VETO')
        row['events'][0]['publish_time']=self.day+'T08:31:01+08:00'
        with self.assertRaises(ValueError):verdict()
        row.update(events=[],gaps=['incomplete'])
        with self.assertRaises(ValueError):verdict()
        row.update(gaps=[])
        published["file_id"]="other"
        with self.assertRaises(ValueError):verdict()

    def test_v5_receipt(self):
        folder=self.root/'20261216/0825';folder.mkdir(parents=True)
        stem='MAC_PRIMARY_TOP200_20261216_0825'
        common=dict(**p.SAFE,trade_date=self.day,slot="0825",producer='MAC_PRIMARY',mode='NATURAL_RESEARCH_ONLY',
                    status='PASS',target_sha256='a'*64,count=1)
        name=stem+'.json'
        pin=p.emit(folder/name,dict(**common,rows=[dict(code='600001')]))
        p.emit(folder/(stem+'.receipt.json'),dict(**common,schema='mac.top200.morning.atomic_receipt.v2',
               generated_at=self.day+'T08:25:13+08:00',files=[dict(**pin,file_name=name,parent=p.W7,file_id='fixture')]))
        def check(time):return p.v5_pair(self.root,self.day,'0825',dt.datetime.fromisoformat(self.day+'T'+time+'+08:00'),'risk')
        self.assertEqual(check('08:26:00')[0]['count'],1)
        with self.assertRaises(ValueError):check('08:25:10')
        with (folder/name).open('ab') as f:f.write(b' ')
        with self.assertRaises(ValueError):check('08:26:00')

    def test_no_false_clear(self):
        result=p.combine(self.root,self.root,dict(rows=[dict(code='600001')]),self.day,dt.datetime.now(p.TZ))
        self.assertEqual(result['rows']['600001']['state'],'UNKNOWN')

    def test_dual_pair(self):
        folder=self.root/'20261216';folder.mkdir()
        refs={}
        for role,start in [('B1-60',1),('OLD28_R1',6)]:
            text='ts_code\n'+''.join(f'600{i:03d}.SH\n' for i in range(start,start+5))
            path=folder/(role+'.csv')
            a=p.emit(path,text.encode())
            marker=folder/'receipts'/(role+'.json')
            r=p.emit(marker,dict(**p.FLAGS,owner='V4_MAIN_0800',run_mode='NATURAL',row_count=5,
                market_regime='R1',signal_date=self.prior,contract_id=role,target_trade_date=self.day,
                observed_at=self.day+'T08:00:35+08:00',artifact_bytes=a['bytes'],artifact_sha256=a['sha256']))
            refs[role]=dict(artifact=dict(path=str(path),**a),receipt=dict(path=str(marker),**r))
        p.emit(folder/(self.day+'.v2_sources.json'),dict(**p.FLAGS,owner='V4_MAIN_0800',signal_date=self.prior,
               target_trade_date=self.day,frozen_sources=dict(pools=refs)))
        legs,_=p.dual(folder,self.day,self.prior)
        self.assertEqual([len(legs[k]) for k in refs],[5,5])
        with (folder/'OLD28_R1.csv').open('ab') as f:f.write(b' ')
        legs,info=p.dual(folder,self.day,self.prior)
        self.assertTrue(info['gap'])
        self.assertEqual(list(legs),['B1-60'])
        with self.assertRaises(ValueError):p.dual(folder,self.day,'2026-12-11')

    def test_merge(self):
        cfg={k:str(self.root) for k in ('watch','pools','ranking')}
        with patch.object(p,'htfz',return_value=({'600001.SH':'A'},{})),patch.object(p,'dual',
            return_value=({'B1-60':[f'60000{i}.SH' for i in range(1,6)],'OLD28_R1':[]},
                          dict(regime='R2',gap=None,index={}))):
            out=p.intake(cfg,self.day,self.prior)
            self.assertEqual(len(out['rows']),5)
            self.assertEqual(out['rows'][0]['sources'],['HTFZ','B1-60'])
            self.assertIn('193',out['issues'])

    def test_clock(self):
        with self.assertRaises(ValueError):
            p.execute(dict(output=str(self.root)),self.day,self.prior,'initial',
                      dt.datetime.fromisoformat(self.day+'T08:00:35+08:00'))

    def test_registry_resolves_empty_and_isolates_mismatch(self):
        registry=dict(stockList=[dict(category="A股",code=c,orgId="ORG123",zwjc="正确") for c in ["600001","600002"]])
        with patch.object(p.risk,'http',return_value=(registry,{})):
            got=p.risk.registry({"600001":"","600002":"错误"},allow_code_only=True)
            self.assertEqual(list(got["issuers"]),["600001"])

    def test_roster_drift(self):
        merged=dict(rows=[dict(code='600001')],refs=dict(dual='one'),issues={})
        signed=p.targets(merged,self.day,self.prior)
        p.validate_targets(signed,merged,self.day)
        for update in [dict(refs=dict(dual='changed')),dict(rows=[dict(code='600002')])]:
            with self.assertRaises(ValueError):p.validate_targets(signed,{**merged,**update},self.day)

    def test_replay_guard(self):
        cfg=dict(output=str(self.root))
        tick=dt.datetime.fromisoformat(self.day+"T08:15:01+08:00")
        folder=self.root/self.day/"targets"
        pin=p.emit(folder/"TOP200_DOT_TARGETS_20261216.json",dict(test=True))
        p.emit(folder/"published.json",dict(file_id="one",**pin))
        p.emit(folder/"outcome.json",dict(trade_date=self.day,slot="targets",status="TARGETS_WRITTEN",id="one"))
        self.assertEqual(p.execute(cfg,self.day,self.prior,"targets",tick)["status"],"NOOP")

    def test_missed_cutoff(self):
        cfg=dict(output=str(self.root),v5=str(self.root))
        tick=dt.datetime.fromisoformat("2026-12-16T08:25:01+08:00")
        merged=dict(rows=[dict(code="600001")],refs={},issues={})
        with patch.object(p,"intake",return_value=merged),patch.object(p,"fallback"),patch.object(p.dt,"datetime") as mock:
            mock.now.return_value=tick+dt.timedelta(minutes=1)
            with self.assertRaisesRegex(ValueError,"missed cutoff"):
                p.execute(cfg,self.day,self.prior,"initial",tick)
            self.assertFalse((self.root/self.day/"initial/risk_screen.receipt.json").exists())
