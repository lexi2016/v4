"""Offline only. Real same-day captured pair, virtual file clocks confined to temp files."""
import json
import tempfile
import unittest
from datetime import datetime,date,timedelta
from pathlib import Path
from unittest.mock import patch
import v5_hk_catalyst as sender
import hk057_live_job as receiver
import hk_premarket_independent_merger as merger

class LocalPair(unittest.TestCase):
    def run_pair(self,damage=None):
        target=date(2026,12,15)
        w=sender.authority.window_for(target)
        self.assertEqual(sender.STATE_ROOT/'natural', receiver.HKC_PAIR_ROOT)
        doc=json.loads((sender.STATE_ROOT/'natural'/w.stamp/'prepared.json').read_bytes())
        csvs={k:v.encode() for k,v in doc['csvs'].items()}
        t=datetime.fromisoformat(doc['report']['prepared_hkt'])+timedelta(seconds=1)
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):return t.astimezone(tz)
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d).resolve()/w.stamp
            folder.mkdir()
            for name,blob in csvs.items():
                (folder/name).write_bytes(blob)
            stat=Path.stat
            sweep='HK_SWEEP_'+w.stamp+'.csv'
            marker=sender.names(w)[2]
            def logical(p,**kwargs):
                real=stat(p,**kwargs)
                if p.parent!=folder:return real
                stamp=t+timedelta(seconds=int(p.name==marker))
                if damage=='late' and p.name==sweep:stamp=w.deadline
                class View:
                    st_mtime=st_ctime=stamp.timestamp()
                    def __getattr__(self,k):return getattr(real,k)
                return View()
            with patch.object(Path,'stat',logical),patch.object(sender,'datetime',Clock),patch.object(
                    receiver,'HKC_PAIR_ROOT',folder.parent),patch.object(receiver,'GoogleDrive',side_effect=OSError('401')),patch.object(
                    sender,'publish',side_effect=OSError('401')):
                outcome=sender.commit_hkc(folder,w,csvs,doc['report'])
                self.assertEqual(outcome['status'],'LOCAL_COMMITTED')
                if damage=='bad':(folder/sweep).write_bytes(csvs[sweep]+b' ')
                if damage=='missing':(folder/sweep).unlink()
                if damage=='marker':(folder/marker).unlink()
                if damage=='link':
                    (folder/sweep).unlink()
                    (folder/sweep).symlink_to(folder/marker)
                if damage=='date':
                    p=folder/marker
                    p.write_text(json.dumps(dict(json.loads(p.read_bytes()),date='2026-12-14')))
                inp,files,_=receiver.freeze_inputs(folder.parent,None,None,target,w.deadline,False)
                scan=receiver.admit_securities(inp,files,target,w.previous,w.deadline,{})
                self.assertTrue(merger.valid_paired_scan(scan,target))
                self.assertEqual(scan['marker']['source'],'HKC_LOCAL_PAIR')
    def test_no_drive(self):self.run_pair()
    def test_rejections(self):
        for damage in ['bad','missing','marker','link','date','late']:
            with self.subTest(damage=damage),self.assertRaises(receiver.SecuritiesInputError) as e:
                self.run_pair(damage)
            self.assertEqual(e.exception.status,'LATE_EMPTY_OR_INCOMPLETE' if damage=='late' else
                'FAIL_CATALYST_COVERAGE' if damage in ['date','marker'] else 'FAIL_MISSING_SWEEP_BLOCKED')

if __name__=='__main__':unittest.main()
