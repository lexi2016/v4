"""Offline transition regression. No launchctl invocations or live plist access."""
import datetime as dt
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch
import slot_transition as s


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.manifest=json.loads((Path(os.environ['R05E_PACK'])/'manifest.json').read_bytes())
        self.jobs=self.manifest['jobs']
        self.root=Path(os.environ['TEST_RUN_ROOT'])/self._testMethodName
        self.root.mkdir(parents=True,mode=0o700)
        self.retire=[j for j in self.jobs if j['role']=='retire_after_acceptance']
        self.keep=[j for j in self.jobs if j['role']=='retain_rebind']

    def test_gate_rejects_early(self):
        with self.assertRaises(ValueError):
            s.gate({},self.manifest,self.retire,self.keep,dt.datetime(2026,12,16,8,25,tzinfo=s.TZ))

    def test_gate_rejects_incomplete_approval(self):
        d=dict(owner_release=False,scope="TOP200_W8_R05E")
        with self.assertRaises(ValueError):
            s.gate(d,self.manifest,self.retire,self.keep,dt.datetime(2026,12,16,21,0,tzinfo=s.TZ))

    def test_revive_offline(self):
        with patch.object(s,"HOME",self.root),patch.object(s,"active",return_value=set()), \
             patch.object(s,"ctl") as call,patch.object(s,"registration") as verify:
            call.return_value.returncode=0
            park=self.root/"parked";park.mkdir()
            for item in self.retire:
                place=self.root/item['agent'];place.parent.mkdir(parents=True,exist_ok=True)
                original=self.root/item['original'];original.parent.mkdir(parents=True,exist_ok=True)
                sample=park/place.name
                if item['link']:
                    original.write_text(item['label'])
                    sample.symlink_to(original)
                else:
                    sample.write_text(item['label'])
                j=dict(item,sha256=s.digest(sample))
                s.revive(j,park)
                self.assertEqual(place.resolve(),original)
                self.assertEqual(place.read_text(),j['label'])
                self.assertEqual(call.call_args.args,('bootstrap',s.DOMAIN,str(original)))
            self.assertEqual(verify.call_count,16)

    def test_no_overwrite(self):
        with patch.object(s,"HOME",self.root),patch.object(s,"ctl") as call:
            j=self.retire[0];place=self.root/j['agent'];place.parent.mkdir(parents=True)
            place.write_text("changed")
            park=self.root/"parked";park.mkdir()
            (park/place.name).write_text("prior")
            with self.assertRaises(ValueError):s.revive(j,park)
            call.assert_not_called()
            self.assertEqual(place.read_text(),"changed")

    def test_completion(self):
        now=dt.datetime(2026,12,16,16,0,tzinfo=s.TZ)
        def valid(stamp):
            s.completion('natural_accepted',dict(completed_at=stamp,trade_date="2026-12-16"),now)
        valid('2026-12-16T15:25:00+08:00')
        valid('2026-12-16T07:26:00Z')
        for stamp in ('','2026-12-16T15:24:59+08:00','2026-12-16T16:00:01+08:00',
                      '2026-12-16T15:26:00','2026-12-17T15:25:00+08:00'):
            with self.assertRaises(ValueError):
                valid(stamp)
