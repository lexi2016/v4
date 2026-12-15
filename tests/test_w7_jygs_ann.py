from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from ops.w7_mac import jygs_ann as j

NOW=datetime(2026,12,16,8,15,12,tzinfo=j.TZ)
URL='https://www.jiuyangongshe.com/a/abc123'
BODY='No.2\n公告精选\n甲公司：公告中标\n乙公司：公告回购\nNo.3\n其他\n'

class SelectionTest(unittest.TestCase):
    def test_sections_and_url_boundaries(self):
        self.assertTrue(j.valid_url(URL))
        for url in ('https://www.jiuyangongshe.com/','https://www.jiuyangongshe.com/search/new?k=x',
                    'https://www.jiuyangongshe.com/a/abc?x=1','https://evil.test/a/abc'):
            self.assertFalse(j.valid_url(url))
        self.assertEqual(j.sections(BODY)[0][0],'NO2')
        self.assertEqual(len(j.items(j.sections(BODY)[0][1])),2)
        self.assertEqual(j.sections('4、公司公告\n甲公司：公告\n7）互动平台\n')[0][0],'COMPANY')
        self.assertEqual(j.sections('No4:公告精选\n1、公告\nNo5:历史新高\n')[0][0],'NO4')
    def test_morning_evidence_and_prior_night_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            j.publish(root,'20261215','2130',[{'source':'test'}],[],NOW)
            art=dict(url=URL,title='盘前解读',published_at='2026-12-16 07:00:00',
                     fetched_at='2026-12-16T00:10:00+00:00',body_text=BODY)
            with patch.object(j,'clock',return_value=NOW):
                j.morning_evidence('20261216','0815',[art],root,NOW)
                j.morning_evidence('20261216','0815',[art],root,NOW)
            body=json.loads((root/'20261216/0815.json').read_bytes())
            self.assertEqual(body['context']['status'],'VERIFIED')
            self.assertTrue(body['records'][0]['published_after_prior_2130'])
            self.assertEqual(body['records'][0]['source_timezone'],'TIMEZONE_UNKNOWN')
            self.assertEqual(body['records'][0]['time_semantics'],'ARTICLE_PUBLICATION_NOT_ORIGINAL_PDF')
            rec=json.loads((root/'20261216/0815.receipt.json').read_bytes())
            self.assertEqual(rec['sha256'],j.digest((root/'20261216/0815.json').read_bytes()))
    def test_wrong_slot_and_missing_body_do_not_fetch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(j,'get_public',side_effect=AssertionError):
            self.assertIsNone(j.morning_evidence('20261216','0824',[],Path(tmp),NOW))
            self.assertIsNone(j.night_collect('20261216',Path(tmp)))
    def test_exact_night_titles(self):
        for title in ('12月16日晚间重要公告','12月16日晚间公告','12月16日晚间公告精选'):
            self.assertTrue(j.title_ok(title,'20261216'))
        for title in ('12月16日异动复盘','12月15日晚间公告','12月16日晚间公告精选解读'):
            self.assertFalse(j.title_ok(title,'20261216'))
    def test_partial_and_corrupt_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            j.publish(root,'20261215','2130',[],[],NOW)
            (root/'20261215/2130.json').write_text('{}')
            self.assertEqual(j.night_reference(root,'20261216')['status'],'INVALID')
            with self.assertRaises(ValueError):
                j.publish(root,'20261215','2130',[],[],NOW)
    def test_night_timeout_is_local_partial(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(j,'ROOT',Path(tmp)), \
             patch.object(j,'clock',return_value=NOW.replace(hour=21,minute=30)), \
             patch.object(j.subprocess,'run',side_effect=j.subprocess.TimeoutExpired('test',4.5)):
            j.bounded_child(['--night','20261216'])
            obj=json.loads((Path(tmp)/'20261216/2130.json').read_bytes())
            self.assertEqual(obj['status'],'PARTIAL')
            self.assertEqual(obj['records'],[])
    def test_search_binding_and_decimal_dates(self):
        from types import SimpleNamespace
        parser=SimpleNamespace(_decode_js=lambda s:s)
        raw='title:"12.15晚间重要公告",article_id:"abc",create_time:"2026-12-15 22:14:54",'
        raw+='title:"12.14晚间公告",article_id:"def",create_time:"2026-12-14 21:00:00"'
        rows=j.search_records(raw,parser)
        self.assertEqual([(r['id'],r['title']) for r in rows],
                         [('abc','12.15晚间重要公告'),('def','12.14晚间公告')])
        self.assertTrue(j.title_ok('12.15晚间公告精选','20261215'))
        self.assertFalse(j.title_ok('12.14晚间公告','20261215'))
        crossed='title:"12.15晚间公告",article_id:"abc",title:"other",create_time:"2026-12-15 22:14:54"'
        self.assertEqual(j.search_records(crossed,parser),[])
    def test_flat_headlines_exclude_dynamic(self):
        section='甲公司：公告中标 乙公司：公告回购 丙公司：异动复盘 丁公司：动态更新 戊公司：互动平台'
        result=j.items(section)
        self.assertEqual(len(result),2)
        self.assertTrue(result[0].startswith('甲公司'))
    def test_missing_night_fetches_all(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(j,'clock',return_value=NOW), \
             patch.object(j,'collect_public',return_value=([],['NO_READABLE_SELECTION'])) as collect:
            j.late_collect('20261216','0815',Path(tmp))
            self.assertIsNone(collect.call_args.kwargs['after'])

    def test_explicit_blocks_and_nonannouncement_sentences(self):
        s='首段保留。四、异动公告 后续不留 五、动态更新'
        self.assertEqual(j.items(s),['首段保留。'])
        s='甲公司：公告。非公告内容。乙公司：浙江荣泰相关说明。'
        self.assertEqual(j.items(s),['甲公司：公告。','乙公司：浙江荣泰相关说明。'])
    def test_nested_blocks_and_wrong_slot_child(self):
        s='前文。六、股价异动内容七、其他保留。四、异动公告后文'
        self.assertEqual(j.items(s),['前文。七、其他保留。'])
        with patch.object(j,'clock',return_value=NOW), patch.object(j.subprocess,'run',side_effect=AssertionError):
            j.bounded_child(['--night','20261216'])
    def test_invalid_previous_night_structures_are_partial_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            j.publish(root,'20261215','2130',[{'source':'test'}],[],NOW)
            body=root/'20261215/2130.json'
            receipt=root/'20261215/2130.receipt.json'
            receipt.write_text('[]')
            self.assertEqual(j.night_reference(root,'20261216')['status'],'INVALID')
            receipt.write_text('{bad')
            self.assertEqual(j.night_reference(root,'20261216')['status'],'INVALID')
            with patch.object(Path,'read_bytes',side_effect=OSError):
                self.assertEqual(j.night_reference(root,'20261216')['status'],'INVALID')
            body.write_text('[]')
            receipt.write_text(json.dumps(dict(day='20261215',file=body.name,
                schema='jygs.ann.side_receipt.v1',bytes=2,sha256=j.digest(b'[]'))))
            self.assertEqual(j.night_reference(root,'20261216')['status'],'INVALID')
    def test_optional_boundary_retains_sanitized_failure(self):
        from ops.w7_mac.morning import optional_side
        with tempfile.TemporaryDirectory() as tmp:
            def fail():
                raise AttributeError('private detail')
            root=Path(tmp)
            self.assertIsNone(optional_side(root,'0815','morning',fail))
            data=json.loads((root/'jygs_0815_morning.failure.json').read_bytes())
            self.assertEqual(data['error'],'AttributeError')
            self.assertNotIn('private detail',str(data))
    def test_patched_night_survives_broken_sidecar_and_stderr(self):
        import subprocess
        import sys
        patchfile=Path(__file__).resolve().parents[1]/'ops/w7_mac/night_prescan.patch'
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            stub=root/'night_prescan.py'
            prefix="""import json,sys
from pathlib import Path
from types import SimpleNamespace
def build_night_preview(*args,**kwargs):
    return {'main':'BUILD_OK'}
class BrokenStderr:
    def write(self,*args):
        raise OSError('private detail')
    def flush(self):
        pass
"""
            prefix+='\n'*(925-len(prefix.splitlines()))
            stub.write_text(prefix+"""def run(args):
    if args.run_night_preview:
        out_dir = Path(args.out_dir) if args.out_dir else (V5_216_HOME / "runs" / now_bjt().strftime("%Y%m%d"))
        res = build_night_preview(out_dir, publish_drivefs=args.publish_drivefs, scheduled_2130=args.scheduled_2130)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
if __name__=='__main__':
    original=sys.stderr
    if len(sys.argv)>1:
        sys.stderr=BrokenStderr()
    try:
        result=run(SimpleNamespace(run_night_preview=True,out_dir='unused',publish_drivefs=False,scheduled_2130=True))
    finally:
        sys.stderr=original
    sys.exit(result)
""")
            (root/'jygs_ann.py').write_text('def broken(:\n')
            subprocess.run(['/usr/bin/patch','-p1','-i',str(patchfile)],cwd=root,
                           capture_output=True,check=True)
            for args in ([],['broken-stderr']):
                result=subprocess.run([sys.executable,'-B',str(stub),*args],
                                      cwd=root,capture_output=True,text=True,check=True)
                self.assertEqual(json.loads(result.stdout),{'main':'BUILD_OK'})
                self.assertEqual(result.stderr,'' if args else 'JYGS_SIDE_LOAD_FAILED\n')
