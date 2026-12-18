(() => {
  'use strict';
  const el = id => document.getElementById('lan-' + id);
  const dialog = el('dialog');
  const kinds = {document:'文档', image:'图片', video:'视频'};
  const strings = list => [...new Set((Array.isArray(list) ? list : []).map(String))].sort();
  const normalize = value => ({
    mode:value?.mode === 'all' ? 'all' : 'selected',
    kinds:strings(value?.kinds).filter(key => Object.prototype.hasOwnProperty.call(kinds,key)),
    collections:strings(value?.collections), files:strings(value?.files), excluded:strings(value?.excluded)
  });
  const same = (a,b) => JSON.stringify(normalize(a)) === JSON.stringify(normalize(b));
  let status = null, catalog = null, base = null, draft = null, revision = null;
  let tab = 'collections', limit = 100, generation = 0, request = 0, timer = 0;
  let loading = false, working = null, storageKey = '', readError = false;
  let qrRequest = 0, qrPending = false;
  let indexed = new Map(), mapped = new Map(), lastRows = [];
  let target = '', metadata = null, original = null, deviceOptions = '';
  const held = new Map();
  const devices = () => Array.isArray(status?.deviceList) ? status.deviceList : [];
  const currentDevice = () => devices().find(device => device.id === target);
  const deviceMeta = device => ({name:device.name || '', upload:device.upload === true, inherit:device.scope == null});
  const sameMeta = (a,b) => a?.name === b?.name && a?.upload === b?.upload && a?.inherit === b?.inherit;
  const followsDefault = () => !!target && metadata?.inherit === true;
  const scopeShown = () => followsDefault() ? normalize(status?.scope) : draft;
  const dirty = () => !!draft && ((!followsDefault() && !same(draft,base)) || !!target && !sameMeta(metadata,original));
  const busy = () => loading || !!working || !catalog;
  const conflict = () => dirty() && status && (target
    ? currentDevice()?.revision !== revision
    : status.revision !== revision && !same(status.scope,base));
  const draftKey = () => target ? storageKey + '.device.' + target : storageKey;

  function storageName() {
    return 'shiyue.lan.scope-draft.v1.' + (typeof state !== 'undefined' && state.status?.data_path || location.pathname);
  }
  function storeDraft() {
    if (!storageKey) return;
    const key = draftKey();
    const data = dirty() ? JSON.stringify({base,draft,revision,metadata,original}) : null;
    if (data) held.set(key,data); else held.delete(key);
    try {
      if (data) localStorage.setItem(key,data); else localStorage.removeItem(key);
    } catch (_) { /* The in-memory copy also survives switching devices. */ }
  }
  function restoreDraft() {
    try {
      const saved = JSON.parse(held.get(draftKey()) || localStorage.getItem(draftKey()));
      if (saved?.draft && saved.base && Number.isInteger(saved.revision)) {
        if (target && (!saved.metadata || !saved.original)) return;
        base = normalize(saved.base); draft = normalize(saved.draft); revision = saved.revision;
        metadata = saved.metadata || null; original = saved.original || null;
      }
    } catch (_) { /* Use the range returned by the server. */ }
  }
  function notice(text = '', error = false) {
    el('message').textContent = text;
    el('message').hidden = !text;
    el('message').dataset.error = String(error);
  }
  function indexCatalog(data) {
    catalog = {collections:data.collections || [], files:data.files || []};
    indexed = new Map(catalog.collections.map(item => [String(item.id),item]));
    mapped = new Map();
    for (const key of indexed.keys()) {
      const chain = [], seen = new Set([key]);
      let parent = indexed.get(key).parent_id;
      while (parent != null && parent !== '' && indexed.has(String(parent)) && !seen.has(String(parent))) {
        const id = String(parent);
        chain.push(id); seen.add(id); parent = indexed.get(id).parent_id;
      }
      mapped.set(key,chain);
    }
  }
  function accept(data) {
    status = data;
    if (target && !currentDevice()) {
      draft = base = metadata = original = null;
      storeDraft();
      selectTarget('');
      notice('此设备已解除配对，已返回默认范围。');
      return;
    }
    const device = currentDevice();
    const incoming = normalize(device?.scope ?? data.scope);
    const incomingMeta = device ? deviceMeta(device) : null;
    const version = device ? device.revision : data.revision;
    const matches = (!target || sameMeta(metadata,incomingMeta)) &&
      (target && incomingMeta?.inherit || same(draft,incoming));
    if (!draft || !dirty() || matches) {
      base = incoming; draft = normalize(incoming); revision = version;
      original = incomingMeta; metadata = incomingMeta && {...incomingMeta};
    } else if (!target && same(base,incoming)) {
      revision = version;
    }
    storeDraft();
  }
  function selectTarget(id) {
    storeDraft();
    target = id;
    try { localStorage.setItem(storageKey + '.target',target); } catch (_) {}
    base = draft = metadata = original = revision = null;
    restoreDraft();
    if (status) accept(status);
    tab = 'collections'; limit = 100; el('query').value = ''; el('file-filter').value = 'all';
    el('items').scrollTop = 0; notice(); paint();
  }
  function deviceFacts() {
    const device = currentDevice(), disabled = busy();
    const options = JSON.stringify(devices().map(d => [d.id,d.name]));
    if (options !== deviceOptions) {
      const labels = new Map();
      for (const d of devices()) labels.set(d.name,(labels.get(d.name) || 0) + 1);
      const first = element('option','默认共享范围'); first.value = '';
      const nodes = [first];
      for (const d of devices()) {
        const name = labels.get(d.name)>1 ? d.name + ' · ' + d.id.slice(-4) : d.name;
        const option = element('option',name); option.value=d.id; nodes.push(option);
      }
      el('device').replaceChildren(...nodes); deviceOptions = options;
    }
    el('device').value = target;
    el('device').disabled = disabled;
    el('device-panel').hidden = el('remove-device').hidden = !device;
    el('scope-heading').textContent = device ? (followsDefault() ? '沿用的默认可读范围' : '此设备的独立范围') : '默认可读范围';
    if (!device || !metadata) return;
    if (el('device-name').value !== metadata.name) el('device-name').value = metadata.name;
    el('device-name').disabled = el('device-upload').disabled = el('device-inherit').disabled = disabled;
    el('device-upload').checked = metadata.upload;
    el('device-inherit').checked = metadata.inherit;
    el('remove-device').disabled = disabled || conflict();
    el('device-seen').textContent = device.lastSeen ? '最近活跃 ' + new Date(device.lastSeen*1000).toLocaleString('zh-CN') : '尚未活跃';
    el('device-scope-note').textContent = metadata.inherit ? '默认范围的后续修改会同步生效。' :
      '独立规则取代默认范围，只对这台设备生效。';
  }
  function facts() {
    const running = !!status?.running, n = Array.isArray(status?.devices) ? status.devices.length : Number(status?.devices || 0);
    const code = running ? String(status.code || '') : '';
    el('running').textContent = !status ? '正在读取' : running ? '共享中' : '已停止';
    el('running').dataset.running = String(running);
    el('host').textContent = status?.host || '—';
    el('code').textContent = code || '—';
    el('devices').textContent = n + ' 台';
    let deadline = '';
    if (code && status.expires) {
      const value = status.expires;
      const raw = Number(value);
      const date = Number.isFinite(raw) ? new Date(raw < 1e12 ? raw * 1000 : raw) : new Date(value);
      if (!Number.isNaN(date.getTime())) deadline = '有效至 ' + date.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'});
    }
    el('expiry').textContent = deadline;
    const installUrl = running ? status.installUrl || '' : '';
    if (el('install-url').value !== installUrl) clearQR();
    el('install-url').value = installUrl;
    el('copy-apk').disabled = !installUrl;
    el('qr').disabled = !installUrl || qrPending;
    el('start').hidden = running;
    el('start').textContent = dirty() && !target ? '保存并开启' : '开启共享';
    el('start').disabled = busy() || conflict() || !!target && dirty();
    el('stop').hidden = !running;
    el('stop').disabled = !!working;
    el('newcode').disabled = !running || !!working;
    el('revoke').disabled = !n || !!working;
    el('refresh').disabled = loading || !!working;
    const invalidName = !!target && (!metadata?.name?.trim() || Array.from(metadata.name.trim()).length > 48);
    el('save').disabled = busy() || !dirty() || conflict() || invalidName;
    el('save').textContent = target ? '保存设备设置' : '保存范围';
    el('device-name-error').hidden = !invalidName;
    el('device-name').setAttribute('aria-invalid',String(invalidName));
    el('device-name').setCustomValidity(invalidName ? '请输入 1 至 48 个字的设备别名' : '');
    deviceFacts();
    el('scope-state').textContent = !draft ? '' : dirty() ? '有未保存的更改' : '已保存';
    el('conflict').hidden = !conflict();
    el('live-count').textContent = !target && running && Number.isInteger(status.count) ? '当前共享 ' + status.count + ' 份' : '';
    el('server-error').hidden = !status?.error;
    el('server-error').textContent = status?.error || '';
  }
  function evaluation() {
    const draft = scopeShown();
    const selected = new Set(draft.collections), excluded = new Set(draft.excluded);
    const files = new Set(draft.files), allowed = new Set(draft.kinds), inherited = new Set();
    for (const [key,parents] of mapped) if (parents.some(p => selected.has(p))) inherited.add(key);
    function result(file) {
      const id = String(file.id);
      if (excluded.has(id)) return {ok:false, label:'已排除'};
      if (!allowed.has(file.kind)) return {ok:false, label:'类型已关闭'};
      if (draft.mode === 'all') return {ok:true, label:'全部资料'};
      if (files.has(id)) return {ok:true, label:'单份纳入'};
      if ((file.collections || []).some(k => selected.has(String(k)) || inherited.has(String(k)))) {
        return {ok:true, label:'分类纳入'};
      }
      return {ok:false, label:'未纳入'};
    }
    return {selected, excluded, files, inherited, result};
  }
  function element(tag, text) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    return node;
  }
  function collectionRow(item, values) {
    const id = String(item.id), inherited = values.inherited.has(id), all = scopeShown().mode === 'all';
    const label = element('label'); label.className = 'lan-row';
    const check = element('input'); check.type = 'checkbox'; check.dataset.lanCollection = id;
    check.checked = all || inherited || values.selected.has(id);
    check.disabled = busy() || followsDefault() || all || inherited;
    label.append(check,element('span',item.path_label || item.name));
    if (all || inherited) label.append(element('small',all ? '全部资料' : '随上级分类'));
    return label;
  }
  function fileRow(file, values) {
    const id = String(file.id), naming = file.name || id;
    const row = element('label'); row.className = 'lan-row';
    const select = element('select');
    select.dataset.lanFile = id; select.setAttribute('aria-label',naming + ' 的共享规则');
    for (const [key,label] of [['auto','跟随范围'],['include','单独纳入'],['exclude','单独排除']]) {
      const option = element('option',label);
      option.value = key; select.append(option);
    }
    select.value = values.excluded.has(id) ? 'exclude' : values.files.has(id) ? 'include' : 'auto';
    select.disabled = busy() || followsDefault();
    row.append(element('span',naming),element('small', (kinds[file.kind] || file.kind || '其他') + ' · ' + values.result(file).label),select);
    return row;
  }
  function showRows(values) {
    const wrap = el('items'), fragment = document.createDocumentFragment();
    const active = document.activeElement;
    const focusKey = active?.dataset?.lanFile ?? active?.dataset?.lanCollection;
    const y = wrap.scrollTop;
    if (values) {
      for (const item of lastRows.slice(0,limit)) {
        fragment.append(tab === 'files' ? fileRow(item,values) : collectionRow(item,values));
      }
    }
    if (!fragment.childNodes.length) {
      const msg = element('p',!catalog ? loading ? '正在读取资料库…' : '请刷新以读取资料库' : '没有匹配的项目');
      msg.className = 'lan-empty'; fragment.append(msg);
    }
    wrap.replaceChildren(fragment);
    if (focusKey !== undefined && values) {
      const control = [...wrap.querySelectorAll('input, select')].find(n => (n.dataset.lanFile ?? n.dataset.lanCollection) === focusKey);
      if (control && !control.disabled) control.focus({preventScroll:true});
    }
    wrap.scrollTop = y;
    el('more').hidden = lastRows.length <= limit;
    if (!el('more').hidden) el('more').textContent = '显示更多（共 ' + lastRows.length + ' 项）';
  }
  function paintScope() {
    const isFiles = tab === 'files', draft = scopeShown();
    el('mode-all').checked = draft?.mode === 'all';
    el('mode-selected').checked = draft?.mode === 'selected';
    for (const name of Object.keys(kinds)) el('kind-' + name).checked = !!draft?.kinds.includes(name);
    for (const node of el('scope').querySelectorAll('fieldset input, .lan-catalog-controls button, .lan-search input, .lan-search select')) {
      node.disabled = busy() || followsDefault() && (node.closest('fieldset') || node.id === 'lan-clear');
    }
    el('tab-files').setAttribute('aria-pressed',String(isFiles));
    el('tab-collections').setAttribute('aria-pressed',String(!isFiles));
    el('file-filter').hidden = !isFiles;
    el('query').placeholder = isFiles ? '搜索文件名、分类或标签' : '搜索分类路径';
    if (!catalog || !draft) {
      lastRows = []; showRows(null); el('preview-count').textContent = '等待读取范围'; return;
    }
    const values = evaluation();
    const count = catalog.files.reduce((n,f) => n + Number(values.result(f).ok),0);
    el('preview-count').textContent = '预计可读 ' + count + ' 份';
    const q = el('query').value.trim().toLocaleLowerCase(), filter = el('file-filter').value;
    if (!isFiles) {
      lastRows = catalog.collections.filter(c => String(c.path_label || c.name).toLocaleLowerCase().includes(q));
    } else {
      lastRows = catalog.files.filter(f => {
        const id = String(f.id);
        if (filter === 'included' && !values.files.has(id) || filter === 'excluded' && !values.excluded.has(id)) return false;
        if (filter === 'readable' && !values.result(f).ok || filter === 'unreadable' && values.result(f).ok) return false;
        if (!q) return true;
        const folders = (f.collections || []).map(key => indexed.get(String(key))?.path_label || '');
        return [f.name,...(f.tags || []),...folders].join(' ').toLocaleLowerCase().includes(q);
      });
    }
    showRows(values);
  }
  function paint() { facts(); paintScope(); }
  function change(mutator) {
    if (busy() || !draft || followsDefault()) return;
    mutator(draft);
    draft = normalize(draft);
    storeDraft();
    notice();
    paint();
  }
  function toggle(key, value, include) {
    const without = draft[key].filter(id => id !== value);
    draft[key] = include ? [...without,value] : without;
  }
  async function config() {
    if (working || !dialog.open) return;
    const epoch = generation, ticket = ++request;
    loading = true; paint();
    try {
      const data = await api('/lan/config');
      if (epoch !== generation || ticket !== request) return;
      indexCatalog(data.catalog); accept(data);
      if (readError) notice();
      readError = false;
    } catch (error) {
      if (epoch === generation && ticket === request) { readError = true; notice(error.message,true); }
    } finally {
      if (epoch === generation && ticket === request) { loading = false; paint(); }
    }
  }
  let polling = false;
  async function poll() {
    if (!dialog.open || loading || working || polling || !catalog) return;
    const epoch = generation, ticket = request;
    polling = true;
    try {
      const data = await api('/lan/status');
      if (epoch !== generation || ticket !== request || working) return;
      const before = JSON.stringify([scopeShown(),target,metadata?.inherit]);
      accept(data);
      if (readError) { readError = false; notice(); }
      facts();
      if (before !== JSON.stringify([scopeShown(),target,metadata?.inherit])) paintScope();
    } catch (error) {
      if (epoch === generation && ticket === request && !working) { readError = true; notice(error.message,true); }
    } finally { polling = false; }
  }
  async function open() {
    showDialog('#lan-dialog');
    const epoch = ++generation;
    if (!draft || storageKey !== storageName()) {
      storageKey = storageName();
      status = catalog = base = draft = revision = metadata = original = null;
      try { target = localStorage.getItem(storageKey + '.target') || ''; } catch (_) { target = ''; }
      restoreDraft();
    }
    notice(); paint();
    if (working) await working.catch(() => {});
    if (epoch !== generation || !dialog.open) return;
    await config();
    if (epoch === generation && dialog.open) { clearInterval(timer); timer = setInterval(poll,4000); }
  }
  async function control(action) {
    if (busy()) return;
    const device = currentDevice();
    let payload;
    if (action === 'save' && target) {
      if (!device || conflict() || !metadata.name.trim() || Array.from(metadata.name.trim()).length>48) return;
      action = 'setDevice';
      payload = {action,device:target,deviceRevision:revision,name:metadata.name.trim(),
        upload:metadata.upload,deviceScope:metadata.inherit ? null : normalize(draft)};
    } else if (action === 'removeDevice') {
      if (!device || conflict()) return;
      payload = {action,device:target,deviceRevision:revision};
    } else if (action === 'save' || action === 'start') {
      if (conflict() || target && dirty()) return;
      payload = {action,scope:normalize(target ? status.scope : draft), revision:target ? status.revision : revision};
    } else payload = {action};
    ++request;
    notice();
    const submission = api('/lan/control',payload);
    working = submission;
    paint();
    let failure;
    try {
      const data = await submission;
      if (action === 'setDevice' || !target && (action === 'save' || action === 'start')) {
        draft = base = original = metadata = null;
      }
      accept(data);
      notice(({setDevice:'设备设置已保存',removeDevice:'已撤销此设备的配对',save:'共享范围已保存',start:'共享已开启',stop:'共享已停止',newcode:'已生成新配对码',revoke:'已撤销全部设备配对'})[action]);
    } catch (error) {
      failure = error; notice(error.message,true);
    } finally {
      working = null; paint();
    }
    if (failure && dialog.open) await config();
  }
  el('settings-button').addEventListener('click',open);
  dialog.addEventListener('close',() => {
    ++generation; ++request; clearInterval(timer); loading = false;
    clearQR();
  });
  el('refresh').onclick = config;
  for (const key of ['start','stop','save']) el(key).onclick = () => control(key);
  el('newcode').onclick = () => control('newcode');
  el('revoke').onclick = async () => {
    if (await confirmAction({title:'撤销全部设备配对？',message:'已配对设备将失去局域网读取权限。再次连接需要新的配对码。',ok:'撤销全部'})) {
      await control('revoke');
    }
  };
  function clearQR() {
    ++qrRequest; qrPending = false;
    el('qr-panel').hidden = true;
    el('qr-image').removeAttribute('src');
    el('qr').setAttribute('aria-expanded','false');
    el('qr').textContent = '扫码安装';
  }
  el('qr').onclick = async () => {
    if (!el('qr-panel').hidden) { clearQR(); return; }
    const url = el('install-url').value;
    if (!url || qrPending) return;
    const ticket = ++qrRequest;
    qrPending = true; el('qr').disabled = true;
    try {
      const data = await api('/lan/qr');
      if (!dialog.open || ticket !== qrRequest || url !== el('install-url').value) return;
      if (url !== data.url || typeof data.image !== 'string' || !/^data:image\/png;base64,[A-Za-z0-9+/]+=*$/.test(data.image)) {
        throw Error('二维码与当前地址不匹配，请刷新后重试');
      }
      el('qr-image').src = data.image;
      el('qr-panel').hidden = false;
      el('qr').setAttribute('aria-expanded','true');
      el('qr').textContent = '收起二维码';
    } catch (error) {
      if (dialog.open && ticket === qrRequest) notice(error.message,true);
    } finally {
      if (ticket === qrRequest) { qrPending = false; el('qr').disabled = !el('install-url').value; }
    }
  };
  el('copy-apk').onclick = async () => {
    const field = el('install-url');
    if (!field.value) return;
    try {
      if (!navigator.clipboard) throw Error();
      await navigator.clipboard.writeText(field.value);
      notice('安装包地址已复制');
    } catch (_) {
      field.focus(); field.select();
      notice(document.execCommand('copy') ? '安装包地址已复制' : '地址已选中，可按 ⌘C 复制');
    }
  };
  for (const mode of ['all','selected']) el('mode-' + mode).onchange = () => change(s => { s.mode = mode; });
  for (const k of Object.keys(kinds)) el('kind-' + k).onchange = e => change(() => toggle('kinds',k,e.target.checked));
  for (const name of ['files','collections']) el('tab-' + name).onclick = () => {
    tab = name; limit = 100; el('query').value = ''; el('items').scrollTop = 0; paintScope();
  };
  el('items').addEventListener('change', e => {
    const node = e.target;
    const c = node.dataset.lanCollection, f = node.dataset.lanFile;
    if (c !== undefined) change(() => toggle('collections',c,node.checked));
    if (f !== undefined) change(() => { toggle('files',f,node.value === 'include'); toggle('excluded',f,node.value === 'exclude'); });
  });
  el('clear').onclick = () => change(s => { s.mode = 'selected'; s.collections = []; s.files = []; s.excluded = []; });
  function filter() { limit = 100; el('items').scrollTop = 0; paintScope(); }
  el('query').oninput = filter;
  el('file-filter').onchange = filter;
  el('more').onclick = () => { limit += 100; paintScope(); };
  el('device').onchange = e => { if (!busy()) selectTarget(e.target.value); };
  el('device-name').oninput = e => {
    if (busy() || !metadata) return;
    metadata.name = e.target.value; storeDraft(); notice(); facts();
  };
  el('device-upload').onchange = e => {
    if (busy() || !metadata) return;
    metadata.upload = e.target.checked; storeDraft(); notice(); facts();
  };
  el('device-inherit').onchange = e => {
    if (busy() || !metadata) return;
    if (!e.target.checked && original.inherit && same(draft,base)) draft = normalize(status.scope);
    metadata.inherit = e.target.checked; storeDraft(); notice(); paint();
  };
  el('remove-device').onclick = async () => {
    const saved = currentDevice();
    if (!saved || busy() || conflict()) return;
    if (await confirmAction({title:'撤销此设备的配对？',message:'「' + saved.name + '」将失去读取、同步和上传权限。再次连接需要新的配对码。',ok:'撤销此设备'})) {
      if (target === saved.id && currentDevice()?.revision === saved.revision) await control('removeDevice');
      else notice('设备已变更，请核对后再操作。',true);
    }
  };
  el('keep-draft').onclick = () => {
    const device = currentDevice();
    base = normalize(device?.scope ?? status.scope); revision = device ? device.revision : status.revision;
    original = device ? deviceMeta(device) : null;
    storeDraft(); notice('草稿已保留，核对后可保存'); paint();
  };
  el('use-latest').onclick = () => {
    draft = base = metadata = original = null; accept(status);
    notice('已载入最新设置'); paint();
  };
})();
