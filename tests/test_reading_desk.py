import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_epub import make_book
from knowledge_mcp import Knowledge, serve
from local_summary import Summaries
import reading_desk as desk
import paper_reader
from vault import Vault, digest


class DeskTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root/'山水.EPUB'
        make_book(self.path)
        self.v = Vault(self.root/'library',start_worker=False)
        self.addCleanup(self.v.close)
        self.sid = self.v.add_source(self.path,'in-place','file')
        self.fid = self.v.ingest(self.path,self.sid,'in-place')
        self.key = desk.desk(self.v,self.fid,digest(self.path))
        self.data = dict(self.key,section=0,body='读山水笔记',evidence=[{'quote':'云中山水','at':2}])
        self.k = Knowledge(self.v.root)

    def test_private_shared_revoked_and_stale_writes(self):
        note = desk.save(self.v,self.data)
        self.assertEqual(self.k.reading_notes('读山水')['results'],[])
        edit = dict(self.data,note_id=note['id'],expected=note['updated_at'],shared=True)
        latest = desk.save(self.v,edit)
        with self.assertRaises(ValueError):
            desk.save(self.v,dict(edit,remove=True))
        cid = self.v.create_collection('研究')['id']
        profile = self.v.save_knowledge_profile('限定书架',collection_ids=[cid])['id']
        limited = Knowledge(self.v.root,profile)
        self.assertFalse(limited.reading_notes()['results'])
        self.v.assign_collection(cid,[self.fid])
        self.assertEqual(limited.reading_notes('读山水',file_id=self.fid)['results'][0]['id'],note['id'])
        self.v.save_knowledge_profile('限定书架',collection_ids=[cid],id=profile,enabled=False)
        with self.assertRaises(ValueError): limited.reading_notes('读山水')
        records = self.k.reading_notes('云中山水')['results']
        self.assertEqual(len(records),1)
        ref = records[0]['evidence'][0]['refs'][0]
        self.assertIn('云中山水',self.k.passage(self.fid,ref['passage_id'],0)['passages'][0]['text'])
        desk.save(self.v,dict(edit,expected=latest['updated_at'],remove=True))
        self.assertFalse(self.k.reading_notes()['results'])

    def test_fake_quotes_wrong_section_and_changed_file(self):
        for args in (dict(section=1),dict(extraction='a'*64),dict(evidence=[{'quote':'伪造','at':2}]),
                     dict(evidence=[{'quote':'云中山水','at':0}]),dict(shared='false')):
            with self.assertRaises(ValueError):desk.save(self.v,dict(self.data,**args))
        desk.save(self.v,dict(self.data,shared=True))
        make_book(self.path,'2')
        self.assertEqual(self.v.ingest(self.path,self.sid,'in-place'),self.fid)
        self.assertFalse(self.k.reading_notes()['results'])
        with self.assertRaises(ValueError):desk.save(self.v,self.data)
        current = desk.desk(self.v,self.fid,digest(self.path))
        self.assertNotEqual(current['extraction'],current['notes'][0]['extraction_id'])
        self.assertEqual(current['notes'][0]['evidence'][0]['quote'],'云中山水')

    def test_shelf_mark_offline_trash_restore_and_backup(self):
        book=paper_reader.indexed(self.v,self.fid)
        self.assertEqual(self.key['id'],desk.desk(self.v,'',book['sha'])['id'])
        paper_reader.bookmark(self.v,book['key'],{'section':1,'ratio':.6,'within':.2,'edition':self.key['edition']})
        desk.save(self.v,dict(self.data,shared=True))
        self.path.unlink()
        self.assertTrue(desk.cover(self.v,self.fid)['offline'])
        self.assertEqual(paper_reader.indexed(self.v,self.fid)['sha'],book['sha'])
        bid=self.v.trash_files([self.fid])['trash_id']
        self.assertFalse(self.k.reading_notes()['results'])
        self.assertFalse(desk.shelf(self.v)['books'])
        self.v.restore_trash(bid)
        row=desk.shelf(self.v)['books'][0]
        self.assertEqual((row['notes'],row['mark']['section']),(1,1))
        path=self.v.job_backup('fixture',{})['path']
        restored=Path(self.v.restore_backup(path)['path'])
        self.assertEqual(Knowledge(restored).reading_notes()['results'][0]['body'],'读山水笔记')

    def test_summary_rebuilds_citations_and_rejects_untrusted_locations(self):
        worker=Summaries(self.v)
        args=dict(self.data,model='mock',token='test-request')
        with patch('local_summary.models',return_value=[{'key':'mock'}]):
            with patch('local_summary.generate',return_value='[{"n":100,"text":"编造的段落"}]'):
                with self.assertRaises(ValueError):worker.run(args)
            with patch('local_summary.generate',return_value='[{"n":1,"text":"云中山水","quote":"伪造的引文"}]'):
                draft=worker.run(args)
        self.assertIn('云中山水',draft['evidence'][0]['quote'])
        self.assertNotIn('伪造',str(draft))
        self.assertFalse(desk.desk(self.v,self.fid,self.key['sha'])['notes'])
        draft['evidence'][0]['refs']=[{'passage_id':'forged'}]
        saved=desk.save(self.v,{**args,**draft,'kind':'summary','shared':True})
        self.assertNotIn('forged',str(saved))
        proof=saved['evidence'][0]['refs']
        updated=desk.save(self.v,{**args,'note_id':saved['id'],'expected':saved['updated_at'],'points':['复核后的概括'],'shared':True})
        self.assertEqual(updated['evidence'][0]['refs'],proof)
        self.assertTrue(self.k.reading_notes('复核后')['results'])
        self.assertTrue(worker.run(dict(args,model='extract'))['evidence'])

    def test_scoped_stdio_and_offline_identity(self):
        desk.save(self.v,dict(self.data,shared=True))
        raw = [{'jsonrpc':'2.0','id':1,'method':'initialize'},
               {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'search_reading_notes','arguments':{'query':'读山水'}}}]
        out=io.StringIO()
        serve(self.v.root,io.StringIO('\n'.join(map(json.dumps,raw))),out)
        result=json.loads(out.getvalue().splitlines()[-1])['result']
        self.assertFalse(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text'])['results'][0]['file_id'],self.fid)
        self.assertNotIn(str(self.root),str(result))

    def test_repeated_phrase_after_astral_character_and_cross_chunk(self):
        text='🌙 云中山水\n'+'河'*1790+'云中山水'
        with self.v.db() as db:
            chunks=[{'text':text[:1798],'section':0,'label':'正文','offset':0},
                    {'text':text[1798:],'section':0,'label':'正文','offset':1798}]
            db.execute('UPDATE objects SET chunks_json=?',(json.dumps(chunks,ensure_ascii=False),))
            self.v._index(db,self.fid)
        new=desk.desk(self.v,self.fid,digest(self.path))
        entry=desk.save(self.v,dict(new,section=0,evidence=[{'quote':'云中山水','at':1795}]))
        self.assertEqual(len(entry['evidence'][0]['refs']),2)



    def test_repair_only_archives_fully_redundant_compound_ids(self):
        cid = self.v.create_collection('导入')['id']
        other = self.root/'另一本.txt'
        other.write_text('书目')
        sid = self.v.add_source(other,'in-place','file')
        fid = self.v.ingest(other,sid,'in-place')
        combined = self.fid+' '+fid
        self.v.assign_collection(cid,[self.fid])
        # Simulate a 1.10.8 library modified by a client without FK checks.
        db=sqlite3.connect(self.v.dbpath)
        try:
            db.execute('DROP TRIGGER valid_collection_link_INSERT')
            db.execute('INSERT INTO collection_files VALUES(?,?,?)',(cid,combined,'old'))
            db.commit()
            self.v.init_collections()
            self.assertEqual(len(db.execute('PRAGMA foreign_key_check').fetchall()),1)
            self.v.assign_collection(cid,[fid])
            self.v.init_collections()
            self.v.init_collections()
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            self.assertEqual(db.execute('SELECT file_id FROM collection_link_recovery').fetchall(),[(combined,)])
            self.assertEqual({r[0] for r in db.execute('SELECT file_id FROM collection_files')},{self.fid,fid})
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO collection_files VALUES(?,?,?)',(cid,combined,'again'))
        finally:db.close()

    def test_shared_notes_supports_multi_keyword_space_query(self):
        desk.save(self.v,dict(self.data,body='刘备关羽张飞在桃园结义',shared=True))
        self.assertEqual(len(self.k.reading_notes('刘备 桃园')['results']),1)
        self.assertEqual(len(self.k.reading_notes('山水 结义')['results']),1)
        self.assertEqual(len(self.k.reading_notes('刘备 曹操')['results']),0)

    def test_offline_bookmark_does_not_regress_online_shelf_progress(self):
        online=paper_reader.indexed(self.v,self.fid)
        paper_reader.bookmark(self.v,online['key'],{'section':11,'ratio':.5,'within':.3,'edition':self.key['edition']})
        self.path.unlink()
        offline=paper_reader.indexed(self.v,self.fid)
        paper_reader.bookmark(self.v,offline['key'],{'section':0,'ratio':.1,'within':.0,'edition':self.key['edition']})
        self.assertEqual(desk.shelf(self.v)['books'][0]['mark']['section'],11)
        paper_reader.bookmark(self.v,offline['key'],{'section':15,'ratio':.7,'within':.2,'edition':self.key['edition']})
        self.assertEqual(desk.shelf(self.v)['books'][0]['mark']['section'],15)

    def test_cover_cache_hits_invalidates_on_change_and_redacts_on_lock(self):
        import original_lock
        first=desk.cover(self.v,self.fid)
        self.assertEqual(first['sections'],2)
        with patch('reading_desk.extract',side_effect=AssertionError('should use cache')):
            second=desk.cover(self.v,self.fid)
        self.assertEqual((second['title'],second['sections']),(first['title'],first['sections']))
        # Changed original bypasses cache and warns instead of returning stale metadata.
        make_book(self.path,'modified')
        changed=desk.cover(self.v,self.fid)
        self.assertIn('原件有变化',changed.get('notice',''))
        # Offline book still marks offline=True while serving cached cover metadata.
        self.path.unlink()
        off=desk.cover(self.v,self.fid)
        self.assertTrue(off['offline'])
        self.assertEqual(off['sections'],2)
        # Locking redacts cached cover rows so locked book metadata is not left in plaintext.
        with self.v.db() as c:
            original_lock.redact(self.v.root,c,{'ids':[self.fid],'objects':[],'tables':{'media':[]}})
            self.assertEqual(c.execute('SELECT count(*) FROM epub_covers').fetchone()[0],0)

    def test_summary_points_prefers_final_json_array_and_cli_fallback(self):
        import local_summary
        class StubCh:
            def point(self,part,heading,quote):
                return {'at':part['offset'],'point':heading,'quote':quote}
        parts=[{'offset':0,'text':'刘备关羽张飞在桃园结义，发誓同生死。'},
               {'offset':30,'text':'黄巾军起义，幽州太守刘焉发榜招兵。'}]
        raw='格式示例：[{"n":2,"text":"两人同心协力为乡亲解围"}]\n最终结果：[{"n":1,"text":"刘备关羽张飞桃园结义"}]'
        res=local_summary.points(StubCh(),parts,raw)
        self.assertEqual(len(res),1)
        self.assertEqual(res[0]['at'],0)
        self.assertEqual(res[0]['point'],'刘备关羽张飞桃园结义')
        fake_bin=self.root/'fake-lms'; fake_bin.write_text('#!/bin/sh\n'); fake_bin.chmod(0o755)
        with patch.object(local_summary,'CLI',self.root/'missing-lms'), \
             patch('pathlib.Path.home',return_value=self.root/'empty-home'), \
             patch('shutil.which',return_value=str(fake_bin)):
            self.assertEqual(local_summary.cli_path(),fake_bin)
