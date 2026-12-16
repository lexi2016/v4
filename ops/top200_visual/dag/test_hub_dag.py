"""Offline fixtures only. No writes to live inputs. No network or launchctl."""
import os
import sys
import json
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

RUNTIME=Path.home()/'Library/Application Support/com.top200.hub.research/runtime'
sys.path.insert(1,str(RUNTIME))
import hub_plan_daily as h
import v2_catalyst_card_runner as v

DAY='2026-12-17'
PRIOR='2026-12-16'
def clock(t):
    return datetime.fromisoformat((DAY if t.startswith('08') else PRIOR)+'T'+t+':00+08:00')


class TestDAG(unittest.TestCase):
    def setUp(self):
        self.root=Path(os.environ['HUB_DAG_TEST_ROOT']).resolve()/self._testMethodName
        self.root.mkdir(exist_ok=False)
        self.inbox=self.root/'inputs'
        self.inbox.mkdir()
        self.output=self.root/'staging'
        self.state=self.root/'state'
        self.pool=self.state/'data/preselection_pools/20261217'
        self.pool.mkdir(parents=True)
        self.safe=dict(market='A',RESEARCH_ONLY=True,FIT=0,production_allowed=False,
                       orders_sent=False,buy_gate_updated=False,NO_CUTOVER_POLICY='ACTIVE')
        for key,val in dict(IN=self.inbox,NS=self.output/'ns',DATA=self.state/'data',HUB=self.root).items():
            obj=patch.object(h,key,val)
            obj.start()
            self.addCleanup(obj.stop)
        self.axis=h.verified_calendar_for_job()
        self.row=dict(ts_code='000593.SZ',market='A',signal_date='20261216',target_date='20261217',
                      orders_sent=False,production_allowed=False,buy_gate_updated=False)
        self.source=dict(trade_date='20261217',signal_date='20261216',source_role='SHARED_VERIFIED_V192',
                         source_sha256='a'*64,rows=[self.row],**self.safe)
        self.save(self.pool/'a_d1_premarket_pool.json',self.source)
        self.save(self.pool/'receipts/a_d1_premarket_pool.json',
                  dict(trade_date='20261217',source_role='SHARED_VERIFIED_V192',source_sha256='a'*64,
                       artifact_sha256=h.sha(self.pool/'a_d1_premarket_pool.json')))
        for file in ('a-20261216.json','a_sync_authority/official_daily/20261216/input.json'):
            self.save(self.state/'research_panel_daily/receipts'/file,dict(target_date=20261216,**self.safe))
        self.folder=self.root/'v5-216/runs/20261216/1900'
        self.json=self.folder/'V5_EVENING_1900_RISK_SWEEP_20261217.json'
        self.marker=self.json.with_suffix('.receipt.json')

    def save(self,p,d):
        p.parent.mkdir(exist_ok=True,parents=True)
        h.publish(p,h.wire(d))

    def card(self,transition=False):
        args=['--output-root',str(self.output),'--state-root',str(self.state),'--hub-root',str(self.root)]
        args+=['--trade-date','20261217','--transition-prebuild-before-1705'] if transition else ['--scheduled']
        def mock_close(doc,*_):
            doc['close']={'000593.SZ':dict(close=10.1,amount_cny=208000000)}
        with patch.object(v,'bind_raw_close',mock_close):
            code,result=v.run_cli(args,now_override=clock('16:35' if transition else '19:00'))
        self.assertEqual(code,0)
        self.assertEqual(result['trade_date'],DAY)
        if transition:
            evidence=h.load(Path(result['files']['evidence']['path']))
            self.assertTrue(evidence['transition_mode'])
            self.assertEqual(evidence['coverages']['roster_origin'],'TARGET_DATE')
            self.assertEqual(evidence['coverages']['transition_carryover_rows'],0)
            self.assertTrue(all(r['risk_veto'] and not r['source_pools'] and
                                r['v4_premarket_recommendation_state']=='TRANSITION_TARGET_FACTS_ONLY'
                                for r in evidence['stocks']))
            self.assertEqual(result['counts']['card'],0)
        for pin in result['files'].values():
            self.assertEqual(v.file_ref(Path(pin['path'])),pin)
        return result

    def sweep(self,bad=None):
        common=dict(**self.safe,trade_date=DAY,signal_date=PRIOR,slot='1900',dag_phase='EVENING_MAIN_1900',
            observed_at=clock('19:01').isoformat(),red_list_count=0,notices_status='PASS')
        data=dict(common,schema='v5.evening_1900_risk_sweep.v1',panel_asof_date=PRIOR,
            pool_coverage=dict(union_count=1,vetoed_pool_codes=[],missing={}),red_list=[],
            notices_gap_codes=[],notices_count=1,notices_rows=[dict(code='000593',gaps=[])])
        if bad=='date':data['trade_date']=PRIOR
        if bad=='orders':data['orders_sent']=True
        if bad=='gap':data['notices_rows'][0]['gaps']=['TEST']
        if bad=='coverage':data['notices_rows'][0]['code']='000001'
        self.save(self.json,data)
        md=self.json.with_suffix('.md')
        h.publish(md,b'# TEST ONLY')
        files=[dict(file_name=p.name,**h.w8.desc(p.read_bytes())) for p in [md,self.json]]
        if bad=='sha':files[-1]['sha256']='0'*64
        self.save(self.marker,dict(common,schema='v5.evening_1900_risk_sweep.receipt.v1',pool_union_count=1,
            status='PASS',completed_at=clock('20:10' if bad=='future' else '19:10').isoformat(),files=files))

    def sign(self,when='20:00'):
        with patch.object(h,'now',return_value=clock(when)):
            return h.scheduled()

    def test_issue(self):
        self.card(True)
        self.card()
        self.sweep()
        result=self.sign()
        self.assertEqual(result['state'],'EVENING_PLAN_PUBLISHED')
        self.assertEqual(self.sign(),result)
        self.assertFalse((self.inbox/(DAY+'.plan.json')).exists())
        with self.assertRaises(ValueError),h.receipts.approved(self.inbox,DAY,self.axis,clock('20:00'),'issue'):
            self.fail('W8 must not confer W6 authority')
        with self.assertRaises(ValueError),h.receipts.approved(h.evening_root(),DAY,self.axis,clock('20:00'),'issue'):
            self.fail('W6 legacy verifier must remain closed')
        plan=h.verify_evening(DAY,PRIOR,clock('20:00'))
        self.assertEqual(h.load(h.checked(plan['premarket']))['as_of'],clock('19:00').isoformat())
        self.assertTrue((h.evening_root()/(DAY+'.evening_gate.svg')).is_file())
        self.assertEqual(len(list((self.output/'.v2_generations').glob('*/V2_PREPARED_EVIDENCE.json'))),1)
        self.assertEqual(self.sign('18:29')['state'],'NOT_DUE')

    def test_no_target_before_1705(self):
        prior=self.pool.parent/'20261216'
        stock=dict(self.row,target_date='20261216',signal_date='20261215')
        source=dict(self.source,rows=[stock],signal_date='20261215',trade_date='20261216')
        art=prior/'a_d1_premarket_pool.json'
        self.save(art,source)
        self.save(prior/'receipts'/art.name,dict(trade_date='20261216',source_role='SHARED_VERIFIED_V192',
                  source_sha256='a'*64,artifact_sha256=h.sha(art)))
        self.pool.rename(self.pool.parent/'not_yet_published')
        with patch.object(v,'bind_raw_close',lambda c,*_:c.update(close={'000593.SZ':dict(close=10,amount_cny=123)})):
            code,result=v.run_cli(['--trade-date','20261217','--transition-prebuild-before-1705',
                       '--output-root',str(self.output),'--state-root',str(self.state),'--hub-root',str(self.root)],
                       now_override=clock('16:35'))
        self.assertEqual(code,0)
        with patch.object(h,'now',return_value=clock('16:40')):
            body,_=h.prepared(DAY,PRIOR)
        self.assertEqual(body['coverages']['roster_origin'],'SIGNAL_DATE_REFERENCE_ONLY')
        self.assertEqual(body['coverages']['transition_carryover_rows'],1)
        self.assertEqual(body['stocks'][0]['d1_close_raw'],10)
        self.assertTrue(body['stocks'][0]['risk_veto'])
        self.assertEqual(result['counts']['card'],0)

    def test_no_sweep(self):
        self.card()
        with self.assertRaises(FileNotFoundError):self.sign()

    def test_not_official(self):
        self.card(True)
        self.sweep()
        with self.assertRaises(ValueError):self.sign()

    def morning(self,veto):
        self.card()
        self.sweep()
        self.sign()
        before=h.ref(h.evening_root()/(DAY+'.plan.json'))
        with patch.object(h.dag,'incremental',return_value=({'sha256':'a'*64},veto)):
            h.review_overnight(DAY,PRIOR,clock('08:25'),True)
            result=self.sign('08:30')
        self.assertEqual(result['vetoed_codes'],list(veto))
        audit=h.load(h.checked(h.load(h.checked(result['review']))['audit']))
        self.assertEqual(audit['effective_vetoed_codes'],list(veto))
        self.assertFalse(audit['applied_to_production'])
        self.assertEqual(h.ref(h.evening_root()/(DAY+'.plan.json')),before)
        self.assertEqual((h.evening_root()/(DAY+'.overnight_patch.json')).exists(),bool(veto))

    def test_reuse(self):self.morning({})
    def test_delta(self):self.morning({'000593':['INVESTIGATION']})

    def test_missing_ann(self):
        self.card()
        self.sweep()
        self.sign()
        with self.assertRaises(FileNotFoundError):
            h.review_overnight(DAY,PRIOR,clock('08:30'))

    def test_ann_chain(self):
        self.card()
        self.sweep()
        self.sign()
        base=self.root/'v5-209/primary/20261217/0820'
        src=base/'ann_research.json'
        stamp=clock('08:20').isoformat()
        item=dict(available_0830=True,observed_at=stamp,display_at=clock('08:19').isoformat(),codes=['000593'],title='停牌')
        self.save(src,dict(self.safe,status='OBSERVED',trade_date=DAY,slot='0820',rows=[item],
                            eastmoney={'complete':True},observed_at=stamp,completed_at=stamp))
        common=dict(self.safe,trade_date=DAY,slot='0820',status='PASS',kind='ANN',execution_eligible=False,
            pit_certified=False,original_sha256=h.sha(src),original_bytes=src.stat().st_size)
        f=base/'MAC_RESEARCH_ANN_20261217_0820.json'
        self.save(f,dict(common,schema='w7.research.summary.v1'))
        pin=dict(file_name=f.name,file_id='FIXTURE',parent='1hFU0Vajdr6VgTScijhpz8NAamV-8LROc',**h.w8.desc(f.read_bytes()))
        self.save(f.with_suffix('.receipt.json'),dict(common,schema='w7.research.atomic_receipt.v1',files=[pin],generated_at=stamp))
        self.assertEqual(h.review_overnight(DAY,PRIOR,clock('08:25'),True)['vetoed_codes'],['000593'])
        self.assertEqual(h.review_overnight(DAY,PRIOR,clock('08:30'))['vetoed_codes'],['000593'])

    def test_wrong_d1(self):
        self.card()
        with patch.object(h,'now',return_value=clock('20:00')), self.assertRaises(ValueError):
            h.prepared(DAY,'2026-12-15')

    def test_security(self):
        self.card()
        self.sweep()
        with patch.object(h,'now',return_value=clock('18:29')), self.assertRaises(ValueError):
            h.issue_evening(DAY,self.axis)


def negative(case):
    def run(self):
        self.card()
        self.sweep(case)
        with self.assertRaises(ValueError):self.sign()
        self.assertFalse((h.evening_root()/(DAY+'.plan.receipt.json')).exists())
    return run

for key in ['sha','date','orders','gap','coverage','future']:
    setattr(TestDAG,'test_'+key,negative(key))

if __name__=='__main__':unittest.main(verbosity=2)
