"""Offline HKC fixtures. No market requests or slot execution."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import shadow


class VerifiedEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.source, self.cache = base / 'source', base / 'shadow' / 'pdf'
        (self.source / 'pdf').mkdir(parents=True)
        self.cache.mkdir(parents=True)
        self.primary = base / 'primary'
        start = datetime.fromisoformat('2026-06-01T16:00:00+08:00')
        self.w = SimpleNamespace(target=start.date()+timedelta(days=1), start=start,
                                 cutoff=start+timedelta(hours=16, minutes=20))
        self.body = b'%PDF-1.7\n%%EOF'
        self.doc = dict(filename='2026052900001_c.pdf', issuer='00005', verified={'page': 1},
                        publish_time=(start-timedelta(days=3)).isoformat(), sha=shadow.sha(self.body))
        self.src = self.source / 'pdf' / self.doc['filename']
        self.dest = self.cache / self.doc['filename']
        self.src.write_bytes(self.body)
        self.pack = dict(code='00005', fundamental=[self.doc])
        self.staged = dict(start=start.isoformat(), cutoff=self.w.cutoff.isoformat(), files=[self.pack])
        self.bind()

    def bind(self):
        pins = json.dumps({'00005': self.doc}).encode()
        (self.source/'verified_income.json').write_bytes(pins)
        freeze = json.dumps({'earnings': shadow.sha(pins)}).encode()
        (self.source/'freeze.json').write_bytes(freeze)
        self.seal = shadow.sha(freeze)

    def prepare(self):
        with patch.object(shadow, 'FROZEN', self.seal):
            return shadow.prepare_verified_pdfs(self.staged, self.source, self.cache,
                                                self.primary, self.primary, self.w)

    def test_only_missing_bound_evidence(self):
        self.assertEqual(self.prepare(), [self.src.name])
        self.assertEqual(self.dest.read_bytes(), self.body)
        self.assertNotEqual(self.dest.stat().st_ino, self.src.stat().st_ino)
        self.assertEqual(self.prepare(), [])

    def test_primary_has_precedence(self):
        (self.primary/'pdf').mkdir(parents=True)
        (self.primary/'pdf'/self.src.name).write_bytes(self.body)
        self.assertEqual(self.prepare(), [])
        self.assertFalse(self.dest.exists())

    def test_conflict_never_overwritten(self):
        self.dest.write_bytes(b'bad')
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.dest.read_bytes(), b'bad')

    def test_source_changed_or_missing(self):
        self.src.write_bytes(b'%PDF-different')
        with self.assertRaises(ValueError):
            self.prepare()
        self.src.rename(self.src.with_suffix('.old'))
        with self.assertRaises(FileNotFoundError):
            self.prepare()
        self.assertFalse(self.dest.exists())

    def test_link_rejected(self):
        self.dest.symlink_to(self.src)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_no_writes_to_authority_roots(self):
        for i in range(3):
            roots = [self.source, self.primary, self.primary]
            roots[i] = self.cache.parent
            with self.subTest(index=i), self.assertRaisesRegex(ValueError, 'overlapping'):
                shadow.prepare_verified_pdfs(self.staged, roots[0], self.cache, *roots[1:], self.w)
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            shadow.require_shadow_root(self.cache, self.cache.parent, self.primary, self.primary)
        self.assertFalse(self.dest.exists())

    def test_issuer_and_publication_cutoff(self):
        self.pack['code'] = '00006'
        with self.assertRaises(ValueError):
            self.prepare()
        self.pack['code'] = '00005'
        self.doc['publish_time'] = self.w.start.isoformat()
        self.bind()
        with self.assertRaises(ValueError):
            self.prepare()

    def test_tampered_bindings(self):
        self.doc['filename'] = '../bad.pdf'
        with self.assertRaises(ValueError):
            self.prepare()
        self.bind()
        with self.assertRaises(ValueError):
            self.prepare()
        (self.source/'verified_income.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'earnings seal'):
            self.prepare()
        self.seal = 'bad'
        with self.assertRaisesRegex(ValueError, 'R06 evidence seal'):
            self.prepare()

    def test_event_is_never_repaired(self):
        self.pack['events'] = self.pack.pop('fundamental')
        self.pack['fundamental'] = []
        self.assertEqual(self.prepare(), [])
        self.assertFalse(self.dest.exists())
