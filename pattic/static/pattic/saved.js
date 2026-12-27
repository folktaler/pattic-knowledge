// Saved items, in place of the India Grants bookmarks.js: the same browser database and records, but with a Save button
// on every list row, the kind and law of each item, and a page that lists them. Nothing leaves the browser.
const buttons = document.querySelectorAll('[data-save]');
const page = document.querySelector('[data-saved-page]');
const KINDS = {qa: ['Q&A', 'qa'], announcement: ['Announcement', 'an'], deadline: ['Deadline', 'dl'], course: ['Course', 'co'], concept: ['Concept', 'cn']};
const absolute = (path) => new URL(path, location.origin).href;

const open = () => new Promise((resolve, reject) => {
  const request = indexedDB.open('india-grants-bookmarks', 1);
  request.onupgradeneeded = () => request.result.createObjectStore('bookmarks', {keyPath: 'url'});
  request.onsuccess = () => resolve(request.result);
  request.onerror = () => reject(request.error);
});

const failed = (text) => ot.toast(text, '', {variant: 'error', placement: 'top-center'});

async function init() {
  const db = await open();
  let items = [];

  const query = (method, value) => new Promise((resolve, reject) => {
    const transaction = db.transaction('bookmarks', method === 'getAll' ? 'readonly' : 'readwrite');
    const request = transaction.objectStore('bookmarks')[method](value);
    transaction.oncomplete = () => resolve(request.result);
    transaction.onabort = () => reject(transaction.error);
  });

  const row = (item) => {
    const el = page.querySelector('[data-saved-row]').content.cloneNode(true);
    const link = el.querySelector('h3 a');
    link.href = item.url;
    link.textContent = item.title;
    const [label, name] = KINDS[item.kind] || ['', ''];
    const parts = {'[data-kind]': label, '[data-law]': item.law,
      '[data-saved-at]': item.savedAt && `Saved ${new Date(item.savedAt).toLocaleDateString('en-GB', {day: 'numeric', month: 'short', year: 'numeric'})}`};
    for (const [selector, text] of Object.entries(parts)) {
      if (text) el.querySelector(selector).textContent = text; else el.querySelector(selector).remove();
    }
    if (label) el.querySelector('[data-kind]').className = `kind kind-${name}`;
    const remove = el.querySelector('[data-remove]');
    remove.setAttribute('aria-label', `Remove ${item.title}`);
    remove.addEventListener('click', () => update('delete', item.url));
    return el;
  };

  const refresh = async () => {
    items = (await query('getAll')).sort((a, b) => (b.savedAt || '').localeCompare(a.savedAt || ''));
    const urls = new Set(items.map((item) => item.url));
    document.querySelector('[data-saved-count]').textContent = items.length || '';
    for (const button of buttons) {
      const saved = urls.has(absolute(button.dataset.url));
      button.setAttribute('aria-pressed', String(saved));
      button.title = saved ? 'Saved' : 'Save';
      const label = button.querySelector('[data-save-label]');
      if (label) label.textContent = button.title;
      button.disabled = false;
    }
    if (page) {
      page.querySelector('[data-saved-list]').replaceChildren(...items.map(row));
      page.querySelector('[data-saved-actions]').hidden = items.length === 0;
      document.querySelector('[data-saved-summary]').textContent =
        items.length ? `${items.length} item${items.length === 1 ? '' : 's'} saved on this browser.` : 'Nothing saved on this browser yet.';
    }
  };

  const update = async (method, value) => {
    try {
      await query(method, value);
      await refresh();
      document.querySelector('[data-saved-status]').textContent = {put: 'Saved.', delete: 'Removed.', clear: 'All saved items cleared.'}[method];
    } catch {
      failed('Could not update your saved items. Please try again.');
    }
  };

  for (const button of buttons) {
    button.addEventListener('click', () => {
      const {url, title, kind, law} = button.dataset;
      if (button.getAttribute('aria-pressed') === 'true') return update('delete', absolute(url));
      update('put', {url: absolute(url), title, icon: '', kind, law, savedAt: new Date().toISOString()});
    });
  }
  page?.querySelector('[data-saved-clear]').addEventListener('click', async () => {
    await update('clear');
    document.getElementById('clear-saved').close();
  });
  page?.querySelector('[data-saved-export]').addEventListener('click', () => {
    const text = items.map((item) => `## ${item.title}\n${item.url}`).join('\n\n') + '\n';
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([text], {type: 'text/plain;charset=utf-8'}));
    link.download = 'pattic-saved.txt';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });
  await refresh();
}

init().catch(() => {
  if (page || buttons.length) failed('Saving is unavailable. Please allow browser storage.');
});
