"""Native-only original file protection. SQL keeps stable identities; VaultCore owns all keys."""
import base64
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import uuid
import zlib

SCHEMA = """
CREATE TABLE IF NOT EXISTS lan_reading_state(
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,sha TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0, progress REAL DEFAULT NULL,
    bookmarks TEXT NOT NULL DEFAULT '[]',annotations TEXT NOT NULL DEFAULT '[]',PRIMARY KEY(file_id,sha));
CREATE TRIGGER IF NOT EXISTS lan_reading_favorite AFTER UPDATE OF starred ON files
WHEN OLD.starred IS NOT NEW.starred BEGIN
    INSERT INTO lan_reading_state(file_id,sha,revision) VALUES(NEW.id,NEW.sha,1)
    ON CONFLICT(file_id,sha) DO UPDATE SET revision=revision+1;
END;
CREATE TABLE IF NOT EXISTS origin_batches(id TEXT PRIMARY KEY,vault TEXT NOT NULL,state TEXT NOT NULL,manifest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS origin_locks(file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE RESTRICT,batch TEXT NOT NULL REFERENCES origin_batches(id));
CREATE TABLE IF NOT EXISTS origin_objects(sha TEXT PRIMARY KEY REFERENCES objects(sha) ON DELETE RESTRICT,batch TEXT NOT NULL REFERENCES origin_batches(id));
"""
DENIED = '原件已加锁，请在拾页内的藏页解锁预览。'
MAGIC = b'DVLT0001'
LIBC = ctypes.CDLL(None,use_errno=True)

@contextlib.contextmanager
def guard(root, exclusive=False):
    with (Path(root)/'.originals.guard').open('a+b') as f:
        try:
            fcntl.flock(f, (fcntl.LOCK_EX | fcntl.LOCK_NB) if exclusive else fcntl.LOCK_SH)
        except BlockingIOError:
            raise ValueError('拾页正在读取、备份或扫描资料。请待任务结束后再操作。') from None
        yield

def serialized(fn):
    def wrapped(self,*args,**kwargs):
        v = self if hasattr(self,'dbpath') else self.server.vault
        with guard(v.root):
            return fn(self,*args,**kwargs)
    return wrapped

def encoded(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()

def sha(data):
    return hashlib.sha256(data).hexdigest()

def regular(path):
    p = Path(path)
    s = p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.getuid():
        raise ValueError('文件需为当前用户拥有的独立普通文件：' + p.name)
    return s

def checksum(p):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(p,flags),'rb') as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode): raise ValueError('需要普通文件')
        h = hashlib.file_digest(f,'sha256').hexdigest()
        t = os.fstat(f.fileno())
        if (s.st_ino,s.st_size,s.st_ctime_ns) != (t.st_ino,t.st_size,t.st_ctime_ns):
            raise ValueError('检查期间文件发生变化，请重试')
        return h

def sync_directory(path):
    fd = os.open(path,os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)

def reject_symlinks(p):
    # macOS aliases /var and /tmp to /private; handle those system roots explicitly.
    p = Path(p)
    if p.parts[:2] in (('/','tmp'),('/','var'),('/','etc')): p=Path('/private')/p.relative_to('/')
    if not p.is_absolute() or '..' in p.parts or p.parent.resolve() != p.parent or p.is_symlink():
        raise ValueError('文件或上级目录使用符号链接，请选择真实原件：' + p.name)
    return p

def file_attrs(path):
    # Store reversible user xattrs in the encrypted index. Reject ACLs, flags and
    # resource forks we cannot safely restore before the first write.
    path_b=os.fsencode(path)
    acl_get=LIBC.acl_get_file
    acl_get.argtypes=[ctypes.c_char_p,ctypes.c_int]; acl_get.restype=ctypes.c_void_p
    acl=acl_get(path_b,0x100)
    if acl:
        try:
            entry=ctypes.c_void_p()
            if LIBC.acl_get_entry(ctypes.c_void_p(acl),0,ctypes.byref(entry)) == 0:
                raise ValueError('原件包含自定义访问控制列表，已保留原样：'+path.name)
        finally: LIBC.acl_free(ctypes.c_void_p(acl))
    if path.stat().st_flags & ~0x40: raise ValueError('原件具有特殊文件标志，无法安全替换：'+path.name)
    count=LIBC.listxattr(path_b,None,0,1)
    if count < 0 or count > 1024*1024: raise ValueError('无法读取扩展属性：'+path.name)
    if not count: return {}
    buf=ctypes.create_string_buffer(count)
    if LIBC.listxattr(path_b,buf,count,1)!=count: raise ValueError('原件属性已变化')
    attrs={}
    for key in buf.raw.rstrip(b'\0').split(b'\0'):
        if key == b'com.apple.provenance': continue  # OS-managed provenance, not user data
        length=LIBC.getxattr(path_b,key,None,0,0,1)
        if length < 0 or length > 2*1024*1024: raise ValueError('原件扩展属性过大或不可读：'+path.name)
        val=ctypes.create_string_buffer(length)
        if LIBC.getxattr(path_b,key,val,length,0,1)!=length: raise ValueError('原件属性已变化')
        attrs[key.decode()]=base64.b64encode(val.raw).decode()
    return attrs

