"""Transport guards, content-version ranges, LAN discovery and managed imports."""
from collections import OrderedDict
from pathlib import Path
import hashlib
import ipaddress
import os
import re
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import urllib.parse

from lan_share import Problem, SHA

MIB = 1024 * 1024
MAX_UPLOAD = 4 * 1024 * MIB
BLOCK = MIB


class Discovery:
    """Answer a versioned, nonce-bearing query on the same network. No catalog is advertised."""
    def __init__(self, host, network, port):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.host = host
        self.network = network
        self.port = port
        self.process = None

    def start(self):
        try:
            # On a Mac with Wi-Fi and ethernet in the same subnet, the default reply
            # can use the other interface. Send from the address serving pinned TLS.
            for channel in (self.socket, self.sender):
                channel.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                channel.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEPORT,1)
            self.socket.bind(('', self.port+2))
            self.sender.bind((self.host, self.port+2))
            threading.Thread(target=self.listen, name='local-discovery',daemon=True).start()
        except OSError:
            self.socket.close()
            self.sender.close()
        try:
            alias = 'shiyue-home.local.'
            self.process = subprocess.Popen(['/usr/bin/dns-sd','-P','拾页资料库','_shiyue._tcp','local.',str(self.port),alias,self.host,'v=2'],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def listen(self):
        while True:
            try:
                ready,_,_=select.select([self.socket,self.sender],[],[],.5)
                if not ready:
                    continue
                data,peer = ready[0].recvfrom(128)
                if ipaddress.ip_address(peer[0]) not in self.network:
                    continue
                if re.fullmatch(b'SHIYUE2[?][0-9a-f]{32}',data):
                    self.sender.sendto(data.replace(b'?',b'!'),peer)
            except (OSError,ValueError):
                break

    def close(self):
        self.socket.close()
        self.sender.close()
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


class Blocks:
    """Index verified 1 MiB digests once per file version, without storing copies of large videos."""
    def __init__(self):
        self.lock = threading.Lock()
        self.locks = [threading.Lock() for _ in range(16)]
        self.entries = OrderedDict()

    @staticmethod
    def identity(source):
        st = os.fstat(source.fileno())
        return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns

    def build(self,source,sha,authorize):
        key=(sha,self.identity(source))
        with self.locks[int(sha[0],16)]:
            with self.lock:
                if key in self.entries:
                    self.entries.move_to_end(key)
                    return self.entries[key]
            whole=hashlib.sha256()
            chunks=[]
            source.seek(0)
            while chunk:=source.read(BLOCK):
                authorize()
                whole.update(chunk)
                chunks.append(hashlib.sha256(chunk).digest())
            if whole.hexdigest()!=sha or key[1]!=self.identity(source):
                raise Problem(409,'原件已变动，请在电脑上更新索引。')
            with self.lock:
                self.entries[key]=chunks
                while len(self.entries)>40:
                    self.entries.popitem(last=False)
            return chunks

    def range(self,source,sha,header,size,authorize):
        m=re.fullmatch(r'bytes=(\d{1,18})-(\d{1,18})',header)
        if not m:
            raise Problem(416,'无效的分段范围。')
        first,last=map(int,m.groups())
        if first>last or first>=size or last-first+1>2*MIB:
            raise Problem(416,'分段超出读取范围。')
        last=min(last,size-1)
        chunks=self.build(source,sha,authorize)
        data=bytearray()
        for index in range(first//BLOCK,last//BLOCK+1):
            authorize()
            start=index*BLOCK
            source.seek(start)
            block=source.read(BLOCK)
            if hashlib.sha256(block).digest()!=chunks[index]:
                raise Problem(409,'分段内容已变化，请重新打开。')
            data.extend(block[max(first-start,0):last-start+1])
        authorize()
        return first,last,bytes(data)


def receive(handler, vault, authorize):
    """A device may append to its own managed inbox, never overwrite an existing desktop path."""
    if handler.headers.get('Transfer-Encoding') or len(handler.headers.get_all('Content-Length',[]))!=1:
        raise Problem(411,'请提供文件长度。')
    length=int(handler.headers['Content-Length'])
    if not 0<=length<=MAX_UPLOAD:
        raise Problem(413,'单次传入文件上限为 4 GiB。')
    name=urllib.parse.unquote(handler.headers.get('X-Shiyue-Filename',''),errors='strict').strip()
    sha=handler.headers.get('X-Shiyue-SHA256','')
    if (not SHA.fullmatch(sha) or not name or name.startswith('.') or len(name.encode())>240
            or re.search(r'[\\/:\x00-\x1f\x7f]',name)):
        raise Problem(400,'文件名或校验值无效。')
    if shutil.disk_usage(vault.root).free < 2*length+64*MIB:
        raise Problem(507,'电脑可用空间不足。')
    with tempfile.TemporaryDirectory(dir=vault.root/'tmp',prefix='lan-in-') as tmp:
        staged=Path(tmp)/name
        digest=hashlib.sha256()
        with staged.open('xb') as out:
            remaining=length
            while remaining:
                authorize()
                data=handler.rfile.read(min(MIB,remaining))
                if not data:
                    raise Problem(400,'传输中断。')
                digest.update(data)
                out.write(data)
                remaining-=len(data)
        if digest.hexdigest()!=sha:
            raise Problem(400,'文件校验不一致，已取消接收。')
        if name.lower().endswith(('.app','.exe','.dmg','.pkg','.command','.apk','.bat','.scr','.com','.msi')):
            raise Problem(415,'移动收件仅接收资料文件。')
        import original_lock
        with original_lock.guard(vault.root), vault.lock:
            authorize()
            origin='pack://mobile/'+handler.device['id']+'/'+sha+'/'+name
            # The virtual source references a single managed object. No user-provided path is opened.
            source=vault.add_source(vault.root/'mobile-inbox','managed','pack','移动收件')
            with vault.db() as db:
                existing=db.execute('SELECT id,sha FROM files WHERE source_id=? AND origin_path=?',(source,origin)).fetchone()
            if existing and existing['sha']==sha:
                return {'message':'文件已在电脑的「移动收件」中。'}
            fid=vault.ingest(staged,source,'managed',name=name,origin=origin)
            vault.assign_collection(None,[fid],name='移动收件')
            vault.manifest()
            return {'message':'已存入电脑拾页的「移动收件」。','id':fid}
