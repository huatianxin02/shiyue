(() => {
  'use strict';
  const root = document.documentElement;
  const groups = [
    {attr:'paperSize', label:'字号', items:[['small','小'],['medium','中'],['large','大']]},
    {attr:'paperTheme', label:'纸色', items:[['light','纸白'],['sepia','羊皮纸'],['dark','夜读']]}
  ];
  const controls = [];
  let pending = Promise.resolve();
  function nativeTheme() {
    window.webkit?.messageHandlers?.native?.postMessage({action:'paper-theme', theme:root.dataset.paperTheme || 'light'});
  }
  nativeTheme();
  function select(attr, value) {
    document.dispatchEvent(new Event('paper-before-appearance'));
    root.dataset[attr] = value;
    if (attr === 'paperTheme') nativeTheme();
    controls.forEach(({button, field, key}) => button.setAttribute('aria-pressed', String(root.dataset[field] === key)));
    document.dispatchEvent(new Event('paper-appearance'));
    const params = {theme:root.dataset.paperTheme, size:root.dataset.paperSize};
    pending = pending.then(() => api('/reader/appearance', params)).catch(error => toast(error.message, true));
  }
  for (const holder of document.querySelectorAll('[data-appearance]')) {
    for (const {attr, label, items} of groups) {
      const set = document.createElement('div');
      set.className = 'paper-segment';
      set.setAttribute('role','group');
      set.setAttribute('aria-label', label);
      const caption = document.createElement('span');
      caption.className = 'paper-control-label';
      caption.textContent = label;
      holder.append(caption, set);
      root.dataset[attr] ||= attr === 'paperSize' ? 'medium' : 'light';
      for (const [key, text] of items) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = text;
        button.setAttribute('aria-pressed', String(root.dataset[attr] === key));
        button.addEventListener('click', () => select(attr, key));
        controls.push({button, field:attr, key});
        set.append(button);
      }
    }
  }
})();