def install_attrs(path, item):
    for name,value in item.get('attrs',{}).items():
        raw=base64.b64decode(value,validate=True)
        if LIBC.setxattr(os.fsencode(path),name.encode(),raw,len(raw),0,1):
            raise ValueError('无法恢复文件扩展属性：'+name)
    if 'gid' in item: os.chown(path,-1,item['gid'])
    os.chmod(path,item['mode'])
    if item.get('mtime') is not None: os.utime(path,ns=(item['mtime'],item['mtime']))

def rows(c,sql,args=()):
    return [dict(r) for r in c.execute(sql,args)]

def selection(c,ids):
    if not isinstance(ids,list) or not 1<=len(ids)<=10000 or any(not isinstance(i,str) or not re.fullmatch('[0-9a-f]{32}',i) for i in ids) or len(set(ids))!=len(ids):
        raise ValueError('请选择有效文件')
    found=rows(c,'SELECT f.id,f.sha,f.name,f.origin_path,s.mode,l.batch,b.vault,b.state FROM files f JOIN sources s ON s.id=f.source_id LEFT JOIN origin_locks l ON l.file_id=f.id LEFT JOIN origin_batches b ON b.id=l.batch JOIN json_each(?) j ON j.value=f.id ORDER BY j.key',(json.dumps(ids),))
    if len(found)!=len(ids): raise ValueError('部分文件已移除')
    return found

def describe(c,ids):
    files=selection(c,ids)
    batches={f['batch'] for f in files}
    if len(batches)!=1: raise ValueError('请分开选择待加锁文件，或打开同一批已加锁的原件')
    result=dict(ids=ids,names=[f['name'] for f in files],digests=[f['sha'] for f in files],state=files[0]['state'] or 'new')
    if files[0]['batch']:
        result.update(batch=str(uuid.UUID(files[0]['batch'])),vault=files[0]['vault'])
        result['batchNames']=[r[0] for r in c.execute('SELECT f.name FROM files f JOIN origin_locks l ON l.file_id=f.id WHERE batch=? ORDER BY f.name',(files[0]['batch'],))]
    else:
        for f in files:
            if f['mode']=='read-only': raise ValueError('只读资料包没有可原位加锁的独立原件')
    return result

def scope_queries(c,ids):
    c.execute('CREATE TEMP TABLE IF NOT EXISTS chosen(id TEXT PRIMARY KEY)')
    c.execute('DELETE FROM chosen')
    c.executemany('INSERT INTO chosen VALUES(?)',[(i,) for i in ids])
    c.execute('CREATE TEMP TABLE IF NOT EXISTS hashes(sha TEXT PRIMARY KEY)')
    c.execute('DELETE FROM hashes')
    c.execute('INSERT INTO hashes SELECT sha FROM files WHERE id IN chosen UNION SELECT sha FROM revisions WHERE file_id IN chosen')
    c.execute('CREATE TEMP TABLE IF NOT EXISTS extract_ids AS SELECT id FROM extractions WHERE 0')
    c.execute('DELETE FROM extract_ids')
    c.execute('INSERT INTO extract_ids SELECT id FROM extractions WHERE object_sha IN hashes')
    c.execute('CREATE TEMP TABLE IF NOT EXISTS passage_ids(id TEXT PRIMARY KEY)')
    c.execute('DELETE FROM passage_ids')
    c.execute('INSERT INTO passage_ids SELECT id FROM passages WHERE extraction_id IN extract_ids')

