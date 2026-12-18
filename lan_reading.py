"""Reading state shared explicitly by Mac and paired devices for one exact library edition."""
import contextlib
import json
import math
import re
import sqlite3

import original_lock


class ReadingConflict(ValueError):
    """The reader must reload the current edition state before editing."""


def _ratio(value):
    if type(value) not in (float, int) or not 0 <= value <= 1 or not math.isfinite(value):
        raise ValueError('阅读进度应为 0 至 1 的数值')
    return float(value)


def _entry_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})', value):
        raise ValueError('阅读条目标识无效')
    return value


def _apply(snapshot, change):
    allowed = {'revision', 'progress', 'starred', 'putBookmark', 'putAnnotation', 'deleteBookmark', 'deleteAnnotation'}
    if not isinstance(change, dict) or not set(change) <= allowed or len(change) < 2:
        raise ValueError('阅读变更格式无效')
    if type(change.get('revision')) is not int or change['revision'] < 0:
        raise ValueError('缺少阅读状态版本')
    result = dict(snapshot)
    if 'starred' in change:
        if type(change['starred']) is not bool:
            raise ValueError('收藏值无效')
        result['starred'] = change['starred']
    if 'progress' in change:
        result['progress'] = _ratio(change['progress'])
        result['hasProgress'] = True
    for name, key, limit in [('Bookmark','bookmarks',160), ('Annotation','annotations',4000)]:
        put, delete = 'put' + name, 'delete' + name
        if put not in change and delete not in change:
            continue
        if put in change and delete in change:
            raise ValueError('请分别提交添加与删除')
        entries = {row['id']:row for row in snapshot[key]}
        if delete in change:
            entries.pop(_entry_id(change[delete]), None)
        else:
            item = change[put]
            if not isinstance(item, dict) or set(item) != {'id','text','progress'}:
                raise ValueError('阅读条目字段无效')
            rid = _entry_id(item['id'])
            text = item.get('text')
            if not isinstance(text, str) or not text.strip() or len(text) > limit or '\x00' in text:
                raise ValueError('书签或批注文字为空或过长')
            entries[rid] = {'id':rid,'text':text.strip(),'progress':_ratio(item['progress'])}
        if len(entries) > 1000:
            raise ValueError('单份资料同类阅读条目最多 1000 条')
        result[key] = list(entries.values())
    return result


def state(vault, fid, sha, change=None):
    if not isinstance(fid, str) or not re.fullmatch('[0-9a-f]{32}', fid):
        raise ValueError('资料标识无效')
    if not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{64}', sha):
        raise ValueError('内容版本无效')
    with original_lock.guard(vault.root), contextlib.closing(sqlite3.connect(vault.dbpath, timeout=8)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE' if change is not None else 'BEGIN')
        row = db.execute('SELECT f.sha,f.starred,EXISTS(SELECT 1 FROM origin_locks WHERE file_id=f.id),'
                         'EXISTS(SELECT 1 FROM origin_objects WHERE sha=f.sha) FROM files f WHERE f.id=?',(fid,)).fetchone()
        if not row or row[0] != sha:
            raise FileNotFoundError('此版本的资料已不可用')
        if row[2] or row[3]:
            raise PermissionError(original_lock.DENIED)
        saved = db.execute('SELECT revision,progress,bookmarks,annotations FROM lan_reading_state WHERE file_id=? AND sha=?',
                           (fid,sha)).fetchone() or (0,None,'[]','[]')
        snapshot = dict(id=fid,sha=sha,starred=bool(row[1]),revision=saved[0],progress=saved[1] or 0.0,hasProgress=saved[1] is not None,
                        bookmarks=json.loads(saved[2]),annotations=json.loads(saved[3]))
        if change is None:
            return snapshot
        result = _apply(snapshot,change)
        if change['revision'] > snapshot['revision']:
            raise ReadingConflict('阅读版本不同，请刷新后重试')
        if result == snapshot:
            return snapshot
        if len(json.dumps(result,ensure_ascii=False,separators=(',',':')).encode()) > 7*1024*1024:
            raise ValueError('这份资料的同步笔记已满，请整理后再添加。')
        if change['revision'] != snapshot['revision']:
            raise ReadingConflict('另一台设备已修改阅读状态，请刷新后再提交')
        if result['starred'] != snapshot['starred']:
            db.execute('UPDATE files SET starred=? WHERE id=?',(int(result['starred']),fid))
        result['revision'] += 1
        db.execute('INSERT OR REPLACE INTO lan_reading_state(file_id,sha,revision,progress,bookmarks,annotations) VALUES(?,?,?,?,?,?)',
                   (fid,sha,result['revision'],result['progress'] if result['hasProgress'] else None,json.dumps(result['bookmarks'],ensure_ascii=False),
                    json.dumps(result['annotations'],ensure_ascii=False)))
        return result
