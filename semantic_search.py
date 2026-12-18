"""Local-only hybrid semantic search core: LM Studio loopback client, int8 MRL quantization,
Swift Accelerate VectorSearch bridge, and resumable background embedding job.

No external cloud calls, no third-party Python packages, strict loopback and Cangye lock discipline.
"""
from __future__ import annotations

import json
import math
import os
import re
import socket
import sqlite3
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import original_lock

DEFAULT_ENDPOINT = 'http://127.0.0.1:1234'
DEFAULT_MODEL = 'text-embedding-qwen3-embedding-4b'
DEFAULT_DIM = 512
ALLOWED_DIMS = (256, 512, 768, 1024)
MIN_PASSAGE_CHARS = 15
QUERY_TIMEOUT_SECONDS = 1.5
BATCH_TIMEOUT_SECONDS = 30.0
COOLDOWN_SECONDS = 15.0
DEFAULT_MIN_SCORE = 0.28
PROMPT_VERSION = 1
QUERY_PREFIX = 'Instruct: Given a search query, retrieve relevant passages that answer the query\nQuery: '
MODEL_KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/@+-]{0,149}$')

BASE = Path(__file__).resolve().parent
HELPER_PATH = BASE / 'bin' / 'VectorSearch'

SEMANTIC_SCHEMA = '''
CREATE TABLE IF NOT EXISTS embedding_models (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    model_key      TEXT    NOT NULL,
    dim            INTEGER NOT NULL CHECK (dim IN (256, 512, 768, 1024)),
    quant          TEXT    NOT NULL DEFAULT 'int8' CHECK (quant = 'int8'),
    prompt_version INTEGER NOT NULL DEFAULT 1,
    active         INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT    NOT NULL,
    UNIQUE (model_key, dim, quant, prompt_version)
);
CREATE TABLE IF NOT EXISTS passage_vectors (
    model_id      INTEGER NOT NULL REFERENCES embedding_models(id) ON DELETE CASCADE,
    passage_seq   INTEGER NOT NULL REFERENCES passage_seq(seq) ON DELETE CASCADE,
    extraction_id TEXT    NOT NULL REFERENCES extractions(id) ON DELETE CASCADE,
    scale         REAL    NOT NULL,
    vec           BLOB    NOT NULL,
    updated_at    TEXT    NOT NULL,
    PRIMARY KEY (model_id, passage_seq)
);
CREATE INDEX IF NOT EXISTS pv_extraction ON passage_vectors(extraction_id);
'''


