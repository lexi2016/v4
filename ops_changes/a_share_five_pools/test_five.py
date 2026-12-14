import unittest
from five import validate, encode, groups, IDS


def fixture():
    row = dict(ts_code='000001.SZ', name='样本', rank=1, signal_date='20261214', target_date='20261215')
    pools = [dict(pool_id=k, source_sha256='a'*64, status='SELECTED', rows=[row.copy()]) for k in IDS]
    return dict(signal_date='20261214', target_date='20261215', mode='SHADOW', market='A',
                generation='0'*64, pools=pools)


class Checks(unittest.TestCase):
    def test_repeated(self):
        a = fixture()
        validate(a)
        joint, union = groups(a['pools'])
        self.assertEqual(encode(joint), b'000001\r\n')
        self.assertEqual(len(union), 1)
        self.assertEqual(sum(len(p['rows']) for p in a['pools']), 5)

    def test_unknown_is_not_zero(self):
        import tempfile, json
        from pathlib import Path
        from five import export
        with tempfile.TemporaryDirectory(dir=__import__('os').getenv('TMPDIR')) as directory:
            a = fixture()
            a['notice'] = 'test'
            for pool in a['pools']:
                pool.update(rows=[],status='NO_SIGNAL',reason='test')
            a['pools'][3]['status']='NOT_RUN'
            export(a,Path(directory))
            meta=json.loads((Path(directory)/'preselection_pools/20261215/registry.json').read_bytes())
            self.assertIsNone(meta['registry'][3]['count'])
            self.assertEqual(meta['registry'][2]['count'],0)
            self.assertIsNone(meta['union'])
            self.assertIsNone(meta['joint'])
            self.assertEqual(meta['union_known'],0)

    def test_reject(self):
        for field, bad in [('ts_code','00700.HK'),('signal_date','20261211'),('rank',2)]:
            a = fixture()
            a['pools'][0]['rows'][0][field] = bad
            with self.assertRaises(ValueError):
                validate(a)
        for status in ['SELECTED','MISSING']:
            a = fixture()
            a['pools'][0].update(rows=[],status=status)
            with self.assertRaises(ValueError):
                validate(a)
