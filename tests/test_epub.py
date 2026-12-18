import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import paper_reader
from document_extract import extract
from knowledge_mcp import Knowledge
from vault import Vault, digest


def make_book(path, version='3', encrypted=False, missing=False):
    ncx = '<ncx><navMap><navPoint><navLabel><text>上卷</text></navLabel><content src="t/%E7%94%B2.xhtml"/></navPoint></navMap></ncx>'
    nav = '''<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body>
    <nav epub:type="landmarks"><a href="t/b.xhtml">忽略地标</a></nav>
    <nav epub:type="toc"><ol><li><a href="t/甲.xhtml#first">上卷</a>
    <ol><li><a href="t/甲.xhtml#two"><span>另一节</span></a></li></ol></li></ol></nav></body></html>'''
    with zipfile.ZipFile(path,'w') as archive:
        archive.writestr('mimetype','application/epub+zip')
        archive.writestr('META-INF/container.xml','<container><rootfiles><rootfile full-path="OPS/p.opf"/></rootfiles></container>')
        if encrypted:
            archive.writestr('META-INF/encryption.xml','<encryption><CipherReference URI="OPS/t/甲.xhtml"/></encryption>')
        archive.writestr('OPS/p.opf',f'''<package version="{version}.0"><manifest>
          <item id="b" href="t/b.xhtml" media-type="application/xhtml+xml"/>
          <item id="a" href="t/%E7%94%B2.xhtml" media-type="application/xhtml+xml"/>
          <item id="nav" href="nav.xhtml" properties="nav" media-type="application/xhtml+xml"/>
          <item id="ncx" href="menu.ncx" media-type="application/x-dtbncx+xml"/>
          </manifest><spine toc="ncx"><itemref idref="a"/><itemref idref="b"/></spine></package>''')
        archive.writestr('OPS/menu.ncx',ncx)
        if version=='3':
            archive.writestr('OPS/nav.xhtml',nav)
        if not missing:
            archive.writestr('OPS/t/b.xhtml','<html><head><title>下卷</title></head><body><aside id="foot">第二章注释</aside></body></html>')
        archive.writestr('OPS/t/甲.xhtml','''<html><body><h1 id="first">题记</h1><p>云中山水<a href="b.xhtml#foot"><sup>注</sup></a></p>
          <p id="two">河畔与庭院</p><script>忽略脚本</script><div hidden>不应出现</div>
          <img src="https://example.invalid/pic" alt="缺图" onerror="主动事件"><a href="../../other.xhtml">外部</a></body></html>''')


class EpubTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.docs = self.root/'docs'
        self.docs.mkdir()
        self.path = self.docs/'山水.EPUB'
        make_book(self.path)

    def test_reading_order_anchors_inert_content_and_upload(self):
        data = self.path.read_bytes()
        doc = paper_reader.uploaded(io.BytesIO(data),len(data),'epub')
        self.assertEqual(doc['key'],paper_reader.read_file(self.path,'epub')['key'])
        first, second = doc['pages']
        self.assertEqual([label for key,label in first['toc']],['上卷','另一节'])
        self.assertEqual(second['title'],'下卷')
        for key,label in first['toc']:
            self.assertIn(f'id="{key}"', first['markup'])
        link = first['markup'].split('href="#')[1].split('"')[0]
        self.assertIn(f'id="{link}"',second['markup'])
        self.assertIn('第二章注释',second['markup'])
        for term in ('忽略脚本','不应出现','example.invalid','主动事件','other.xhtml','忽略地标'):
            self.assertNotIn(term,json.dumps(doc,ensure_ascii=False))

    def test_epub2_ncx_legacy_upgrade_keeps_identity_and_offline_body(self):
        make_book(self.path,'2')
        library = self.root/'library'
        vault = Vault(library,start_worker=False)
        self.addCleanup(vault.close)
        sid = vault.add_source(self.docs,'in-place')
        with patch('vault.extraction_version',return_value=2), patch('vault.extract',return_value=([], '旧版仅登记原件')):
            fid = vault.ingest(self.path,sid,'in-place')
        other = self.docs/'unchanged.html'
        other.write_text('<p>保留其他文稿</p>')
        vault.ingest(other,sid,'in-place')
        cid = vault.create_collection('读书')['id']
        vault.assign_collection(cid,[fid])
        vault.edit(fid,['已整理'],True)
        before = digest(self.path)
        vault.close()
        new = Vault(library,start_worker=False)
        self.addCleanup(new.close)
        with new.db() as db:
            row = db.execute("SELECT id FROM jobs WHERE kind='refresh' AND state='queued'").fetchone()
        self.assertIsNotNone(row)
        result = new.job_refresh(row[0],{})
        self.assertEqual(result['updated'],1,result)
        detail = new.detail(fid)
        self.assertEqual(detail['sha'],before)
        self.assertEqual(digest(self.path),before)
        self.assertEqual(detail['collections'][0]['id'],cid)
        self.assertEqual(detail['tags'],['已整理'])
        self.assertTrue(detail['starred'])
        self.assertEqual([part['label'] for part in detail['chunks']],['上卷','下卷'])
        hit=Knowledge(library,None).search('云中山水',collection_ids=[cid])['results'][0]
        self.assertEqual(hit['label'],'上卷')
        self.assertIn('云中山水',hit['snippet'])
        self.assertEqual(new.job_refresh(row[0],{})['updated'],0)
        self.path.unlink()
        offline=paper_reader.indexed(new,fid)
        self.assertIn('原件离线',offline['notice'])
        self.assertIn('第二章注释',offline['pages'][1]['markup'])

    def test_encryption_missing_spine_and_corrupt_archive(self):
        for flags,reason in (({'encrypted':True},'加密'),({'missing':True},'缺少正文')):
            make_book(self.path,**flags)
            chunks, warning=extract(self.path,self.path.name)
            self.assertFalse(chunks)
            self.assertIn(reason,warning)
            with self.assertRaisesRegex(ValueError,reason):
                paper_reader.read_file(self.path,'epub')
        self.path.write_bytes(b'not an EPUB')
        with self.assertRaisesRegex(ValueError,'EPUB'):
            paper_reader.read_file(self.path,'epub')

    def test_upgrade_can_search_before_unrelated_source_reconciliation_finishes(self):
        library = self.root/'startup'
        vault = Vault(library,start_worker=False)
        sid = vault.add_source(self.docs,'in-place')
        with patch('vault.extraction_version',return_value=2), patch('vault.extract',return_value=([], '仅登记')):
            fid = vault.ingest(self.path,sid,'in-place')
        vault.close()
        scanning, release = threading.Event(), threading.Event()
        def slow_scan():
            scanning.set()
            release.wait(15)
        with patch.object(Vault,'watch_tick',side_effect=slow_scan):
            new = Vault(library)
            try:
                self.assertTrue(scanning.wait(10))
                hits = Knowledge(library,None).search('云中山水')['results']
                self.assertIn(fid,[hit['id'] for hit in hits])
            finally:
                release.set()
                new.close()

    def test_automatic_refresh_defers_offline_until_reconnected(self):
        library = self.root/'offline'
        vault = Vault(library,start_worker=False)
        sid = vault.add_source(self.docs,'in-place')
        with patch('vault.extraction_version',return_value=2), patch('vault.extract',return_value=([], '仅登记')):
            fid = vault.ingest(self.path,sid,'in-place')
        vault.close()
        source = self.path.read_bytes()
        self.path.unlink()
        new = Vault(library,start_worker=False)
        self.addCleanup(new.close)
        with new.db() as db:
            job = dict(db.execute("SELECT * FROM jobs WHERE kind='refresh' AND state='queued'").fetchone())
        new.run_job(job)
        with new.db() as db:
            status, result = db.execute('SELECT state,result FROM jobs WHERE id=?',(job['id'],)).fetchone()
        self.assertEqual(status,'done')
        self.assertEqual(json.loads(result)['deferred_offline'],1)
        self.assertEqual(new.job_refresh('manual',{'force':True})['failure_count'],1)
        self.path.write_bytes(source)
        self.assertEqual(new.job_refresh('next',{'automatic':True})['updated'],1)
        self.assertIn('云中山水',new.detail(fid)['chunks'][0]['text'])

    def test_evidence_prefers_real_chapter_title_over_repeated_label(self):
        vault = Vault(self.root/'evidence',start_worker=False)
        self.addCleanup(vault.close)
        sid = vault.add_source(self.docs,'in-place')
        passages = [{'label':'山水长卷', 'text':'山水长卷\n'+'原文'*320,'offset':0,'section':0},
                    {'label':'山水长卷', 'text':'最后一行','offset':645,'section':0}]
        with patch('vault.extract',return_value=(passages,'')):
            fid=vault.ingest(self.path,sid,'in-place')
        library=Knowledge(vault.root,None)
        hit=library.search('山水长卷')['results'][0]
        self.assertIn('山水长卷',hit['snippet'])
        self.assertIn('山水长卷',library.passage(fid,hit['passage_id'],0)['passages'][0]['text'])
