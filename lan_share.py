"""Paired local network adapter for the desktop Shiyue library."""
import base64
import contextlib
import fcntl
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import urllib.parse

ROOT = Path.home() / 'Library/Application Support/拾页资料库'
STATE = ROOT.parent / '拾页局域网'
PORT = 39280
APK = Path(__file__).with_name('shiyue.apk')
ID = re.compile('[0-9a-f]{32}')
SHA = re.compile('[0-9a-f]{64}')
PAGE_SIZE = 50
PRIVATE = tuple(ipaddress.ip_network(net) for net in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))
SOURCES = """ FROM files f JOIN objects o ON o.sha=f.sha JOIN sources s ON s.id=f.source_id """
UNLOCKED = """ WHERE NOT EXISTS(SELECT 1 FROM origin_locks l WHERE l.file_id=f.id)
    AND NOT EXISTS(SELECT 1 FROM origin_objects p WHERE p.sha=f.sha) """
VISIBLE = SOURCES+UNLOCKED

class Problem(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status

def local_network():
    result = subprocess.run(['/sbin/ifconfig','-a'], capture_output=True, text=True, timeout=5, check=True)
    interface = ''
    for line in result.stdout.splitlines():
        if line and not line[0].isspace():
            interface = line.split(':')[0]
        if not re.fullmatch(r'en\d+',interface):
            continue
        m = re.search(r'\binet (\d+\.\d+\.\d+\.\d+) netmask (0x[a-fA-F\d]+)', line)
        if not m:
            continue
        addr = ipaddress.ip_address(m[1])
        if any(addr in subnet for subnet in PRIVATE):
            mask = ipaddress.ip_address(int(m[2],16))
            return str(addr), ipaddress.ip_network(f'{addr}/{mask}',strict=False)
    return None, None

KINDS = ('document', 'image', 'video')


def validated_scope(value):
    if not isinstance(value, dict) or value.get('mode') not in ('all', 'selected'):
        raise ValueError('请选择共享方式。')
    result = {'mode': value['mode']}
    for key in ('kinds', 'collections', 'files', 'excluded'):
        values = value.get(key)
        if not isinstance(values, list):
            raise ValueError('共享范围不完整，请重新选择。')
        for item in values:
            if not isinstance(item, str) or not (item in KINDS if key == 'kinds' else ID.fullmatch(item)):
                raise ValueError('资料标识或文件类型无效。')
        result[key] = sorted(set(values))
    return result


class ScopeStore:
    """One library, one explicit policy. Saving it never turns the network on."""
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.revision = 0
        self.error = ''
        self.scope = dict(mode='selected', kinds=list(KINDS), collections=[], files=[], excluded=[])
        if path.exists():
            try:
                stored = json.loads(path.read_text())
                revision = stored['revision']
                if type(revision) is not int or revision < 0:
                    raise ValueError()
                self.scope = validated_scope(stored['scope'])
                self.revision = revision
            except (OSError, KeyError, ValueError, TypeError):
                self.error = '共享范围文件异常，已收起全部内容。请重新选择并保存范围。'

    def save(self, scope, revision):
        proposed = validated_scope(scope)
        with self.lock:
            if type(revision) is not int or self.revision != revision:
                raise ValueError('其他窗口已修改范围。请刷新后重新核对。')
            if not self.error and self.path.exists() and self.scope == proposed:
                return
            from vault import atomic_write
            data = {'scope': proposed, 'revision': self.revision+1}
            atomic_write(self.path, json.dumps(data, separators=(',',':')).encode())
            self.scope = proposed
            self.revision += 1
            self.error = ''


class Access:
    """Evaluate the current directory tree and the same rule for both listing and opening."""
    def __init__(self, db, scope):
        self.whole = scope is None or scope['mode']=='all'
        self.kinds = set(scope['kinds']) if scope else set(KINDS)
        self.folders = set(scope['collections']) if scope else set()
        self.files = set(scope['files']) if scope else set()
        self.excluded = set(scope['excluded']) if scope else set()
        self.tree = {row['id']: (row['name'],row['parent_id'])
                     for row in db.execute('SELECT id,name,parent_id FROM collections')}
        self.chains = {}
        self.labels = {}
        for cid in self.tree:
            current = cid
            chain = []
            while current in self.tree and current not in chain and len(chain)<9:
                chain.append(current)
                current = self.tree[current][1]
            self.chains[cid] = chain[::-1]
            self.labels[cid] = ' / '.join(self.tree[i][0] for i in self.chains[cid])
        self.members = {}
        for fid,cid in db.execute('SELECT file_id,collection_id FROM collection_files'):
            if cid in self.tree:
                self.members.setdefault(fid,[]).append(cid)

    def visible_folders(self, fid):
        ids = self.members.get(fid,[])
        if self.whole:
            return ids
        return [cid for cid in ids if not self.folders.isdisjoint(self.chains[cid])]

    def allows(self, fid, kind):
        if fid in self.excluded or kind not in self.kinds:
            return False
        return self.whole or fid in self.files or bool(self.visible_folders(fid))


class Library:
    def __init__(self, root, scope_store=None):
        self.store = scope_store
        self.vault = None
        self.override = None
        self.root = root
        self.dbpath = root / 'library.sqlite3'

    @contextlib.contextmanager
    def reading(self):
        # Coordinate with the same lock the desktop app holds exclusively while sealing originals.
        with (self.root / '.originals.guard').open('a+b') as guard:
            try:
                fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Problem(423,'电脑正在处理受保护资料，请稍后刷新。')
            with contextlib.closing(sqlite3.connect(self.dbpath.as_uri()+'?mode=ro',uri=True,timeout=4)) as db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                yield db

    def access(self, db):
        scope = self.override if self.override is not None else (self.store.scope if self.store else None)
        return Access(db, scope)

    def for_device(self, device):
        if device['scope'] is None:
            return self
        view = Library(self.root, self.store)
        view.vault = self.vault
        view.override = device['scope']
        return view

    def count(self):
        with self.reading() as db:
            access=self.access(db)
            return sum(access.allows(fid,kind) for fid,kind in db.execute('SELECT f.id,f.kind'+VISIBLE))

    def catalog(self):
        # Only the authenticated, loopback-only settings page can request this selector.
        with self.reading() as db:
            access=self.access(db)
            collections=[dict(id=cid,name=name,parent_id=parent,path_label=access.labels[cid])
                         for cid,(name,parent) in access.tree.items()]
            collections.sort(key=lambda item:item['path_label'].casefold())
            files=[]
            for row in db.execute('SELECT f.id,f.name,f.kind,f.tags'+VISIBLE+' ORDER BY f.added_at DESC,f.id'):
                files.append(dict(id=row['id'],name=row['name'],kind=row['kind'],
                                  tags=json.loads(row['tags'] or '[]'),collections=access.members.get(row['id'],[])))
            return dict(files=files,collections=collections)

    def page(self, query, kind, collection, offset):
        if kind not in ('', *KINDS) or len(query)>240 or not 0<=offset<=10000000:
            raise Problem(400,'筛选参数无效。')
        with self.reading() as db:
            access=self.access(db)
            used=set()
            sql='SELECT f.id,f.name,f.kind,f.starred,f.added_at,f.tags,f.sha,o.size'+VISIBLE
            query=query.strip().casefold()
            total=0
            files=[]
            revision=hashlib.sha256()
            for row in db.execute(sql+' ORDER BY f.added_at DESC,f.id'):
                if not access.allows(row['id'],row['kind']):
                    continue
                ids=access.visible_folders(row['id'])
                for cid in ids:
                    used.update(access.chains[cid])
                if kind and kind!=row['kind']:
                    continue
                if collection and not any(collection in access.chains[c] for c in ids):
                    continue
                r=dict(row)
                r['tags']=json.loads(r['tags'] or '[]')
                r['collections']=sorted(access.labels[c] for c in ids)
                if query and query not in ' '.join([r['name'],*r['tags'],*r['collections']]).casefold():
                    continue
                if offset <= total < offset+PAGE_SIZE:
                    files.append(r)
                total+=1
                revision.update((r['id']+r['sha']).encode())
            if collection and collection not in used:
                raise Problem(409,'可读分类已更改，请选择全部分类或重新打开电脑资料。')
            filters=[dict(id=cid,name=access.labels[cid]) for cid in sorted(used,key=lambda c:(access.labels[c],c))]
            return dict(files=files,total=total,collections=filters,revision=revision.hexdigest())

    def path(self, row):
        if row['vault_path']:
            sha=row['sha']
            expected = Path('objects')/sha[:2]/sha
            if Path(row['vault_path'])!=expected:
                raise Problem(403,'库内路径无法验证。')
            p=self.root/expected
        else:
            p=Path(row['origin_path'])
            root=Path(row['root'])
            if row['mode']!='in-place' or not p.is_absolute() or '..' in p.parts:
                raise Problem(404,'这份文件暂时无法访问。')
            if not (row['source_kind']=='file' and root==p or row['source_kind']=='folder' and root in p.parents):
                raise Problem(409,'文件来源已变化，请在电脑端刷新。')
        if p.resolve(strict=True)!=p:
            raise Problem(409,'文件路径已变化，请在电脑端重新索引。')
        return p

    @contextlib.contextmanager
    def allowed(self, fid, sha):
        if not ID.fullmatch(fid) or not SHA.fullmatch(sha):
            raise Problem(400,'文件标识无效。')
        with self.reading() as db:
            row=db.execute('SELECT f.kind,f.sha,f.origin_path,o.vault_path,o.size,s.root,s.mode,s.kind AS source_kind'+VISIBLE+' AND f.id=?',(fid,)).fetchone()
            if not row or not self.access(db).allows(fid,row['kind']):
                raise Problem(404,'这份资料已移出可读范围或受到保护。')
            if row['sha']!=sha:
                raise Problem(409,'资料已更新，请刷新列表。')
            yield row

    @contextlib.contextmanager
    def open_original(self, fid, sha):
        with self.allowed(fid,sha) as row:
            try:
                p=self.path(row)
                fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            except (OSError,RuntimeError):
                raise Problem(404,'原件离线，或 Mac 尚未允许读取该文件。')
            with os.fdopen(fd,'rb') as source:
                info=os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size!=row['size']:
                    raise Problem(409,'文件已变化，请在电脑端刷新索引。')
                if source.read(8)==b'DVLT0001':
                    raise Problem(404,'这份资料受到保护。')
                source.seek(0)
                yield source,info

    @contextlib.contextmanager
    def verified(self, fid, sha, authorize):
        with self.open_original(fid,sha) as (source,info):
            with tempfile.SpooledTemporaryFile(max_size=8*1024*1024) as snapshot:
                # Return exactly the bytes verified against the index, including during concurrent edits.
                digest=hashlib.sha256()
                while block:=source.read(1024*1024):
                    authorize()
                    if snapshot.tell()+len(block)>info.st_size:
                        raise Problem(409,'读取时文件发生变化。')
                    if not snapshot.tell() and block.startswith(b'DVLT0001'):
                        raise Problem(404,'这份资料受到保护。')
                    digest.update(block)
                    snapshot.write(block)
                if digest.hexdigest()!=sha or snapshot.tell()!=info.st_size:
                    raise Problem(409,'文件已变化，请在电脑端刷新索引。')
                snapshot.seek(0)
                authorize()
                yield snapshot,info.st_size

class Devices:
    def __init__(self, directory, notify):
        self.lock=threading.RLock()
        self.notify=notify
        self.path=directory/'devices.json'
        saved=json.loads(self.path.read_text()) if self.path.exists() else {}
        if isinstance(saved,list):
            saved={digest:self.record() for digest in saved}
            self.save(saved)
        self.records=saved
        self.seen={}
        self.keys=set(saved)
        self.code=''
        self.expires=0
        self.failures=0
        if not self.keys:
            self.newcode()

    def newcode(self):
        with self.lock:
            self.code=f'{secrets.randbelow(1000000):06d}'
            self.expires=int(time.time())+600
            self.failures=0
            self.notify()

    @staticmethod
    def record(name=''):
        return dict(id=secrets.token_hex(12), name=name[:48], scope=None, upload=False, revision=0)

    def describe(self):
        with self.lock:
            return [{**r,'name':r['name'] or '已配对设备 ' + r['id'][-4:],
                     'lastSeen':self.seen.get(r['id'],0)} for r in self.records.values()]

    def configure(self, payload):
        with self.lock:
            key=next((k for k,r in self.records.items() if r['id']==payload.get('device')),None)
            if not key:
                raise ValueError('这台设备已解除配对，请刷新。')
            old=self.records[key]
            if payload.get('deviceRevision')!=old['revision']:
                raise ValueError('设备设置已更新，请刷新后重试。')
            records=dict(self.records)
            if payload['action']=='removeDevice':
                del records[key]
            else:
                scope=payload['deviceScope']
                if scope is not None:
                    scope=validated_scope(scope)
                name=payload.get('name')
                if not isinstance(name,str) or not 1<=len(name.strip())<=48 or type(payload.get('upload'))!=bool:
                    raise ValueError('需填写设备名称和上传权限。')
                records[key]={**old,'name':name.strip(),'scope':scope,
                              'upload':payload['upload'],'revision':old['revision']+1}
            self.save(records)

    def save(self, records):
        with tempfile.NamedTemporaryFile(mode='w',dir=self.path.parent,delete=False) as stream:
            json.dump(records,stream,ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name,self.path)
        self.records=records
        self.keys=set(records)

    def revoke(self):
        with self.lock:
            self.save({})
            self.code=''
            self.expires=0
            self.notify()

    def pair(self, submitted, model=""):
        with self.lock:
            if not self.code or self.expires<=time.time():
                raise Problem(403,'请在 Mac 上生成新的配对码。')
            if not re.fullmatch('[0-9]{6}', submitted) or not hmac.compare_digest(self.code,submitted):
                self.failures+=1
                if self.failures>=6:
                    self.code=''
                    self.expires=0
                    self.notify()
                raise Problem(403,'配对码无效，请核对 Mac 窗口。')
            token=secrets.token_urlsafe(32)
            self.save({**self.records,hashlib.sha256(token.encode()).hexdigest(): self.record(model)})
            self.code=''
            self.expires=0
            self.notify()
            return token

    def check(self, token, model=''):
        with self.lock:
            key=hashlib.sha256(token.encode()).hexdigest()
            device=self.records.get(key)
            if not device:
                raise Problem(401,'访问授权已失效，请重新配对。')
            if model and not device['name']:
                device={**device,'name':model}
                self.save({**self.records,key:device})
            self.seen[device['id']]=int(time.time())
            return device

class Endpoint(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.0'
    def log_message(self,*args):
        pass

    def headers_for(self, status, mime, size):
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(size))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()

    def reply(self, payload, status=200):
        raw=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()
        self.headers_for(status,'application/json; charset=utf-8',len(raw))
        self.wfile.write(raw)

    def authorize(self):
        store = self.server.library.store
        if store and getattr(self, 'read_revision', store.revision) != store.revision:
            raise Problem(409, '共享范围已更改，请刷新资料。')
        if self.server.stopping.is_set():
            raise Problem(503,'共享已停止。')
        auth=self.headers.get('Authorization','')
        device=self.server.devices.check(auth[7:] if auth.startswith('Bearer ') else '', self.model)
        if hasattr(self,'device') and self.device['revision']!=device['revision']:
            raise Problem(409,'这台设备的权限已更新，请刷新。')
        self.device=device

    def request_data(self):
        url=urllib.parse.urlsplit(self.path)
        if self.server.installer:
            if self.command!='GET' or url.path!='/shiyue.apk':
                raise Problem(404,'仅提供安装包。')
            with self.server.apk.open('rb') as apk:
                self.headers_for(200,'application/vnd.android.package-archive',os.fstat(apk.fileno()).st_size)
                self.wfile.write(apk.read())
            return
        if self.command=='GET' and self.path=='/v1/identity':
            return self.reply({'service':'shiyue','version':2})
        self.model=urllib.parse.unquote(self.headers.get('X-Shiyue-Model',''))[:48]
        self.model=''.join(c for c in self.model if c.isprintable()).strip()
        if self.command=='POST' and self.path=='/v1/pair':
            return self.reply({'token':self.server.devices.pair(self.headers.get('X-Pair-Code',''),self.model)})
        if self.server.library.store:
            self.read_revision=self.server.library.store.revision
        self.authorize()
        library=self.server.library.for_device(self.device)
        args=dict(urllib.parse.parse_qsl(url.query,max_num_fields=8))
        if self.command=='POST' and self.path=='/v1/upload':
            if not self.device['upload'] or not library.vault:
                raise Problem(403,'请在电脑的设备设置中开启「允许上传」。')
            import lan_transfer
            return self.reply(lan_transfer.receive(self,library.vault,self.authorize))
        reading=re.fullmatch('/v1/reading/([0-9a-f]{32})',url.path)
        if reading and library.vault:
            import lan_reading
            fid=reading[1]
            sha=args.get('sha','')
            change=None
            if self.command=='POST':
                if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length',[]))!=1:
                    raise Problem(400,'缺少阅读操作。')
                size=int(self.headers['Content-Length'])
                if not 0<size<=128*1024:
                    raise Problem(400,'阅读记录过长。')
                change=json.loads(self.rfile.read(size))
                if not isinstance(change,dict):
                    raise Problem(400,'阅读操作无效。')
            try:
                with library.allowed(fid,sha):
                    self.authorize()
                    state=lan_reading.state(library.vault,fid,sha,change)
                    self.authorize()
                    return self.reply(state)
            except lan_reading.ReadingConflict:
                raise Problem(409,'阅读记录在另一端发生变化。')
            except (FileNotFoundError,PermissionError):
                raise Problem(404,'这份资料当前不可用。')
        if self.command!='GET':
            raise Problem(405,'不支持此操作。')
        if url.path=='/v1/items':
            page=library.page(args.get('q',''),args.get('kind',''),args.get('collection',''),int(args.get('offset','0')))
            self.authorize()
            return self.reply({**page,'canUpload':self.device['upload'] and library.vault is not None})
        match=re.fullmatch('/v1/files/([0-9a-f]{32})',url.path)
        if not match:
            raise Problem(404,'请求的资料不存在。')
        sha=args.get('sha','')
        if 'Range' in self.headers:
            with library.open_original(match[1],sha) as (source,info):
                first,last,data=self.server.blocks.range(source,sha,self.headers['Range'],info.st_size,self.authorize)
                self.send_response(206)
                self.send_header('Content-Type','application/octet-stream')
                self.send_header('Accept-Ranges','bytes')
                self.send_header('Content-Range',f'bytes {first}-{last}/{info.st_size}')
                self.send_header('Content-Length',str(len(data)))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Block-SHA256',hashlib.sha256(data).hexdigest())
                self.end_headers()
                for offset in range(0,len(data),256*1024):
                    self.authorize()
                    self.wfile.write(data[offset:offset+256*1024])
            return
        with library.verified(match[1],sha,self.authorize) as (snapshot,size):
            self.headers_for(200,'application/octet-stream',size)
            while chunk:=snapshot.read(256*1024):
                self.authorize()
                self.wfile.write(chunk)

    def handle_read(self):
        self.sent=False
        try:
            self.request_data()
        except Problem as exc:
            if not self.sent:
                self.reply({'message':str(exc)},exc.status)
        except (ValueError,UnicodeError):
            if not self.sent:
                self.reply({'message':'参数无效。'},400)
        except (ConnectionError,ssl.SSLError,socket.timeout):
            pass
        except (OSError,sqlite3.Error):
            if not self.sent:
                self.reply({'message':'电脑暂时无法读取资料，请检查拾页资料库。'},503)

    def end_headers(self):
        self.sent=True
        super().end_headers()

    do_GET=handle_read
    do_POST=handle_read

class Listener(http.server.ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self, address, network, library, devices, stop, tls=None, apk=APK):
        from lan_transfer import Blocks
        self.blocks=Blocks()
        self.allowed=network
        self.library=library
        self.devices=devices
        self.tls=tls
        self.installer=tls is None
        self.apk=apk
        self.stopping=stop
        self.slots=threading.BoundedSemaphore(12)
        super().__init__(address,Endpoint)

    def verify_request(self, request, address):
        return ipaddress.ip_address(address[0]) in self.allowed and self.slots.acquire(False)

    def process_request_thread(self, request, address):
        try:
            request.settimeout(15)
            if self.tls:
                request=self.tls.wrap_socket(request,server_side=True)
            super().process_request_thread(request,address)
        except OSError:
            request.close()
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass

@contextlib.contextmanager
def serving(host, network, library, devices, state, apk=APK, port=PORT):
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(state/'server.pem',state/'server.key')
    stop=threading.Event()
    with contextlib.ExitStack() as stack:
        def start(server):
            stack.enter_context(server)
            threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.2},daemon=True).start()
            stack.callback(server.shutdown)
        start(Listener((host,port),network,library,devices,stop,ctx))
        if not ipaddress.ip_address(host).is_loopback:
            from lan_transfer import Discovery
            discovery=Discovery(host,network,port)
            stack.callback(discovery.close)
            discovery.start()
        url=''
        if apk.is_file():
            try:
                start(Listener((host,port+1),network,library,devices,stop,apk=apk))
                url=f'http://{host}:{port+1}/shiyue.apk'
            except OSError:
                pass
        try:
            yield url
        finally:
            stop.set()