FILTERS = {
    'extractions':'object_sha IN hashes','passages':'extraction_id IN extract_ids',
    'active_extractions':'object_sha IN hashes','passage_search':'passage_id IN passage_ids',
    'search':'file_id IN chosen',
    'lan_reading_state':'file_id IN chosen','reading_notes':'file_id IN chosen','file_notes':'file_id IN chosen','ocr':'sha IN hashes','media':'sha IN hashes',
    'file_preferences':'file_id IN chosen OR preferred_id IN chosen',
}
def snapshot(root,c,ids):
    fs=selection(c,ids)
    if any(f['batch'] or f['mode']=='read-only' for f in fs): raise ValueError('部分原件已加锁或属于只读资料包')
    scope_queries(c,ids)
    if c.execute('SELECT 1 FROM files WHERE (sha IN hashes OR origin_path IN (SELECT origin_path FROM files WHERE id IN chosen)) AND id NOT IN chosen UNION ALL SELECT 1 FROM revisions WHERE sha IN hashes AND file_id NOT IN chosen UNION ALL SELECT 1 FROM trash_refs WHERE sha IN hashes LIMIT 1').fetchone():
        raise ValueError('其他索引或回收站也引用这些内容。请一并选择关联文件，或先处理回收站中的引用。')
    objects=rows(c,'SELECT sha,vault_path,chunks_json,warning,extract_version FROM objects WHERE sha IN hashes ORDER BY sha')
    targets={}; items={}
    def add(path,h,name,managed):
        p=reject_symlinks(path)
        if managed:
            if p!=root/'objects'/h[:2]/h: raise ValueError('托管对象路径不符合清单')
        elif root==p or root in p.parents or any(x.suffix in ('.app','.dvault','.dvbackup') for x in p.parents):
            raise ValueError('不能替换资料库、应用或保险箱内部的文件')
        if str(p) in targets:
            if targets[str(p)]['sha']!=h: raise ValueError('同一路径出现不同内容版本')
            return
        st=regular(p)
        if not os.access(p.parent,os.W_OK) or checksum(p)!=h: raise ValueError('原件离线、不可写或内容已变化，请重新扫描：'+name)
        if st.st_mode & 0o7000: raise ValueError('原件含有特殊权限，保持原样：'+name)
        attributes=file_attrs(p)
        # Prove permissions and xattrs can be replayed on this volume before sealing.
        if attributes or st.st_gid!=p.parent.stat().st_gid:
            import tempfile
            with tempfile.TemporaryFile(dir=p.parent) as probe:
                os.fchown(probe.fileno(),-1,st.st_gid)
                for key,value in attributes.items():
                    raw=base64.b64decode(value)
                    if LIBC.fsetxattr(probe.fileno(),key.encode(),raw,len(raw),0,0):
                        raise ValueError('无法无损恢复文件属性，已保留原件：'+name)
        targets[str(p)]=dict(path=str(p),sha=h,managed=managed,gid=st.st_gid,mode=stat.S_IMODE(st.st_mode),mtime=st.st_mtime_ns,attrs=attributes)
        items.setdefault(h,dict(path=str(p),digest=h,name=name,folders=[]))
    for f in fs: add(f['origin_path'],f['sha'],f['name'],False)
    for o in objects:
        if o['vault_path']: add(root/o['vault_path'],o['sha'],'历史版本-'+o['sha'][:12],True)
    tables={name:rows(c,'SELECT * FROM '+name+' WHERE '+predicate+' ORDER BY rowid') for name,predicate in FILTERS.items()}
    for r in tables.get('extractions',[]):
        z=r.pop('chunks_z',None)
        if z is not None:
            r['chunks_json']=zlib.decompress(z).decode('utf-8')
    library_id=c.execute("SELECT value FROM settings WHERE key='original_library_id'").fetchone()[0]
    data=encoded(dict(version=1,library=library_id,ids=ids,root=str(root),targets=list(targets.values()),objects=objects,tables=tables))
    if len(data)>96*1024*1024: raise ValueError('本批索引过大，请减少选择')
    zipped=zlib.compress(data,5)
    if len(zipped)>12*1024*1024: raise ValueError('本批索引过大，请减少选择')
    return list(items.values()),zipped

def compact(c):
    c.commit()
    for table in ('search','passage_search'):
        c.execute("INSERT INTO "+table+"("+table+") VALUES('rebuild')")
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='passage_terms'").fetchone():
        pt_cols={r[1] for r in c.execute('PRAGMA table_info(passage_terms)')}
        cmd='rebuild' if 'passage_id' in pt_cols else 'optimize'
        c.execute("INSERT INTO passage_terms(passage_terms) VALUES('"+cmd+"')")
    c.commit()
    if c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]: raise ValueError('等待索引读取结束后，再继续完成加锁')
    c.execute('VACUUM')
    if c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]: raise ValueError('索引仍在使用，请稍后继续加锁')

