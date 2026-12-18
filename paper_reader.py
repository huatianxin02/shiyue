"""Offline text reflow. Opening a document never creates an indexed file."""
import csv
import hashlib
import io
import json
import math
import re
import tempfile
import zipfile
from html import escape
from html.parser import HTMLParser
from pathlib import Path

from document_extract import extract, office_xml
from safe_content import ReadableHTML, decode_text

EXTENSIONS = {'html', 'htm', 'md', 'markdown', 'txt', 'log', 'csv', 'tsv', 'pdf', 'docx', 'pptx', 'xlsx', 'epub'}
OFFICE = {'pdf', 'docx', 'pptx', 'xlsx'}
MAX_FILE = 64 * 1024 * 1024
MAX_TEXT = 2_000_000
THEMES = ('light', 'sepia', 'dark')
SIZES = ('small', 'medium', 'large')
DEFAULTS = {'theme': 'light', 'size': 'medium'}


class ReadingHTML(HTMLParser):
    """Emit only inert typography, remapping local anchors into a separate namespace."""
    blocked = ReadableHTML.BLOCKED | {'nav', 'aside', 'form', 'button', 'select', 'textarea', 'audio', 'video', 'canvas'}
    classes = {'article-head', 'kicker', 'subtitle', 'ci-title'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output = []
        self.stack = []
        self.ids = {}
        self.labels = {}
        self.active_link = None
        self.elements = 0

    def anchor(self, value):
        return 'paper-src-' + str(self.ids.setdefault(value, len(self.ids)))

    def handle_starttag(self, tag, attrs):
        self.elements += 1
        if self.elements > 60000 or len(self.stack) >= 192:
            raise ValueError('网页结构过大，请分章打开或在资料详情查看已索引正文')
        values = dict(attrs)
        parent_hidden = bool(self.stack and self.stack[-1][1])
        style = re.sub(r'\s+', '', (values.get('style') or '').lower())
        hidden = parent_hidden or tag in self.blocked or 'hidden' in values or values.get('aria-hidden') == 'true' or 'display:none' in style or 'visibility:hidden' in style
        href = values.get('href') or ''
        fragment = href[1:] if href.startswith('#') and 1 < len(href) <= 513 else ''
        if tag == 'a' and fragment and len(self.labels) < 4096 and any(t in {'nav', 'aside'} for t, _, _ in self.stack):
            self.active_link = [self.anchor(fragment), '']
        output_tag = ''
        if not hidden:
            if tag in ReadableHTML.ALLOWED:
                output_tag = tag
            elif tag == 'a' and fragment:
                output_tag = 'a'
            if output_tag:
                safe = []
                ident = values.get('id') or ''
                if ident and len(ident) <= 512:
                    safe.append('id="' + self.anchor(ident) + '"')
                classes = self.classes.intersection((values.get('class') or '').split())
                if classes:
                    safe.append('class="' + ' '.join(sorted(classes)) + '"')
                if output_tag == 'a':
                    safe.append('href="#' + self.anchor(fragment) + '"')
                if tag in {'td', 'th'}:
                    for attr in ('rowspan', 'colspan'):
                        count = values.get(attr) or ''
                        if re.fullmatch('[1-9][0-9]?', count):
                            safe.append(f'{attr}="{count}"')
                self.output.append('<' + ' '.join([output_tag, *safe]) + '>')
            elif tag == 'img' and values.get('alt'):
                self.output.append('<span>' + escape(values['alt']) + '</span>')
        if tag not in ReadableHTML.VOID:
            self.stack.append((tag, hidden, output_tag))

    def handle_endtag(self, tag):
        if tag == 'a' and self.active_link is not None:
            key, label = self.active_link
            if label.strip():
                self.labels.setdefault(key, label.strip())
            self.active_link = None
        for pos in range(len(self.stack) - 1, -1, -1):
            if self.stack[pos][0] == tag:
                for _, _, output in reversed(self.stack[pos:]):
                    if output:
                        self.output.append('</' + output + '>')
                del self.stack[pos:]
                break

    def handle_data(self, data):
        if self.active_link and len(self.active_link[1]) < 300:
            self.active_link[1] = (self.active_link[1] + data)[:300]
        if not self.stack or not self.stack[-1][1]:
            self.output.append(escape(data))

    def document(self):
        self.close()
        while self.stack:
            self.handle_endtag(self.stack[-1][0])
        return ''.join(self.output)


def paragraphs(value):
    lines = re.split(r'\n\s*\n', value.strip(), maxsplit=4000)
    return ''.join('<p>' + escape(line) + '</p>' for line in lines if line)


def inline(value):
    pattern = r'(\x60[^\x60\n]+\x60|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\([^)\n]+\))'
    parts = []
    for i, token in enumerate(re.split(pattern, value)):
        if i % 2 == 0:
            parts.append(escape(token))
        elif token.startswith('\x60'):
            parts.append('<code>' + escape(token[1:-1]) + '</code>')
        elif token.startswith('**'):
            parts.append('<strong>' + escape(token[2:-2]) + '</strong>')
        else:
            parts.append(escape(token[1:token.index('](')]))
    return ''.join(parts)


def markdown(text):
    blocks, buf = [], []
    mode = 'p'
    fence = ''
    def flush():
        if not buf:
            return
        value = '\n'.join(buf)
        if mode == 'pre':
            blocks.append('<pre><code>' + escape(value) + '</code></pre>')
        elif mode in ('ol', 'ul'):
            blocks.append(f'<{mode}>' + ''.join('<li>' + inline(s) + '</li>' for s in buf) + f'</{mode}>')
        else:
            blocks.append(f'<{mode}>' + inline(value) + f'</{mode}>')
        buf.clear()

    for line in text.splitlines():
        marker = re.match(r'^ {0,3}(\x60{3,}|~{3,})(.*)$', line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                flush()
                mode, fence = 'p', ''
            else:
                buf.append(line)
            continue
        if marker:
            flush()
            mode, fence = 'pre', marker[1]
            continue
        heading = re.match(r'^ {0,3}(#{1,6})\s+(.+)', line)
        item = re.match(r'^\s*([-*+]|\d+[.)])\s+(.+)', line)
        if heading:
            flush()
            level = len(heading[1])
            blocks.append(f'<h{level}>' + inline(heading[2]) + f'</h{level}>')
        elif not line.strip():
            flush()
        else:
            next_mode = ('ol' if item[1][0].isdigit() else 'ul') if item else 'blockquote' if line.lstrip().startswith('>') else 'p'
            if next_mode != mode:
                flush()
            mode = next_mode
            buf.append(item[2] if item else line.lstrip()[1:].lstrip() if mode == 'blockquote' else line)
    flush()
    return ''.join(blocks)


def word_blocks(path):
    """Preserve Word structure in source order inside the bounded extraction worker."""
    ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    blocks, styles = [], {}
    total = 0

    def text_of(node):
        runs = {ns+'br':'\n', ns+'cr':'\n', ns+'tab':'\t'}
        return ''.join(el.text or '' if el.tag == ns+'t' else runs[el.tag]
                       for el in node.iter() if el.tag == ns+'t' or el.tag in runs)

    def heading(style, props):
        level = props.find(ns+'outlineLvl') if props is not None else None
        if level is not None and re.fullmatch('[0-8]', level.get(ns+'val','')):
            return 'h' + str(min(6, int(level.get(ns+'val')) + 2))
        name = style.lower().replace(' ', '')
        if name in ('title','标题'):
            return 'h1'
        match = re.fullmatch(r'(?:heading|标题)([1-9])', name)
        if match:
            return 'h' + str(min(6, int(match[1]) + 1))
        return 'blockquote' if name in ('quote','intensequote','引用','明显引用') else 'p'

    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) > 20000 or len(names) != len(set(names)):
            raise ValueError('Word 条目异常')
        def xml(name):
            if archive.getinfo(name).file_size > 32_000_000:
                raise ValueError('Word 正文过大')
            return office_xml(archive.read(name))
        if 'word/styles.xml' in names:
            for style in xml('word/styles.xml').iter(ns+'style'):
                name = style.find(ns+'name')
                if name is not None:
                    styles[style.get(ns+'styleId')] = heading(name.get(ns+'val',''), style.find(ns+'pPr'))
        body = xml('word/document.xml').find(ns+'body')
        if body is None:
            raise ValueError('缺少 Word 正文')
        def elements(parent):
            for node in parent:
                if node.tag in (ns+'p', ns+'tbl'):
                    yield node
                elif node.tag in (ns+'sdt', ns+'sdtContent', ns+'customXml', ns+'ins'):
                    yield from elements(node)
        for node in elements(body):
            if node.tag == ns+'tbl':
                rows = []
                for row in node.findall(ns+'tr'):
                    cells = ['\n'.join(text_of(p) for p in cell.iter(ns+'p')) for cell in row.findall(ns+'tc')]
                    total += sum(map(len, cells))
                    if cells:
                        rows.append(cells)
                blocks.append({'block':'table','rows':rows})
            else:
                value = text_of(node)
                if not value.strip():
                    continue
                props = node.find(ns+'pPr')
                style = node.find(ns+'pPr/'+ns+'pStyle')
                key = style.get(ns+'val','') if style is not None else ''
                tag = heading(key, props)
                if tag == 'p':
                    tag = styles.get(key,'p')
                blocks.append({'block':tag, 'text':value})
                total += len(value)
            if total >= MAX_TEXT or len(blocks) >= 40000:
                return blocks, '正文已达到阅读器排版上限，以下内容可在原件中查看。'
    return blocks, ''


def word_markup(blocks):
    output = []
    for item in blocks:
        tag = item['block']
        if tag == 'table':
            rows = ['<tr>' + ''.join('<td>' + escape(value) + '</td>' for value in cells) + '</tr>' for cells in item['rows']]
            output.append('<table><tbody>' + ''.join(rows) + '</tbody></table>')
        else:
            output.append(f'<{tag}>' + escape(item['text']) + f'</{tag}>')
    return ''.join(output)


def structured_chunks(chunks):
    # Offsets are positions within a page/slide. Join split words before laying out paragraphs.
    groups = []
    for item in chunks:
        label = str(item.get('label') or '正文')
        if not groups or groups[-1][0] != label:
            groups.append((label, []))
        groups[-1][1].append(('\n' if item.get('ocr') and groups[-1][1] else '') + (item.get('text') or ''))
    return ''.join(('<h2>' + escape(label) + '</h2>' if label != '正文' else '') +
                   paragraphs(''.join(parts)) for label, parts in groups)


def result(markup, labels=None, notice=''):
    content_key = hashlib.sha256(markup.encode('utf-8')).hexdigest()
    return {'markup': markup, 'labels': labels or {}, 'notice': notice, 'key': content_key}


def extension(value):
    if value not in EXTENSIONS:
        raise ValueError('此格式暂不支持文字重排')
    return value


def read_file(path, ext):
    extension(ext)
    if path.stat().st_size > MAX_FILE:
        raise ValueError('直接阅读支持 64 MiB 以内的文件')
    if ext == 'epub':
        content, warning = extract(path, 'book.epub', reading=True)
        if not content:
            raise ValueError(warning or '无法读取这本 EPUB')
        key = hashlib.sha256(b'epub:1:')
        sha = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024*1024), b''):
                key.update(block)
                sha.update(block)
        return {**content, 'key':key.hexdigest(), 'sha':sha.hexdigest(), 'notice':warning}
    if ext in OFFICE:
        chunks, warning = extract(path, 'book.' + ext, reading=ext == 'docx')
        if not chunks:
            if ext == 'pdf':
                raise ValueError('无法提取 PDF 正文。扫描件可在资料详情翻页或识别文字，加密文件请先解锁。')
            raise ValueError('未能提取文档正文，请检查文件是否加密、损坏或只有图片')
        return result(word_markup(chunks) if ext == 'docx' else structured_chunks(chunks), notice=warning)
    with path.open('rb') as source:
        raw = source.read(MAX_TEXT * 4 + 1)
    text = decode_text(raw[:MAX_TEXT * 4]).replace('\r\n', '\n').replace('\r', '\n').replace('\0', '')
    if len(raw) > MAX_TEXT * 4 or len(text) > MAX_TEXT or text.count('\n') > 50000:
        raise ValueError('文字或行数超出单次重排上限（200 万字、5 万行），请分章打开')
    if ext in ('htm', 'html'):
        parser = ReadingHTML()
        parser.feed(text)
        return result(parser.document(), parser.labels)
    if ext in ('md', 'markdown'):
        return result(markdown(text))
    if ext in ('csv', 'tsv'):
        rows, count = [], 0
        try:
            for row in csv.reader(io.StringIO(text), delimiter=',' if ext == 'csv' else '\t'):
                tag = 'td' if rows else 'th'
                count += len(row)
                if count > 50000:
                    raise ValueError('表格超过 5 万个单元格，请分表打开')
                rows.append('<tr>' + ''.join(f'<{tag}>' + escape(cell) + f'</{tag}>' for cell in row) + '</tr>')
        except csv.Error as error:
            raise ValueError('表格字段过大或无法解析') from error
        return result('<table><tbody>' + ''.join(rows) + '</tbody></table>')
    return result(paragraphs(text))


