(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const dialog = byId('paper-reader');
  const scroll = byId('paper-scroll');
  const article = byId('paper-body');
  const outline = byId('paper-outline');
  const nav = byId('paper-toc');
  const status = byId('paper-status');
  const input = byId('paper-input');
  const formats = new Set(input.accept.split(',').map(ext => ext.slice(1)));
  const suffix = name => name.includes('.') ? name.split('.').pop().toLowerCase() : '';
  const clamp = n => Math.max(0, Math.min(1, n));
  let ticket = '', book = '', chapters = [], offsets = [], active = -1;
  let dirty = false, timer = 0, beforeResize = null, writeQueue = Promise.resolve(), frame = 0;
  let lastMark = null;
  const visibleTitle = byId('paper-filename');
  const query = byId('epub-query');
  const controls = byId('epub-controls');
  const nextPage = byId('epub-continue');
  let epub = null, pageIndex = 0, hits = [], cursor = -1;

  function showStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }
  function measure() {
    if (epub) return;
    const base = scroll.getBoundingClientRect().top - scroll.scrollTop;
    offsets = chapters.map(({node}) => Math.max(0, node.getBoundingClientRect().top - base - 14));
  }
  function location() {
    const top = scroll.scrollTop;
    const end = Math.max(0, scroll.scrollHeight - scroll.clientHeight);
    if (epub) {
      const within = end ? clamp(top / end) : 0;
      const ratio = (pageIndex + (end ? within : 1)) / epub.pages.length;
      return {section:epub.pages[pageIndex]?.section ?? pageIndex, within, ratio};
    }
    let low = 0, high = offsets.length;
    while (low < high) {
      const mid = (low + high) >>> 1;
      if (offsets[mid] <= top + 1) low = mid + 1;
      else high = mid;
    }
    const section = low - 1, start = offsets[section] || 0;
    return {section, within:clamp((top - start) / Math.max(1, (offsets[section+1] ?? end) - start)), ratio:end ? clamp(top / end) : 0};
  }
  function restore(mark) {
    if (!mark || !Number.isFinite(mark.ratio)) return;
    const end = Math.max(0, scroll.scrollHeight - scroll.clientHeight);
    if (epub) { scroll.scrollTop = clamp(mark.within) * end; return; }
    const start = offsets[mark.section] ?? 0;
    const next = offsets[mark.section + 1] ?? end;
    scroll.scrollTop = mark.ratio > .999 ? end : mark.section >= -1 && mark.section < offsets.length
      ? start + clamp(mark.within) * Math.max(0, next - start) : clamp(mark.ratio) * end;
  }
  function update() {
    if (!dialog.open) return;
    const mark = location();
    byId('paper-progress').value = mark.ratio;
    if (epub) return;
    const idx = mark.ratio >= .999 && offsets.length ? offsets.length - 1 : Math.max(0, mark.section);
    if (active !== idx) {
      chapters[active]?.button.removeAttribute('aria-current');
      chapters[idx]?.button.setAttribute('aria-current', 'location');
      active = idx;
    }
  }
  function persist() {
    clearTimeout(timer);
    if (!book || !dirty || !lastMark) return;
    const data = {key:book, mark:{...lastMark}};
    window.LanReading?.position(ticket,lastMark.ratio);
    if (epub?.desk?.edition) data.mark.edition = epub.desk.edition;
    dirty = false;
    writeQueue = writeQueue.then(() => api('/reader/mark', data)).catch(error => toast(error.message, true));
  }
  function remember() {
    if (!book || !dialog.open) return;
    lastMark = location();
    dirty = true;
    clearTimeout(timer);
    timer = setTimeout(persist, 450);
  }
  scroll.addEventListener('scroll', () => {
    if (!book || !dialog.open) return;
    remember();
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; update(); });
  }, {passive:true});
  document.addEventListener('paper-before-appearance', () => { beforeResize = book && dialog.open ? location() : null; });
  document.addEventListener('paper-appearance', () => {
    if (beforeResize) { measure(); restore(beforeResize); update(); beforeResize = null; }
  });
  if (window.ResizeObserver) {
    const observer = new ResizeObserver(() => { if (book && dialog.open) { measure(); update(); } });
    observer.observe(article);
    observer.observe(scroll);
  }
  function fold() {
    outline.classList.remove('unfolded');
    byId('paper-toc-toggle').setAttribute('aria-expanded', 'false');
  }
  byId('paper-toc-toggle').onclick = () => {
    const open = outline.classList.toggle('unfolded');
    byId('paper-toc-toggle').setAttribute('aria-expanded', String(open));
    requestAnimationFrame(measure);
  };
  function go(node) {
    fold();
    const top = node.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop;
    const inset = epub && byId('paper-toc-toggle').offsetHeight ? outline.offsetHeight : 0;
    scroll.scrollTop = Math.max(0, top - 14 - inset);
    measure(); update();
  }
  function resetEpub() {
    window.ReadingDesk?.reset();
    epub = null; pageIndex = 0; query.value = '';
    hits = []; cursor = -1;
    byId('hit-back').hidden = byId('hit-next').hidden = true;
    controls.hidden = byId('epub-find').hidden = nextPage.hidden = true;
    dialog.classList.remove('is-epub');
    byId('epub-count').textContent = '';
    nextPage.textContent = '';
  }
  function highlightText(term, offset = 0) {
    const walker = document.createTreeWalker(article, NodeFilter.SHOW_TEXT);
    const nodes = [];
    let joined = '';
    while (walker.nextNode()) {
      const node = walker.currentNode;
      nodes.push({node, start:joined.length});
      joined += node.data;
    }
    const lower = joined.toLowerCase(), needle = term.toLowerCase();
    let position = needle ? lower.indexOf(needle, Math.max(0, offset - 20)) : -1;
    if (needle && position < 0) position = lower.indexOf(needle);
    if (position < 0) return offset ? nodes.find(({node,start}) => start + node.length >= offset)?.node.parentElement : null;
    for (const {node,start} of nodes) {
      const from = Math.max(0, position-start), to = Math.min(node.length, position+needle.length-start);
      if (from >= to) continue;
      const mark = document.createElement('mark');
      const matched = node.splitText(from);
      matched.splitText(to-from);
      mark.textContent = matched.data;
      matched.replaceWith(mark);
    }
    return article.querySelector('mark');
  }
  function turnPage(index, {anchor='', term='', offset=0, mark=null, pin=null} = {}) {
    if (!epub || !epub.pages[index]) return;
    pageIndex = index;
    const page = epub.pages[index];
    fold();
    article.innerHTML = page.markup;
    for (const image of article.querySelectorAll('img[data-image]')) {
      image.src = epub.images[Number(image.dataset.image)];
    }
    const next = epub.pages[index+1];
    nextPage.hidden = !next;
    nextPage.textContent = next ? '下一节 · ' + next.title + '  ›' : '';
    byId('epub-prev').disabled = index === 0;
    byId('epub-next').disabled = !next;
    byId('epub-position').textContent = `${index+1} / ${epub.pages.length}`;
    nav.querySelector('[aria-current]')?.removeAttribute('aria-current');
    const selected = chapters.find(entry => entry.index === index && entry.anchor === anchor) || chapters.find(entry => entry.index === index);
    if (selected) {
      const button = selected.button;
      button.setAttribute('aria-current', 'location');
      if (!button.hidden && outline.clientHeight && !byId('paper-toc-toggle').offsetHeight) {
        outline.scrollTop = Math.max(0, button.offsetTop - outline.clientHeight/3);
      }
    }
    scroll.scrollTop = 0;
    const target = window.ReadingDesk?.page(page, page.section ?? index, pin)
      || (term || offset ? highlightText(term, offset) : null) || (anchor && document.getElementById(anchor));
    if (target && article.contains(target)) go(target.closest('h1,h2,h3,h4,h5,h6') || target);
    else if (mark) restore(mark);
    if (!mark) remember();
    update();
    scroll.focus({preventScroll:true});
  }
  function filterPages() {
    if (!epub) return;
    const needle = query.value.trim().toLowerCase(), titles = [], body = [];
    const matching = new Set(), named = new Map();
    cursor=-1; hits=[];
    for (const entry of chapters) {
      const titleHit = entry.button.textContent.toLowerCase().includes(needle);
      entry.button.hidden = !titleHit;
      if (needle && titleHit && !named.has(entry.index)) {
        const hit={index:entry.index, anchor:entry.anchor, term:needle};
        named.set(entry.index,hit);
        titles.push(hit);
      }
    }
    if (needle) epub.pages.forEach((page,index)=>{
      const lower = page.text.toLowerCase();
      let at=0, ordinal=0, pos=0, pinned=false;
      // Keep every location; derive code-point offsets incrementally for long chapters.
      while ((at=lower.indexOf(needle,at))!==-1) {
        matching.add(index);
        if (body.length+titles.length>=10000) break;
        pos += Array.from(page.text.slice(ordinal,at).replace(/\s/g,'')).length;
        const hit={index,term:needle,pin:{at:pos,quote:page.text.slice(at,at+needle.length)}};
        if (named.has(index) && !pinned && page.title.toLowerCase().includes(needle)) {
          const title = named.get(index);
          if (title) title.pin=hit.pin;
          pinned=true;
        } else body.push(hit);
        ordinal=at; at+=needle.length;
      }
    });
    for (const entry of chapters) {
      if (matching.delete(entry.index)) entry.button.hidden=false;
    }
    hits=titles.concat(body);
    byId('epub-count').textContent=needle ? hits.length ? '共 '+hits.length+(hits.length>=10000?'+':'')+' 处' : '没有找到匹配内容' : '';
    byId('hit-back').hidden = byId('hit-next').hidden = !hits.length;
    outline.scrollTop=nav.scrollTop=0;
    for(const mark of article.querySelectorAll('mark'))mark.replaceWith(mark.textContent);
    if(!needle){
      const current=nav.querySelector('[aria-current]');
      if(current)outline.scrollTop=Math.max(0,current.offsetTop-outline.clientHeight/3);
    }
  }
  function selectHit(i) {
    if (!hits.length) return;
    cursor=(i+hits.length)%hits.length;
    byId('epub-count').textContent=(cursor+1)+' / '+hits.length+(hits.length>=10000?'+':'')+' 处';
    const hit=hits[cursor]; turnPage(hit.index,hit);
    if(!byId('paper-toc-toggle').offsetHeight)query.focus({preventScroll:true});
  }
  byId('hit-back').onclick=()=>selectHit(cursor<0?-1:cursor-1);
  byId('hit-next').onclick=()=>selectHit(cursor+1);
  query.addEventListener('input',filterPages);
  query.addEventListener('keydown',event=>{
    if(event.isComposing)return;
    if(event.key==='Enter'){
      event.preventDefault();selectHit(event.shiftKey?(cursor<0?-1:cursor-1):cursor+1);
    }else if(event.key==='Escape'&&query.value){
      event.preventDefault();query.value='';filterPages();
    }
  });
  byId('epub-prev').onclick = () => turnPage(pageIndex-1);
  byId('epub-next').onclick = nextPage.onclick = () => turnPage(pageIndex+1);
  dialog.addEventListener('keydown', event => {
    if (!epub || event.isComposing || event.target.closest?.('#notebook')) return;
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'f') {
      if(!byId('notebook').hidden)byId('study-close').click();
      event.preventDefault();
      outline.classList.add('unfolded');
      byId('paper-toc-toggle').setAttribute('aria-expanded','true');
      query.focus(); query.select();
    } else if (event.target !== query && !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey && ['ArrowLeft','ArrowRight'].includes(event.key)) {
      event.preventDefault(); turnPage(pageIndex + (event.key === 'ArrowRight' ? 1 : -1));
    }
  });
  async function openEpub(id, payload, jump) {
    let mark = null;
    try {
      await writeQueue;
      if (!jump) ({mark} = await api('/reader/mark?key=' + encodeURIComponent(payload.key)));
    } catch (error) { payload.notice = '无法载入上次阅读位置。' + (payload.notice || ''); }
    if (ticket !== id || !dialog.open) return;
    if (payload.sha) {
      try { payload.desk=await api('/reader/desk?'+new URLSearchParams({sha:payload.sha,id:payload.file_id||''})); }
      catch(error){payload.notice=error.message;}
    }
    if (ticket !== id || !dialog.open) return;
    epub = payload;
    window.ReadingDesk?.open(epub,(section,pin)=>{
      const index=epub.pages.findIndex((page,i)=>(page.section??i)===section);
      if(index>=0)turnPage(index,{pin});
      else showStatus('此节没有可用的索引正文。');
    });
    book = payload.key;
    dialog.classList.add('is-epub');
    controls.hidden = byId('epub-find').hidden = outline.hidden = false;
    showStatus(payload.notice || '');
    epub.pages.forEach((page,index) => {
      page.toc.forEach(([anchor,title], subIndex) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'paper-toc-entry' + (subIndex ? ' subheading' : '');
        button.textContent = title;
        button.onclick = () => {
          const at=hits.findIndex(h=>h.index===index);
          if(at>=0 && !subIndex)selectHit(at);
          else turnPage(index,{anchor,term:query.value.trim()});
        };
        nav.append(button);
        chapters.push({index,button,anchor});
      });
    });
    if (jump) {
      const index = epub.pages.findIndex((page, ordinal) => (page.section ?? ordinal) === jump.section);
      if (index < 0) showStatus('该节与索引不一致，请重新扫描原件。');
      turnPage(Math.max(index,0), {term:jump.query || '', offset:jump.offset || 0});
    } else {
      const saved = mark || (payload.offline ? payload.desk?.mark : null);
      const startIndex = saved?.section != null
        ? (() => {
            const matched = epub.pages.findIndex((page, ordinal) => (page.section ?? ordinal) === saved.section);
            return matched >= 0 ? matched : (epub.pages[saved.section] ? saved.section : 0);
          })()
        : 0;
      turnPage(startIndex, {mark:saved || {within:0,ratio:0}});
    }
    lastMark = location();
    if(epub.desk?.id && (!payload.offline || mark || !payload.desk?.mark))remember();
  }
  article.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#paper-src-"]');
    if (!link) return;
    event.preventDefault();
    if (epub) {
      const anchor = link.hash.slice(1);
      const index = Number(anchor.split('-')[2]);
      if (index === pageIndex && document.getElementById(anchor)) go(document.getElementById(anchor));
      else turnPage(index, {anchor});
      return;
    }
    const target = article.querySelector(link.getAttribute('href'));
    if (target) go(target);
  });
  function begin(name, id = crypto.randomUUID()) {
    persist(); window.LanReading?.leave(ticket);
    resetEpub();
    ticket = id;
    book = ''; active = -1; chapters = []; offsets = []; dirty = false; lastMark = null;
    fold(); outline.hidden = true; nav.replaceChildren(); article.replaceChildren();
    visibleTitle.textContent = name;
    byId('paper-progress').value = 0;
    showStatus('正在排版…');
    if (!dialog.open) dialog.showModal();
    scroll.scrollTop = 0;
    scroll.focus({preventScroll:true});
    return id;
  }
  function buildOutline(labels, titleHeading) {
    const seen = new Set();
    const elements = article.querySelectorAll('[id], h1, h2, h3, h4, h5, h6');
    for (const el of elements) {
      let label = labels[el.id] || '';
      if (!label && (!/^H[1-6]$/.test(el.tagName) || el === titleHeading)) continue;
      if (seen.has(el)) continue;
      if (label && !/^H[1-6]$/.test(el.tagName)) {
        const first = el.querySelector('h1,h2,h3,h4,h5,h6');
        if (first && (first === el.firstElementChild || first.textContent.trim() === label)) seen.add(first);
      }
      label ||= el.textContent.trim();
      if (!label || chapters.length >= 600) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'paper-toc-entry';
      button.textContent = label.slice(0, 300);
      if (/^H[3-6]$/.test(el.tagName)) button.classList.add('subheading');
      button.addEventListener('click', () => go(el));
      nav.append(button);
      chapters.push({node:el, button});
    }
    outline.hidden = !chapters.length;
  }
  async function finish(id, payload, jump=null) {
    if (ticket !== id || !dialog.open) return;
    if (payload.error) { showStatus(payload.error); return; }
    if (payload.pages?.length) return openEpub(id, payload, jump);
    // The local parser emits inert typography and internally remapped links.
    const template = document.createElement('template');
    template.innerHTML = payload.markup;
    const fragment = template.content;
    const mains = fragment.querySelectorAll('main'), articles = fragment.querySelectorAll('article');
    const primary = mains.length === 1 ? mains[0] : articles.length === 1 ? articles[0] : null;
    article.replaceChildren(...(primary ? Array.from(primary.childNodes) : [fragment]));
    if (!article.textContent.trim()) {
      article.replaceChildren(); showStatus('这份文件没有可重排的正文。'); return;
    }
    const titleHeading = article.querySelector('h1');
    if (!titleHeading) {
      const heading = document.createElement('h1');
      heading.textContent = visibleTitle.textContent.replace(/\.[^.]+$/, '') || visibleTitle.textContent;
      article.prepend(heading);
    }
    buildOutline(payload.labels || {}, titleHeading || article.querySelector('h1'));
    showStatus(payload.notice || '');
    measure();
    update();
    const start = scroll.scrollTop;
    try {
      await writeQueue;
      const {mark} = await api('/reader/mark?key=' + encodeURIComponent(payload.key));
      if (ticket !== id || !dialog.open) return;
      measure();
      if (scroll.scrollTop === start) restore(mark);
    } catch (error) { if (ticket === id) showStatus('无法载入上次阅读位置。' + error.message); }
    if (ticket === id && dialog.open) { book = payload.key; lastMark = location(); update(); }
  }
  async function openIndexed(id, name, jump=null) {
    const current = begin(name);
    try {
      const payload = await api('/files/' + encodeURIComponent(id) + '/paper');
      await finish(current,payload,jump);
      if (ticket === current && book && dialog.open && payload.sha) {
        window.LanReading?.attach(current,{id,sha:payload.sha,name},byId('paper-close').parentElement,
          ()=>location().ratio, ratio=>{
            if (epub && epub.pages.length) {
              const index=Math.min(epub.pages.length-1, Math.floor(ratio*epub.pages.length));
              turnPage(index,{mark:{ratio,within:clamp(ratio*epub.pages.length-index)}});
            } else { scroll.scrollTop=ratio*Math.max(0,scroll.scrollHeight-scroll.clientHeight); update(); }
          },{restore:!jump});
      }
    }
    catch (error) { finish(current, {error:error.message}); }
  }
  byId('paper-open').onclick = () => {
    if (window.webkit?.messageHandlers?.native) window.webkit.messageHandlers.native.postMessage({action:'read-file'});
    else input.click();
  };
  input.addEventListener('change', async () => {
    const file = input.files[0];
    if (!file) return;
    input.value = '';
    const current = begin(file.name), format = suffix(file.name);
    try {
      if (!formats.has(format)) throw Error('此格式暂不支持文字重排');
      if (file.size > 64 * 1024 * 1024) throw Error('直接阅读支持 64 MiB 以内的文件');
      const response = await fetch('/api/reader/file?format=' + format, {method:'POST', headers:{
        'Content-Type':'application/octet-stream', 'X-Vault-Token':document.querySelector('meta[name="vault-token"]').content
      }, body:file});
      await finish(current, await response.json());
    } catch (error) { finish(current, {error:error.message}); }
  });
  byId('paper-close').onclick = () => { if(window.ReadingDesk?.canClose()===false)return; persist(); dialog.close(); };
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    persist(); window.LanReading?.leave(ticket); ticket = ''; book = ''; chapters = []; offsets = [];
    resetEpub();
    writeQueue.then(()=>window.ReadingDesk?.refreshShelf());
    nav.replaceChildren(); article.replaceChildren(); showStatus('');
  });
  window.addEventListener('pagehide', persist);
  window.PaperReader = {begin, finish, openIndexed, supports:name => formats.has(suffix(name))};
})();
