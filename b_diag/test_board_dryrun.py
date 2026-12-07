"""Targeted no-outcome regression tests for the v2 premarket gates."""
from datetime import date
import unittest

from board_dryrun import issuer_events, midrank, rank_funnel, shape_gate, size_gate


D1 = date(2026, 12, 4)


class BoardV2Test(unittest.TestCase):
    def test_float_cap_derives_only_from_aligned_dated_evidence(self):
        native = {'close': 25.0, 'amount': 2e8}
        cap = {'close': 25.0, 'float_share_10k': 120001, 'turnover_rate_status': 'GBBQ_DATED_SNAPSHOT'}
        row = size_gate(native, cap, D1)
        self.assertFalse(row['size_pass'])
        self.assertGreater(row['d1_caps_yi']['float']['yi'], 300)
        self.assertEqual(size_gate(native, cap | {'close': 24}, D1)['size_gate_status'], 'PASS_D1_AMOUNT_PROXY')
        self.assertEqual(size_gate(native, cap | {'turnover_rate_status': 'UNVERIFIED'}, D1)['size_gate_status'],
                         'PASS_D1_AMOUNT_PROXY')
        self.assertFalse(size_gate({}, cap, D1)['size_pass'])

    def test_amount_proxy_never_overwrites_real_size(self):
        native = {'close': 25.0, 'amount': 3e9}
        self.assertEqual(size_gate(native, {}, D1)['size_gate_status'], 'REJECT_D1_AMOUNT_PROXY')
        dated = {'close': 25.0, 'market_cap_yi': 300.0, 'finance_source_date': '20261204'}
        self.assertTrue(size_gate(native, dated, D1)['size_pass'])
        self.assertFalse(size_gate(native, dated | {'finance_source_date': '20261207'}, D1)['size_pass'])

    def test_independent_a1_paths(self):
        base = {'prior_rel_volume': 1.25, 'prior_dist_ma20': .02, 'prior_dist_ma60': .10,
                'prior_ret20': .15, 'd1_amount_yi': .8, 'prior_build_sessions': [],
                'qualifying_theme_article_count': 2, 'hard_announcement_event_ids': []}
        native = {'low': 8, 'high': 10, 'close': 9.6, 'pre_close': 9.7}
        first = shape_gate(base, native, D1)
        self.assertTrue(first['a1_shape1'])
        self.assertFalse(first['a1_shape2'])
        second = shape_gate(base | {'prior_rel_volume': .91, 'qualifying_theme_article_count': 3}, native, D1)
        self.assertFalse(second['a1_shape1'])
        self.assertTrue(second['a1_shape2'])
        overextended = shape_gate(base | {'qualifying_theme_article_count': 3, 'prior_ret20': .23}, native, D1)
        self.assertFalse(overextended['a1_shape2'])
        shrink = shape_gate(base | {'prior_rel_volume': .7, 'prior_build_sessions': ['2026-12-03'],
                                    'prior_volume_settled': True}, native, D1)
        self.assertTrue(shrink['a1_shape1'])

    def test_issuer_first_name_corroboration_and_scope(self):
        aliases = {'天元智能': {'603273.SH'}, '快意电梯': {'002774.SZ'}, '其他主体': {'000002.SZ'}}
        rows = [
            {'article_id': 'a', 'body': '快意电梯:拟作新闻。 No4:公告精选 快意电梯:拟取得江木智能60%股权并取得控制权 No5:其他 其他主体:拟收购资产'},
            {'article_id': 'b', 'body': 'No.2 公告精选 快 意 电 梯：拟现金取得江木智能60%股权 天元智能：拟终止购买资产 本周解禁市值 其他主体:拟收购资产'},
        ]
        events, sections = issuer_events(rows, aliases)
        self.assertEqual(len(sections), 2)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['ts_code'], '002774.SZ')
        self.assertEqual(set(events[0]['support']), {'a', 'b'})

    def test_rank_is_bounded_and_repeatable_under_input_permutation(self):
        rows = [{'ts_code': f'{n:06d}.SZ', 'size_pass': True, 'risk_pass': True,
                 'size_gate_status': 'PASS_KNOWN_DATED_CAP', 'prior_limit_up_est': 0, 'a1_shape1': True, 'a1_shape2': False,
                 'prior_ret4': n / 100, 'd1_ret': n / 100, 'd1_volume_anomaly': .25,
                 'qualifying_theme_article_count': 3, 'hard_announcement_event_ids': []} for n in range(30)]
        one, two = rank_funnel(rows), rank_funnel(list(reversed(rows)))
        self.assertEqual(one, two)
        self.assertEqual(len(one['final_codes']['A1']), 25)
        self.assertEqual(one['final_codes']['A1'][0], '000029.SZ')
        self.assertEqual(midrank([1, 1, 1], 1), .5)


if __name__ == '__main__':
    unittest.main()
