import shutil
import tempfile
import unittest
from pathlib import Path

from vault import Vault
from original_lock import snapshot

class OriginalPreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.base=Path(self.tmp.name).resolve()
        self.v=Vault(self.base/'library',start_worker=False)
        self.directory=self.base/'source'; self.directory.mkdir()
        self.file=self.directory/'材料.txt'; self.file.write_text('synthetic private note')
        self.sid=self.v.add_source(self.directory)
        self.fid=self.v.ingest(self.file,self.sid,'managed')
    def tearDown(self):
        self.v.close(); self.tmp.cleanup()
    def plan(self,ids):
        with self.v.db() as c: return snapshot(self.v.root,c,ids)
    def test_shared_content_requires_all_owners(self):
        other=self.directory/'另一个名称.txt';shutil.copyfile(self.file,other)
        other_id=self.v.ingest(other,self.sid,'managed')
        with self.assertRaisesRegex(ValueError,'引用'):self.plan([self.fid])
        items,meta=self.plan([self.fid,other_id])
        self.assertEqual(len(items),1);self.assertTrue(meta)
        self.assertEqual(other.read_bytes(),self.file.read_bytes())
    def test_changed_or_missing_original_never_falls_back_to_managed_copy(self):
        self.file.write_text('edited since ingestion')
        with self.assertRaises(ValueError):self.plan([self.fid])
        self.assertEqual(self.file.read_text(),'edited since ingestion')
        self.file.unlink()
        with self.assertRaises(FileNotFoundError):self.plan([self.fid])
        self.assertFalse(self.file.exists())
    def test_symlink_and_hardlink_never_replace_another_path(self):
        alias=self.directory/'external'
        self.file.rename(alias)
        self.file.symlink_to(alias)
        with self.assertRaises(ValueError):self.plan([self.fid])
        self.file.unlink(); self.file.hardlink_to(alias)
        with self.assertRaises(ValueError):self.plan([self.fid])
        self.assertEqual(alias.read_text(),'synthetic private note')

