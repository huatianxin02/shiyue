"""Synthetic integration fixture. Called from the native VaultCore round-trip test."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import zipfile

sys.path.insert(0,os.environ.get("ORIGINAL_TEST_RUNTIME",str(Path(__file__).resolve().parents[1])))
from vault import Vault
from knowledge_mcp import Knowledge
from original_lock import checksum, describe

def create_office(directory):
    types='<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    rels='http://schemas.openxmlformats.org/package/2006/relationships'
    office='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    word='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    sheet='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    slide='http://schemas.openxmlformats.org/presentationml/2006/main'
    draw='http://schemas.openxmlformats.org/drawingml/2006/main'
    def save(ext,main,typ,parts):
        with zipfile.ZipFile(directory/('样本.'+ext),'w',zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('[Content_Types].xml',types+f'<Override PartName="/{main}" ContentType="application/vnd.openxmlformats-officedocument.{typ}"/></Types>')
            archive.writestr('_rels/.rels',f'<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{office}/officeDocument" Target="{main}"/></Relationships>')
            for k,v in parts.items(): archive.writestr(k,v)
    save('docx','word/document.xml','wordprocessingml.document.main+xml',{'word/document.xml':f'<w:document xmlns:w="{word}"><w:body><w:p><w:r><w:t>保密合同的正文</w:t></w:r></w:p></w:body></w:document>'})
    save('xlsx','xl/workbook.xml','spreadsheetml.sheet.main+xml',{'xl/workbook.xml':f'<workbook xmlns="{sheet}" xmlns:r="{office}"><sheets><sheet name="预算" sheetId="1" r:id="rId1"/></sheets></workbook>','xl/_rels/workbook.xml.rels':f'<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{office}/worksheet" Target="worksheets/sheet2.xml"/></Relationships>','xl/sharedStrings.xml':f'<sst xmlns="{sheet}"><si><t>机密单元格</t></si></sst>','xl/worksheets/sheet2.xml':f'<worksheet xmlns="{sheet}"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>42</v></c></row></sheetData></worksheet>'})
    save('pptx','ppt/presentation.xml','presentationml.presentation.main+xml',{'ppt/presentation.xml':f'<p:presentation xmlns:p="{slide}" xmlns:r="{office}"><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>','ppt/_rels/presentation.xml.rels':f'<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{office}/slide" Target="slides/slide3.xml"/></Relationships>','ppt/slides/slide3.xml':f'<p:sld xmlns:p="{slide}" xmlns:a="{draw}"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>演示正文可见</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>'})

def main():
    action=sys.argv[1]
    base=Path(sys.argv[2]).resolve()
    directory=base/'原件'; root=base/'library'; info=base/'fixture.json'
    if action=='setup':
        directory.mkdir()
        create_office(directory)
        html=directory/'议事记录.html'
        html.write_text('<!doctype html><html><body><p>OldQuillCobalt</p></body></html>')
        v=Vault(root,start_worker=False)
        sid=v.add_source(directory)
        first=v.ingest(html,sid,'managed')
        old=checksum(html)
        with v.db() as db: fingerprint=db.execute('SELECT fingerprint FROM extractions WHERE object_sha=?',(old,)).fetchone()[0]
        assert 'OldQuillCobalt' in json.dumps(Knowledge(root).read(first,expected_sha=old,expected_extract=fingerprint))
        html.write_text('<!doctype html><html><head><title>样本</title></head><body><h1>议事记录</h1><p>BlueQuillMarker 正文可见</p><script>HiddenScriptMarker</script></body></html>')
        assert v.ingest(html,sid,'managed')==first
        v.note(first,'AmberNoteMarker')
        c=v.create_collection('本地项目')['id']; ids=[]; hashes=[]
        for path in [html]+[directory/('样本.'+ext) for ext in ('docx','xlsx','pptx')]:
            ids.append(v.ingest(path,sid,'managed'));hashes.append(checksum(path))
        from test_epub import make_book
        from reading_desk import desk, save
        path=directory/'读本.epub'
        make_book(path)
        book_id=v.ingest(path,sid,'managed')
        ids.append(book_id);hashes.append(checksum(path))
        context=desk(v,book_id,hashes[-1])
        save(v, dict(context,section=0,evidence=[{'at':2,'quote':'云中山水'}],body='JadeReadingMarker',shared=True))
        other=directory/'公开.txt';other.write_text('PublicQuartzMarker')
        fid=v.ingest(other,sid,'managed')
        v.assign_collection(c,ids)
        info.write_text(json.dumps(dict(ids=ids,other=fid,folder=c,hashes=hashes,history=old,fingerprint=fingerprint,source=sid)))
        v.close()
    elif action in ('locked','restored'):
        v=Vault(root,start_worker=False); knowledge=Knowledge(root); x=json.loads(info.read_text())
        files=v.list_files(collection=x['folder'])['files']
        assert sorted(f['id'] for f in files)==sorted(x['ids'])
        assert x['other'] in [r['id'] for r in knowledge.recent()['results']]
        first=x['ids'][0]
        if action=='locked':
            for f in files:
                assert f['private_locked'] and not f['excerpt'] and v.detail(f['id'])['chunks']==[]
                assert Path(f['origin_path']).read_bytes()[:8]==b'DVLT0001'
                assert not (root/'objects'/f['sha'][:2]/f['sha']).exists()
                assert v.ingest(f['origin_path'],x['source'],'managed')==f['id']
                try: v.file_row(f['id'])
                except PermissionError: pass
                else: raise AssertionError('unlocked file_row')
            for historic in (None,x['history']):
                try: knowledge.read(first,expected_sha=historic,expected_extract=x['fingerprint'] if historic else None)
                except (ValueError,PermissionError): pass
                else: raise AssertionError('read accessible')
            assert knowledge.reading_notes('JadeReadingMarker')['results']==[]
            for word in ('BlueQuillMarker','OldQuillCobalt','AmberNoteMarker','JadeReadingMarker'):
                assert not v.list_files(q=word)['files']
                needle=word.encode()
                for p in [root/'library.sqlite3',root/'library.sqlite3-wal']:
                    assert not p.is_file() or needle not in p.read_bytes(),(word,p)
            assert not set(x['ids']).intersection(r['id'] for r in knowledge.recent()['results'])
        else:
            for f in files:
                assert not f['private_locked'] and checksum(f['origin_path'])==f['sha']==x['hashes'][x['ids'].index(f['id'])]
                assert checksum(root/'objects'/f['sha'][:2]/f['sha'])==f['sha']
            assert knowledge.reading_notes('JadeReadingMarker')['results'][0]['evidence'][0]['quote']=='云中山水'
            assert v.note(first)['body']=='AmberNoteMarker' and v.list_files(q='BlueQuillMarker')['total']==1
            assert 'OldQuillCobalt' in json.dumps(knowledge.read(first,expected_sha=x['history'],expected_extract=x['fingerprint']))
            assert checksum(root/'objects'/x['history'][:2]/x['history'])==x['history']
        v.close()
    else: raise ValueError(action)
if __name__=='__main__': main()

