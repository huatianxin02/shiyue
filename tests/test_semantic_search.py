"""Phase B regression & security tests: local hybrid semantic search, MRL 512-dim int8
quantization, Swift Accelerate VectorSearch, RRF fusion, cursor pagination, profile
pre-filtering, versioned citations, Cangye zero vector residue, SSRF and auth boundaries."""
import hashlib
import io
import json
import math
import socket
import tempfile
import threading
import time
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import original_lock
import semantic_search as ss
from knowledge_mcp import Knowledge, serve as mcp_serve
from server import Handler
from vault import Vault


def _make_topic_vector(text: str, full_dim: int = 2560) -> list[float]:
    """Deterministic 2560-dim embedding generator grouping conceptual synonyms in first 512 dims."""
    lower = text.lower()
    vec = [0.0] * full_dim
    # Topic 0: Three Kingdoms / Taoyuan / political mistake (zero lexical overlap test!)
    if any(k in lower for k in ('刘备', '关羽', '张飞', '伐吴', '夷陵', '桃园结义', '政治失误')):
        for i in range(0, 64):
            vec[i] += 1.0
    # Topic 1: Quantum computing / qubits
    if any(k in lower for k in ('量子', '超导比特', '退相干', 'quantum', 'qubit')):
        for i in range(64, 128):
            vec[i] += 1.0
    # Topic 2: Botanical / Alpine flora
    if any(k in lower for k in ('高山植物', '杜鹃', '海拔', '冰川')):
        for i in range(128, 192):
            vec[i] += 1.0
    # Topic 3: Secret topic (for profile pre-filtering leak test)
    if any(k in lower for k in ('秘密计划', '绝密财务', 'secret_concept')):
        for i in range(192, 256):
            vec[i] += 1.0
    # Add small deterministic fingerprint in dims 256..512 so every text has non-zero norm
    digest = hashlib.sha256(text.encode('utf-8')).digest()
    for i in range(32):
        vec[256 + i] += ((digest[i] - 128) / 128.0) * 0.05
    # Put garbage noise in trailing dims 512..2560 to verify MRL truncation ignores them!
    for i in range(512, full_dim):
        vec[i] = 99.0 if (i % 2 == 0) else -99.0
    return vec


class MockEmbeddingServer:
    def __init__(self, fail_after_calls: int | None = None, on_request=None):
        self.calls = []
        self.fail_after_calls = fail_after_calls
        self.on_request = on_request
        outer = self

        class MockHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == '/v1/models':
                    body = json.dumps({'data': [{'id': ss.DEFAULT_MODEL}]}).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                if self.path != '/v1/embeddings':
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get('Content-Length', '0'))
                req = json.loads(self.rfile.read(length).decode('utf-8'))
                outer.calls.append(req)
                if outer.on_request:
                    outer.on_request(req, len(outer.calls))
                if outer.fail_after_calls is not None and len(outer.calls) > outer.fail_after_calls:
                    self.send_response(503)
                    self.end_headers()
                    return
                inputs = req.get('input', [])
                if isinstance(inputs, str):
                    inputs = [inputs]
                data = [{'index': i, 'embedding': _make_topic_vector(t, 2560)} for i, t in enumerate(inputs)]
                body = json.dumps({'data': data}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), MockHandler)
        self.endpoint = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _FakeSocket:
    def __init__(self, data: bytes):
        self.input = io.BytesIO(data)
        self.output = io.BytesIO()

    def makefile(self, *_):
        return self.input

    def sendall(self, data: bytes):
        self.output.write(data)