class Controller:
    """The desktop process owns the server lifetime. Only its local settings API controls it."""
    def __init__(self, root, state=STATE, apk=APK, port=PORT):
        self.root = Path(root).resolve()
        self.state = state
        self.apk = apk
        self.port = port
        self.lock = threading.RLock()
        self.scope = ScopeStore(self.root / '.lan-read-scope.json')
        self.library = Library(self.root, self.scope)
        self.host = ''
        self.network = None
        self.install_url = ''
        self.error = ''
        self.listener = None
        self.monitor = None
        self.closed = False
        self._devices = None

    def devices(self):
        if self._devices is None:
            # Pairings belong to the current library, even when multiple libraries share one Mac.
            key = hashlib.sha256(os.fsencode(self.root)).hexdigest()
            folder = self.state / 'libraries' / key
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            legacy = self.state / 'devices.json'
            if self.root == ROOT.resolve() and legacy.is_file() and not (folder/'devices.json').exists():
                os.replace(legacy, folder/'devices.json')
            self._devices = Devices(folder, lambda: None)
            self._devices.code = ''
            self._devices.expires = 0
        return self._devices

    def status(self, catalog=False):
        with self.lock:
            devices = self.devices()
            with devices.lock:
                state = dict(devices=len(devices.keys), code=devices.code if devices.expires>time.time() else '',
                             expires=devices.expires)
            state['deviceList']=devices.describe()
            state.update(running=self.listener is not None, host=self.host, installUrl=self.install_url,
                         count=self.library.count(), error=self.error or self.scope.error,
                         scope=self.scope.scope, revision=self.scope.revision)
            if catalog:
                state['catalog'] = self.library.catalog()
            return state

    def _bind(self, host, network):
        if not host:
            raise ValueError('请先接入局域网，再开启共享。')
        devices = self.devices()
        listener = serving(host, network, self.library, devices, self.state, self.apk, self.port)
        try:
            self.install_url = listener.__enter__()
        except FileNotFoundError:
            raise ValueError('未找到配套的局域网证书，请恢复这台 Mac 的拾页共享配置。') from None
        except ssl.SSLError:
            raise ValueError('无法加载这台 Mac 的局域网证书。') from None
        except OSError:
            raise ValueError('无法监听局域网地址，请检查网络并关闭旧版独立共享窗口。') from None
        self.listener = listener
        self.host, self.network = host, network
        self.error = ''

    def _unbind(self):
        if self.listener:
            self.listener.__exit__(None, None, None)
        self.listener = None
        self.host = self.install_url = ''
        self.network = None

    def _watch(self, stop):
        while not stop.wait(10):
            try:
                address = local_network()
                with self.lock:
                    if stop.is_set():
                        return
                    if (self.host,self.network) != address:
                        self._unbind()
                        self._bind(*address)
            except (OSError, ValueError, subprocess.SubprocessError):
                with self.lock:
                    if not stop.is_set():
                        self._stop()
                        self.error = '局域网连接已更改，共享已停止。请检查网络后重新开启。'
                return

    def _stop(self):
        if self.monitor:
            self.monitor.set()
            self.monitor = None
        self._unbind()
        if self._devices:
            with self._devices.lock:
                self._devices.code = ''
                self._devices.expires = 0

    def close(self):
        with self.lock:
            self.closed = True
            self._stop()

    def control(self, payload):
        action = payload.get('action')
        with self.lock:
            if self.closed:
                raise ValueError('拾页正在退出。')
            if action in ('save','start'):
                self.scope.save(payload.get('scope'),payload.get('revision'))
                if action=='start' and self.listener is None:
                    self._bind(*local_network())
                    if not self.devices().keys:
                        self.devices().newcode()
                    self.monitor = threading.Event()
                    threading.Thread(target=self._watch, args=(self.monitor,),daemon=True).start()
            elif action in ('setDevice','removeDevice'):
                self.devices().configure(payload)
            elif action=='stop':
                self._stop()
                self.error = ''
            elif action=='newcode' and self.listener:
                self.devices().newcode()
            elif action=='revoke':
                self.devices().revoke()
            else:
                raise ValueError('共享未开启或请求无效。')
            return self.status()

    def qr(self):
        with self.lock:
            if not self.install_url:
                raise ValueError('请先开启共享，确认安装包地址可用。')
            tool = Path(__file__).parent/'bin'/'LanQR'
            try:
                result = subprocess.run([str(tool),self.install_url],timeout=5,capture_output=True,check=True)
            except (OSError, subprocess.SubprocessError):
                raise ValueError('二维码生成失败，可以复制安装包地址。') from None
            return dict(url=self.install_url,image='data:image/png;base64,'+base64.b64encode(result.stdout).decode())
