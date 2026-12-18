import hashlib
from pathlib import Path
import tempfile
import unittest

from private_project import plan, selected_plan
from vault import Vault


class PrivateProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vault = Vault(self.root / 'data', start_worker=False)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.vault.close)

    def add(self, name, text, mode):
        source = self.root / name
        source.write_text(text)
        sid = self.vault.add_source(source, mode, 'file')
        fid = self.vault.ingest(source, sid, mode)
        return source, fid

    def test_plan_uses_managed_bytes_and_scopes_child_collections(self):
        original, selected = self.add('测试计划.txt', 'picked bytes', 'managed')
        _, outside = self.add('外部.txt', 'outside', 'in-place')
        leaf = self.vault.assign_collection(None, [selected], path=['工作', '研发'])['collection']
        self.vault.assign_collection(None, [selected, outside], path=['其他'])
        original.unlink()
        transfer = plan(self.vault.root, leaf['parent_id'])
        self.assertEqual(transfer['name'], '工作')
        self.assertEqual(transfer['shared'], 1)
        self.assertEqual(len(transfer['items']), 1)
        item = transfer['items'][0]
        self.assertEqual(item['name'], '测试计划.txt')
        self.assertEqual(item['folders'], ('研发',))
        self.assertEqual(Path(item['path']).read_bytes(), b'picked bytes')
        self.assertEqual(item['digest'], hashlib.sha256(b'picked bytes').hexdigest())
        self.assertEqual(len(self.vault.file_collections(selected)), 2)

    def test_offline_source_stops_whole_project(self):
        original, selected = self.add('原件.txt', 'indexed', 'in-place')
        group = self.vault.assign_collection(None, [selected], path=['工作'])['collection']
        original.unlink()
        with self.assertRaisesRegex(ValueError, '1 份资料.*离线'):
            plan(self.vault.root, group['id'])

    def test_selected_plan_resolves_only_checked_ids_preserving_names_and_order(self):
        original, managed = self.add('托管文稿.md', 'first', 'managed')
        _, indexed = self.add('就地.txt', 'second', 'in-place')
        self.add('对照.txt', 'unselected', 'in-place')
        original.unlink()
        items = selected_plan(self.vault.root, [indexed, managed])['items']
        self.assertEqual([item['name'] for item in items], ['就地.txt', '托管文稿.md'])
        self.assertEqual([Path(item['path']).read_bytes() for item in items], [b'second', b'first'])
        self.assertEqual(items[1]['digest'], hashlib.sha256(b'first').hexdigest())

    def test_missing_offline_or_duplicate_selection_stops_the_batch(self):
        origin, fid = self.add('临时.txt', 'source', 'in-place')
        for ids in ([], [fid, fid], [fid, '0' * 32], ['/tmp/unrelated'], 'abc'):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                selected_plan(self.vault.root, ids)
        origin.unlink()
        with self.assertRaisesRegex(ValueError, '离线'):
            selected_plan(self.vault.root, [fid])
