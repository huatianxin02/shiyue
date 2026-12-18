"""Offline EPUB reflow and indexing. Called only inside the document worker."""
import base64
import hashlib
import posixpath
import re
import struct
import zipfile
from collections import defaultdict
from html import escape
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from safe_content import ReadableHTML, decode_text

MIB = 1024 * 1024
MAX_PAGES = 2000
MAX_LINKS = 6000
MAX_IMAGE_BYTES = 6 * MIB


def resolve(base, href):
    if not href or len(href) > 2048:
        return '', ''
    try:
        link = urlsplit(href.strip())
        path = unquote(link.path, errors='strict')
        fragment = unquote(link.fragment, errors='strict')
    except ValueError:
        return '', ''
    if link.scheme or link.netloc or path.startswith('/') or '\\' in path or '\0' in path:
        return '', ''
    name = posixpath.normpath(posixpath.join(posixpath.dirname(base), path)) if path else base
    if name in ('.', '..') or name.startswith('../'):
        return '', ''
    return name, fragment


def anchor(index, fragment):
    suffix = hashlib.sha256(fragment.encode()).hexdigest()[:20] if fragment else ''
    return f'paper-src-{index}-{suffix}'


def clean(value):
    return ' '.join(value.split())[:300]


def picture_info(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n') and len(data) >= 24 and data[12:16] == b'IHDR':
        return 'png', *struct.unpack_from('>II', data, 16)
    if data.startswith((b'GIF87a', b'GIF89a')) and len(data) >= 10:
        return 'gif', *struct.unpack_from('<HH', data, 6)
    if data.startswith(b'\xff\xd8'):
        pos = 2
        while pos + 9 <= len(data) and data[pos] == 255:
            marker = data[pos+1]
            if marker == 255:
                pos += 1
                continue
            if marker in (0xc0, 0xc1, 0xc2):
                height, width = struct.unpack_from('>HH', data, pos+5)
                return 'jpeg', width, height
            size = int.from_bytes(data[pos+2:pos+4], 'big')
            if size < 2 or marker in (0xda, 0xd9):
                break
            pos += 2 + size
    return '', 0, 0


class Publication:
    def __init__(self, archive, reading):
        self.archive = archive
        self.reading = reading
        self.remaining = 40 * MIB
        self.image_bytes = 0
        self.images = []
        self.pictures = {}
        self.skipped = set()
        self.notices = []
        names = archive.namelist()
        if len(names) > 20000 or len(set(names)) != len(names):
            raise ValueError('EPUB 文件条目过多或重复')
        self.encrypted = set()
        if 'META-INF/encryption.xml' in names:
            encrypted = self.xml('META-INF/encryption.xml')
            self.encrypted = {resolve('', item.get('URI'))[0] for item in encrypted.findall('.//{*}CipherReference')}
        container = self.xml('META-INF/container.xml')
        root = container.find('.//{*}rootfile')
        if root is None:
            raise ValueError('EPUB 缺少书籍描述文件')
        package = resolve('', root.get('full-path'))[0]
        document = self.xml(package)
        manifest = document.find('{*}manifest')
        spine = document.find('{*}spine')
        if manifest is None or spine is None or not 1 <= len(spine) <= MAX_PAGES:
            raise ValueError('EPUB 阅读顺序缺失或超过 2000 节')
        items = {item.get('id'): item for item in manifest if item.get('id')}
        paths = {key: resolve(package, item.get('href'))[0] for key, item in items.items()}
        self.title = clean(document.findtext('{*}metadata/{*}title', ''))
        self.author = clean('、'.join(e.text or '' for e in document.findall('{*}metadata/{*}creator')))
        cover = next((e.get('content') for e in document.findall('{*}metadata/{*}meta') if e.get('name')=='cover'), None)
        self.cover = paths.get(cover) or next((paths[k] for k,v in items.items() if 'cover-image' in v.get('properties','').split()), '')
        self.illustrations = {paths[key] for key, item in items.items() if item.get('media-type', '').startswith('image/')}
        nav = next((paths[key] for key, item in items.items() if 'nav' in item.get('properties', '').split()), '')
        ncx = paths.get(spine.get('toc')) or next((paths[key] for key, item in items.items()
                                                  if item.get('media-type') == 'application/x-dtbncx+xml'), '')
        self.toc = defaultdict(list)
        for filename in (nav, ncx):
            if not filename:
                continue
            try:
                entries = self.navigation(filename, filename == nav)
            except (ET.ParseError, KeyError, ValueError):
                continue
            for name, fragment, label in entries[:MAX_LINKS]:
                if name and label:
                    self.toc[name].append((fragment, label))
            if self.toc:
                break
        self.order = []
        extra = []
        for ref in spine.findall('{*}itemref'):
            key = ref.get('idref')
            name = paths.get(key)
            if not name or name not in archive.NameToInfo:
                if ref.get('linear') == 'no':
                    continue
                raise ValueError('EPUB 缺少正文文件，请检查原书是否完整')
            if items[key].get('media-type') not in ('application/xhtml+xml', 'text/html', 'application/xml'):
                self.notices.append('部分特殊版式无法重排。')
                continue
            if ref.get('linear') == 'no':
                if name != nav:
                    extra.append(name)
            else:
                self.order.append(name)
        self.order = list(dict.fromkeys(self.order + extra))
        self.indices = {name: index for index, name in enumerate(self.order)}

    def read(self, name, limit=4*MIB):
        entry = self.archive.getinfo(name)
        if entry.flag_bits & 1 or name in self.encrypted:
            raise ValueError('此 EPUB 正文受加密保护，请使用已授权的阅读器打开')
        if entry.file_size > min(limit, self.remaining):
            raise ValueError('EPUB 解压内容过大，请按卷拆分后阅读')
        self.remaining -= entry.file_size
        return self.archive.read(entry)

    def xml(self, name):
        raw = decode_text(self.read(name, 2*MIB))
        if '\x00' in raw or '<!ENTITY' in raw.upper() or re.search(r'<!DOCTYPE[^>]*\[', raw, re.I):
            raise ValueError('EPUB 的 XML 文档包含不支持的实体声明')
        return ET.fromstring(raw)

    def navigation(self, name, html):
        tree = self.xml(name)
        result = []
        if html:
            for nav in tree.iterfind('.//{*}nav'):
                if 'toc' not in nav.get('{http://www.idpf.org/2007/ops}type', '').split() and nav.get('role') != 'doc-toc':
                    continue
                for link in nav.iterfind('.//{*}a'):
                    result.append((*resolve(name, link.get('href')), clean(''.join(link.itertext()))))
                break
        else:
            for point in tree.iterfind('.//{*}navPoint'):
                link = point.find('{*}content')
                if link is not None:
                    label = point.findtext('{*}navLabel/{*}text', '')
                    result.append((*resolve(name, link.get('src')), clean(label)))
        return result

    def image(self, chapter, attrs):
        alt = clean(attrs.get('alt', ''))
        name = resolve(chapter, attrs.get('src') or attrs.get('xlink:href') or attrs.get('href'))[0]
        if not self.reading:
            return ''
        if name not in self.pictures and name in self.illustrations and name not in self.skipped:
            try:
                data = self.read(name, min(3*MIB, MAX_IMAGE_BYTES - self.image_bytes))
                kind, width, height = picture_info(data)
                if kind and 0 < width <= 8192 and 0 < height <= 8192 and width*height <= 20_000_000:
                    self.pictures[name] = (len(self.images), width, height)
                    self.images.append(f'data:image/{kind};base64,' + base64.b64encode(data).decode('ascii'))
                    self.image_bytes += len(data)
            except (ValueError, KeyError, zipfile.BadZipFile):
                pass
        if name not in self.pictures:
            self.skipped.add(name)
            return escape(alt or '〔图片〕')
        number, width, height = self.pictures[name]
        inline = max(width, height) <= 144 or 'inline' in attrs.get('class', '').lower().split()
        kind = 'epub-glyph' if inline else 'epub-art'
        return f'<img class="{kind}" data-image="{number}" width="{width}" height="{height}" alt="{escape(alt)}">'


class Chapter(HTMLParser):
    blocked = (ReadableHTML.BLOCKED - {'svg'}) | {'form', 'audio', 'video', 'canvas', 'button', 'select', 'textarea', 'foreignobject'}
    headings = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

    def __init__(self, book, name):
        super().__init__()
        self.book = book
        self.name = name
        self.index = book.indices[name]
        self.stack = []
        self.markup = []
        self.text = []
        self.heading = []
        self.title = []
        self.anchors = set()
        self.count = 0

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > 60000 or len(self.stack) >= 128:
            raise ValueError('EPUB 单节结构过于复杂，请按章拆分后阅读')
        values = {key: value or '' for key, value in attrs}
        style = re.sub(r'\s+', '', values.get('style', '').lower())
        hidden = (self.stack and self.stack[-1][1]) or tag in self.blocked or 'hidden' in values or \
            values.get('aria-hidden') == 'true' or 'display:none' in style or 'visibility:hidden' in style
        output = ''
        if not hidden:
            ident = values.get('id') or values.get('name', '')
            if ident and len(ident) <= 1024 and ident not in self.anchors:
                self.anchors.add(ident)
                self.markup.append(f'<span id="{anchor(self.index, ident)}"></span>')
            if tag in ReadableHTML.BLOCKS:
                self.text.append('\n')
            if tag in ('img', 'image'):
                self.markup.append(self.book.image(self.name, values))
                self.text.append(clean(values.get('alt', '')) or '〓')
            elif tag == 'a':
                target, fragment = resolve(self.name, values.get('href'))
                if target in self.book.indices:
                    output = 'a'
                    self.markup.append(f'<a href="#{anchor(self.book.indices[target], fragment)}">')
            elif tag in ReadableHTML.ALLOWED:
                output = tag
                note = ' class="epub-note"' if tag == 'p' and 'note' in values.get('class', '').split() else ''
                self.markup.append(f'<{tag}{note}>')
        if tag not in ReadableHTML.VOID:
            self.stack.append((tag, bool(hidden), output))

    def handle_endtag(self, tag):
        for pos in range(len(self.stack)-1, -1, -1):
            if self.stack[pos][0] != tag:
                continue
            for original, hidden, output in reversed(self.stack[pos:]):
                if output:
                    self.markup.append(f'</{output}>')
                if not hidden and original in ReadableHTML.BLOCKS:
                    self.text.append('\n')
            del self.stack[pos:]
            break

    def handle_data(self, data):
        if self.stack and self.stack[-1][1]:
            if self.stack[-1][0] == 'title':
                self.title.append(data)
            return
        if not self.heading and any(tag in self.headings for tag, _, _ in self.stack) and data.strip():
            self.heading.append(data)
        self.markup.append(escape(data))
        self.text.append(data)

    def parse(self):
        self.feed(decode_text(self.book.read(self.name)).replace('\0', ''))
        self.close()
        while self.stack:
            self.handle_endtag(self.stack[-1][0])
        entries = {}
        for fragment, label in self.book.toc[self.name]:
            key = anchor(self.index, fragment) if fragment in self.anchors else ''
            if key in entries and entries[key] != label:
                entries[key] = (entries[key] + ' · ' + label)[:300]
            else:
                entries[key] = label
        if not entries:
            title = clean(''.join(self.heading)) or clean(''.join(self.title))
            if title.lower() == 'cover':
                title = '封面'
            entries[''] = title or f'第 {self.index+1} 节'
        text = '\n'.join(line.strip() for line in ''.join(self.text).splitlines() if line.strip())
        return {'title': next(iter(entries.values())), 'toc': list(entries.items()),
                'markup': ''.join(self.markup), 'text': text}


def extract_epub(path, reading, max_text):
    try:
        if path.stat().st_size > 64*MIB:
            raise ValueError('EPUB 阅读和正文索引支持 64 MiB 以内的原件')
        with zipfile.ZipFile(path) as archive:
            book = Publication(archive, reading)
            if reading == 'cover':
                if book.cover:
                    book.image('', {'src':book.cover})
                if not book.images:
                    for i, name in enumerate(book.order[:2]):
                        Chapter(book, name).parse()
                        if book.images: break
                return {'title':book.title, 'author':book.author, 'sections':len(book.order),
                        'cover':book.images[0] if book.images else ''}, ''
            pages, chunks = [], []
            total = markup_size = elements = 0
            for index, name in enumerate(book.order):
                chapter = Chapter(book, name)
                page = chapter.parse()
                elements += chapter.count
                markup_size += len(page['markup'].encode())
                if elements > 250000 or markup_size > 12*MIB:
                    raise ValueError('EPUB 排版内容过大，请按卷拆分后阅读')
                text = page['text']
                if len(text) > max_text - total:
                    if reading:
                        raise ValueError('EPUB 正文超过 200 万字，请按卷拆分后阅读')
                    book.notices.append('正文索引已达到 200 万字符上限。')
                    text = text[:max_text-total]
                total += len(text)
                if reading:
                    pages.append(page)
                elif text.strip('〓\n '):
                    for offset in range(0, len(text), 1800):
                        chunks.append({'label':page['title'], 'text':text[offset:offset+1800],
                                       'offset':offset, 'section':index, 'page':None})
                if not reading and total >= max_text:
                    break
            if book.skipped:
                book.notices.append('部分图片超出限制、缺失或格式不支持，已用文字占位。')
            notice = ''.join(dict.fromkeys(book.notices))
            if not reading:
                return chunks, notice if chunks else '未发现可索引的 EPUB 正文，可能是图片书。'
            if not pages or (not book.images and not any(page['text'].strip('〓\n ') for page in pages)):
                raise ValueError('此 EPUB 没有可重排的正文或支持的图片')
            return {'pages':pages, 'images':book.images}, notice
    except ValueError as error:
        return [], str(error)[:180]
    except (OSError, KeyError, ET.ParseError, RuntimeError, zipfile.BadZipFile, EOFError):
        return [], '无法解析 EPUB，请检查原书是否完整或受加密保护'
