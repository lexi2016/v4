import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import visual as v


class Timeout(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.dest = root / "cloud"
        self.dest.mkdir()
        self.stage = root / "03_ISOLATED_STAGING"
        self.stage.mkdir()
        self.path = root / "slot.png"
        self.path.write_bytes(b"research")
        self.pin = v.describe(self.path)
        self.cfg = dict(account_sha256="match")
        self.item = dict(id="1"+"a"*32, name=self.path.name, parents=[v.FOLDER],
                         size=self.pin["bytes"], sha256Checksum=self.pin["sha256"])

    def call(self, pages, user="match"):
        with patch.object(v, "identity", return_value=user), \
             patch.object(v, "gws", side_effect=pages) as api, \
             patch.object(v, "drive_id", side_effect=lambda p: {self.dest:v.FOLDER,self.stage:v.STAGING_ID}.get(p,"")), \
             patch.object(v.time, "monotonic", side_effect=[0,1,2,3,76]), \
             patch.object(v.time, "sleep") as sleeper:
            self.api = api
            result = v.sync_batch([(self.path,self.pin)],self.dest,self.cfg)
            self.assertEqual([x.args[0] for x in sleeper.call_args_list[:3]], [1,2,4])
        ack = json.loads(self.path.with_name("slot.png.ack.json").read_bytes())
        self.assertEqual(ack["id"], result[self.path.name])
        self.assertTrue((self.stage/self.path.name).exists())
        self.assertFalse((self.dest/self.path.name).exists())
        return ack["via"]

    def test_absent_creates_only_once(self):
        self.assertEqual(self.call([dict(files=[]),dict(files=[]),self.item]), "GWS")
        self.assertEqual([c.args[1] for c in self.api.call_args_list], ["list","list","create"])

    def test_late_ack_reused(self):
        self.assertEqual(self.call([dict(files=[]),dict(files=[self.item])]), "DriveFS_RECONCILED")
        self.assertEqual(self.api.call_count,2)

    def test_conflict(self):
        with self.assertRaisesRegex(ValueError,"REMOTE_COLLISION"):
            self.call([dict(files=[dict(self.item,size=99)])])
        self.assertEqual(self.api.call_count,1)

    def test_wrong_account(self):
        with self.assertRaisesRegex(ValueError,"WRONG_ACCOUNT"):
            self.call([],user="wrong")
        self.api.assert_not_called()

    def test_incomplete(self):
        with self.assertRaisesRegex(ValueError,"REMOTE_COLLISION"):
            self.call([dict(files=[],incompleteSearch=True)])
        self.assertEqual(self.api.call_count,1)

    def test_cache_alias(self):
        with patch.object(v,"ROOT",self.path.parent):
            conf=self.path.parent/"original"
            conf.mkdir()
            (conf/"credentials.enc").touch()
            cache=v.cache_binding(conf)
            self.assertTrue((cache/"credentials.enc").is_symlink())
            (cache/"token_cache.json").symlink_to(self.path)
            with self.assertRaisesRegex(ValueError,"GWS_CACHE_FILE"):
                v.cache_binding(conf)

    def test_promote_never_overwrites(self):
        item = self.item["id"]
        source = self.stage/self.path.name
        target = self.dest/self.path.name
        source.write_bytes(b"new")
        target.write_bytes(b"prior")
        with patch.object(v,"drive_id",side_effect=lambda p: v.FOLDER if p==self.dest else item):
            with self.assertRaises(OSError):
                v.promote(source,target,item)
            self.assertEqual(target.read_bytes(),b"prior")
            v.promote(source,self.dest/"fresh.png",item)
            self.assertEqual((self.dest/"fresh.png").read_bytes(),b"new")
