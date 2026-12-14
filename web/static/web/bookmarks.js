const toggle = document.querySelector('[data-bookmark]');
const menuToggle = document.querySelector('[data-bookmarks-toggle]');
const list = document.querySelector('[data-bookmark-list]');
const exportButton = document.querySelector('[data-bookmark-export]');
const clearButton = document.querySelector('[data-bookmark-clear]');
const url = new URL(location.pathname, location.origin).href;
let items = [];

async function init() {
  const db = await new Promise((resolve, reject) => {
    const request = indexedDB.open('india-grants-bookmarks', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('bookmarks', {keyPath: 'url'});
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });

  const query = (method, value) => new Promise((resolve, reject) => {
    const transaction = db.transaction('bookmarks', method === 'getAll' ? 'readonly' : 'readwrite');
    const request = transaction.objectStore('bookmarks')[method](value);
    transaction.oncomplete = () => resolve(request.result);
    transaction.onabort = () => reject(transaction.error);
  });

  const refresh = async () => {
    items = (await query('getAll')).sort((a, b) => a.title.localeCompare(b.title));
    list.replaceChildren(...items.map((item) => {
      const link = document.createElement('a');
      link.href = item.url;
      link.title = item.title;
      link.setAttribute('aria-label', item.title);
      link.className = 'unstyled';
      link.setAttribute('role', 'menuitem');
      link.tabIndex = -1;
      const icon = document.createElement('figure');
      icon.className = 'org-icon';
      icon.dataset.variant = 'avatar';
      icon.setAttribute('aria-hidden', 'true');
      if (item.icon) {
        const image = Object.assign(document.createElement('img'), {src: item.icon, alt: '', loading: 'lazy'});
        icon.append(image);
      } else {
        icon.append(menuToggle.querySelector('svg').cloneNode(true));
      }
      const title = Object.assign(document.createElement('span'), {className: 'bookmark-title', textContent: item.title});
      link.append(icon, title);
      return link;
    }));
    document.querySelector('[data-bookmark-count]').textContent = items.length;
    menuToggle.closest('ot-dropdown').hidden = items.length === 0;
    menuToggle.setAttribute('aria-label', `Bookmarks (${items.length})`);
    exportButton.disabled = clearButton.disabled = items.length === 0;
    if (toggle) {
      const saved = items.some((item) => item.url === url);
      toggle.setAttribute('aria-pressed', String(saved));
      toggle.setAttribute('aria-label', saved ? 'Bookmarked. Remove bookmark for this page' : 'Bookmark this page');
      toggle.querySelector('[data-bookmark-label]').textContent = saved ? 'Bookmarked' : 'Bookmark';
      toggle.disabled = false;
    }
    menuToggle.disabled = false;
  };

  const update = async (method, value) => {
    if (toggle) toggle.disabled = true;
    clearButton.disabled = true;
    try {
      await query(method, value);
      await refresh();
      document.querySelector('[data-bookmark-status]').textContent = method === 'clear' ? 'All bookmarks cleared.' : method === 'put' ? 'Page bookmarked.' : 'Bookmark removed.';
    } catch {
      ot.toast('Could not update bookmarks. Please try again.', '', {variant: 'error', placement: 'top-center'});
    } finally {
      if (toggle) toggle.disabled = false;
      clearButton.disabled = items.length === 0;
    }
  };

  const swoosh = () => {
    const source = toggle.querySelector('svg');
    const target = menuToggle.querySelector('svg');
    const from = source.getBoundingClientRect();
    const to = target.getBoundingClientRect();
    if (!to.width || matchMedia('(prefers-reduced-motion: reduce)').matches) return;

    const icon = source.cloneNode(true);
    icon.classList.add('bookmark-swoosh');
    Object.assign(icon.style, {left: `${from.x}px`, top: `${from.y}px`});
    document.body.append(icon);

    const [dx, dy] = [to.x + to.width / 2 - from.x - from.width / 2, to.y + to.height / 2 - from.y - from.height / 2];
    icon.animate([
      {transform: 'none', opacity: 1},
      {transform: `translate(${dx}px, ${dy}px) scale(0.5)`, opacity: 0.4},
    ], {duration: 550, easing: 'cubic-bezier(.4, 0, .2, 1)'}).finished.then(() => {
      icon.remove();
      target.animate([{scale: 1}, {scale: 1.35}, {scale: 1}], {duration: 320, easing: 'ease-out'});
    });
  };

  toggle?.addEventListener('click', async () => {
    if (toggle.getAttribute('aria-pressed') === 'true') return update('delete', url);
    await update('put', {url, title: toggle.dataset.bookmarkTitle.trim(), icon: toggle.dataset.bookmarkIcon});
    if (toggle.getAttribute('aria-pressed') === 'true') swoosh();
  });
  clearButton.addEventListener('click', () => {
    clearButton.disabled = true;
    menuToggle.focus();
    document.getElementById('bookmarks').hidePopover();
    const confirmation = ot.toast.el(document.getElementById('bookmark-clear-confirm'), {duration: 0, placement: 'bottom-center'});
    const cancel = () => {
      ot.toast.clear('bottom-center');
      clearButton.disabled = false;
      menuToggle.focus();
    };
    confirmation.querySelector('[data-bookmark-cancel]').addEventListener('click', cancel);
    confirmation.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        cancel();
      }
    });
    confirmation.querySelector('[data-bookmark-confirm]').addEventListener('click', async (event) => {
      event.currentTarget.disabled = true;
      await update('clear');
      ot.toast.clear('bottom-center');
      (toggle || document.querySelector('.brand')).focus();
    });
    confirmation.querySelector('[data-bookmark-cancel]').focus();
  });
  exportButton.addEventListener('click', () => {
    const text = items.map((item) => `## ${item.title}\n${item.url}`).join('\n\n') + '\n';
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([text], {type: 'text/plain;charset=utf-8'}));
    link.download = 'india-grants-bookmarks.txt';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });
  await refresh();
}

init().catch(() => {
  ot.toast('Bookmarks are unavailable. Please allow browser storage.', '', {variant: 'error', placement: 'top-center'});
});
