(() => {
  'use strict';
  const panel=document.createElement('dialog');
  panel.id='lan-reading-dialog';
  panel.className='wide-dialog';
  panel.setAttribute('aria-labelledby','lr-title');
  panel.innerHTML=`<div class="dialog-heading"><h2 id="lr-title">跨端阅读</h2><button type="button" id="lr-close" class="icon-button" aria-label="关闭跨端阅读">×</button></div>
  <div class="lr-body">
    <strong id="lr-file"></strong><p class="muted">此页的书签与批注随这份资料在已配对设备间同步。</p>
    <p id="lr-status" role="status"></p>
    <div class="lr-row"><label for="lr-progress">阅读进度</label><input id="lr-progress" type="number" min="0" max="100" step="0.1">%
      <button type="button" class="secondary" id="lr-set">保存进度</button><button type="button" class="secondary" id="lr-star">收藏</button>
      <button type="button" class="text-button" id="lr-refresh">刷新</button></div>
    <h3>书签</h3><div id="lr-bookmarks" class="lr-list"></div>
    <div class="lr-row"><input id="lr-label" type="text" maxlength="160" aria-label="书签名称" placeholder="书签名称"><button id="lr-bookmark" class="secondary">添加书签</button></div>
    <h3>批注</h3><div id="lr-annotations" class="lr-list"></div>
    <textarea id="lr-text" rows="3" maxlength="4000" aria-label="同步批注" placeholder="写下要与平板同步的批注"></textarea>
    <button id="lr-annotate" class="secondary">保存批注</button>
  </div>`;
  document.body.append(panel);
  const by=s=>panel.querySelector('#lr-'+s);
  let session=null, view=null, loadSerial=0, poll=null;
  const percent=r=>(r*100).toFixed(1).replace(/\.0$/,'');
  const message=(ctx,text)=>{ if(view===ctx) by('status').textContent=text; };
  const get=ctx=>api('/lan/reading?'+new URLSearchParams({id:ctx.file.id,sha:ctx.file.sha}));
  const localRatio=ctx=>ctx.position ? ctx.position() : (ctx.state?.progress||0);
  function context(file) {
    return {file,state:null,tail:Promise.resolve(),pending:0,seq:0,lastRatio:null,blocked:false};
  }
  function makeButton(text,onClick) {
    const button=document.createElement('button'); button.type='button';
    button.className='secondary'; button.textContent=text; button.onclick=onClick;
    return button;
  }
  function paint(ctx, init=false) {
    if (view!==ctx || !panel.open) return;
    const state=ctx.state, disabled=!state || ctx.pending>0;
    for(const key of ['set','star','bookmark','annotate'])by(key).disabled=disabled;
    if(!state){
      by('bookmarks').replaceChildren();by('annotations').replaceChildren();by('progress').value='';
      by('star').textContent='收藏';return;
    }
    if(init || document.activeElement!==by('progress') && !by('progress').dataset.edited)
      by('progress').value=percent(ctx.position ? localRatio(ctx) : state.progress);
    by('star').textContent=state.starred?'★ 已收藏':'☆ 收藏';
    by('star').setAttribute('aria-pressed',String(state.starred));
    for(const [key,type] of [['bookmarks','Bookmark'],['annotations','Annotation']]){
      const list=by(key); list.replaceChildren();
      for(const item of state[key]){
        const row=document.createElement('div'); row.className='lr-item';
        const name=document.createElement('span'); name.textContent=item.text;
        const jump=makeButton(percent(item.progress)+'%',()=>{
          by('progress').value=percent(item.progress);by('progress').dataset.edited='1';
          if(ctx.seek){ ctx.seek(item.progress); enqueue(ctx,{progress:item.progress}); panel.close(); }
        });
        jump.title=ctx.seek?'跳到阅读位置':'选择这个位置';
        const remove=makeButton('移除',()=>enqueue(ctx,{['delete'+type]:item.id}));
        remove.setAttribute('aria-label','移除'+(key==='bookmarks'?'书签':'批注')+' '+item.text.slice(0,50));
        remove.disabled=disabled; row.append(jump,name,remove);list.append(row);
      }
      if(!state[key].length)list.textContent=key==='bookmarks'?'还没有同步书签。':'还没有同步批注。';
    }
  }
  async function read(ctx,{restore=false,initial=false}={}) {
    const seq=++ctx.seq, oldRatio=ctx.position ? localRatio(ctx) : 0;
    let incoming;
    try { incoming=await get(ctx); }
    catch(error){
      if(ctx.seq===seq && !ctx.pending){ctx.state=null;ctx.blocked=true;paint(ctx);}
      throw error;
    }
    if(ctx.seq!==seq || ctx.pending)return;
    ctx.state=incoming;
    if(restore && session===ctx && ctx.seek && incoming.hasProgress && Math.abs(localRatio(ctx)-oldRatio)<0.0005){
      ctx.applying=true;
      try { ctx.seek(incoming.progress); ctx.lastRatio=localRatio(ctx); }
      finally { ctx.applying=false; }
    }
    paint(ctx,initial);
  }
  function refresh(ctx) {
    return read(ctx).then(()=>{ctx.blocked=false;message(ctx,'已读取最新状态');})
      .catch(error=>message(ctx,error.message));
  }
  function enqueue(ctx,delta,onDone) {
    ctx.pending++;ctx.seq++;paint(ctx);
    const task=ctx.tail.then(async()=>{
      if(!ctx.state)ctx.state=await get(ctx);
      ctx.state=await api('/lan/reading',{id:ctx.file.id,sha:ctx.file.sha,change:{revision:ctx.state.revision,...delta}});
      ctx.blocked=false;
      if(view===ctx && onDone)onDone();
      message(ctx,'已同步');
    }).catch(async error=>{
      ctx.blocked=true;
      try{ctx.state=await get(ctx);}catch(_){ctx.state=null;}
      message(ctx,error.message);
      if(view!==ctx && typeof toast==='function')toast(error.message,true);
    }).finally(()=>{ctx.pending--;paint(ctx);});
    ctx.tail=task;return task;
  }
  function show(ctx) {
    view=ctx;loadSerial++;
    by('file').textContent=ctx.file.name;
    by('status').textContent='正在读取…';
    by('label').value=by('text').value='';by('progress').value='';
    by('bookmarks').replaceChildren();by('annotations').replaceChildren();delete by('progress').dataset.edited;
    panel.showModal();paint(ctx,true);
    const token=loadSerial;
    ctx.tail.then(()=>read(ctx,{initial:true})).then(()=>{if(view===ctx && token===loadSerial)message(ctx,'');})
      .catch(error=>message(ctx,error.message));
    clearInterval(poll);
    poll=setInterval(()=>{
      if(view===ctx && panel.open && !document.hidden && !ctx.pending && !ctx.blocked &&
          !panel.contains(document.activeElement?.closest('input,textarea')) && !by('label').value && !by('text').value)
        read(ctx).catch(error=>message(ctx,error.message));
    },4000);
  }
  function formRatio(){
    const field=by('progress');
    if(field.value==='' || !field.reportValidity())throw Error('请填写 0 至 100 之间的进度');
    return field.valueAsNumber/100;
  }
  function submit(fn){if(!view)return;try {fn(view);}catch(e){message(view,e.message);}}
  by('progress').oninput=()=>{by('progress').dataset.edited='1';};
  by('close').onclick=()=>panel.close();
  by('refresh').onclick=()=>{if(view) refresh(view);};
  by('set').onclick=()=>submit(ctx=>{
    const ratio=formRatio();enqueue(ctx,{progress:ratio},()=>{delete by('progress').dataset.edited;ctx.seek?.(ratio);});
  });
  by('star').onclick=()=>submit(ctx=>enqueue(ctx,{starred:!ctx.state.starred}));
  for(const [button,field,key] of [['bookmark','label','putBookmark'],['annotate','text','putAnnotation']]){
    by(button).onclick=()=>submit(ctx=>{
      const ratio=formRatio();
      const text=by(field).value.trim() || (field==='label' ? '阅读位置 '+percent(ratio)+'%' : '');
      if(!text){by(field).focus();return;}
      enqueue(ctx,{[key]:{id:crypto.randomUUID(),text,progress:ratio}},()=>{by(field).value='';});
    });
  }
  panel.addEventListener('close',()=>{
    clearInterval(poll);poll=null;view=null;loadSerial++;
    by('file').textContent=by('status').textContent='';by('label').value=by('text').value='';
    by('bookmarks').replaceChildren();by('annotations').replaceChildren();
  });
  function detail(file,toolbar){
    if(!toolbar || !file.sha || file.private_locked)return;
    toolbar.append(makeButton('跨端阅读',()=>show(context(file))));
  }
  function leave(ticket){
    if (session?.ticket!==ticket)return;
    session.button.remove();session=null;
  }
  function attach(ticket,file,toolbar,position,seek,{restore=true}={}){
    if(session)leave(session.ticket);
    const ctx=context(file);session=ctx;
    Object.assign(ctx,{ticket,position,seek,lastRatio:position()});
    ctx.button=makeButton('跨端阅读',()=>show(ctx));toolbar.append(ctx.button);
    read(ctx,{restore}).catch(error=>{ctx.blocked=true;ctx.button.title=error.message;});
  }
  function position(ticket,value){
    const ctx=session;
    if(!ctx || ticket!==ctx.ticket || !ctx.state || ctx.applying || ctx.blocked || !Number.isFinite(value) ||
       Math.abs(value-ctx.lastRatio)<0.0005)return;
    ctx.lastRatio=value;enqueue(ctx,{progress:Math.min(1,Math.max(0,value))});
  }
  window.LanReading={detail,attach,position,leave};
})();
