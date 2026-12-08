"""Mechanics tests with synthetic arrays and zero solver calls."""

from types import SimpleNamespace
import unittest

import numpy as np

from path_features import MODEL_FEATURES, PATH_FEATURES, feature_block
from pq_model import FAMILIES, GRID, daily_orders, left_tail_labels
from pq_replay import CONTROLS, freeze
from signals import clean_labels
from whitebox_model import purged_days


def sample(n):
    def constant(value):
        return np.full((n, 1), value, dtype=float)
    return [constant(100.), constant(102.), constant(98.), constant(100.),
            constant(100.), constant(1000.), np.ones((n, 1), dtype=bool)]


class PathTests(unittest.TestCase):
    def test_long_price_range_windows_and_ipo(self):
        o, h, l, c, v, a, good = sample(1251)
        h[0], l[0] = 200., 50.
        h[1], l[1] = 140., 80.
        values = feature_block(o,h,l,c,v,a,good)
        self.assertAlmostEqual(values[0][0,0], 1/3.)
        self.assertAlmostEqual(values[0][-1,0], .5)
        self.assertAlmostEqual(values[1][-1,0], 1/3.)
        self.assertAlmostEqual(values[2][-1,0], 100/102-1.)

    def test_anomaly_counts_and_completed_pullback(self):
        o,h,l,c,v,a,good = sample(30)
        h[20], c[20], v[20] = 111., 110., 200.
        v[21:24] = 50.
        h[25], v[25] = 120., 220.
        values = feature_block(o,h,l,c,v,a,good)
        np.testing.assert_equal(values[3][18:24,0], [0,0,1,1,1,1])
        np.testing.assert_equal(values[5][20:25,0], [1,1,1,.25,.25])
        self.assertEqual(values[4][25,0], 1.)
        v[22] = np.nan
        self.assertEqual(feature_block(o,h,l,c,v,a,good)[5][23,0], 1.)

    def test_red_amount_body_and_tail_asymmetry(self):
        o,h,l,c,v,a,good = sample(4)
        c[:,0] = [100.,110.,99.,99.]
        h[:,0] = [101.,111.,101.,101.]
        l[:,0] = [99.,99.,98.,98.]
        o[3,0] = 99.
        a[:,0] = [10.,100.,20.,10.]
        computed = feature_block(o,h,l,c,v,a,good)
        self.assertAlmostEqual(computed[6][-1,0], 120/140)
        self.assertAlmostEqual(computed[7][-1,0], 120/140)
        self.assertEqual(computed[8][-1,0], 5.)
        self.assertEqual(computed[9][-1,0], 0.)

    def test_features_are_prefix_invariant(self):
        arrays = sample(67)
        arrays[3][23:31] = 104.
        arrays[1][23:31] = 105.
        arrays[4][23] = 210.
        prefix = feature_block(*(x[:40] for x in arrays))
        arrays[1][40:] = 1020.
        arrays[3][40:] = 480.
        arrays[4][40:] = 1e9
        full = feature_block(*arrays)
        for before, after in zip(prefix, full, strict=True):
            np.testing.assert_allclose(before, after[:40], equal_nan=True)

    def test_left_tail_threshold_missing_and_exit_intraday(self):
        shape = (14, 5)
        low = np.full(shape, 96.)
        opening = np.full(shape, 100.)
        low[4,0], low[4,1], low[4,2], low[4,3] = 90., 90.001, np.nan, 89.
        low[11] = 50.
        missing = np.zeros(shape, dtype=bool)
        missing[5,3] = True
        blocked = np.zeros(shape, dtype=bool)
        blocked[1,4] = True
        stage = SimpleNamespace(start=0,stop=14,tape=SimpleNamespace(open=opening,low=low),
                                missing=missing,entry_blocked=blocked,entry_unknown=np.zeros_like(blocked))
        design = SimpleNamespace(day=np.repeat(np.arange(14),5),symbol=np.tile(np.arange(5),14))
        labels = left_tail_labels(stage,design)
        np.testing.assert_equal(labels[:5], [1.,0.,np.nan,1.,np.nan])
        self.assertTrue(np.isnan(labels[15:]).all())

    def test_clean_top200_ranks_outside_pool_first(self):
        shape = (12, 203)
        opening = np.full(shape, 100.)
        opening[-1] += np.arange(203)
        flags = np.zeros(shape, dtype=bool)
        tape = SimpleNamespace(open=opening, low=np.full(shape, 95.))
        stage = SimpleNamespace(start=0,stop=12,tape=tape,missing=flags,entry_blocked=flags,
                                entry_unknown=flags)
        design = SimpleNamespace(day=np.zeros(202,dtype=int),symbol=np.arange(202))
        labels = clean_labels(stage,design,10)
        self.assertEqual(int(labels.sum()), 199)
        self.assertEqual(labels[2],0.)
        self.assertEqual(labels[3],1.)

    def test_fixed_grid_gate_and_retain_diagnostic(self):
        self.assertEqual(len(FAMILIES),3)
        self.assertEqual(len(GRID),6)
        self.assertEqual(len(PATH_FEATURES),10)
        cards = [dict(arm=arm,sharpe=.5,maxdd=-.25,calmar=.6,top200_lift=1.249)
                 for arm in (*GRID,*CONTROLS)]
        first = freeze(cards)
        self.assertEqual(first['decision'],'RETAIN_V4_DUALCORE')
        self.assertEqual(first['latest_pool_role'],'IS_RANKED_DIAGNOSTIC_ONLY')
        cards[1].update(top200_lift=1.25,maxdd=-.5587)
        cards[2].update(top200_lift=2.,sharpe=.294)
        second = freeze(cards)
        self.assertEqual(second['selected_arm'],cards[1]['arm'])
        self.assertEqual(second['passing_arms'],[cards[1]['arm']])

    def test_tail_filter_rank_and_latest_explanation(self):
        shape = (20,len(MODEL_FEATURES))
        x = np.zeros(shape)
        x[:,0], x[:,-10] = np.arange(20), 3.
        design=SimpleNamespace(day=np.zeros(20,dtype=int),symbol=np.arange(20),matrix=x,
                               complete={'PATH_QUALITY':np.ones(20,dtype=bool)})
        stage=SimpleNamespace(tape=SimpleNamespace(days=['2021-01-01'],codes=[f'S{i}' for i in range(20)]))
        coef=np.zeros(shape[1])
        coef[0],coef[-10]=1.,2.
        model=dict(center=np.zeros(shape[1]),scale=np.ones(shape[1]),coefficient=coef,intercept=0.)
        ranks, latest = daily_orders(stage,design,0,1,[model]*3,'PQ_70_30__TAIL_FILTER20',capture_latest=True)
        self.assertEqual(ranks[0][0],(15,14,13,12,11))
        self.assertEqual(len(latest),10)
        self.assertEqual(latest[0]['code'],'S15')
        self.assertEqual(latest[0]['excluded_by_tail'],4)
        self.assertEqual(latest[0]['POS750__ret_term'],6.)

    def test_h10_purge_uses_exit_endpoint_plus_embargo(self):
        got = np.flatnonzero(purged_days(np.arange(45),10,(13,24)))
        np.testing.assert_equal(got,np.r_[0:2,35:45])
