from datetime import date,timedelta
from types import SimpleNamespace
from unittest import TestCase

import numpy as np
import pyarrow.parquet as pq

from database import BIG,LEFT,IS,event_table,excursions,order
from rules import FEATURES,asset,previous_anchor


class AtlasTests(TestCase):
    def test_rank_uses_exact_return_and_code_tie(self):
        seen=order(np.array([.08,.05,np.nan,.08,.09]),np.array(['B','D','A','A','E']))
        np.testing.assert_array_equal(seen,[4,3,0,1])

    def test_tag_features_have_no_future_dependency(self):
        i=np.arange(900)
        c=np.linspace(6,9,len(i))+np.sin(i)*.12
        v=10.0+np.cos(i)*3
        data=[c-.05,c+.10,c-.15,c,v,v*c,np.zeros(len(c))]
        a=asset(i,*data)
        for t in data[:-1]:
            t[850:]*=2
        b=asset(i,*data)
        for key in a.values:
            np.testing.assert_array_equal(a.values[key][:850],b.values[key][:850])
        np.testing.assert_array_equal(a.mask[:850],b.mask[:850])
        np.testing.assert_array_equal(a.known[:850],b.known[:850])

    def test_calendar_anchor_distinguishes_long_suspension(self):
        last,age=previous_anchor(np.array([True,False,False,True]),np.array([0,2,20,21]))
        self.assertEqual(age[2],20)
        self.assertEqual(last[3],0)

    def test_white_lines_and_full_three_year_observation(self):
        bars=np.repeat(10.,760)
        b=asset(np.arange(760),bars,bars,bars,bars,bars,bars,np.zeros(len(bars)))
        self.assertTrue(np.isnan(b.values['yellow'][112]))
        self.assertEqual(b.values['yellow'][113],10)
        self.assertEqual(b.values['white'][0],10)
        self.assertTrue(np.isnan(b.values['pos750'][748]))
        self.assertAlmostEqual(b.values['pos750'][749],375.5/750)
        self.assertAlmostEqual(b.values['j'][749],50)

    def test_outcomes_entry_cost_exit_labels_and_non_maturity(self):
        shape=(32,3)
        price=np.ones(shape)*10
        high,low=price+.2,price-.2
        price[17,0]=11.5
        high[7:17,0]=11.2
        low[7:17,1]=8.4
        flags=np.zeros(shape,bool)
        tape=SimpleNamespace(days=np.datetime64('2006-01-04')+np.arange(shape[0]),
                             quotes={'open':price,'high':high,'low':low},valid=~flags,
                             missing=flags.copy(),entry_block=flags.copy(),entry_unknown=flags.copy(),
                             exit_block=flags.copy())
        tape.entry_block[7,2]=True
        res=excursions(tape,6,np.arange(3))
        self.assertEqual(res['path_label'].tolist()[:2],[BIG,LEFT])
        self.assertAlmostEqual(res['h10_net'][0],11.5*.997/(10*1.003)-1)
        self.assertEqual(res['t1_open_status'][2],'UP_LIMIT')
        self.assertEqual(res['h10_status'][2],'ENTRY_REJECTED')
        self.assertEqual(excursions(tape,31,np.array([0]))['t1_open_status'][0],'NOT_MATURE')

    def test_future_event_flag_stays_out_of_pre_mask(self):
        n=50
        dates=np.datetime64('2006-01-04')+np.arange(n)
        shape=(n,1)
        ones=np.ones(shape,bool)
        zeros=np.zeros(shape,bool)
        marks=np.ones(shape)*10
        from database import QUOTE
        tape=SimpleNamespace(days=dates,codes=np.array(['000001.SZ']),regimes=np.repeat('R1',n),common=ones,
                             quotes={key:marks for key in QUOTE},features={key:marks for key in FEATURES},
                             valid=ones,known=np.zeros(shape,dtype=np.uint16),tags=np.zeros(shape,dtype=np.uint16),
                             limit=np.zeros(shape),one_price=zeros,missing=zeros,entry_block=zeros,
                             entry_unknown=zeros,exit_block=zeros)
        tape.tags[22,0]=1
        one=event_table(tape,21,[0],IS).to_pylist()[0]
        self.assertEqual(one['pre_tag_present_mask'],0)
        self.assertEqual(len(one['path']),41)
        self.assertEqual(one['path'][20]['offset'],0)
        self.assertEqual(one['path'][21]['tag_mask'],1)
        self.assertIsNone(one['path'][20]['turnover_rate'])


def real_smoke(tape,out):
    smoke_dates=('2006-01-04','2007-10-16','2008-01-02')
    counts=[]
    for y in smoke_dates:
        k=int(np.searchsorted(tape.days,np.datetime64(y)))
        assert str(tape.days[k])==y
        chosen=order(tape.features['ret_1d'][k],tape.codes)
        assert len(chosen)==200
        view=event_table(tape,k,chosen,IS)
        first=view.to_pylist()[0]
        assert first['event_date'].isoformat()==y and len(first['path'])==41 and first['rank']==1
        assert first['path'][20]['date'].isoformat()==y and first['path'][20]['close']>0
        assert not first['path'][20]['turnover_rate']
        counts.append(dict(date=y,top200=len(chosen),top1=first['code'],observed_bars=first['window_bars_observed']))
    return counts