def redact(root,c,metadata):
    scope_queries(c,metadata['ids'])
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='passage_vectors'").fetchone():
        c.execute('DELETE FROM passage_vectors WHERE extraction_id IN extract_ids')
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='passage_seq'").fetchone():
        c.execute('DELETE FROM passage_terms WHERE rowid IN (SELECT seq FROM passage_seq WHERE passage_id IN passage_ids)')
        c.execute('DELETE FROM passage_seq WHERE passage_id IN passage_ids')
    for table in ('lan_reading_state','reading_notes','file_notes','file_preferences','ocr','media','search','active_extractions','extractions'):
        c.execute('DELETE FROM '+table+' WHERE '+FILTERS[table])
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='epub_covers'").fetchone():
        c.execute('DELETE FROM epub_covers WHERE sha IN hashes')
    c.execute("UPDATE objects SET chunks_json='[]',warning='',vault_path=NULL WHERE sha IN hashes")
    for f in c.execute('SELECT id,name,tags FROM files WHERE id IN chosen').fetchall():
        from chinese_search import index_words
        c.execute('INSERT INTO search VALUES(?,?,?,?)',(f['id'],f['name']+' '+index_words(f['name']),f['tags'],''))
    for o in metadata['objects']:
        h=o['sha']
        for p in [root/'meta'/h[:2]/(h+'.json'), root/'thumbs'/h[:2]/(h+'.jpg'),root/'tmp'/'reader'/h]:
            remove_cache(root,p)
    for m in metadata['tables']['media']:
        if m['thumb_path']: remove_cache(root,root/m['thumb_path'])

def remove_cache(root,p):
    if not p.exists(): return
    p=reject_symlinks(p)
    if not any(p.is_relative_to(root/x) for x in ('thumbs','meta','tmp/reader')): raise ValueError('缓存路径无效')
    if p.is_dir(): shutil.rmtree(p)
    else: p.unlink()

def restore_index(c,m):
    scope_queries(c,m['ids'])
    for o in m['objects']:
        c.execute('UPDATE objects SET chunks_json=?,warning=?,vault_path=?,extract_version=? WHERE sha=?',
                  (o['chunks_json'],o['warning'],o['vault_path'],o['extract_version'],o['sha']))
    c.execute('DELETE FROM search WHERE file_id IN chosen')
    # Reconstructible thumbnails were purged. Request a fresh probe on next refresh.
    for name in FILTERS:
        cols=[x[1] for x in c.execute('PRAGMA table_info('+name+')')]
        for r in ([] if name in ('reading_notes','lan_reading_state') and name not in m['tables'] else m['tables'][name]):
            r=dict(r)
            if name=='media': r.update(thumb_path=None,version=0)
            if name=='extractions' and 'chunks_z' in cols and 'chunks_z' not in r:
                raw_chunks=r.get('chunks_json') or ''
                if raw_chunks:
                    r['chunks_z']=zlib.compress(raw_chunks.encode('utf-8'),6)
                    r['chunks_json']=''
                else:
                    r['chunks_z']=None
            if set(r)!=set(cols): raise ValueError('索引格式不同，无法安全恢复')
            c.execute('INSERT INTO '+name+'('+','.join(cols)+') VALUES('+','.join('?' for _ in cols)+')',[r[k] for k in cols])
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='passage_seq'").fetchone():
        from chinese_search import index_words
        for p in m['tables'].get('passages',[]):
            cur=c.execute('INSERT INTO passage_seq(passage_id) VALUES(?)',(p['id'],))
            c.execute('INSERT INTO passage_terms(rowid,text) VALUES(?,?)',(cur.lastrowid,index_words(p['text'])))
    elif 'passage_terms' in m['tables']:
        cols=[x[1] for x in c.execute('PRAGMA table_info(passage_terms)')]
        for r in m['tables']['passage_terms']:
            if set(r)!=set(cols): raise ValueError('索引格式不同，无法安全恢复')
            c.execute('INSERT INTO passage_terms('+','.join(cols)+') VALUES('+','.join('?' for _ in cols)+')',[r[k] for k in cols])
    c.execute('DELETE FROM scan_state WHERE file_id IN chosen')