class ServiceUnavailable(RuntimeError):
    """Raised when local LM Studio embedding service is offline, timed out, or in cooldown."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError('本机向量服务不允许重定向')


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
_COOLDOWN_LOCK = threading.Lock()
_COOLDOWN_UNTIL: dict[str, float] = {}


def stamp():
    return datetime.now(timezone.utc).isoformat()


def reset_cooldown(endpoint: str | None = None):
    with _COOLDOWN_LOCK:
        if endpoint is None:
            _COOLDOWN_UNTIL.clear()
        else:
            _COOLDOWN_UNTIL.pop(endpoint, None)


def in_cooldown(endpoint: str) -> bool:
    with _COOLDOWN_LOCK:
        return time.monotonic() < _COOLDOWN_UNTIL.get(endpoint, 0.0)


def mark_cooldown(endpoint: str, seconds: float = COOLDOWN_SECONDS):
    with _COOLDOWN_LOCK:
        _COOLDOWN_UNTIL[endpoint] = time.monotonic() + seconds


def validate_endpoint(url: str) -> str:
    if not isinstance(url, str) or not 1 <= len(url.strip()) <= 200:
        raise ValueError('本地向量服务地址无效')
    raw = url.strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme != 'http':
        raise ValueError('本地向量服务仅支持 http 回环地址')
    if parsed.username is not None or parsed.password is not None:
        raise ValueError('本地向量服务地址不能包含认证信息')
    if parsed.query or parsed.fragment or parsed.path not in ('', '/'):
        raise ValueError('本地向量服务地址仅填写协议、主机和端口，例如 http://127.0.0.1:1234')
    host = (parsed.hostname or '').lower()
    if host not in ('127.0.0.1', 'localhost'):
        raise ValueError('本地向量服务仅允许连接本机回环地址（127.0.0.1 或 localhost）')
    try:
        port = parsed.port
    except ValueError:
        raise ValueError('本地向量服务端口无效') from None
    if port is None:
        port = 1234
    if not 1 <= port <= 65535:
        raise ValueError('本地向量服务端口超出范围')
    return f'http://{host}:{port}'


def validate_model_key(key: str) -> str:
    if not isinstance(key, str) or not MODEL_KEY_RE.fullmatch(key.strip()):
        raise ValueError('模型标识无效')
    return key.strip()


def validate_dim(dim) -> int:
    if type(dim) is not int or dim not in ALLOWED_DIMS:
        raise ValueError(f'向量维度仅支持 {list(ALLOWED_DIMS)}')
    return dim


def get_config(c: sqlite3.Connection) -> dict:
    row = c.execute("SELECT value FROM settings WHERE key='semantic_config'").fetchone()
    cfg = {
        'enabled': False,
        'endpoint': DEFAULT_ENDPOINT,
        'model_key': DEFAULT_MODEL,
        'dim': DEFAULT_DIM,
    }
    if row and row[0]:
        try:
            saved = json.loads(row[0])
            if isinstance(saved, dict):
                if isinstance(saved.get('enabled'), bool):
                    cfg['enabled'] = saved['enabled']
                if isinstance(saved.get('endpoint'), str):
                    try:
                        cfg['endpoint'] = validate_endpoint(saved['endpoint'])
                    except ValueError:
                        pass
                if isinstance(saved.get('model_key'), str) and MODEL_KEY_RE.fullmatch(saved['model_key'].strip()):
                    cfg['model_key'] = saved['model_key'].strip()
                if type(saved.get('dim')) is int and saved['dim'] in ALLOWED_DIMS:
                    cfg['dim'] = saved['dim']
        except (ValueError, TypeError):
            pass
    return cfg


def ensure_model(c: sqlite3.Connection, model_key: str, dim: int, activate: bool = True) -> dict:
    model_key = validate_model_key(model_key)
    dim = validate_dim(dim)
    c.execute(
        'INSERT OR IGNORE INTO embedding_models(model_key,dim,quant,prompt_version,active,created_at) '
        "VALUES(?,?,'int8',?,0,?)",
        (model_key, dim, PROMPT_VERSION, stamp()),
    )
    row = c.execute(
        "SELECT * FROM embedding_models WHERE model_key=? AND dim=? AND quant='int8' AND prompt_version=?",
        (model_key, dim, PROMPT_VERSION),
    ).fetchone()
    if activate:
        c.execute('UPDATE embedding_models SET active=CASE WHEN id=? THEN 1 ELSE 0 END', (row['id'],))
        row = c.execute('SELECT * FROM embedding_models WHERE id=?', (row['id'],)).fetchone()
    return dict(row)


def active_model(c: sqlite3.Connection) -> dict | None:
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embedding_models'").fetchone():
        return None
    row = c.execute('SELECT * FROM embedding_models WHERE active=1 ORDER BY id DESC LIMIT 1').fetchone()
    return dict(row) if row else None


def save_config(vault, data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError('配置格式无效')
    with vault.lock, vault.db() as c:
        cfg = get_config(c)
        if 'enabled' in data:
            if type(data['enabled']) is not bool:
                raise ValueError('enabled 必须为布尔值')
            cfg['enabled'] = data['enabled']
        if 'endpoint' in data:
            cfg['endpoint'] = validate_endpoint(data['endpoint'])
        if 'model_key' in data:
            cfg['model_key'] = validate_model_key(data['model_key'])
        if 'dim' in data:
            cfg['dim'] = validate_dim(data['dim'])
        c.execute(
            "INSERT OR REPLACE INTO settings(key,value) VALUES('semantic_config',?)",
            (json.dumps(cfg, ensure_ascii=False),),
        )
        model = ensure_model(c, cfg['model_key'], cfg['dim'], activate=True)
    reset_cooldown(cfg['endpoint'])
    return {**cfg, 'active_model_id': model['id']}


def format_passage_text(heading: str | None, text: str) -> str:
    h = (heading or '').strip()
    body = text or ''
    combined = f'{h}\n{body}' if h else body
    return combined[:2000]


def format_query_text(query: str) -> str:
    return QUERY_PREFIX + query


def truncate_and_normalize(vec, dim: int) -> list[float] | None:
    if not isinstance(vec, (list, tuple)) or len(vec) < dim:
        return None
    sliced = []
    sum_sq = 0.0
    for i in range(dim):
        v = float(vec[i])
        if not math.isfinite(v):
            return None
        sliced.append(v)
        sum_sq += v * v
    norm = math.sqrt(sum_sq)
    if norm <= 1e-12:
        return None
    inv = 1.0 / norm
    return [v * inv for v in sliced]


def quantize_int8(unit_vec: list[float]) -> tuple[float, bytes] | None:
    if not unit_vec:
        return None
    max_abs = max(abs(v) for v in unit_vec)
    scale = max_abs / 127.0
    if scale <= 1e-12:
        return None
    inv = 1.0 / scale
    q = [max(-127, min(127, int(round(v * inv)))) for v in unit_vec]
    return scale, struct.pack(f'{len(q)}b', *q)


class SemanticClient:
    def __init__(self, endpoint: str = DEFAULT_ENDPOINT):
        self.endpoint = validate_endpoint(endpoint)

    def embed_texts(self, texts: list[str], model_key: str, dim: int, *, is_query: bool = False, timeout: float | None = None) -> list[list[float] | None]:
        if not texts:
            return []
        model_key = validate_model_key(model_key)
        dim = validate_dim(dim)
        if is_query and in_cooldown(self.endpoint):
            raise ServiceUnavailable('本地向量服务暂不可用（冷却中）')
        payload = json.dumps({
            'model': model_key,
            'input': texts,
            'dimensions': dim,
        }, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(
            self.endpoint + '/v1/embeddings',
            data=payload,
            headers={'Content-Type': 'application/json', 'Accept': 'application/json'},
            method='POST',
        )
        wait = timeout if timeout is not None else (QUERY_TIMEOUT_SECONDS if is_query else BATCH_TIMEOUT_SECONDS)
        try:
            with _OPENER.open(req, timeout=wait) as resp:
                raw = resp.read(32 * 1024 * 1024)
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            mark_cooldown(self.endpoint)
            raise ServiceUnavailable(f'无法连接本机向量服务（{self.endpoint}）：{exc}') from None
        try:
            body = json.loads(raw.decode('utf-8'))
            data = body.get('data')
            if not isinstance(data, list) or len(data) != len(texts):
                raise ValueError('向量服务返回条目数量与请求不符')
            ordered = sorted(data, key=lambda item: int(item.get('index', 0)))
            out = []
            for item in ordered:
                emb = item.get('embedding')
                out.append(truncate_and_normalize(emb, dim))
            return out
        except (ValueError, TypeError, KeyError) as exc:
            raise ServiceUnavailable(f'向量服务返回格式异常：{exc}') from None


def probe_service(endpoint: str = DEFAULT_ENDPOINT, timeout: float = 1.0) -> tuple[bool, list[dict]]:
    endpoint = validate_endpoint(endpoint)
    req = urllib.request.Request(endpoint + '/v1/models', headers={'Accept': 'application/json'}, method='GET')
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024)
        body = json.loads(raw.decode('utf-8'))
        items = body.get('data') if isinstance(body, dict) else None
        models = []
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                key = str(item.get('id') or '').strip()
                if key and MODEL_KEY_RE.fullmatch(key):
                    models.append({'key': key, 'name': key, 'source': 'http'})
        return True, models
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ValueError):
        return False, []


def discover_models(endpoint: str = DEFAULT_ENDPOINT, check_cli: bool = True) -> tuple[bool, list[dict]]:
    online, http_models = probe_service(endpoint)
    seen = {}
    for m in http_models:
        if 'embed' in m['key'].lower() or m['key'] == DEFAULT_MODEL:
            seen[m['key']] = m
    if check_cli:
        try:
            import local_summary
            binary = local_summary.cli_path()
            if binary:
                out = subprocess.run(
                    [str(binary), 'ls', '--json'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=5, check=True,
                )
                for item in json.loads(out.stdout):
                    if item.get('type') != 'embedding' or item.get('deviceIdentifier') is not None:
                        continue
                    key = str(item.get('modelKey') or '').strip()
                    if key and MODEL_KEY_RE.fullmatch(key):
                        seen.setdefault(key, {'key': key, 'name': item.get('displayName') or key, 'source': 'lms'})
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
            pass
    if DEFAULT_MODEL not in seen:
        seen[DEFAULT_MODEL] = {'key': DEFAULT_MODEL, 'name': DEFAULT_MODEL, 'source': 'default'}
    ordered = sorted(seen.values(), key=lambda x: (x['key'] != DEFAULT_MODEL, x['key']))
    return online, ordered


class VectorScorer:
    """Bridges Python to native bin/VectorSearch (Accelerate vDSP/CBLAS), with daemon & oneshot modes."""

    def __init__(self, db_path: Path | str, *, daemon: bool = False, helper: Path | None = None):
        self.db_path = Path(db_path).resolve()
        self.daemon = daemon
        self.helper = Path(helper) if helper is not None else HELPER_PATH
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def _ensure_daemon(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = subprocess.Popen(
            [str(self.helper), '--daemon', str(self.db_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        return self._proc

    def close(self):
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None and proc.stdin:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except Exception:
                    pass
            finally:
                for pipe in (proc.stdin, proc.stdout):
                    if pipe:
                        try:
                            pipe.close()
                        except Exception:
                            pass

    def reload(self):
        if not self.daemon:
            return
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.stdin.write('{"cmd":"reload"}\n')
                    self._proc.stdin.flush()
                    self._proc.stdout.readline()
                except OSError:
                    self._proc.kill()
                    self._proc = None

    def score(
        self,
        model_id: int,
        dim: int,
        query_vec: list[float],
        allowed_seqs: list[int],
        top_k: int = 40,
        min_score: float = DEFAULT_MIN_SCORE,
    ) -> dict:
        if not allowed_seqs:
            return {'hits': [], 'scanned': 0, 'elapsed_ms': 0.0}
        req_line = json.dumps({
            'model_id': int(model_id),
            'dim': int(dim),
            'query': [round(float(x), 7) for x in query_vec],
            'allowed_seqs': [int(s) for s in allowed_seqs],
            'top_k': int(top_k),
            'min_score': float(min_score),
        }, separators=(',', ':'))

        if self.helper.is_file() and os.access(self.helper, os.X_OK):
            if self.daemon:
                with self._lock:
                    for attempt in range(2):
                        proc = self._ensure_daemon()
                        try:
                            proc.stdin.write(req_line + '\n')
                            proc.stdin.flush()
                            line = proc.stdout.readline()
                            if not line:
                                raise BrokenPipeError('VectorSearch daemon closed')
                            resp = json.loads(line)
                            if 'error' in resp:
                                raise RuntimeError(resp['error'])
                            return resp
                        except (OSError, ValueError, RuntimeError):
                            try:
                                proc.kill()
                                proc.wait(timeout=1)
                            except Exception:
                                pass
                            self._proc = None
                            if attempt == 1:
                                raise
            else:
                res = subprocess.run(
                    [str(self.helper), '--oneshot', str(self.db_path)],
                    input=req_line + '\n',
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=True,
                )
                resp = json.loads(res.stdout.strip())
                if 'error' in resp:
                    raise RuntimeError(resp['error'])
                return resp

        return self._python_fallback_score(model_id, dim, query_vec, allowed_seqs, top_k, min_score)

    def _python_fallback_score(self, model_id, dim, query_vec, allowed_seqs, top_k, min_score):
        t0 = time.perf_counter()
        allowed_set = set(int(s) for s in allowed_seqs)
        fmt = f'{dim}b'
        hits = []
        scanned = 0
        with closing(sqlite3.connect(self.db_path.as_uri() + '?mode=ro', uri=True, timeout=5)) as c:
            c.execute('PRAGMA query_only=ON')
            for seq, scale, blob in c.execute('SELECT passage_seq, scale, vec FROM passage_vectors WHERE model_id=?', (model_id,)):
                if seq not in allowed_set or len(blob) != dim:
                    continue
                scanned += 1
                ints = struct.unpack(fmt, blob)
                dot = sum(a * b for a, b in zip(ints, query_vec)) * scale
                if dot >= min_score:
                    hits.append({'seq': seq, 'score': dot})
        hits.sort(key=lambda h: (-h['score'], h['seq']))
        return {
            'hits': hits[:top_k],
            'scanned': scanned,
            'elapsed_ms': round((time.perf_counter() - t0) * 1000, 3),
        }


def semantic_status(vault, check_service: bool = True) -> dict:
    with vault.db() as c:
        cfg = get_config(c)
        model = active_model(c)
        if not model:
            model = c.execute(
                "SELECT * FROM embedding_models WHERE model_key=? AND dim=? AND quant='int8' AND prompt_version=?",
                (cfg['model_key'], cfg['dim'], PROMPT_VERSION),
            ).fetchone()
            model = dict(model) if model else None
        total_eligible = c.execute(
            'SELECT count(*) FROM passages p '
            'JOIN active_extractions a ON a.extraction_id=p.extraction_id '
            'WHERE a.object_sha NOT IN (SELECT sha FROM origin_objects) '
            'AND length(trim(p.text)) >= ?',
            (MIN_PASSAGE_CHARS,),
        ).fetchone()[0]
        embedded = 0
        vec_bytes = 0
        if model:
            row = c.execute(
                'SELECT count(*), coalesce(sum(length(pv.vec)), 0) '
                'FROM passage_vectors pv '
                'JOIN passage_seq ps ON ps.seq=pv.passage_seq '
                'JOIN passages p ON p.id=ps.passage_id '
                'JOIN active_extractions a ON a.extraction_id=p.extraction_id '
                'WHERE pv.model_id=? AND a.object_sha NOT IN (SELECT sha FROM origin_objects)',
                (model['id'],),
            ).fetchone()
            embedded, vec_bytes = row[0], row[1]
        active_job = c.execute(
            "SELECT id,state,total,done,cursor,error,updated_at FROM jobs "
            "WHERE kind='embed_passages' AND state IN ('queued','running') "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    online, models = discover_models(cfg['endpoint'], check_cli=check_service) if check_service else (False, [])
    return {
        'enabled': cfg['enabled'],
        'endpoint': cfg['endpoint'],
        'model_key': cfg['model_key'],
        'dim': cfg['dim'],
        'active_model_id': model['id'] if model else None,
        'total_eligible_passages': total_eligible,
        'embedded_passages': embedded,
        'coverage': round(embedded / total_eligible, 4) if total_eligible else 1.0,
        'vector_bytes': vec_bytes,
        'service_online': online,
        'available_models': models,
        'active_job': dict(active_job) if active_job else None,
        'native_helper_ready': bool(HELPER_PATH.is_file() and os.access(HELPER_PATH, os.X_OK)),
    }


def job_embed_passages(vault, jid: str, payload: dict) -> dict:
    """Resumable background-lane embedding builder. Never holds DB or Cangye locks across HTTP calls."""
    incremental = bool(payload.get('incremental', True)) and not bool(payload.get('rebuild', False))
    batch_size = max(1, min(int(payload.get('batch_size', 24)), 64))

    with original_lock.guard(vault.root), vault.lock, vault.db() as c:
        cfg = get_config(c)
        endpoint = validate_endpoint(payload.get('endpoint') or cfg['endpoint'])
        model_key = validate_model_key(payload.get('model_key') or cfg['model_key'])
        dim = validate_dim(payload.get('dim') if payload.get('dim') is not None else cfg['dim'])
        model = ensure_model(c, model_key, dim, activate=True)
        model_id = model['id']
        job_row = c.execute('SELECT cursor, done FROM jobs WHERE id=?', (jid,)).fetchone()
        raw_cursor = (job_row['cursor'] or '').strip() if job_row else ''
        last_seq = int(raw_cursor) if raw_cursor.isdigit() else 0
        done_so_far = int(job_row['done'] or 0) if job_row and last_seq > 0 else 0
        if not incremental and last_seq == 0:
            c.execute('DELETE FROM passage_vectors WHERE model_id=?', (model_id,))
        remaining = c.execute(
            'SELECT count(*) FROM passage_seq ps '
            'JOIN passages p ON p.id=ps.passage_id '
            'JOIN active_extractions a ON a.extraction_id=p.extraction_id '
            'WHERE ps.seq > ? '
            'AND a.object_sha NOT IN (SELECT sha FROM origin_objects) '
            'AND length(trim(p.text)) >= ? '
            'AND NOT EXISTS (SELECT 1 FROM passage_vectors pv WHERE pv.model_id=? AND pv.passage_seq=ps.seq)',
            (last_seq, MIN_PASSAGE_CHARS, model_id),
        ).fetchone()[0]
    total = done_so_far + remaining
    vault.job_update(jid, total=total, done=done_so_far)

    client = SemanticClient(endpoint)
    reset_cooldown(endpoint)
    embedded = 0
    skipped = 0

    while True:
        vault.bg_checkpoint()
        # 1. Short shared lock to read next batch
        with original_lock.guard(vault.root), vault.db() as c:
            rows = [dict(r) for r in c.execute(
                'SELECT ps.seq, p.id AS passage_id, p.extraction_id, a.object_sha, p.heading, p.text '
                'FROM passage_seq ps '
                'JOIN passages p ON p.id=ps.passage_id '
                'JOIN active_extractions a ON a.extraction_id=p.extraction_id '
                'WHERE ps.seq > ? '
                'AND a.object_sha NOT IN (SELECT sha FROM origin_objects) '
                'AND length(trim(p.text)) >= ? '
                'AND NOT EXISTS (SELECT 1 FROM passage_vectors pv WHERE pv.model_id=? AND pv.passage_seq=ps.seq) '
                'ORDER BY ps.seq ASC LIMIT ?',
                (last_seq, MIN_PASSAGE_CHARS, model_id, batch_size),
            ).fetchall()]
        if not rows:
            break

        # 2. Unlocked HTTP call to local LM Studio
        texts = [format_passage_text(r['heading'], r['text']) for r in rows]
        vectors = client.embed_texts(texts, model_key, dim, is_query=False)

        # Quantize outside locks
        prepared = []
        for r, vec in zip(rows, vectors):
            q = quantize_int8(vec) if vec is not None else None
            prepared.append((r, q))

        # 3. Short lock + short transaction to persist vectors after re-verifying lock state
        vault.bg_checkpoint()
        batch_last_seq = rows[-1]['seq']
        with original_lock.guard(vault.root), vault.lock, vault.db() as c:
            c.execute('BEGIN IMMEDIATE')
            ts = stamp()
            for r, q in prepared:
                if q is None:
                    skipped += 1
                    continue
                # Redline 3: discard if locked or removed while inference was in flight
                if c.execute('SELECT 1 FROM origin_objects WHERE sha=?', (r['object_sha'],)).fetchone():
                    skipped += 1
                    continue
                if not c.execute('SELECT 1 FROM passage_seq WHERE seq=?', (r['seq'],)).fetchone():
                    skipped += 1
                    continue
                scale, blob = q
                c.execute(
                    'INSERT OR REPLACE INTO passage_vectors(model_id,passage_seq,extraction_id,scale,vec,updated_at) '
                    'VALUES(?,?,?,?,?,?)',
                    (model_id, r['seq'], r['extraction_id'], scale, blob, ts),
                )
                embedded += 1
            done_so_far += len(rows)
            last_seq = batch_last_seq
            c.execute(
                'UPDATE jobs SET done=?, cursor=?, updated_at=? WHERE id=?',
                (done_so_far, str(last_seq), ts, jid),
            )

    return {
        'model_id': model_id,
        'model_key': model_key,
        'dim': dim,
        'embedded': embedded,
        'skipped': skipped,
        'errors': [],
    }
