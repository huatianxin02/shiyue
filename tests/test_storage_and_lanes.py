"""Phase A regression tests: storage compaction, contentless FTS5 migration,
dual-lane queue concurrency, and Cangye v1/v2 lock round-trip compatibility."""
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import zlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import original_lock
from knowledge_index import load_object_chunks, is_preview_chunks
from knowledge_mcp import Knowledge
from vault import Vault


class StorageAndDualLaneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.docs = self.root / 'docs'
        self.docs.mkdir()
        self.v = Vault(self.root / 'library', start_worker=False)
        self.sid = self.v.add_source(self.docs, 'in-place')

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def run_job(self, kind, payload, lane='interactive'):
        jid = self.v.queue(kind, payload, lane=lane)['job_id']
        with self.v.db() as c:
            job = dict(c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone())
        if lane == 'background':
            self.v.run_bg_job(job)
        else:
            self.v.run_job(job)
        with self.v.db() as c:
            row = dict(c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone())
        self.assertEqual(row['state'], 'done', row)
        return json.loads(row['result']) if row['result'] else {}

    def test_legacy_1_10_12_schema_migration_is_idempotent_and_backed_up(self):
        # Create a doc, then downgrade schema to exact 1.10.12 shape.
        p = self.docs / 'legacy.txt'
        p.write_text('人工智能在产业治理中的长期实践与数据规范。' * 120)
        fid = self.v.ingest(p, self.sid, 'in-place')
        self.v.close()

        with closing(sqlite3.connect(self.v.dbpath)) as c:
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA foreign_keys=OFF')
            ext_rows = [dict(r) for r in c.execute('SELECT * FROM extractions').fetchall()]
            pas_rows = [dict(r) for r in c.execute('SELECT * FROM passages').fetchall()]
            c.execute('DROP TABLE IF EXISTS passage_vectors')
            c.execute('DROP TABLE IF EXISTS embedding_models')
            c.execute('DROP TRIGGER IF EXISTS passage_seq_delete')
            c.execute('DROP TRIGGER IF EXISTS passages_delete')
            c.execute('DROP TABLE IF EXISTS passage_terms')
            c.execute('DROP TABLE IF EXISTS passage_seq')
            c.execute('DROP TABLE extractions')
            c.execute('''CREATE TABLE extractions(
                id TEXT PRIMARY KEY, object_sha TEXT NOT NULL REFERENCES objects(sha) ON DELETE CASCADE,
                fingerprint TEXT NOT NULL, splitter_version INTEGER NOT NULL, parser_version TEXT NOT NULL,
                chunks_json TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(object_sha,fingerprint,splitter_version))''')
            for r in ext_rows:
                raw_json = zlib.decompress(r['chunks_z']).decode('utf-8') if r['chunks_z'] is not None else r['chunks_json']
                c.execute('INSERT INTO extractions VALUES(?,?,?,?,?,?,?)',
                          (r['id'], r['object_sha'], r['fingerprint'], r['splitter_version'], r['parser_version'], raw_json, r['created_at']))
            c.execute("CREATE VIRTUAL TABLE passage_terms USING fts5(passage_id UNINDEXED,text,tokenize='unicode61')")
            c.execute('''CREATE TRIGGER passages_delete AFTER DELETE ON passages BEGIN
                DELETE FROM passage_search WHERE passage_id=old.id;
                DELETE FROM passage_terms WHERE passage_id=old.id;
            END''')
            from chinese_search import index_words
            for r in pas_rows:
                c.execute('INSERT INTO passage_terms VALUES(?,?)', (r['id'], index_words(r['text'])))
            c.execute("UPDATE settings SET value='1' WHERE key='knowledge_schema'")
            c.commit()

        # Reopen with 1.11 Vault: must backup once and migrate cleanly.
        self.v = Vault(self.v.root, start_worker=False)
        backups = list((self.v.root / 'backups').glob('pre-1.11.0-storage-*.sqlite3'))
        self.assertEqual(len(backups), 1)

        with self.v.db() as c:
            pt_cols = {r[1] for r in c.execute('PRAGMA table_info(passage_terms)')}
            self.assertNotIn('passage_id', pt_cols)
            self.assertEqual(c.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(c.execute("SELECT value FROM settings WHERE key='knowledge_schema'").fetchone()[0], '2')

        # Word search, exact search, and health checks must all work after migration.
        k = Knowledge(self.v.root)
        self.assertEqual(k.search('人工智能 规范')['results'][0]['id'], fid)
        self.assertTrue(self.v.knowledge_health()['counts_consistent'])

        # Reopen again: idempotent, no second backup.
        self.v.close()
        self.v = Vault(self.v.root, start_worker=False)
        self.assertEqual(list((self.v.root / 'backups').glob('pre-1.11.0-storage-*.sqlite3')), backups)

    def test_compact_db_prunes_jobs_compresses_extractions_and_preserves_full_reads(self):
        long_text = ('第一部分：关于本地知识库压缩与检索的详细技术文档。' * 150) + '\n\n' + ('第二部分：独特的尾部关键标记 TAILMARKER98765。' * 80)
        p = self.docs / 'large.txt'
        p.write_text(long_text)
        fid = self.v.ingest(p, self.sid, 'in-place')

        # Simulate legacy uncompressed extraction + bulky objects.chunks_json + old jobs.
        old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        recent_receipt_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        ancient_receipt_ts = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        with self.v.db() as c:
            sha = c.execute('SELECT sha FROM files WHERE id=?', (fid,)).fetchone()[0]
            chunks = load_object_chunks(c, sha)
            big_json = json.dumps(chunks, ensure_ascii=False)
            c.execute('UPDATE objects SET chunks_json=? WHERE sha=?', (big_json, sha))
            c.execute('UPDATE extractions SET chunks_json=?, chunks_z=NULL WHERE object_sha=?', (big_json, sha))
            # Insert 240 old non-receipt interactive jobs + 1 receipt job within 90d + 1 ancient receipt job + 30 bg jobs
            big_res = json.dumps({'padding': 'x' * 4000})
            for i in range(240):
                c.execute(
                    "INSERT INTO jobs(id,kind,payload,state,total,done,result,created_at,updated_at,lane,priority,cursor) "
                    "VALUES(?,'verify','{}','done',1,1,?,?,?,'interactive',0,'')",
                    (f'oldjob-{i:04d}', big_res, old_ts, old_ts),
                )
            c.execute(
                "INSERT INTO jobs(id,kind,payload,state,total,done,result,created_at,updated_at,lane,priority,cursor) "
                "VALUES('receipt-keep','import','{\"items\":[],\"receipt\":true}','done',1,1,'{}',?,?,'interactive',0,'')",
                (recent_receipt_ts, recent_receipt_ts),
            )
            c.execute(
                "INSERT INTO jobs(id,kind,payload,state,total,done,result,created_at,updated_at,lane,priority,cursor) "
                "VALUES('receipt-old','import','{\"items\":[],\"receipt\":true}','done',1,1,'{}',?,?,'interactive',0,'')",
                (ancient_receipt_ts, ancient_receipt_ts),
            )
            for i in range(30):
                c.execute(
                    "INSERT INTO jobs(id,kind,payload,state,total,done,result,created_at,updated_at,lane,priority,cursor) "
                    "VALUES(?,'embed_passages','{}','done',1,1,'{}',?,?,'background',0,'')",
                    (f'bgjob-{i:04d}', old_ts, old_ts),
                )

        res = self.run_job('compact_db', {})
        self.assertGreater(res['pruned_jobs'], 40)
        self.assertEqual(res['compressed_extractions'], 1)
        self.assertEqual(res['trimmed_objects'], 1)
        self.assertLess(res['bytes_after'], res['bytes_before'])

        with self.v.db() as c:
            self.assertIsNotNone(c.execute("SELECT 1 FROM jobs WHERE id='receipt-keep'").fetchone())
            self.assertIsNone(c.execute("SELECT 1 FROM jobs WHERE id='receipt-old'").fetchone())
            bg_left = c.execute("SELECT count(*) FROM jobs WHERE lane='background'").fetchone()[0]
            self.assertEqual(bg_left, 20)
            obj_raw = c.execute('SELECT chunks_json FROM objects WHERE sha=?', (sha,)).fetchone()[0]
            self.assertTrue(is_preview_chunks(json.loads(obj_raw)))
            ext_row = c.execute('SELECT chunks_json, chunks_z FROM extractions WHERE object_sha=?', (sha,)).fetchone()
            self.assertEqual(ext_row['chunks_json'], '')
            self.assertIsNotNone(ext_row['chunks_z'])
            self.assertEqual(c.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])

        # All readers still read full untruncated content (including tail marker).
        detail = self.v.detail(fid)
        self.assertIn('TAILMARKER98765', ''.join(ch['text'] for ch in detail['chunks']))
        listed = self.v.list_files(q='TAILMARKER98765')
        self.assertEqual(listed['total'], 1)
        self.assertIn('TAILMARKER98765', listed['files'][0]['excerpt'])
        k = Knowledge(self.v.root)
        self.assertIn('TAILMARKER98765', ''.join(ch['text'] for ch in k.read(fid)['chunks']))
        self.assertEqual(k.search('TAILMARKER98765')['results'][0]['id'], fid)

    def test_dual_lane_interactive_and_cangye_lock_not_blocked_by_background_job(self):
        self.v.close()
        self.v = Vault(self.root / 'library', start_worker=True)
        bg_started = threading.Event()
        bg_release = threading.Event()
        finish_order = []

        def fake_bg(jid, payload):
            bg_started.set()
            bg_release.wait(timeout=5)
            finish_order.append('background')
            return {'ok': True, 'errors': []}

        self.v.job_fake_bg = fake_bg
        bg_id = self.v.queue('fake_bg', {}, lane='background')['job_id']
        self.assertTrue(bg_started.wait(timeout=3), 'background worker did not start')

        # While background job is running (outside locks), exclusive Cangye guard must succeed immediately!
        with original_lock.guard(self.v.root, exclusive=True):
            pass

        # Interactive import must complete BEFORE the background job finishes.
        f = self.docs / 'quick.txt'
        f.write_text('交互通道优先完成测试内容。')
        imp_id = self.v.submit_import([str(f)], 'in-place')['job_id']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.v.job_receipt(imp_id)['state'] == 'done':
                finish_order.append('interactive')
                break
            time.sleep(0.03)
        self.assertEqual(finish_order, ['interactive'])

        bg_release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.v.job_receipt(bg_id)['state'] == 'done':
                break
            time.sleep(0.03)
        self.assertEqual(self.v.job_receipt(bg_id)['state'], 'done')
        self.assertEqual(finish_order, ['interactive', 'background'])

    def test_bg_pause_does_not_block_interactive_lane(self):
        self.v.close()
        self.v = Vault(self.root / 'library', start_worker=True)
        self.v.set_bg_pause(True)
        ran_bg = threading.Event()
        self.v.job_noop_bg = lambda jid, p: (ran_bg.set(), {'errors': []})[1]
        bg_id = self.v.queue('noop_bg', {}, lane='background')['job_id']
        f = self.docs / 'interactive_ok.txt'
        f.write_text('独立暂停后台通道不影响导入。')
        imp_id = self.v.submit_import([str(f)], 'in-place')['job_id']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.v.job_receipt(imp_id)['state'] != 'done':
            time.sleep(0.03)
        self.assertEqual(self.v.job_receipt(imp_id)['state'], 'done')
        self.assertFalse(ran_bg.is_set())
        self.assertEqual(self.v.job_receipt(bg_id)['state'], 'queued')
        self.v.set_bg_pause(False)
        self.assertTrue(ran_bg.wait(timeout=3))

    def test_original_lock_redact_compact_and_restore_both_new_and_legacy_v1_snapshots(self):
        p = self.docs / 'secret.txt'
        p.write_text('机密测试语料 SecretEmeraldToken 与人工智能治理原则。')
        fid = self.v.ingest(p, self.sid, 'managed')

        # 1. Snapshot + Redact + Compact with new 1.11 format
        with self.v.db() as c:
            _, zipped = original_lock.snapshot(self.v.root, c, [fid])
            meta = json.loads(zlib.decompress(zipped))
            self.assertNotIn('passage_terms', meta['tables'])
            self.assertTrue(meta['tables']['extractions'][0]['chunks_json'])
            self.assertNotIn('chunks_z', meta['tables']['extractions'][0])
            c.execute("PRAGMA secure_delete=ON")
            original_lock.redact(self.v.root, c, meta)
            original_lock.compact(c)

        # Verify zero plaintext residue in SQLite + WAL
        needle = b'SecretEmeraldToken'
        for path in (self.v.dbpath, self.v.root / 'library.sqlite3-wal'):
            if path.is_file():
                self.assertNotIn(needle, path.read_bytes(), f'Plaintext residue in {path}')

        # 2. Restore from new snapshot
        with self.v.db() as c:
            original_lock.restore_index(c, meta)
        self.assertTrue(self.v.knowledge_health()['counts_consistent'])
        k = Knowledge(self.v.root)
        self.assertEqual(k.search('SecretEmeraldToken')['results'][0]['id'], fid)
        self.assertEqual(k.search('人工智能 原则')['results'][0]['id'], fid)

        # 3. Simulate restoring a legacy 1.10.12 v1 snapshot (which contains passage_terms rows and plain chunks_json)
        v1_meta = json.loads(json.dumps(meta))
        v1_meta['tables']['passage_terms'] = [
            {'passage_id': row['id'], 'text': '机密 测试 人工智能 治理'}
            for row in v1_meta['tables']['passages']
        ]
        with self.v.db() as c:
            c.execute("PRAGMA secure_delete=ON")
            original_lock.redact(self.v.root, c, v1_meta)
            original_lock.compact(c)
            original_lock.restore_index(c, v1_meta)
        self.assertTrue(self.v.knowledge_health()['counts_consistent'])
        self.assertEqual(k.search('SecretEmeraldToken')['results'][0]['id'], fid)
        self.assertEqual(k.search('人工智能 原则')['results'][0]['id'], fid)

    def test_rebuild_knowledge_preserves_passage_seq_and_vectors(self):
        import semantic_search as ss
        p = self.docs / 'keepvec.txt'
        p.write_text('重建词面索引时必须保留段落整型序号与已构建的语义向量。')
        self.v.ingest(p, self.sid, 'in-place')
        with self.v.db() as c:
            m = ss.ensure_model(c, ss.DEFAULT_MODEL, 512, activate=True)
            seq, eid = c.execute('SELECT ps.seq, p.extraction_id FROM passage_seq ps JOIN passages p ON p.id=ps.passage_id').fetchone()
            sc, blob = ss.quantize_int8([1.0] + [0.0] * 511)
            c.execute('INSERT INTO passage_vectors VALUES(?,?,?,?,?,?)', (m['id'], seq, eid, sc, blob, ss.stamp()))
            c.execute('DELETE FROM passage_terms')
        self.assertFalse(self.v.knowledge_health()['counts_consistent'])
        self.run_job('rebuild_knowledge', {})
        self.assertTrue(self.v.knowledge_health()['counts_consistent'])
        with self.v.db() as c:
            new_seq = c.execute('SELECT seq FROM passage_seq').fetchone()[0]
            vec_count = c.execute('SELECT count(*) FROM passage_vectors').fetchone()[0]
        self.assertEqual(new_seq, seq)
        self.assertEqual(vec_count, 1)


if __name__ == '__main__':
    unittest.main()
