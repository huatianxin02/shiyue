import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import zipfile

import paper_reader as paper
from server import Server
from vault import Vault


class PaperReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.v = Vault(self.root/'library', start_worker=False)

    def tearDown(self):
        self.v.close()
        self.temp.cleanup()

    def test_html_toc_without_heading_and_semantic_content(self):
        raw = ('<aside><a href="#intro">序言</a></aside><article><section id="intro">'
               '<p>开篇</p><blockquote>诗句<br>下一行</blockquote><table><tr><td colspan="2">甲</td>'
               '</tr></table><img src="cover.png" alt="书封"></section></article>').encode()
        doc = paper.uploaded(io.BytesIO(raw), len(raw), 'html')
        anchor = next(iter(doc['labels']))
        self.assertEqual(doc['labels'][anchor], '序言')
        self.assertIn('id="'+anchor+'"', doc['markup'])
        for expected in ('<article>', '<blockquote>', '<br>', '<table>', 'colspan="2"', '书封'):
            self.assertIn(expected, doc['markup'])
        self.assertNotIn('src=', doc['markup'])
        self.assertNotIn('<aside', doc['markup'])

    def test_open_file_uses_no_index_and_does_not_retain_uploaded_file(self):
        raw = '# 研究日志\n\n## 引言\n\n> 摘录\n\n1. 甲\n2. 乙'.encode()
        before = self.v.status()['stats']['files']
        with tempfile.TemporaryDirectory() as folder:
            from unittest.mock import patch
            with patch('tempfile.tempdir', folder):
                value = paper.uploaded(io.BytesIO(raw),len(raw),'md')
                with self.assertRaises(ValueError):
                    paper.uploaded(io.BytesIO(raw),len(raw)+1,'md')
            self.assertEqual(list(Path(folder).iterdir()), [])
        self.assertIn('<h2>引言</h2>', value['markup'])
        self.assertIn('<blockquote>摘录</blockquote>', value['markup'])
        self.assertIn('<ol><li>甲</li><li>乙</li></ol>', value['markup'])
        self.assertEqual(before, self.v.status()['stats']['files'])

    def test_word_reader_uses_semantic_paragraphs_and_tables(self):
        dest = self.root/'sample.docx'
        with zipfile.ZipFile(dest, 'w') as book:
            book.writestr('word/document.xml', '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
            <w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>札记</w:t></w:r></w:p>
            <w:p><w:pPr><w:pStyle w:val="custom"/></w:pPr><w:r><w:t>开篇</w:t></w:r></w:p>
            <w:p><w:r><w:t>第一行</w:t><w:br/><w:t>下一行</w:t></w:r></w:p>
            <w:tbl><w:tr><w:tc><w:p><w:r><w:t>他山之石</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>''')
            book.writestr('word/styles.xml', '''<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:style w:styleId="custom"><w:name w:val="Heading 1"/></w:style></w:styles>''')
        body = paper.read_file(dest,'docx')['markup']
        for expected in ('<h1>札记</h1>', '<h2>开篇</h2>', '第一行\n下一行', '<td>他山之石</td>'):
            self.assertIn(expected, body)

    def test_pdf_presentation_workbook_and_csv(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'vendor'))
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
        writer = PdfWriter()
        font = DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        for label in (b'Page One', b'Page Two'):
            page = writer.add_blank_page(300, 400)
            page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
            content = DecodedStreamObject()
            content.set_data(b'BT /F1 14 Tf 30 350 Td (' + label + b') Tj ET')
            page[NameObject('/Contents')] = writer._add_object(content)
        dest = self.root/'two.pdf'
        writer.write(dest)
        pdf = paper.read_file(dest,'pdf')['markup']
        self.assertIn('<h2>第 2 页</h2>',pdf)
        self.assertIn('Page Two',pdf)
        for ext,entry,xml,heading in (
            ('pptx','ppt/slides/slide1.xml','<slide><p><t>主题</t></p></slide>','第 1 张幻灯片'),
            ('xlsx','xl/worksheets/sheet1.xml','<sheet><row><c><v>主题</v></c></row></sheet>','工作表 1')):
            path = self.root/('sample.'+ext)
            with zipfile.ZipFile(path,'w') as z:
                z.writestr(entry, xml)
            body = paper.read_file(path,ext)['markup']
            self.assertIn('主题',body)
            self.assertIn('<h2>'+heading+'</h2>',body)
        raw = '书名,关键词\n札记,"甲,乙"'.encode()
        self.assertIn('<td>甲,乙</td>',paper.uploaded(io.BytesIO(raw),len(raw),'csv')['markup'])

    def test_versioned_location_offline_body_and_per_library_preferences(self):
        source = self.root/'docs'
        source.mkdir()
        doc = source/'研究.html'
        doc.write_text('<article><h1>文稿</h1><p>第一版</p></article>')
        sid = self.v.add_source(source, 'in-place')
        fid = self.v.ingest(doc,sid,'in-place')
        first = paper.indexed(self.v,fid)
        mark = {'section':-1,'within':.3,'ratio':.3}
        self.assertEqual(paper.bookmark(self.v,first['key'],mark)['mark'],mark)
        paper.appearance(self.v,{'theme':'sepia','size':'large'})
        self.assertEqual(paper.appearance(self.v),{'theme':'sepia','size':'large'})
        with self.assertRaises(ValueError):
            paper.appearance(self.v,{'theme':'invalid','size':'large'})
        doc.write_text('<p>第二版</p>')
        new = paper.indexed(self.v,fid)
        self.assertNotEqual(first['key'],new['key'])
        self.assertIsNone(paper.bookmark(self.v,new['key'])['mark'])
        doc.unlink()
        fallback = paper.indexed(self.v,fid)
        self.assertIn('原件离线',fallback['notice'])
        self.assertIn('第一版',fallback['markup'])

    def test_http_reader_session_and_persisted_theme_across_pages(self):
        server = Server(('127.0.0.1',0), self.v)
        th = threading.Thread(target=server.serve_forever,daemon=True)
        th.start()
        def request(method,path,data=None,content='application/json',token=None):
            headers={'Content-Type':content}
            if token: headers['X-Vault-Token']=token
            conn=http.client.HTTPConnection(*server.server_address,timeout=10)
            try:
                conn.request(method,path,data,headers)
                response=conn.getresponse()
                return response.status,response.read()
            finally: conn.close()
        try:
            path='/api/reader/file?format=txt'
            self.assertEqual(request('POST',path,b'text','application/octet-stream')[0],403)
            code,body=request('POST',path,b'plain text','application/octet-stream',server.token)
            self.assertEqual(code,200)
            self.assertIn('plain text',json.loads(body)['markup'])
            self.assertEqual(request('POST','/api/reader/appearance',b'{"theme":"dark","size":"large"}',token=server.token)[0],200)
            for page in ('/', '/integration.html'):
                self.assertIn(b'data-paper-theme="dark" data-paper-size="large"',request('GET',page)[1])
            for asset in ('reader.js','paper.css','appearance.js'):
                self.assertEqual(request('GET','/'+asset)[0],200)
            self.assertEqual(self.v.status()['stats']['files'],0)
        finally:
            server.shutdown(); th.join(); server.server_close()
