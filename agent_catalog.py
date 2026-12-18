"""Local authenticated proxy. Agent output stays separate from the search index."""
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

SHARED_COLLECTION = '6b37ea879a805839b0552b508c0305a1'

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError('本机服务不能重定向')

def call(route, data=None, q=None, binary=False):
    allowed={'info','requests','artifacts','publish','accept','cancel','metadata','download','knowledge','scope','read','notifications','artifact-final','artifact-versions','references/resolve','open-console'}
    if route not in allowed:raise ValueError('不支持该协作操作')
    if route=='open-console':
        if data is None:raise ValueError('打开控制台需要 POST 请求')
        # This fixed local launcher must also work before Console has a runtime descriptor.
        # No request value may choose an application, executable, or command argument.
        try:
            subprocess.run(['/usr/bin/open',str(Path.home()/'Desktop'/'小鲸控制台.app')],
                check=True,timeout=8,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except (OSError,subprocess.SubprocessError):
            raise ValueError('小鲸控制台未能打开，请检查桌面上的小鲸控制台应用') from None
        return {'ok':True,'opened':True}
    root=Path(os.environ.get('SHIYUE_CONSOLE_DATA',str(Path.home()/'Library/Application Support/小鲸控制台')))
    try: session=json.loads((root/'runtime.json').read_text())
    except (OSError,ValueError):raise ValueError('请先打开小鲸控制台，再刷新 Agent 成果')
    if not re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}',session.get('origin','')):raise ValueError('本机连接地址无效')
    request=urllib.request.Request(session['origin']+'/api/bridge/'+route+('?' + urllib.parse.urlencode(q) if q else ''),
        data=None if data is None else json.dumps(data).encode(),headers={'X-Console-Token':session['token'],'Content-Type':'application/json'})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open(request,timeout=40) as response:
            raw=response.read(64*1024*1024+1 if binary else 4*1024*1024)
        if binary and len(raw)>64*1024*1024:raise ValueError('文件超过 64 MB')
        return raw if binary else json.loads(raw)
    except urllib.error.HTTPError as e:
        try: message=json.load(e).get('error','协作操作未完成')
        except (ValueError,OSError):message='协作操作未完成'
        raise ValueError(message)
    except urllib.error.URLError:raise ValueError('小鲸控制台未连接，请打开后重试')

def ensure_scope(v):
    """Create a stable, initially empty collection/profile, preserving user edits."""
    from vault import now
    cid=SHARED_COLLECTION
    profile='bf302ef10be950d290e1d7320844a4a9'
    with v.db() as c:
        c.execute('INSERT OR IGNORE INTO collections(id,name,created_at,updated_at) VALUES(?,?,?,?)',(cid,'Agent 已发布成果',now(),now()))
        c.execute('INSERT OR IGNORE INTO knowledge_profiles(id,name,enabled,all_files,source_ids,collection_ids,updated_at) VALUES(?,?,?,?,?,?,?)',
            (profile,'小鲸可检索',1,0,'[]',json.dumps([cid]),now()))
    return {'profile':profile,'collection':cid,'share_import':1}


def share_import(v, job_id, receipt_updated_at, expected_sha=None):
    """Grant the shared collection only the versions saved in this import receipt."""
    from vault import now
    if not isinstance(job_id, str) or not re.fullmatch('[0-9a-f]{32}', job_id):
        raise ValueError('导入任务标识无效')
    if not isinstance(receipt_updated_at, str) or not receipt_updated_at:
        raise ValueError('共享分类需要可核对的入库回执版本')
    if expected_sha is not None and (not isinstance(expected_sha, str) or not re.fullmatch('[0-9a-f]{64}', expected_sha)):
        raise ValueError('登记成果的文件版本无效')
    with v.lock, v.db() as c:
        c.execute('BEGIN IMMEDIATE')
        job = c.execute("SELECT state,result,updated_at FROM jobs WHERE id=? AND kind='import'", (job_id,)).fetchone()
        if not job or job['state'] not in ('done', 'partial') or job['updated_at'] != receipt_updated_at:
            raise ValueError('导入回执已变化，请刷新回执后核对')
        result = json.loads(job['result'] or '{}')
        count = result.get('imported')
        if type(count) is not int or count < 1:
            raise ValueError('本次回执没有成功保存的文件')
        c.execute('CREATE TEMP TABLE shared_batch(id TEXT PRIMARY KEY NOT NULL,sha TEXT NOT NULL)')
        c.executemany('INSERT INTO shared_batch(id,sha) VALUES(?,?)',
                      ((item['id'], item['sha']) for item in result.get('files', [])))
        c.execute('INSERT INTO shared_batch SELECT file_id,sha FROM import_receipt_tail WHERE job_id=?', (job_id,))
        if c.execute('SELECT count(*) FROM shared_batch').fetchone()[0] != count:
            raise ValueError('旧回执缺少完整文件清单。已保存的资料可在拾页选择后加入分类')
        if expected_sha and (count != 1 or c.execute('SELECT sha FROM shared_batch').fetchone()[0] != expected_sha):
            raise ValueError('回执与登记成果的文件版本不同')
        current = c.execute('SELECT count(*) FROM shared_batch b JOIN files f ON f.id=b.id AND f.sha=b.sha').fetchone()[0]
        if current != count:
            raise ValueError('本次入库的文件已移动到回收站或已换版，请在拾页核对后重新选择')
        c.execute('INSERT OR IGNORE INTO collection_files(collection_id,file_id,added_at) SELECT ?,id,? FROM shared_batch',
                  (SHARED_COLLECTION, now()))
        members = c.execute('SELECT count(*) FROM shared_batch b JOIN collection_files m ON m.file_id=b.id WHERE m.collection_id=?',
                            (SHARED_COLLECTION,)).fetchone()[0]
        if members != count:
            raise ValueError('拾页未确认全部文件的分类成员关系')
        ids = [row[0] for row in c.execute('SELECT id FROM shared_batch')]
    v._sync_collection_metadata(ids)
    return {'collection_id':SHARED_COLLECTION, 'job_id':job_id, 'receipt_updated_at':receipt_updated_at, 'member_count':members}