def swap(a,b):
    if LIBC.renamex_np(os.fsencode(a),os.fsencode(b),2): raise OSError(ctypes.get_errno(),'不能原子交换文件')
    sync_directory(a.parent)

def write_target(p,source,old_hash,new_hash,batch,attrs=None,create=False):
    """Darwin atomic swap preserves the displaced inode until its digest is verified."""
    p=reject_symlinks(p)
    stage=p.parent/('.shiyue-lock-'+batch+'-'+sha(os.fsencode(p))[:16])
    if stage.exists():
        regular(stage)
        if p.exists() and checksum(p)==new_hash and checksum(stage)==old_hash:
            stage.unlink(); sync_directory(p.parent); return
        # A crash can interrupt writing this operation's unpublished staging file.
        if p.exists() and checksum(p)==old_hash or (not p.exists() and create):
            stage.unlink()
        else: raise ValueError('存在尚待核对的暂存文件：'+str(stage))
    if p.exists():
        regular(p)
        current=checksum(p)
        if current==new_hash: return
        if current!=old_hash: raise ValueError('原路径内容已变化。请将冲突文件移至其他位置，再重试恢复：'+p.name)
    elif not create:
        raise ValueError('找不到原路径，请接回来源：'+p.name)
    elif not p.parent.is_dir(): raise ValueError('原目录离线，请接回来源：'+p.name)
    fd=os.open(stage,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    try:
        with os.fdopen(fd,'wb') as out, source.open('rb') as inp:
            shutil.copyfileobj(inp,out,1024*1024); out.flush()
            if attrs: install_attrs(stage,attrs)
            os.fsync(out.fileno())
        if checksum(stage)!=new_hash: raise ValueError('待写入内容校验失败')
        if p.exists():
            previous=regular(p)
            swap(stage,p)
            displaced=stage.lstat()
            if displaced.st_ino!=previous.st_ino or checksum(stage)!=old_hash:
                swap(stage,p)
                raise ValueError('原件同时被其他程序修改，已撤回替换')
            stage.unlink()
        else:
            if LIBC.renamex_np(os.fsencode(stage),os.fsencode(p),4): raise ValueError('恢复目标已存在或不可写')
        sync_directory(p.parent)
    finally:
        if stage.exists() and checksum(stage)==new_hash: stage.unlink()

def load_meta(blob):
    zipped=base64.b64decode(blob,validate=True)
    if len(zipped)>12*1024*1024: raise ValueError('无效索引')
    decoder=zlib.decompressobj()
    raw=decoder.decompress(zipped,96*1024*1024+1)
    if not decoder.eof or decoder.unused_data or len(raw)>96*1024*1024: raise ValueError('索引不完整')
    return json.loads(raw),sha(zipped)

def archive_map(vault,links):
    result={}
    for digest,entry in links.items():
        if not re.fullmatch('[0-9a-f]{64}',digest): raise ValueError('无效对象')
        path=vault/'objects'/(str(uuid.UUID(entry)).upper()+'.sealed')
        regular(path)
        with path.open('rb') as f:
            if f.read(8)!=MAGIC: raise ValueError('保险箱密文无效')
        result[digest]=(path,checksum(path))
    return result

def native(root,c,action,p):
    if action=='catalog':
        return {'files':rows(c,'SELECT f.id,f.name FROM files f JOIN origin_locks l ON l.file_id=f.id ORDER BY f.name LIMIT 10000')}
    if action=='describe': return dict(describe(c,p['ids']),root=str(root))
    if action=='verify':
        files=selection(c,p['ids'])
        for f in files:
            if f['state']!='locked': raise ValueError('原件加锁尚未完成')
            row=c.execute('SELECT manifest FROM origin_batches WHERE id=?',(f['batch'],)).fetchone()
            if checksum(reject_symlinks(f['origin_path']))!=json.loads(row[0])['cipher'][f['sha']]:
                raise ValueError('原路径上的密文发生变化。保险箱仍保留已验证的版本。')
        return {'state':'locked'}
    if action=='prepare':
        with c:
            items,blob=snapshot(root,c,p['ids'])
        return dict(items=items,metadata=base64.b64encode(blob).decode())
    group=uuid.UUID(p['batch']).hex
    vault=Path(p['vault']).resolve()
    if not (vault/'catalog.sealed').is_file(): raise ValueError('保险箱不可用')
    meta,dig=load_meta(p['metadata'])
    library_id=c.execute("SELECT value FROM settings WHERE key='original_library_id'").fetchone()
    if meta['version']!=1 or not library_id or library_id[0]!=meta.get('library'): raise ValueError('所选保险箱与资料库不匹配')
    for target in meta['targets']:
        if target['managed']:
            h=target['sha']; suffix=Path('objects')/h[:2]/h
            if Path(target['path'])!=Path(meta['root'])/suffix: raise ValueError('托管恢复位置无效')
            target['path']=str(root/suffix)
    record=c.execute('SELECT * FROM origin_batches WHERE id=?',(group,)).fetchone()
    if record:
        journal=json.loads(record['manifest'])
        if journal['metadata']!=dig: raise ValueError('已封存索引与操作记录不匹配')
    if action=='seal':
        archive=archive_map(vault,p['links'])
        if not record:
            c.execute('BEGIN IMMEDIATE')
            items,fresh=snapshot(root,c,meta['ids'])
            if sha(fresh)!=dig or set(archive)!={i['digest'] for i in items}: raise ValueError('原件或索引发生变化，请重新选择')
            journal=dict(metadata=dig,cipher={h:t[1] for h,t in archive.items()})
            c.execute('INSERT INTO origin_batches VALUES(?,?,?,?)',(group,str(vault),'sealing',json.dumps(journal)))
            c.executemany('INSERT INTO origin_locks VALUES(?,?)',[(i,group) for i in meta['ids']])
            c.executemany('INSERT INTO origin_objects VALUES(?,?)',[(o['sha'],group) for o in meta['objects']])
            redact(root,c,meta)
            c.commit()
        elif record['state']=='locked': return {'state':'locked'}
        elif record['state']!='sealing': raise ValueError('正在恢复，请完成恢复')
        if any(t[1]!=journal['cipher'].get(h) for h,t in archive.items()): raise ValueError('保险箱密钥已轮换，请使用恢复原件')
        for t in meta['targets']:
            path=Path(t['path']); h=t['sha']
            if t['managed']:
                if path.exists():
                    if checksum(path)!=h: raise ValueError('托管内容已变化，已保留文件')
                    path.unlink(); sync_directory(path.parent)
            else: write_target(path,archive[h][0],h,journal['cipher'][h],group)
        with c: redact(root,c,meta)
        compact(c)
        with c: c.execute("UPDATE origin_batches SET state='locked' WHERE id=?",(group,))
        return {'state':'locked'}
    if action=='restore' and record:
        folder=reject_symlinks(root/'tmp'/('.origin-restore-'+group))
        if folder.is_symlink() or not folder.is_dir(): raise ValueError('恢复暂存区不可用')
        for h in journal['cipher']:
            if checksum(folder/h)!=h: raise ValueError('已解密数据的校验失败')
        with c: c.execute("UPDATE origin_batches SET state='restoring' WHERE id=?",(group,))
        for t in meta['targets']:
            h=t['sha']
            if t['managed']: reject_symlinks(Path(t['path'])).parent.mkdir(exist_ok=True,mode=0o700)
            write_target(Path(t['path']),folder/h,journal['cipher'][h],h,group,t,create=True)
        with c:
            # A previously interrupted seal may have stopped before SQL redaction.
            redact(root,c,meta)
            restore_index(c,meta)
            c.execute('DELETE FROM origin_locks WHERE batch=?',(group,))
            c.execute('DELETE FROM origin_objects WHERE batch=?',(group,))
            c.execute('DELETE FROM origin_batches WHERE id=?',(group,))
        return {'state':'restored'}
    raise ValueError('未找到可恢复的原件记录')

def main():
    root=Path(sys.argv[1]).resolve(strict=True)
    action=sys.argv[2]
    data=sys.stdin.buffer.read(22*1024*1024+1)
    if len(data)>22*1024*1024: raise ValueError('本批资料过多')
    p=json.loads(data)
    with guard(root,exclusive=action in ('seal','restore')), contextlib.closing(sqlite3.connect((root/'library.sqlite3').as_uri()+'?mode=rw',uri=True,timeout=6)) as c:
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA synchronous=FULL'); c.execute('PRAGMA secure_delete=ON')
        if action=='prepare': c.execute('BEGIN')
        reply=native(root,c,action,p)
        sys.stdout.buffer.write(encoded(reply))

if __name__=='__main__':
    try: main()
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,zlib.error) as e:
        print(str(e),file=sys.stderr)
        sys.exit(1)

