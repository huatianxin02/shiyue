/* The shelf and the reader share the existing library and its permissions. */
(() => {
  'use strict';
  const grid=$('#shelf-grid'), shelfFilter=$('#shelf-search'), order=$('#shelf-order');
  const reader=$('#paper-reader'), article=$('#paper-body'), panel=$('#notebook');
  const picker=$('#pick-quote'), content=$('#study-content');
  let generation=0, books=[], book=null, section=-1, chapter=null, jump=null;
  let picked=null, draft=null, job=null, mode='', modelCache=null;
  const trim=s=>s.replace(/\s/g,'');
  const shortName=b=>(b.title||b.name.replace(/\.epub$/i,'')).replace(/（[^）]{22,}）$/,'');
  const percent=m=>!m?'未读':m.ratio>=.999?'已读完':Math.max(1,Math.floor(m.ratio*100))+'%';
  function clearShelf(){
    generation++;books=[];grid.replaceChildren();$('#shelf-status').textContent='';
  }
  function card(b){
    const name=shortName(b);
    const heading=b.mark?'继续阅读':'开始阅读';
    const cover=b.cover ? '<img alt="" src="'+esc(b.cover)+'">' : '<span class="cloth-title">'+esc(name.slice(0,18))+'</span>';
    const node=document.createElement('article');
    node.className='shelf-book';
    node.innerHTML='<button class="shelf-read" aria-label="'+heading+' '+esc(name)+'">'+
       '<span class="shelf-cover">'+cover+'</span><strong title="'+esc(b.title||b.name)+'">'+esc(name)+'</strong>'+
       '<span class="shelf-author">'+esc(b.author||'EPUB')+'</span></button>'+
       '<div class="shelf-progress"><progress max="1" value="'+Number(b.mark?.ratio||0)+'"></progress><span>'+percent(b.mark)+'</span></div>'+
       '<div class="shelf-links"><button class="shelf-resume">'+heading+'</button><button class="shelf-detail">详情</button></div>'+
       (b.notes?'<button class="shelf-notes">'+Number(b.notes)+' 条笔记 ›</button>':'')+
       (b.offline||b.notice?'<small>'+esc(b.notice||'原件离线 · 索引文字')+'</small>':'');
    const read=async notes=>{
      await window.PaperReader.openIndexed(b.id,b.name);
      if(notes&&book?.id===b.id)showNotes();
    };
    node.querySelector('.shelf-read').onclick=node.querySelector('.shelf-resume').onclick=()=>read(false);
    if (b.notes)node.querySelector('.shelf-notes').onclick=()=>read(true);
    node.querySelector('.shelf-detail').onclick=()=>action(()=>openDetail(b.id));
    return node;
  }
  function drawShelf(){
    const text=shelfFilter.value.toLowerCase().trim();
    const list=books.filter(b=>[b.name,b.title,b.author].join(' ').toLowerCase().includes(text));
    if(order.value==='recent')list.sort((a,b)=>(b.mark?.seen||'').localeCompare(a.mark?.seen||'')||Number(!!b.mark)-Number(!!a.mark));
    if(order.value==='title')list.sort((a,b)=>shortName(a).localeCompare(shortName(b),'zh-CN'));
    if(order.value==='notes')list.sort((a,b)=>b.notes-a.notes);
    grid.replaceChildren(...list.map(b=>b.card||(b.card=card(b))));
    const one=list.length===1&&!text;
    grid.classList.toggle('one-volume',one);
    if(one){
      const b=list[0], lead=document.createElement('div');
      lead.className='shelf-intro';
      lead.innerHTML='<p class="shelf-kicker">'+(b.mark?'接着上次读':'从这里开始')+'</p><h2>'+esc(shortName(b))+'</h2>'+
        '<p>'+[esc(b.author),b.sections?Number(b.sections)+' 节':'','EPUB'].filter(Boolean).join('　·　')+'</p>'+
        '<p class="shelf-where">'+(b.mark?'上次读到第 '+(b.mark.section+1)+' 节　·　'+percent(b.mark):'从封面开始，或在目录中选择章节。')+'</p>'+
        '<div><button class="primary">'+(b.mark?'继续阅读':'开始阅读')+'</button><button class="secondary">书籍详情</button></div>';
      lead.querySelector('.primary').onclick=b.card.querySelector('.shelf-read').onclick;
      lead.querySelector('.secondary').onclick=b.card.querySelector('.shelf-detail').onclick;
      grid.append(lead);
    }
    $('#shelf-status').textContent=!books.length?'点击「添加资料」选择 EPUB，或把电子书拖进拾页。':!list.length?'未找到这本书。':'';
    $('#page-subtitle').textContent=books.length+' 本 EPUB　·　'+books.reduce((s,b)=>s+b.notes,0)+' 条读书笔记';
  }
  async function loadShelf(){
    const round=++generation;
    const data=await api('/reader/books');
    if(round!==generation||state.view!=='shelf')return;
    books=data.books;drawShelf();
    const todo=books.slice();
    async function fill(){
      while(todo.length && generation===round){
        const b=todo.shift();
        try{
          const meta=await api('/reader/cover?id='+encodeURIComponent(b.id));
          if(round!==generation)return;
          Object.assign(b,meta);b.mark||=meta.previous;
        }catch(e){b.notice='封面暂不可用';}
        if(round!==generation)return;
        b.card=null;
        if(!todo.length||books.length<8||todo.length%8===0)drawShelf();
      }
    }
    await Promise.all([fill(),fill()]);
  }
  shelfFilter.oninput=order.onchange=drawShelf;
  function refreshShelf(){if(state.view==='shelf'&&!reader.open)action(loadShelf);}

  function reset(){
    if(job)stop();
    book=chapter=picked=draft=jump=null;section=-1;
    hidePanel();content.replaceChildren();
    picker.hidden=$('#study-actions').hidden=true;
  }
  function open(payload,turn){
    book=payload.desk||null;
    jump=turn;
    $('#study-actions').hidden=!payload.sha;
    $('#study-notes').textContent=book?.notes?.length?'笔记 '+book.notes.length:'笔记';
  }
  function context(){
    return {id:book.id,sha:book.sha,extraction:book.extraction,section};
  }
  function active(n){return book?.extraction===n.extraction_id;}
  function logical(fragment){
    for(const img of fragment.querySelectorAll('img'))img.replaceWith(img.alt||'〓');
    return trim(fragment.textContent||'');
  }
  function selection(){
    picker.hidden=true;picked=null;
    if(!book?.id||!chapter||!reader.open)return;
    const sel=window.getSelection();
    if(!sel?.rangeCount||sel.isCollapsed)return;
    const r=sel.getRangeAt(0);
    if(!article.contains(r.startContainer)||!article.contains(r.endContainer))return;
    const before=document.createRange();before.selectNodeContents(article);before.setEnd(r.startContainer,r.startOffset);
    const quote=logical(r.cloneContents());
    if(!quote)return;
    const at=Array.from(logical(before.cloneContents())).length;
    picked={at,quote};picker.hidden=false;
  }
  document.addEventListener('selectionchange',selection);
  picker.onmousedown=e=>e.preventDefault();

  // Map visible runs to the same normalized code-point offsets as the stored text.
  // Do not replace the HTML of the page; links and illustrations remain interactive.
  function paint(pin){
    for(const node of article.querySelectorAll('.ink-line'))node.replaceWith(...node.childNodes);
    const lines=book?.notes?.filter(n=>n.kind==='excerpt'&&active(n)&&n.section===section)||[];
    if(!lines.length&&!pin)return null;
    const runs=[],chars=[];
    const walker=document.createTreeWalker(article,NodeFilter.SHOW_TEXT|NodeFilter.SHOW_ELEMENT);
    while(walker.nextNode()){
      const node=walker.currentNode;
      if(node.nodeType!==3){
        if(node.tagName==='IMG')chars.push(...Array.from(trim(node.alt||'〓')));
        continue;
      }
      const start=chars.length,offsets=[];
      let i=0;
      for(const ch of node.data){
        if(!/\s/.test(ch)){chars.push(ch);offsets.push(i);}
        i+=ch.length;
      }
      if(offsets.length)runs.push({node,start,offsets});
    }
    const spans=lines.map(n=>({...n.evidence[0],id:n.id}));
    if(pin)spans.push({...pin,pin:true});
    const valid=spans.filter(s=>{
      const text=trim(s.quote);
      s.end=s.at+Array.from(text).length;
      return text&&chars.slice(s.at,s.end).join('')===text;
    });
    let target=null;
    for(const {node,start,offsets} of runs){
      const max=start+offsets.length;
      const matches=valid.filter(m=>m.at<max&&m.end>start);
      if(!matches.length)continue;
      const cuts=new Set([start,max]);
      for(const m of matches){cuts.add(Math.max(m.at,start));cuts.add(Math.min(m.end,max));}
      const limits=[...cuts].sort((a,b)=>a-b);
      const frag=document.createDocumentFragment();
      let offset=0;
      for(let i=1;i<limits.length;i++){
        const left=limits[i-1],right=limits[i];
        const last=offsets[right-start]??node.length;
        const segment=node.data.slice(offset,last);offset=last;
        const found=matches.filter(m=>m.at<=left&&m.end>=right);
        let elem=document.createTextNode(segment);
        const note=found.find(m=>m.id);
        if(note){
          const line=document.createElement('span');line.className='ink-line';line.dataset.note=note.id;
          line.append(elem);elem=line;
        }
        if(found.some(m=>m.pin)){
          const mark=document.createElement('mark');mark.append(elem);elem=mark;
          target||=mark;
        }
        frag.append(elem);
      }
      node.replaceWith(frag);
    }
    return target;
  }
  function page(data,index,pin){
    section=index;chapter=data;picker.hidden=true;picked=null;
    if(mode==='summary'&&!job&&!draft)summary();
    const target=paint(pin);
    if(pin&&!target&&pin.refs)feedback('未能在当前排版中精确定位，请对照所存引文。');
    return target;
  }
  function feedback(text,error=true){
    const out=$('#study-message');
    if(out&&!panel.hidden){out.textContent=text;out.classList.toggle('bad',error);panel.scrollTop=0;}
    else toast(text,error);
  }
  function resizePanel(open){
    const area=$('#paper-scroll'),max=area.scrollHeight-area.clientHeight;
    const ratio=max>0?area.scrollTop/max:0;
    reader.classList.toggle('with-notes',open);
    area.scrollTop=ratio*Math.max(0,area.scrollHeight-area.clientHeight);
  }
  function hidePanel(){
    panel.hidden=true;mode='';if(reader.classList.contains('with-notes'))resizePanel(false);
  }
  function frame(label,view){
    mode=view;panel.hidden=false;resizePanel(true);
    $('#study-title').textContent=label;
    content.innerHTML='<p id="study-message" role="status"></p>';
    panel.scrollTop=0;
    if(!book?.id){
      content.insertAdjacentHTML('beforeend','<p>请先在资料库用「添加资料」为这本书建立索引，再从「我的书架」打开。已有多份同版记录时，请从对应记录打开。</p>');
      return false;
    }
    return true;
  }
  function evidence(block,item,openSource){
    if(item.point&&item.point!==item.quote){
      const point=document.createElement('p');point.className='study-point';point.textContent=item.point;block.append(point);
    }
    const quote=document.createElement(openSource?'button':'p');
    quote.className='ink-quote';quote.textContent=item.quote;
    if(openSource){quote.title='回到原文';quote.onclick=openSource;}
    block.append(quote);
  }
  function locate(at,line){
    hidePanel();jump(at,line);
  }
  function showNotes(){
    if(!frame('读书笔记','notes'))return;
    const filter=document.createElement('input');
    filter.type='search';filter.placeholder='搜索摘录、批注或总结';filter.setAttribute('aria-label','搜索读书笔记');
    const list=document.createElement('div');
    content.append(filter,list);
    filter.oninput=()=>{
      list.replaceChildren();
      const keyword=filter.value.trim().toLowerCase();
      const ordered=book.notes.filter(n=>[n.label,n.body,...n.evidence.flatMap(e=>[e.point,e.quote])].join(' ').toLowerCase().includes(keyword))
        .sort((a,b)=>Number(active(b))-Number(active(a))||a.section-b.section||a.evidence[0].at-b.evidence[0].at);
      if(!ordered.length)list.textContent=keyword?'没找到匹配笔记。':'选中书中的文字即可划线或写批注，也可以保存章节总结。';
      for(const n of ordered){
        const block=document.createElement('section');block.className='study-entry';
        const current=active(n);
        block.innerHTML='<h3>'+esc(n.label)+'</h3><small>'+[current?'':'历史版本',n.kind==='summary'?(n.model==='原文摘编'?'原文摘编':'AI 总结'):'划线摘录',current&&n.shared?'已共享给获授权的 Agent':'仅自己可见'].filter(Boolean).join(' · ')+'</small>';
        for(const line of n.evidence)evidence(block,line,current?()=>locate(n.section,line):null);
        if(n.body){const body=document.createElement('p');body.className='study-comment';body.textContent=n.body;block.append(body);}
        const edit=document.createElement('button');edit.className='text-button';edit.textContent='编辑';
        edit.onclick=()=>job?busy():editor(structuredClone(n));block.append(edit);list.append(block);
      }
    };
    filter.oninput();
  }
  function syncNote(item,removed){
    book.notes=book.notes.filter(n=>n.id!==item.id);
    if(!removed)book.notes.unshift(item);
    $('#study-notes').textContent=book.notes.length?'笔记 '+book.notes.length:'笔记';
    paint();
  }
  async function write(data,button){
    const current=book;
    if(button.disabled)return;
    button.disabled=true;
    try{
      const result=await api('/reader/note',data);
      if(current!==book)return;
      syncNote(result.removed?{id:data.note_id}:result,result.removed);
      draft=null;
      if(data.quick){hidePanel();toast('划线已保存');}
      else showNotes();
    }catch(e){if(book===current)feedback(e.message);}
    finally{button.disabled=false;}
  }
  function editor(n){
    if(!frame(n.kind==='summary'?'保存章节总结':'划线与批注','edit'))return;
    const sectionNo=n.section;
    draft=n;
    const box=document.createElement('div');
    box.innerHTML='<h3>'+esc(n.label)+'</h3>';
    if(n.kind==='summary'){
      const msg=document.createElement('small');
      msg.textContent=n.model==='原文摘编'?'从本节不同位置选取的原句。':'本地模型 · '+n.model+'。概括可能有误，请对照下方原文核实。';box.append(msg);
    }
    for(const line of n.evidence){
      if(n.kind==='summary'&&n.model!=='原文摘编'){
        const field=document.createElement('textarea');field.className='draft-point';field.rows=3;field.maxLength=400;field.value=line.point;
        field.setAttribute('aria-label','编辑要点');field.oninput=()=>line.point=field.value;box.append(field);
        evidence(box,{quote:line.quote},n.id&&!active(n)?null:()=>locate(sectionNo,line));
      }else evidence(box,line,n.id&&!active(n)?null:()=>locate(sectionNo,line));
    }
    const form=document.createElement('div');
    form.innerHTML='<label>批注<textarea id="ink-body" rows="4" maxlength="8000" placeholder="记下想法（可选）"></textarea></label>'+
      '<label class="share-check"><input id="ink-shared" type="checkbox">允许有此书访问权限的 Agent 查阅这条笔记</label>'+
      '<div class="study-buttons"><button id="ink-submit" class="primary">保存笔记</button><button id="ink-discard" class="secondary">取消</button></div>';
    box.append(form);content.append(box);
    const body=$('#ink-body'),shared=$('#ink-shared');
    body.value=n.body||'';shared.checked=!!n.shared;
    if(n.id&&!active(n)){shared.checked=false;shared.disabled=true;}
    body.oninput=()=>n.body=body.value;shared.onchange=()=>n.shared=shared.checked;
    const build=()=>({...context(),section:sectionNo,kind:n.kind,body:body.value,shared:shared.checked,model:n.model,evidence:n.evidence,note_id:n.id,points:n.kind==='summary'?n.evidence.map(e=>e.point):undefined,expected:n.updated_at});
    $('#ink-submit').onclick=e=>write(build(),e.currentTarget);
    $('#ink-discard').onclick=()=>{draft=null;showNotes();};
    if(n.id){
      const remove=document.createElement('button');remove.className='text-button danger';remove.textContent='删除';
      remove.onclick=()=>{
        remove.textContent='确认删除此笔记';
        remove.onclick=()=>write({...build(),remove:true},remove);
      };
      form.querySelector('.study-buttons').append(remove);
    }
    if(n.kind!=='summary')body.focus();
    panel.scrollTop=0;
  }
  function capture(quick){
    if(!picked||!book?.id)return;
    if(draft||job)return toast('请先处理当前草稿或等待生成完成',true);
    const line=picked;
    if(Array.from(line.quote).length>2000)return toast('请选择不超过 2,000 字的原文',true);
    window.getSelection()?.removeAllRanges();picker.hidden=true;
    const n={section,label:chapter.title,kind:'excerpt',evidence:[line]};
    if(quick)write({...context(),...n,quick:true},$('#ink-save'));
    else editor(n);
  }
  $('#ink-save').onclick=()=>capture(true);
  $('#ink-write').onclick=()=>capture(false);
  article.addEventListener('click',e=>{
    const target=e.target.closest('[data-note]');
    if(!target||e.target.closest('a')||!window.getSelection()?.isCollapsed)return;
    const n=book?.notes.find(n=>n.id===target.dataset.note);
    if(n&&!draft&&!job)editor(structuredClone(n));
  });
  function stop(){
    if(!job)return;
    const token=job.token;
    job=null;api('/reader/stop',{token}).catch(()=>{});
  }
  function busy(){
    frame('正在生成','busy');
    const box=document.createElement('div');
    box.innerHTML='<h3>'+esc(job.label)+'</h3><progress aria-label="本地生成中"></progress><p>正在本机整理本节要点。可收起面板继续阅读。</p><button class="secondary">停止生成</button>';
    box.querySelector('button').onclick=()=>{stop();summary();};
    content.append(box);
  }
  async function generate(model){
    if(job)return;
    const args={...context(),model,token:crypto.randomUUID()}, current={token:args.token,label:chapter.title};
    job=current;busy();
    try{
      const data=await api('/reader/summary',args);
      if(job!==current)return;
      job=null;
      const result={kind:'summary',label:current.label,section:args.section,model:data.model,evidence:data.evidence};
      if(mode==='busy')editor(result);
      else{draft=result;toast('章节总结已生成，点「章节总结」查看');}
    }catch(e){
      if(job!==current)return;
      job=null;if(mode==='busy')await summary();
      feedback(e.message);
    }
  }
  async function summary(){
    if(draft?.kind==='summary')return editor(draft);
    if(job)return busy();
    if(!frame('章节总结','summary'))return;
    const current=book, at=section;
    const box=document.createElement('div');
    box.innerHTML='<h3>'+esc(chapter.title)+'</h3>';
    content.append(box);
    if(!chapter.text.replace(/[〓\s]/g,'')){
      box.insertAdjacentHTML('beforeend','<p>本节没有文字，请从目录选择正文。</p>');return;
    }
    box.insertAdjacentHTML('beforeend','<p>仅将本节的索引文字交给本机 LM Studio。生成后可修改要点、核对引文，再决定是否保存。</p>'+
      '<div id="study-model">正在查看本机模型…</div><button class="secondary" id="study-extract">原文摘编</button><p><small>摘编直接截取本节原句，无需模型。</small></p>');
    $('#study-extract').onclick=()=>generate('extract');
    try{
      const data=modelCache||await api('/reader/models');
      if(current!==book||section!==at||mode!=='summary'||!box.isConnected)return;
      if(data.models.length){
        modelCache=data;
        $('#study-model').innerHTML='<label>本机模型<select id="study-model-choice">'+data.models.map(m=>'<option value="'+esc(m.key)+'">'+esc(m.name)+'</option>').join('')+'</select></label><button class="primary" id="study-generate">生成 AI 总结</button>';
        $('#study-generate').onclick=()=>generate($('#study-model-choice').value);
      }else $('#study-model').textContent='没有找到 LM Studio 已安装的语言模型。仍可使用原文摘编。';
    }catch(e){if(box.isConnected)$('#study-model').textContent=e.message;}
  }
  $('#study-close').onclick=hidePanel;
  $('#study-notes').onclick=()=>draft?editor(draft):showNotes();
  $('#study-ai').onclick=()=>draft?editor(draft):summary();
  function canClose(){
    if(!draft&&!job)return true;
    if(draft)editor(draft);else busy();
    feedback(draft?'有未保存的笔记。请保存或取消编辑后再返回。':'还在生成，停止后可返回资料库。');
    return false;
  }
  reader.addEventListener('cancel',e=>{
    if(!panel.hidden){e.preventDefault();hidePanel();}
    else if(!canClose())e.preventDefault();
  });
  window.ReadingDesk={open,page,reset,loadShelf,clearShelf,refreshShelf,canClose};
})();