def uploaded(stream, length, ext):
    extension(ext)
    if not 0 <= length <= MAX_FILE:
        raise ValueError('直接阅读支持 64 MiB 以内的文件')
    with tempfile.TemporaryDirectory(prefix='shiyue-read-') as folder:
        path = Path(folder) / ('book.' + ext)
        with path.open('wb') as out:
            remaining = length
            while remaining:
                data = stream.read(min(remaining, 256 * 1024))
                if not data:
                    raise ValueError('文件传输中断，请重新打开')
                out.write(data)
                remaining -= len(data)
        return read_file(path, ext)


def indexed(vault, fid):
    row = vault.file_row(fid)
    ext = extension(Path(row['name']).suffix.lower().lstrip('.'))
    path = vault._resolve(row)
    from knowledge_index import load_object_chunks
    with vault.db() as db:
        chunks = load_object_chunks(db, row['sha'], row['chunks_json'])
    if path and (ext not in OFFICE or ext == 'docx' or not chunks):
        try:
            before = path.stat()
            result_book = read_file(path, ext)
            digest = result_book.get('sha')
            if not digest:
                with path.open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            after = path.stat()
            if digest != row['sha'] or (before.st_ino,before.st_size,before.st_ctime_ns) != (after.st_ino,after.st_size,after.st_ctime_ns):
                if ext == 'epub':
                    raise ValueError('原件已有变化，请重新扫描来源。')
                # Local reading can still use this edition. Sharing resumes after it has been indexed.
                result_book['notice'] = (result_book.get('notice','') + ' 原件已有变化，重新扫描后可同步这个版本的阅读记录。').strip()
                return result_book
            return {**result_book, 'file_id':fid, 'sha':row['sha']}
        except (ValueError, OSError) as error:
            warning = str(error)
    else:
        warning = ''
    if not chunks and ext == 'pdf':
        with vault.db() as db:
            ocr = db.execute('SELECT chunks FROM ocr WHERE sha=?', (row['sha'],)).fetchone()
        if ocr:
            chunks = json.loads(ocr[0])
            warning = '显示本地 OCR 识别文字。'
    if not chunks:
        raise ValueError(warning or '原件离线或尚无可读文字，可在资料详情检查来源')
    if not path:
        warning = '原件离线，当前显示已保存的索引正文。' + warning
    elif warning:
        warning += ' 当前使用已保存的文字。'
    elif ext in OFFICE:
        warning = '显示入库时提取的正文。' + (row['warning'] or '')
    if ext == 'epub':
        grouped = {}
        for chunk in chunks:
            grouped.setdefault(chunk.get('section'), []).append(chunk)
        pages = []
        for section, group in grouped.items():
            title = group[0]['label']
            text = ''.join(item['text'] for item in group)
            pages.append({'title':title, 'toc':[['', title]], 'section':section,
                          'markup':paragraphs(text), 'text':text})
        key = hashlib.sha256(('epub:text:' + row['sha']).encode()).hexdigest()
        return {'pages':pages, 'images':[], 'key':key, 'sha':row['sha'], 'file_id':fid, 'offline':True, 'notice':warning + ' 图片和脚注跳转需连接原件。'}
    return {**result(structured_chunks(chunks), notice=warning), 'file_id':fid, 'sha':row['sha']}


