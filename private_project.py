"""Resolve selected files or a collection snapshot for the native vault."""
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from collection_tree import descendant_query

LIMIT = 10_000


def plan(root, collection_id):
    if not re.fullmatch(r'[a-f0-9]{32}', collection_id):
        raise ValueError('分类标识无效')
    root = root.resolve()
    uri = (root / 'library.sqlite3').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        branch = db.execute(
            'SELECT id,name,parent_id FROM collections WHERE id IN (' + descendant_query() + ')',
            (collection_id,),
        ).fetchall()
        collections = {row['id']: row for row in branch}
        if collection_id not in collections:
            raise ValueError('分类已不存在')
        folders = {collection_id: ()}

        def path_for(cid, visiting=()):
            if cid not in folders:
                if cid in visiting or len(visiting) >= 9 or cid not in collections:
                    raise ValueError('分类层级异常')
                row = collections[cid]
                folders[cid] = path_for(row['parent_id'], (*visiting, cid)) + (row['name'],)
            return folders[cid]

        for cid in collections:
            path_for(cid)

        rows = db.execute(
            'SELECT DISTINCT file_id FROM collection_files WHERE collection_id IN ('
            + descendant_query() + ') LIMIT ?', (collection_id, LIMIT + 1),
        ).fetchall()
        if not rows:
            raise ValueError('分类和子分类里没有资料')
        if len(rows) > LIMIT:
            raise ValueError('一个保密项目最多 10,000 份资料，请按子分类分批处理')
        files = db.execute('''
            WITH subtree AS (''' + descendant_query() + '''),
            selected AS (
                SELECT DISTINCT file_id FROM collection_files WHERE collection_id IN subtree
            )
            SELECT f.id,f.name,f.sha,f.origin_path,o.vault_path,s.mode,
                (SELECT count(*) FROM revisions WHERE file_id=f.id) AS versions,
                EXISTS(SELECT 1 FROM file_notes WHERE file_id=f.id) AS note,
                EXISTS(SELECT 1 FROM collection_files cf WHERE cf.file_id=f.id
                    AND cf.collection_id NOT IN subtree) AS shared
            FROM selected t JOIN files f ON f.id=t.file_id
            JOIN objects o ON o.sha=f.sha JOIN sources s ON s.id=f.source_id
            ORDER BY f.id''', (collection_id,)).fetchall()
        if len(files) != len(rows):
            raise ValueError('部分资料记录不完整，请先检查拾页资料库')
        memberships = {}
        for fid, cid in db.execute('''
            SELECT file_id,collection_id FROM collection_files WHERE collection_id IN (
            ''' + descendant_query() + ') ORDER BY file_id,collection_id', (collection_id,)):
            path = folders[cid]
            if fid not in memberships or (len(path), path) < (len(memberships[fid]), memberships[fid]):
                memberships[fid] = path

    items = _resolve_items(root, files, memberships)
    return dict(name=collections[collection_id]['name'], items=items,
                shared=sum(r['shared'] for r in files),
                versions=sum(r['versions'] for r in files),
                notes=sum(r['note'] for r in files))


def _resolve_items(root, files, memberships):
    items = []
    offline = 0
    for file in files:
        managed = file['vault_path']
        if managed:
            source = root / managed
            if not source.is_absolute() or not source.resolve().is_relative_to(root / 'objects'):
                raise ValueError('托管文件位置异常')
        elif file['mode'] != 'read-only':
            source = Path(file['origin_path'])
        else:
            source = None
        if source is None or not source.is_absolute() or not source.is_file() or source.is_symlink():
            offline += 1
            continue
        items.append(dict(path=str(source), name=file['name'], folders=memberships.get(file['id'], ()), digest=file['sha']))
    if offline:
        raise ValueError(f'{offline} 份资料的已索引版本离线，请先重新定位原件或恢复托管副本')
    return items


def selected_plan(root, ids):
    if not isinstance(ids, list) or not 1 <= len(ids) <= LIMIT:
        raise ValueError('请选择 1 至 10,000 份文件')
    if any(not isinstance(fid, str) or not re.fullmatch('[a-f0-9]{32}', fid) for fid in ids):
        raise ValueError('所选文件标识无效')
    if len(set(ids)) != len(ids):
        raise ValueError('所选文件重复，请重新选择')
    root = root.resolve()
    with closing(sqlite3.connect((root / 'library.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        files = db.execute("""
            SELECT f.id,f.name,f.sha,f.origin_path,o.vault_path,s.mode
            FROM json_each(?) selection JOIN files f ON f.id=selection.value
            JOIN objects o ON o.sha=f.sha JOIN sources s ON s.id=f.source_id
            ORDER BY selection.key""", (json.dumps(ids),)).fetchall()
    if len(files) != len(ids):
        raise ValueError('部分所选资料已移除，请刷新列表后重选')
    return dict(items=_resolve_items(root, files, {}))


if __name__ == '__main__':
    try:
        if sys.argv[2] == '--originals' or sys.argv[2].startswith('--original-category='):
            from original_lock import describe
            root=Path(sys.argv[1]).resolve()
            with closing(sqlite3.connect((root/'library.sqlite3').as_uri()+'?mode=ro',uri=True)) as c:
                c.row_factory=sqlite3.Row
                c.execute('BEGIN')
                if sys.argv[2]=='--originals':
                    ids=json.loads(sys.stdin.buffer.read(400_001))
                else:
                    cid=sys.argv[2].split('=',1)[1]
                    ids=[r[0] for r in c.execute('SELECT DISTINCT file_id FROM collection_files WHERE collection_id IN ('+descendant_query()+') ORDER BY file_id',(cid,))]
                    if not ids: raise ValueError('分类中没有文件')
                result=describe(c,ids)
                result['root']=str(root)
        elif sys.argv[2] == '--files':
            raw = sys.stdin.buffer.read(400_001)
            if len(raw) > 400_000:
                raise ValueError('所选文件过多，请分批处理')
            result = selected_plan(Path(sys.argv[1]), json.loads(raw))
        else:
            result = plan(Path(sys.argv[1]), sys.argv[2])
        output = json.dumps(result, ensure_ascii=False).encode('utf-8')
        if len(output) > 12 * 1024 * 1024:
            raise ValueError('项目清单过大，请选择较小的子分类')
        sys.stdout.buffer.write(output)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, sqlite3.Error, IndexError):
        print('无法读取项目清单，请检查资料库状态', file=sys.stderr)
        sys.exit(1)