class SemanticSearchTests(unittest.TestCase):
    def setUp(self):
        ss.reset_cooldown()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.docs = self.root / 'docs'
        self.docs.mkdir()
        self.v = Vault(self.root / 'library', start_worker=False)
        self.sid = self.v.add_source(self.docs, 'in-place')

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()
        ss.reset_cooldown()

    def _run_bg(self, jid):
        with self.v.db() as c:
            job = dict(c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone())
        self.v.run_bg_job(job)
        with self.v.db() as c:
            return dict(c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone())

    def test_mrl_truncation_normalization_and_int8_quantization_accuracy(self):
        raw_a = _make_topic_vector('刘备起兵伐吴导致夷陵惨败', 2560)
        raw_b = _make_topic_vector('桃园结义后的政治失误是什么', 2560)
        raw_c = _make_topic_vector('量子计算中的超导比特退相干问题', 2560)
        va = ss.truncate_and_normalize(raw_a, 512)
        vb = ss.truncate_and_normalize(raw_b, 512)
        vc = ss.truncate_and_normalize(raw_c, 512)
        self.assertEqual(len(va), 512)
        self.assertAlmostEqual(math.sqrt(sum(x * x for x in va)), 1.0, places=5)
        fp_sim_ab = sum(x * y for x, y in zip(va, vb))
        fp_sim_ac = sum(x * y for x, y in zip(va, vc))
        self.assertGreater(fp_sim_ab, 0.95)
        self.assertLess(fp_sim_ac, 0.1)

        import struct
        scale_a, blob_a = ss.quantize_int8(va)
        self.assertEqual(len(blob_a), 512)
        ints_a = struct.unpack('512b', blob_a)
        q_sim_ab = sum(x * y for x, y in zip(ints_a, vb)) * scale_a
        self.assertLess(abs(q_sim_ab - fp_sim_ab), 0.01)

    def test_hybrid_rrf_recall_semantic_only_and_mode_controls(self):
        mock = MockEmbeddingServer()
        try:
            f1 = self.docs / 'history.txt'
            f1.write_text('刘备为报关羽之仇执意兴兵伐吴，结果在夷陵被陆逊火烧连营七百里，蜀汉元气大伤。')
            f2 = self.docs / 'quantum.txt'
            f2.write_text('现代超导比特在低温环境下仍受退相干影响，需要容错量子纠错码保障计算精度。')
            f3 = self.docs / 'short.txt'
            f3.write_text('短句噪声')  # < 15 chars, must be skipped
            fid1 = self.v.ingest(f1, self.sid, 'in-place')
            fid2 = self.v.ingest(f2, self.sid, 'in-place')
            self.v.ingest(f3, self.sid, 'in-place')

            self.v.save_semantic_config({'enabled': True, 'endpoint': mock.endpoint, 'model_key': ss.DEFAULT_MODEL, 'dim': 512})
            jid = self.v.queue_semantic_build()['job_id']
            row = self._run_bg(jid)
            self.assertEqual(row['state'], 'done', row)
            res_job = json.loads(row['result'])
            self.assertEqual(res_job['embedded'], 2)

            status = self.v.semantic_status(check_service=True)
            self.assertTrue(status['service_online'])
            self.assertEqual(status['total_eligible_passages'], 2)
            self.assertEqual(status['embedded_passages'], 2)
            self.assertEqual(status['coverage'], 1.0)
            self.assertEqual(status['vector_bytes'], 1024)

            scorer = ss.VectorScorer(self.v.dbpath, daemon=True)
            try:
                k = Knowledge(self.v.root, scorer=scorer)
                # 1. Pure semantic query with ZERO lexical overlap with f1!
                sem = k.search('桃园结义后的政治失误')
                self.assertEqual(sem['search_mode_used'], 'hybrid')
                self.assertIsNone(sem['fallback_reason'])
                self.assertEqual(sem['results'][0]['id'], fid1)
                self.assertEqual(sem['results'][0]['retrieval'], 'semantic')
                self.assertIn('semantic', sem['results'][0]['explain']['channels'])
                self.assertGreater(sem['results'][0]['explain']['semantic_score'], 0.9)

                # 2. Combined exact + semantic hit -> retrieval='hybrid'
                hyb = k.search('夷陵')
                self.assertEqual(hyb['results'][0]['id'], fid1)
                self.assertEqual(hyb['results'][0]['retrieval'], 'hybrid')
                self.assertIn('exact', hyb['results'][0]['explain']['channels'])
                self.assertIn('semantic', hyb['results'][0]['explain']['channels'])

                # 3. Lexical-only mode skips semantic service completely
                calls_before = len(mock.calls)
                lex = k.search('夷陵', mode='lexical')
                self.assertEqual(len(mock.calls), calls_before)
                self.assertEqual(lex['search_mode_used'], 'lexical')
                self.assertEqual(lex['results'][0]['retrieval'], 'exact')
                self.assertEqual(k.search('桃园结义后的政治失误', mode='lexical')['results'], [])

                # 4. Stdio MCP search_library with mode & cursor
                reqs = [
                    {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'search_library', 'arguments': {'query': '桃园结义后的政治失误', 'mode': 'hybrid'}}},
                ]
                out = io.StringIO()
                mcp_serve(self.v.root, io.StringIO('\n'.join(json.dumps(r) for r in reqs)), out)
                mcp_res = json.loads(json.loads(out.getvalue().splitlines()[-1])['result']['content'][0]['text'])
                self.assertEqual(mcp_res['search_mode_used'], 'hybrid')
                self.assertEqual(mcp_res['results'][0]['id'], fid1)
            finally:
                scorer.close()
        finally:
            mock.close()

    def test_resumable_background_embedding_checkpoint_skips_completed_batches(self):
        # Create 6 docs, batch_size=2, fail on 2nd HTTP call -> resume must only send remaining 4 docs.
        for i in range(6):
            p = self.docs / f'doc_{i}.txt'
            p.write_text(f'第 {i} 份关于量子计算与超导比特的测试研究资料内容正文。')
            self.v.ingest(p, self.sid, 'in-place')

        mock = MockEmbeddingServer(fail_after_calls=1)
        try:
            self.v.save_semantic_config({'enabled': True, 'endpoint': mock.endpoint, 'model_key': ss.DEFAULT_MODEL, 'dim': 512})
            jid = self.v.queue('embed_passages', {'incremental': True, 'batch_size': 2}, lane='background')['job_id']
            failed_row = self._run_bg(jid)
            self.assertEqual(failed_row['state'], 'failed')
            self.assertEqual(failed_row['done'], 2)
            self.assertTrue(failed_row['cursor'].isdigit())
            self.assertEqual(len(mock.calls), 2)  # 1 succeeded (2 docs), 2nd failed

            # Fix server and retry -> must resume from cursor without re-embedding first 2 docs!
            mock.fail_after_calls = None
            self.v.retry(jid)
            resumed_row = self._run_bg(jid)
            self.assertEqual(resumed_row['state'], 'done', resumed_row)
            self.assertEqual(resumed_row['done'], 6)
            # Only 2 more batches (4 docs) sent on resume -> total 4 calls (not 5!)
            self.assertEqual(len(mock.calls), 4)
            self.assertEqual(self.v.semantic_status(check_service=False)['embedded_passages'], 6)
        finally:
            mock.close()

    def test_offline_fallback_and_circuit_breaker_cooldown(self):
        f = self.docs / 'offline.txt'
        f.write_text('离线降级测试：夷陵之战的历史记载与复盘分析材料。')
        fid = self.v.ingest(f, self.sid, 'in-place')

        # Find an unused closed loopback port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(('127.0.0.1', 0))
            closed_port = s.getsockname()[1]
        closed_ep = f'http://127.0.0.1:{closed_port}'
        self.v.save_semantic_config({'enabled': True, 'endpoint': closed_ep, 'model_key': ss.DEFAULT_MODEL, 'dim': 512})
        # Seed a vector row so search actually attempts semantic channel
        with self.v.db() as c:
            m = ss.active_model(c)
            seq, eid = c.execute('SELECT ps.seq, p.extraction_id FROM passage_seq ps JOIN passages p ON p.id=ps.passage_id').fetchone()
            sc, blob = ss.quantize_int8([1.0] + [0.0] * 511)
            c.execute('INSERT INTO passage_vectors VALUES(?,?,?,?,?,?)', (m['id'], seq, eid, sc, blob, ss.stamp()))

        k = Knowledge(self.v.root)
        r1 = k.search('夷陵')
        self.assertEqual(r1['search_mode_used'], 'lexical_fallback')
        self.assertTrue(r1['fallback_reason'])
        self.assertEqual(r1['results'][0]['id'], fid)
        self.assertTrue(ss.in_cooldown(closed_ep))

        # Second call inside cooldown must return immediately (< 100ms) with lexical fallback
        t0 = time.perf_counter()
        r2 = k.search('夷陵')
        elapsed = (time.perf_counter() - t0) * 1000
        self.assertEqual(r2['search_mode_used'], 'lexical_fallback')
        self.assertIn('冷却', r2['fallback_reason'])
        self.assertLess(elapsed, 100.0)

    def test_profile_prefiltering_prevents_semantic_leakage(self):
        mock = MockEmbeddingServer()
        try:
            pub_dir = self.root / 'public'; pub_dir.mkdir()
            sec_dir = self.root / 'secret'; sec_dir.mkdir()
            pub_f = pub_dir / 'pub.txt'
            pub_f.write_text('公开文档：包含一些常规的秘密计划讨论但属于授权公开资料。')
            sec_f = sec_dir / 'sec.txt'
            sec_f.write_text('绝密财务机密文件：最高匹配度的秘密计划 secret_concept 核心细节。')
            pub_sid = self.v.add_source(pub_dir, 'in-place')
            sec_sid = self.v.add_source(sec_dir, 'in-place')
            pub_fid = self.v.ingest(pub_f, pub_sid, 'in-place')
            sec_fid = self.v.ingest(sec_f, sec_sid, 'in-place')

            self.v.save_semantic_config({'enabled': True, 'endpoint': mock.endpoint, 'model_key': ss.DEFAULT_MODEL, 'dim': 512})
            self._run_bg(self.v.queue_semantic_build()['job_id'])

            # Limit profile to pub_sid ONLY!
            limited = self.v.save_knowledge_profile('仅公开', source_ids=[pub_sid], collection_ids=[], all_files=False)['id']
            scorer = ss.VectorScorer(self.v.dbpath, daemon=True)
            try:
                res = Knowledge(self.v.root, limited, scorer=scorer).search('secret_concept', limit=1)
                self.assertEqual([r['id'] for r in res['results']], [pub_fid])
                self.assertNotIn(sec_fid, [r['id'] for r in res['results']])

                # Empty profile must return zero hits and never even call LM Studio!
                empty = self.v.save_knowledge_profile('空范围', source_ids=[], collection_ids=[], all_files=False)['id']
                calls_before = len(mock.calls)
                res_empty = Knowledge(self.v.root, empty, scorer=scorer).search('secret_concept', limit=5)
                self.assertEqual(res_empty['results'], [])
                self.assertEqual(len(mock.calls), calls_before)
            finally:
                scorer.close()
        finally:
            mock.close()

    def test_version_drift_protection_and_cursor_pagination(self):
        mock = MockEmbeddingServer()
        try:
            # 1. Versioned citation after file revision
            f = self.docs / 'evolving.txt'
            f.write_text('第一版内容：刘备兴兵伐吴在夷陵遭遇惨败的原始分析。')
            fid = self.v.ingest(f, self.sid, 'in-place')
            self.v.save_semantic_config({'enabled': True, 'endpoint': mock.endpoint, 'model_key': ss.DEFAULT_MODEL, 'dim': 512})
            self._run_bg(self.v.queue_semantic_build()['job_id'])
            k = Knowledge(self.v.root)
            old_hit = k.search('桃园结义后的政治失误')['results'][0]

            # Revise same file to a totally different topic (quantum)
            f.write_text('第二版内容：超导比特与量子纠错码的全新实验报告文档。')
            self.v.ingest(f, self.sid, 'in-place')
            self._run_bg(self.v.queue_semantic_build()['job_id'])

            # Old topic must NOT recall revised document's stale vector!
            self.assertEqual(k.search('桃园结义后的政治失误')['results'], [])
            # New topic recalls revised version!
            new_hit = k.search('quantum qubit')['results'][0]
            self.assertEqual(new_hit['id'], fid)
            self.assertNotEqual(new_hit['extraction_id'], old_hit['extraction_id'])
            # Old immutable citation STILL reads v1 original passage!
            old_passage = k.passage(fid, old_hit['passage_id'])
            self.assertTrue(old_passage['historical'])
            self.assertIn('夷陵', old_passage['passages'][0]['text'])

            # 2. Cursor pagination across 25 matching docs (> 20 limit)
            for i in range(25):
                df = self.docs / f'page_{i:02d}.txt'
                df.write_text(f'分页测试文档编号 {i:02d}：超导比特与量子纠错码研究记录。')
                self.v.ingest(df, self.sid, 'in-place')
            self._run_bg(self.v.queue_semantic_build()['job_id'])

            p1 = k.search('量子', limit=10)
            self.assertEqual(len(p1['results']), 10)
            self.assertEqual(p1['next_cursor'], 'p:10')
            p2 = k.search('量子', limit=10, cursor=p1['next_cursor'])
            self.assertEqual(len(p2['results']), 10)
            self.assertEqual(p2['next_cursor'], 'p:20')
            p3 = k.search('量子', limit=10, cursor=p2['next_cursor'])
            self.assertGreaterEqual(len(p3['results']), 6)
            self.assertIsNone(p3['next_cursor'])
            all_ids = [r['id'] for r in p1['results'] + p2['results'] + p3['results']]
            self.assertEqual(len(all_ids), len(set(all_ids)), 'Duplicate files across paginated pages')

            with self.assertRaises(ValueError):
                k.search('量子', cursor='invalid-cursor')
        finally:
            mock.close()

    def test_cangye_lock_clears_vectors_and_inflight_embed_discards_locked_doc(self):
        f_lock = self.docs / 'lockme.txt'
        f_lock.write_text('待加锁文档：刘备兴兵伐吴在夷陵遭遇惨败的私密记录 LockVecMarker99。')
        fid_lock = self.v.ingest(f_lock, self.sid, 'managed')

        # 1. Build vector, load into VectorSearch --daemon, then redact + compact -> 0 rows & daemon invalidated!
        mock = MockEmbeddingServer()
        try:
            self.v.save_semantic_config({'enabled': True, 'endpoint': mock.endpoint, 'model_key': ss.DEFAULT_MODEL, 'dim': 512})
            self._run_bg(self.v.queue_semantic_build()['job_id'])
            with self.v.db() as c:
                self.assertEqual(c.execute('SELECT count(*) FROM passage_vectors').fetchone()[0], 1)

            scorer = ss.VectorScorer(self.v.dbpath, daemon=True)
            try:
                k = Knowledge(self.v.root, scorer=scorer)
                self.assertEqual(k.search('桃园结义后的政治失误')['results'][0]['id'], fid_lock)

                # Redact + compact while daemon is alive
                with self.v.db() as c:
                    _, zipped = original_lock.snapshot(self.v.root, c, [fid_lock])
                    meta = json.loads(zlib.decompress(zipped))
                    c.execute('PRAGMA secure_delete=ON')
                    original_lock.redact(self.v.root, c, meta)
                    original_lock.compact(c)
                    self.assertEqual(c.execute('SELECT count(*) FROM passage_vectors').fetchone()[0], 0)

                # Daemon must detect data_version change and return 0 hits!
                self.assertEqual(k.search('桃园结义后的政治失误')['results'], [])
                for p in (self.v.dbpath, self.v.root / 'library.sqlite3-wal'):
                    if p.is_file():
                        self.assertNotIn(b'LockVecMarker99', p.read_bytes())
            finally:
                scorer.close()
        finally:
            mock.close()

        # 2. In-flight lock race: doc gets locked into origin_objects DURING HTTP inference -> vector discarded!
        f_race = self.docs / 'race.txt'
        f_race.write_text('并发加锁竞态测试：高山植物杜鹃在海拔四千米冰川边缘生长。')
        fid_race = self.v.ingest(f_race, self.sid, 'in-place')
        with self.v.db() as c:
            race_sha = c.execute('SELECT sha FROM files WHERE id=?', (fid_race,)).fetchone()[0]

        def lock_mid_flight(req, call_num):
            with self.v.db() as c:
                c.execute("INSERT OR IGNORE INTO origin_batches VALUES('b1','/tmp/v','sealing','{}')")
                c.execute("INSERT OR IGNORE INTO origin_objects VALUES(?,'b1')", (race_sha,))

        mock2 = MockEmbeddingServer(on_request=lock_mid_flight)
        try:
            self.v.save_semantic_config({'enabled': True, 'endpoint': mock2.endpoint, 'model_key': ss.DEFAULT_MODEL, 'dim': 512})
            row = self._run_bg(self.v.queue_semantic_build()['job_id'])
            self.assertEqual(row['state'], 'done', row)
            self.assertEqual(json.loads(row['result'])['embedded'], 0)
            with self.v.db() as c:
                self.assertEqual(c.execute('SELECT count(*) FROM passage_vectors').fetchone()[0], 0)
        finally:
            mock2.close()

    def test_ssrf_endpoint_validation_and_http_auth_boundaries(self):
        # SSRF / non-loopback endpoints must be rejected
        for bad in (
            'https://127.0.0.1:1234',
            'http://192.168.1.10:1234',
            'http://0.0.0.0:1234',
            'http://example.com:1234',
            'http://user:pass@127.0.0.1:1234',
            'http://127.0.0.1:1234/v1/embeddings',
            'http://127.0.0.1:1234?a=1',
            'file:///etc/passwd',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ss.validate_endpoint(bad)

        self.assertEqual(ss.validate_endpoint('http://127.0.0.1:1234/'), 'http://127.0.0.1:1234')
        self.assertEqual(ss.validate_endpoint('http://localhost:8080'), 'http://localhost:8080')

        # HTTP auth boundaries via Handler: media cookie & URL token must be 403; X-Vault-Token must be 200.
        srv = SimpleNamespace(
            server_port=12345, origin='http://127.0.0.1:12345',
            token='test-owner-token', media_token='test-readonly-media', vault=self.v,
        )

        def req(path, method='GET', headers=None, payload=b''):
            pairs = {'Host': '127.0.0.1:12345', 'Connection': 'close', **(headers or {})}
            raw = '\r\n'.join([f'{method} {path} HTTP/1.1'] + [f'{k}: {v}' for k, v in pairs.items()])
            sock = _FakeSocket(raw.encode() + b'\r\n\r\n' + payload)
            Handler(sock, ('127.0.0.1', 1), srv)
            head, body = sock.output.getvalue().split(b'\r\n\r\n', 1)
            return int(head.split()[1]), body

        media_hdr = {'Cookie': 'shiyue_media=test-readonly-media'}
        for method, path in (
            ('GET', '/api/knowledge/semantic/status?probe=0'),
            ('POST', '/api/knowledge/semantic/config'),
            ('POST', '/api/knowledge/semantic/build'),
            ('POST', '/api/maintenance/compact'),
        ):
            self.assertEqual(req(path, method, media_hdr)[0], 403, (method, path))
            sep = '&' if '?' in path else '?'
            self.assertEqual(req(f'{path}{sep}token=test-owner-token', method)[0], 403, (method, path))

        owner_hdr = {'X-Vault-Token': 'test-owner-token', 'Content-Type': 'application/json'}
        code, body = req('/api/knowledge/semantic/status?probe=0', 'GET', owner_hdr)
        self.assertEqual(code, 200)
        self.assertIn('enabled', json.loads(body))

        bad_cfg = json.dumps({'endpoint': 'http://8.8.8.8:1234'}).encode()
        code, _ = req('/api/knowledge/semantic/config', 'POST', {**owner_hdr, 'Content-Length': str(len(bad_cfg))}, bad_cfg)
        self.assertEqual(code, 400)

        good_cfg = json.dumps({'enabled': False, 'endpoint': 'http://127.0.0.1:1234', 'dim': 512}).encode()
        code, body = req('/api/knowledge/semantic/config', 'POST', {**owner_hdr, 'Content-Length': str(len(good_cfg))}, good_cfg)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)['dim'], 512)

        compact_body = b'{}'
        code, body = req('/api/maintenance/compact', 'POST', {**owner_hdr, 'Content-Length': str(len(compact_body))}, compact_body)
        self.assertEqual(code, 200)
        self.assertIn('job_id', json.loads(body))


if __name__ == '__main__':
    unittest.main()