def appearance(vault, values=None):
    with vault.db() as db:
        if values is not None:
            if values.get('theme') not in THEMES or values.get('size') not in SIZES:
                raise ValueError('配色或字号无效')
            value = {k: values[k] for k in DEFAULTS}
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', ('paper.appearance', json.dumps(value)))
            return value
        row = db.execute("SELECT value FROM settings WHERE key='paper.appearance'").fetchone()
    try:
        value = json.loads(row[0]) if row else DEFAULTS
        if value['theme'] in THEMES and value['size'] in SIZES:
            return value
    except (ValueError, KeyError, TypeError):
        pass
    return DEFAULTS


def bookmark(vault, key, value=None):
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('阅读位置无效')
    with vault.db() as db:
        if value is not None:
            if not isinstance(value, dict) or any(type(value.get(k)) not in (float, int) or not math.isfinite(value[k]) or not 0 <= value[k] <= 1 for k in ('ratio','within')) or type(value.get('section')) != int or not -1 <= value['section'] <= 60000:
                raise ValueError('阅读位置无效')
            identity = value.get('edition')
            value = {k: value[k] for k in ('ratio', 'within', 'section')}
            if isinstance(identity, str) and re.fullmatch(r'[0-9a-f]{64}', identity):
                from knowledge_index import stamp
                value.update(edition=identity, seen=stamp())
            db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT value FROM settings WHERE key='paper.bookmarks'").fetchone()
        marks = json.loads(row[0]) if row else {}
        if value is not None:
            marks.pop(key, None)
            marks[key] = value
            while len(marks) > 128:
                del marks[next(iter(marks))]
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', ('paper.bookmarks', json.dumps(marks)))
        return {'mark': marks.get(key)}
