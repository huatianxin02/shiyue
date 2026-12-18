"""Versioned evidence and explicit AI scopes, stored alongside the original index.

SQLite is the authority. FTS rows are rebuildable; extraction text is immutable.
No third-party model or network access is required.
"""
import hashlib
import json
import re
import sqlite3
import uuid
import zlib
from contextlib import closing
from datetime import datetime, timezone

from chinese_search import index_words

SPLITTER_VERSION = 1
KNOWLEDGE_SCHEMA_VERSION = '2'
PREVIEW_THRESHOLD = 2048


def compress_chunks(chunks):
    raw = json.dumps(chunks, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return zlib.compress(raw, 6)


def load_chunks(chunks_json=None, chunks_z=None):
    if chunks_z is not None:
        return json.loads(zlib.decompress(chunks_z).decode('utf-8'))
    return json.loads(chunks_json or '[]')


def is_preview_chunks(chunks):
    return bool(chunks) and isinstance(chunks, list) and isinstance(chunks[0], dict) and bool(chunks[0].get('_preview'))


def make_preview_chunks_json(chunks):
    full = json.dumps(chunks, ensure_ascii=False)
    if len(full.encode('utf-8')) <= PREVIEW_THRESHOLD:
        return full
    first = chunks[0] if chunks else None
    if not first:
        return '[]'
    stub = [{
        'text': (first.get('text') or '')[:400],
        'label': first.get('label', ''),
        'page': first.get('page'),
        'offset': first.get('offset', 0),
        '_preview': True,
    }]
    return json.dumps(stub, ensure_ascii=False)


def load_object_chunks(c, sha, fallback_json=None):
    """Load full chunks for an object; resolve active_extractions when objects.chunks_json is a preview stub."""
    parsed = None
    if fallback_json is not None:
        try:
            parsed = json.loads(fallback_json or '[]')
        except (ValueError, TypeError):
            parsed = None
        if parsed is not None and not is_preview_chunks(parsed):
            return parsed
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_extractions'").fetchone():
        cols = {r[1] for r in c.execute('PRAGMA table_info(extractions)')}
        if 'chunks_z' in cols:
            row = c.execute(
                'SELECT e.chunks_json, e.chunks_z FROM active_extractions a '
                'JOIN extractions e ON e.id=a.extraction_id WHERE a.object_sha=?', (sha,)
            ).fetchone()
            if row:
                return load_chunks(row['chunks_json'], row['chunks_z'])
        else:
            row = c.execute(
                'SELECT e.chunks_json FROM active_extractions a '
                'JOIN extractions e ON e.id=a.extraction_id WHERE a.object_sha=?', (sha,)
            ).fetchone()
            if row:
                return load_chunks(row['chunks_json'])
    if parsed is not None:
        return parsed
    row = c.execute('SELECT chunks_json FROM objects WHERE sha=?', (sha,)).fetchone()
    return json.loads(row['chunks_json'] or '[]') if row else []


def stamp():
    return datetime.now(timezone.utc).isoformat()


def tokens(text):
    return ' '.join(re.findall(r'[\u3400-\u9fff]|[^\W_]+', re.sub(r'([\u3400-\u9fff])', r' \1 ', text.lower()), re.UNICODE))


def extraction_hash(chunks):
    return hashlib.sha256(json.dumps(chunks, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def split_passages(chunks):
    """Split at paragraph/sentence boundaries; keep offsets into legacy chunks."""
    for index, chunk in enumerate(chunks):
        text = chunk.get('text', '')
        heading = chunk.get('label', '')
        for block in re.finditer(r'\S(?:.*?\S)?(?=\n\s*\n|\Z)', text, re.S):
            position, end = block.span()
            while position < end:
                stop = min(position + 800, end)
                if stop < end:
                    boundary = list(re.finditer(r'[。！？.!?；;]\s*|\n', text[position + 350:stop]))
                    if boundary:
                        stop = position + 350 + boundary[-1].end()
                raw = text[position:stop]
                leading = len(raw) - len(raw.lstrip())
                body = raw.strip()
                if body:
                    if body.startswith('#'):
                        heading = body.splitlines()[0].lstrip('# ').strip()[:200]
                    yield {'text': body, 'legacy_index': index, 'chunk_offset': position + leading,
                           'offset': int(chunk.get('offset') or 0) + position + leading,
                           'page': chunk.get('page'), 'bounds': chunk.get('bounds'),
                           'label': chunk.get('label', ''), 'heading': heading}
                position = stop


SCHEMA = '''
CREATE TABLE IF NOT EXISTS extractions(
 id TEXT PRIMARY KEY, object_sha TEXT NOT NULL REFERENCES objects(sha) ON DELETE CASCADE,
 fingerprint TEXT NOT NULL, splitter_version INTEGER NOT NULL, parser_version TEXT NOT NULL,
 chunks_json TEXT NOT NULL, created_at TEXT NOT NULL, chunks_z BLOB DEFAULT NULL,
 UNIQUE(object_sha,fingerprint,splitter_version));
CREATE TABLE IF NOT EXISTS active_extractions(
 object_sha TEXT PRIMARY KEY REFERENCES objects(sha) ON DELETE CASCADE,
 extraction_id TEXT NOT NULL REFERENCES extractions(id));
CREATE TABLE IF NOT EXISTS passages(
 id TEXT PRIMARY KEY, extraction_id TEXT NOT NULL REFERENCES extractions(id) ON DELETE CASCADE,
 ordinal INTEGER NOT NULL, legacy_index INTEGER NOT NULL, chunk_offset INTEGER NOT NULL,
 text TEXT NOT NULL, page INTEGER, bounds TEXT, label TEXT, heading TEXT, offset INTEGER,
 UNIQUE(extraction_id,ordinal));
CREATE TABLE IF NOT EXISTS passage_seq(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,
 passage_id TEXT UNIQUE NOT NULL REFERENCES passages(id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS passages_extraction ON passages(extraction_id,ordinal);
CREATE INDEX IF NOT EXISTS extractions_object ON extractions(object_sha,fingerprint);
CREATE VIRTUAL TABLE IF NOT EXISTS passage_search USING fts5(passage_id UNINDEXED,text,heading,tokenize='unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS passage_terms USING fts5(text,tokenize='unicode61',content='',contentless_delete=1);
CREATE TRIGGER IF NOT EXISTS passages_delete AFTER DELETE ON passages BEGIN
 DELETE FROM passage_search WHERE passage_id=old.id;
END;
CREATE TRIGGER IF NOT EXISTS passage_seq_delete AFTER DELETE ON passage_seq BEGIN
 DELETE FROM passage_terms WHERE rowid=old.seq;
END;
CREATE TABLE IF NOT EXISTS knowledge_profiles(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL,
 all_files INTEGER NOT NULL, source_ids TEXT NOT NULL, collection_ids TEXT NOT NULL,
 updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reading_notes(
 id TEXT PRIMARY KEY, file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
 sha TEXT NOT NULL, extraction_id TEXT NOT NULL, section INTEGER NOT NULL,
 label TEXT NOT NULL, kind TEXT NOT NULL, evidence TEXT NOT NULL, body TEXT NOT NULL,
 model TEXT NOT NULL, shared INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS reading_notes_file ON reading_notes(file_id,section,created_at);
CREATE TABLE IF NOT EXISTS file_notes(
 file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
 body TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS epub_covers(
 sha TEXT PRIMARY KEY REFERENCES objects(sha) ON DELETE CASCADE,
 epub_key TEXT NOT NULL, title TEXT NOT NULL, author TEXT NOT NULL,
 sections INTEGER NOT NULL, cover TEXT NOT NULL, notice TEXT NOT NULL DEFAULT '',
 file_size INTEGER NOT NULL, file_mtime_ns INTEGER NOT NULL,
 updated_at TEXT NOT NULL);
'''


def _ensure_passage_seq(c, pid):
    row = c.execute('SELECT seq FROM passage_seq WHERE passage_id=?', (pid,)).fetchone()
    if row:
        return row[0]
    cur = c.execute('INSERT INTO passage_seq(passage_id) VALUES(?)', (pid,))
    return cur.lastrowid


def record_extraction(c, sha, chunks, parser_version='builtin-2'):
    if any(chunk.get('ocr') for chunk in chunks) and '+vision-ocr' not in parser_version:
        parser_version += '+vision-ocr-1'
    fingerprint = extraction_hash(chunks)
    extraction_id = hashlib.sha256(f'{sha}:{fingerprint}:{SPLITTER_VERSION}'.encode()).hexdigest()
    exists = c.execute('SELECT 1 FROM extractions WHERE id=?', (extraction_id,)).fetchone()
    if not exists:
        c.execute(
            'INSERT INTO extractions(id,object_sha,fingerprint,splitter_version,parser_version,chunks_json,created_at,chunks_z) VALUES(?,?,?,?,?,?,?,?)',
            (extraction_id, sha, fingerprint, SPLITTER_VERSION, parser_version, '', stamp(), compress_chunks(chunks)),
        )
        for ordinal, p in enumerate(split_passages(chunks)):
            pid = hashlib.sha256(f'{extraction_id}:{ordinal}'.encode()).hexdigest()
            c.execute('INSERT INTO passages VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                      (pid, extraction_id, ordinal, p['legacy_index'], p['chunk_offset'], p['text'],
                       p['page'], json.dumps(p['bounds']), p['label'], p['heading'], p['offset']))
            seq = _ensure_passage_seq(c, pid)
            c.execute('INSERT INTO passage_search VALUES(?,?,?)', (pid, tokens(p['text']), tokens(p['heading'])))
            c.execute('INSERT INTO passage_terms(rowid,text) VALUES(?,?)', (seq, index_words(p['text'])))
    c.execute('INSERT INTO active_extractions VALUES(?,?) ON CONFLICT(object_sha) DO UPDATE SET extraction_id=excluded.extraction_id',
              (sha, extraction_id))
    return extraction_id


def initialize(vault):
    with vault.db() as c:
        ready = c.execute("SELECT value FROM settings WHERE key='knowledge_schema'").fetchone()
        needs_v2 = False
        if ready:
            ext_cols = {r[1] for r in c.execute('PRAGMA table_info(extractions)')}
            pt_cols = {r[1] for r in c.execute('PRAGMA table_info(passage_terms)')}
            needs_v2 = (ready[0] != KNOWLEDGE_SCHEMA_VERSION or 'chunks_z' not in ext_cols or 'passage_id' in pt_cols)
    if not ready:
        # The snapshot belongs to the old schema, before any new tables or backfill.
        backup = vault.root / 'backups' / ('pre-1.4.0-' + uuid.uuid4().hex[:8] + '.sqlite3')
        with closing(sqlite3.connect(vault.dbpath)) as src, closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
    elif needs_v2:
        backup = vault.root / 'backups' / ('pre-1.11.0-storage-' + uuid.uuid4().hex[:8] + '.sqlite3')
        with closing(sqlite3.connect(vault.dbpath)) as src, closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
    with vault.db() as c:
        c.executescript(SCHEMA)
        from semantic_search import SEMANTIC_SCHEMA
        c.executescript(SEMANTIC_SCHEMA)
        c.execute('BEGIN IMMEDIATE')
        if 'chunks_z' not in {r[1] for r in c.execute('PRAGMA table_info(extractions)')}:
            c.execute('ALTER TABLE extractions ADD COLUMN chunks_z BLOB DEFAULT NULL')
        # Ensure passages_delete trigger does not reference legacy passage_terms.passage_id.
        trig = c.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='passages_delete'").fetchone()
        if trig and 'passage_terms' in (trig[0] or ''):
            c.execute('DROP TRIGGER passages_delete')
            c.execute('CREATE TRIGGER passages_delete AFTER DELETE ON passages BEGIN DELETE FROM passage_search WHERE passage_id=old.id; END')
        # Migrate legacy passage_terms(passage_id, text) to contentless passage_terms(text) keyed by passage_seq.seq.
        if 'passage_id' in {r[1] for r in c.execute('PRAGMA table_info(passage_terms)')}:
            c.execute('DROP TRIGGER IF EXISTS passage_seq_delete')
            c.execute('DELETE FROM passage_seq WHERE passage_id NOT IN (SELECT id FROM passages)')
            c.execute('INSERT OR IGNORE INTO passage_seq(passage_id) SELECT id FROM passages ORDER BY extraction_id, ordinal')
            c.execute("CREATE VIRTUAL TABLE passage_terms_v2 USING fts5(text,tokenize='unicode61',content='',contentless_delete=1)")
            c.execute(
                'INSERT INTO passage_terms_v2(rowid,text) '
                'SELECT ps.seq, pt.text FROM passage_seq ps '
                'JOIN passage_terms pt ON pt.passage_id=ps.passage_id '
                'GROUP BY ps.seq'
            )
            c.execute('DROP TABLE passage_terms')
            c.execute('ALTER TABLE passage_terms_v2 RENAME TO passage_terms')
            c.execute('CREATE TRIGGER IF NOT EXISTS passage_seq_delete AFTER DELETE ON passage_seq BEGIN DELETE FROM passage_terms WHERE rowid=old.seq; END')
        if not ready:
            c.execute('DELETE FROM passage_seq WHERE passage_id NOT IN (SELECT id FROM passages)')
            for row in c.execute('SELECT sha,chunks_json,extract_version FROM objects').fetchall():
                record_extraction(c, row['sha'], json.loads(row['chunks_json']), f'builtin-{row["extract_version"]}')
            c.execute("INSERT OR IGNORE INTO knowledge_profiles VALUES('default','默认 AI 访问',1,1,'[]','[]',?)", (stamp(),))
        else:
            c.execute('DELETE FROM passage_seq WHERE passage_id NOT IN (SELECT id FROM passages)')
            c.execute('INSERT OR IGNORE INTO passage_seq(passage_id) SELECT id FROM passages ORDER BY extraction_id, ordinal')
        c.execute("INSERT OR REPLACE INTO settings VALUES('knowledge_schema',?)", (KNOWLEDGE_SCHEMA_VERSION,))


def scope_sql(c, profile='default', alias='f'):
    scope,args=_profile_scope(c,profile,alias)
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='origin_locks'").fetchone():
        scope=f'({scope}) AND NOT EXISTS(SELECT 1 FROM origin_locks ol WHERE ol.file_id={alias}.id)'
    return scope,args

def _profile_scope(c, profile='default', alias='f'):
    """Evaluate on every call, before ranking/LIMIT. None is local owner UI only."""
    if profile is None:
        return '1', []
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_profiles'").fetchone():
        if profile == 'default':
            return '1', []
        raise ValueError('AI 访问范围不存在或已撤销')
    row = c.execute('SELECT * FROM knowledge_profiles WHERE id=?', (profile,)).fetchone()
    if not row or not row['enabled']:
        raise ValueError('AI 访问范围不存在或已撤销')
    if row['all_files']:
        return '1', []
    sources, collections = json.loads(row['source_ids']), json.loads(row['collection_ids'])
    if not sources and not collections:
        return '0', []
    clauses, args = [], []
    if sources:
        clauses.append(f'{alias}.source_id IN (' + ','.join('?' for _ in sources) + ')')
        args.extend(sources)
    if collections:
        placeholders=','.join('?' for _ in collections)
        if 'parent_id' in {row[1] for row in c.execute('PRAGMA table_info(collections)')}:
            from collection_tree import descendant_query
            selected=descendant_query(placeholders)
        else:
            selected='SELECT id FROM collections WHERE id IN ('+placeholders+')'
        clauses.append(f'EXISTS(SELECT 1 FROM collection_files cf WHERE cf.file_id={alias}.id AND cf.collection_id IN ('+selected+'))')
        args.extend(collections)
    return ' AND '.join(clauses), args


class KnowledgeFeatures:
    def _db_disk_bytes(self):
        total = 0
        for suffix in ('', '-wal', '-shm'):
            p = self.dbpath.parent / (self.dbpath.name + suffix)
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    def knowledge_health(self):
        with self.db() as c:
            passages = c.execute('SELECT count(*) FROM passages').fetchone()[0]
            indexed = c.execute('SELECT count(*) FROM passage_search').fetchone()[0]
            has_seq = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='passage_seq'").fetchone())
            seq_count = c.execute('SELECT count(*) FROM passage_seq').fetchone()[0] if has_seq else passages
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='passage_terms_docsize'").fetchone():
                terms = c.execute('SELECT count(*) FROM passage_terms_docsize').fetchone()[0]
            else:
                terms = c.execute('SELECT count(*) FROM passage_terms').fetchone()[0]
            missing = c.execute('SELECT count(*) FROM objects o LEFT JOIN active_extractions a ON a.object_sha=o.sha WHERE a.extraction_id IS NULL').fetchone()[0]
            ext_cols = {r[1] for r in c.execute('PRAGMA table_info(extractions)')}
            legacy_uncompressed = c.execute("SELECT count(*) FROM extractions WHERE chunks_z IS NULL AND chunks_json!=''").fetchone()[0] if 'chunks_z' in ext_cols else 0
            return {'passages': passages, 'extractions': c.execute('SELECT count(*) FROM extractions').fetchone()[0],
                    'notes': c.execute('SELECT count(*) FROM file_notes WHERE body!=""').fetchone()[0],
                    'indexed_passages': indexed, 'word_indexed_passages': terms, 'passage_seq_count': seq_count,
                    'missing_extractions': missing, 'counts_consistent': passages == indexed == terms == seq_count and missing == 0,
                    'db_bytes': self._db_disk_bytes(), 'legacy_uncompressed_extractions': legacy_uncompressed,
                    'notice': '此处检查计数一致性；重建检索索引会从已保留正文重新生成索引。'}

    def job_rebuild_knowledge(self, jid, payload):
        # One transaction: cancellation or failure leaves the previous index intact.
        with self.lock, self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            for obj in c.execute('SELECT sha,chunks_json FROM objects WHERE sha NOT IN(SELECT sha FROM origin_objects)').fetchall():
                self.checkpoint()
                record_extraction(c, obj['sha'], load_object_chunks(c, obj['sha'], obj['chunks_json']))
            c.execute('DELETE FROM passage_search')
            c.execute('DELETE FROM passage_terms')
            c.execute('DELETE FROM passage_seq WHERE passage_id NOT IN (SELECT id FROM passages)')
            count = 0
            for p in c.execute('SELECT * FROM passages ORDER BY extraction_id, ordinal').fetchall():
                self.checkpoint()
                seq = _ensure_passage_seq(c, p['id'])
                c.execute('INSERT INTO passage_search VALUES(?,?,?)', (p['id'], tokens(p['text']), tokens(p['heading'] or '')))
                c.execute('INSERT INTO passage_terms(rowid,text) VALUES(?,?)', (seq, index_words(p['text'])))
                count += 1
            for f in c.execute('SELECT id FROM files').fetchall():
                self._index(c, f['id'])
            for table in ('search', 'passage_search', 'passage_terms'):
                c.execute(f"INSERT INTO {table}({table}) VALUES('integrity-check')")
        return {'passages': count, 'errors': []}

    def job_compact_db(self, jid, payload):
        """Prune old terminal jobs, compress legacy extractions, trim redundant object previews, optimize FTS and VACUUM."""
        bytes_before = self._db_disk_bytes()
        pruned_jobs = 0
        compressed_extractions = 0
        trimmed_objects = 0
        with self.lock:
            with self.db() as c:
                c.execute('BEGIN IMMEDIATE')
                pruned_jobs = self.prune_jobs(c)
                legacy_ids = [r[0] for r in c.execute("SELECT id FROM extractions WHERE chunks_z IS NULL AND chunks_json!=''").fetchall()]
                obj_rows = c.execute(
                    "SELECT o.sha, o.chunks_json FROM objects o "
                    "JOIN active_extractions a ON a.object_sha=o.sha "
                    "WHERE o.sha NOT IN (SELECT sha FROM origin_objects) AND length(o.chunks_json) > ?",
                    (PREVIEW_THRESHOLD,),
                ).fetchall()
                total_work = len(legacy_ids) + len(obj_rows) + 2
                c.commit()
            self.job_update(jid, total=total_work, done=0)
            done = 0
            # Batch compress legacy extractions
            for i in range(0, len(legacy_ids), 100):
                self.checkpoint()
                batch = legacy_ids[i:i + 100]
                with self.db() as c:
                    c.execute('BEGIN IMMEDIATE')
                    for eid in batch:
                        row = c.execute('SELECT chunks_json, chunks_z FROM extractions WHERE id=?', (eid,)).fetchone()
                        if not row or row['chunks_z'] is not None or not row['chunks_json']:
                            continue
                        chunks = json.loads(row['chunks_json'])
                        c.execute("UPDATE extractions SET chunks_z=?, chunks_json='' WHERE id=?", (compress_chunks(chunks), eid))
                        compressed_extractions += 1
                done += len(batch)
                self.job_update(jid, done=done)
            # Batch trim redundant objects.chunks_json into lightweight preview stubs
            for i in range(0, len(obj_rows), 100):
                self.checkpoint()
                batch = obj_rows[i:i + 100]
                with self.db() as c:
                    c.execute('BEGIN IMMEDIATE')
                    for o in batch:
                        raw = o['chunks_json'] or '[]'
                        try:
                            parsed = json.loads(raw)
                        except (ValueError, TypeError):
                            continue
                        if is_preview_chunks(parsed):
                            continue
                        preview = make_preview_chunks_json(parsed)
                        if len(preview) < len(raw):
                            c.execute('UPDATE objects SET chunks_json=? WHERE sha=?', (preview, o['sha']))
                            trimmed_objects += 1
                done += len(batch)
                self.job_update(jid, done=done)
            self.checkpoint()
            with self.db() as c:
                c.execute('BEGIN IMMEDIATE')
                for table in ('search', 'passage_search', 'passage_terms'):
                    c.execute(f"INSERT INTO {table}({table}) VALUES('optimize')")
                    c.execute(f"INSERT INTO {table}({table}) VALUES('integrity-check')")
            done += 1
            self.job_update(jid, done=done)
            self.checkpoint()
            with closing(sqlite3.connect(self.dbpath, timeout=30, isolation_level=None)) as vc:
                vc.execute('PRAGMA foreign_keys=ON')
                vc.execute('VACUUM')
                vc.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            done += 1
            self.job_update(jid, done=done)
        bytes_after = self._db_disk_bytes()
        return {
            'bytes_before': bytes_before,
            'bytes_after': bytes_after,
            'saved_bytes': max(0, bytes_before - bytes_after),
            'pruned_jobs': pruned_jobs,
            'compressed_extractions': compressed_extractions,
            'trimmed_objects': trimmed_objects,
            'errors': [],
        }

    def job_embed_passages(self, jid, payload):
        import semantic_search
        return semantic_search.job_embed_passages(self, jid, payload)

    def semantic_status(self, check_service=True):
        import semantic_search
        return semantic_search.semantic_status(self, check_service=check_service)

    def save_semantic_config(self, data):
        import semantic_search
        return semantic_search.save_config(self, data)

    def queue_semantic_build(self, incremental=True, rebuild=False):
        with self.db() as c:
            existing = c.execute(
                "SELECT id FROM jobs WHERE kind='embed_passages' AND state IN ('queued','running') LIMIT 1"
            ).fetchone()
            if existing:
                return {'job_id': existing['id'], 'reused': True}
        return self.queue(
            'embed_passages',
            {'incremental': bool(incremental) and not bool(rebuild), 'rebuild': bool(rebuild)},
            lane='background',
            priority=0,
        )

    def knowledge_profiles(self):
        with self.db() as c:
            out = []
            for r in c.execute('SELECT * FROM knowledge_profiles ORDER BY updated_at,id'):
                row = dict(r)
                for key in ('source_ids', 'collection_ids'):
                    row[key] = json.loads(row[key])
                out.append(row)
            return out

    def save_knowledge_profile(self, name, source_ids=None, collection_ids=None, all_files=False, enabled=True, id=None):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError('范围名称需要 1–80 字')
        if type(all_files) is not bool or type(enabled) is not bool:
            raise ValueError('范围开关无效')
        with self.db() as c:
            for values, table in ((source_ids, 'sources'), (collection_ids, 'collections')):
                if values is not None and (not isinstance(values, list) or len(values) > 1000 or any(not isinstance(v, str) for v in values)):
                    raise ValueError('范围选择无效')
                if any(not c.execute(f'SELECT 1 FROM {table} WHERE id=?', (v,)).fetchone() for v in values or []):
                    raise ValueError('所选来源或分类已不存在')
            if id is not None and not c.execute('SELECT 1 FROM knowledge_profiles WHERE id=?', (id,)).fetchone():
                raise ValueError('AI 访问范围不存在')
            identifier = id or uuid.uuid4().hex
            c.execute('INSERT INTO knowledge_profiles VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,enabled=excluded.enabled,all_files=excluded.all_files,source_ids=excluded.source_ids,collection_ids=excluded.collection_ids,updated_at=excluded.updated_at',
                      (identifier, name.strip(), int(enabled), int(all_files), json.dumps(source_ids or []), json.dumps(collection_ids or []), stamp()))
        return {'id': identifier}

    def note(self, file_id, body=None, expected_updated_at=None):
        self.check_unlocked(file_id)
        with self.db() as c:
            if not c.execute('SELECT 1 FROM files WHERE id=?', (file_id,)).fetchone():
                raise ValueError('资料不存在')
            row = c.execute('SELECT * FROM file_notes WHERE file_id=?', (file_id,)).fetchone()
            if body is not None:
                if not isinstance(body, str) or len(body) > 100000:
                    raise ValueError('笔记最多 10 万字')
                if (row['updated_at'] if row else '') != (expected_updated_at or ''):
                    raise ValueError('笔记已在其他窗口修改，请重新打开后合并')
                c.execute('INSERT INTO file_notes VALUES(?,?,?) ON CONFLICT(file_id) DO UPDATE SET body=excluded.body,updated_at=excluded.updated_at', (file_id, body, stamp()))
                row = c.execute('SELECT * FROM file_notes WHERE file_id=?', (file_id,)).fetchone()
            return dict(row) if row else {'file_id': file_id, 'body': '', 'updated_at': ''}
