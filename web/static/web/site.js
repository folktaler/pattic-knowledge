import { autocomp } from './vendor/autocomp.js';
import './bookmarks.js';

document.addEventListener('DOMContentLoaded', () => {
  const tabs = document.querySelector('#calendar-views');
  if (!tabs) return;
  const mobile = matchMedia('(max-width: 768px)');
  let view = 'month';
  try { view = localStorage.getItem('calendar-view') || view; } catch (e) {}
  const updateView = () => { tabs.activeIndex = mobile.matches || view === 'agenda' ? 1 : 0; };
  updateView();
  mobile.addEventListener('change', updateView);
  tabs.addEventListener('ot-tab-change', (event) => {
    if (mobile.matches) return;
    view = event.detail.index === 1 ? 'agenda' : 'month';
    try { localStorage.setItem('calendar-view', view); } catch (e) {}
  });
});

for (const shareButton of document.querySelectorAll('[data-share]')) {
  if (typeof navigator.share !== 'function') continue;
  shareButton.hidden = false;
  // Mobile browsers can pass the tap that dismisses a native <select> picker (eg: "Sort by") through
  // to whatever is underneath. Only act on taps that started on the button while no picker was open.
  // Keyboard activation (detail 0) has no pointerdown.
  let armed = false;
  shareButton.addEventListener('pointerdown', () => {
    const active = document.activeElement;
    armed = active?.tagName !== 'SELECT';
    if (!armed) active.blur();
  });
  shareButton.addEventListener('click', async (event) => {
    const ok = armed || event.detail === 0;
    armed = false;
    if (!ok) return;
    shareButton.disabled = true;
    try {
      await navigator.share({title: document.title, url: location.href});
    } catch (error) {
      if (error.name !== 'AbortError') {
        ot.toast('Could not share this page. Please use your browser’s share menu.', '', {variant: 'error', placement: 'top-center'});
      }
    } finally {
      shareButton.disabled = false;
    }
  });
}

const copyApi = document.querySelector('[data-copy-api]');
copyApi?.addEventListener('focus', () => copyApi.select());
document.querySelector('[data-copy-api-button]')?.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(`Quickly study this API/MCP so that we can explore research grants. Once ready, prompt me as a grant discovery assistant: ${copyApi.value.trim()}`);
    ot.toast('Prompt copied. Paste into your AI agent', '', {variant: 'success', placement: 'top-center'});
  } catch {
    ot.toast('Could not copy the prompt. Please try again.', '', {variant: 'error', placement: 'top-center'});
  }
});

// Theme: auto → light → dark → auto. No stored value follows the system.
const themes = ['auto', 'light', 'dark'];
const root = document.documentElement;
const themeSwitches = document.querySelectorAll('[data-theme-switch]');
const setTheme = (theme, store) => {
  if (store) {
    try {
      if (theme === 'auto') localStorage.removeItem('theme'); else localStorage.setItem('theme', theme);
    } catch (e) {}
  }
  if (theme === 'auto') delete root.dataset.theme; else root.dataset.theme = theme;
  themeSwitches.forEach((el) => { el.title = el.ariaLabel = `Theme: ${theme}. Switch theme`; });
};
setTheme(root.dataset.theme || 'auto');
themeSwitches.forEach((el) => el.addEventListener('click', () => {
  setTheme(themes[(themes.indexOf(root.dataset.theme || 'auto') + 1) % themes.length], true);
}));

// Filters apply as soon as a box is ticked. Empty fields stay out of the URL.
const filterForm = document.querySelector('#filters');
// Remember each section across grant listings and page reloads.
filterForm?.querySelectorAll('[data-filter-section]').forEach((section) => {
  const key = `grant-filter-section:${section.dataset.filterSection}`;
  try {
    const saved = localStorage.getItem(key);
    if (saved !== null) section.open = saved === 'open';
  } catch (e) {}
  section.addEventListener('toggle', () => {
    try { localStorage.setItem(key, section.open ? 'open' : 'closed'); } catch (e) {}
  });
});
const fundingCurrency = filterForm?.querySelector('[data-funding-currency]');
if (fundingCurrency) {
  const params = new URLSearchParams(location.search);
  const rememberCurrency = () => {
    try { localStorage.setItem('funding-currency', fundingCurrency.value); } catch (e) {}
  };
  // Shared URLs win. Older amount-filter URLs without a currency mean INR.
  if (!params.has('currency') && !params.has('min') && !params.has('max')) {
    try {
      const saved = localStorage.getItem('funding-currency');
      if ([...fundingCurrency.options].some((option) => option.value === saved)) fundingCurrency.value = saved;
    } catch (e) {}
  }
  if (params.has('currency')) rememberCurrency();
  fundingCurrency.addEventListener('change', rememberCurrency);
}
filterForm?.addEventListener('change', (event) => {
  if (event.target.matches('input[type="checkbox"], input[type="radio"]')) filterForm.requestSubmit();
});
filterForm?.addEventListener('submit', () => {
  for (const el of filterForm.elements) {
    if (el.name && !el.value) el.disabled = true;
  }
});

const sortSelect = document.querySelector('[data-sort]');
sortSelect?.addEventListener('change', () => {
  filterForm.elements.sort.value = sortSelect.value;
  filterForm.requestSubmit();
});

// Small screens: the sidebar folds behind a toggle.
const filterToggle = document.querySelector('[data-filter-toggle]');
if (filterToggle) {
  const filters = document.getElementById(filterToggle.getAttribute('aria-controls'));
  filterToggle.hidden = false;
  filters.classList.add('collapsible');
  filterToggle.addEventListener('click', () => {
    const expanded = filterToggle.getAttribute('aria-expanded') !== 'true';
    filterToggle.setAttribute('aria-expanded', String(expanded));
    filters.classList.toggle('expanded', expanded);
  });
}

// Narrow long option lists as you type.
document.addEventListener('input', (event) => {
  const input = event.target.closest('[data-facet-search]');
  if (!input) return;
  const needle = input.value.trim().toLowerCase();
  for (const option of input.closest('fieldset').querySelectorAll('.facet-option')) {
    option.hidden = needle !== '' && !option.textContent.toLowerCase().includes(needle);
  }
});

// Type-ahead. Header and home page boxes search the whole site; a listing's sidebar box sends its
// filters along to the listing itself (?format=json), so suggestions match what Enter would show.
for (const input of document.querySelectorAll('[data-suggest]')) {
  const cache = new Map();
  let controller;
  autocomp(input, {
    autoSelect: false,
    onQuery: async (val) => {
      const q = val.trim();
      if (q.length < 2) return [];
      const url = new URL(input.dataset.suggest, location.href);
      for (const [key, value] of new FormData(input.form)) {
        if (value && key !== 'q') url.searchParams.append(key, value);
      }
      url.searchParams.set('q', q);
      if (cache.has(url.href)) return cache.get(url.href);
      controller?.abort();
      controller = new AbortController();
      try {
        const response = await fetch(url, {signal: controller.signal});
        const results = response.ok ? await response.json() : [];
        cache.set(url.href, results);
        return results;
      } catch {
        return [];
      }
    },
    onRender: (item) => {
      // Same markup as the org-icon include.
      const el = (tag, props) => Object.assign(document.createElement(tag), props);
      const row = el('a', {href: item.url, className: 'unstyled'});
      const icon = row.appendChild(el('span'));
      const figure = icon.appendChild(el('figure', {className: 'org-icon'}));
      figure.dataset.variant = 'avatar';
      if (item.icon) figure.appendChild(el('img', {src: item.icon, alt: '', loading: 'lazy'}));
      const title = row.appendChild(el('span', {textContent: item.title}));
      if (item.badge) title.append(' ', el('span', {className: 'badge outline', textContent: item.badge}));
      if (item.subtitle) row.appendChild(el('small', {textContent: item.subtitle}));
      return row;
    },
    onSelect: (item) => {
      location.href = item.url;
      return input.value;
    },
  });
}

// Corrections. Turnstile loads only when the dialog is first opened, so reading a page makes no third-party requests.
const correctionForm = document.querySelector('[data-correction-form]');
if (correctionForm) {
  const dialog = correctionForm.closest('dialog');
  const status = correctionForm.querySelector('[data-correction-status]');
  const submit = correctionForm.querySelector('[type=submit]');

  document.querySelector('[data-correction-open]').addEventListener('click', () => {
    if (document.querySelector('script[data-turnstile]')) return;
    const script = Object.assign(document.createElement('script'),
      {src: 'https://challenges.cloudflare.com/turnstile/v0/api.js', async: true});
    script.dataset.turnstile = '';
    document.head.append(script);
  });
  dialog.addEventListener('close', () => { status.hidden = true; });

  correctionForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    submit.disabled = true;
    let message = 'Could not send the correction. Please try again.';
    try {
      const response = await fetch(correctionForm.action, {method: 'POST', body: new FormData(correctionForm), credentials: 'same-origin'});
      const data = await response.json().catch(() => ({}));
      if (response.ok) {
        message = '';
        correctionForm.reset();
        dialog.close();
        ot.toast('Thank you. Your correction has been sent.', '', {variant: 'success', placement: 'top-center'});
      } else if (data.error) {
        message = data.error;
      }
    } catch { /* Network failure: keep the generic message. */ }
    if (message) {
      status.textContent = message;
      status.dataset.variant = 'error';
      status.hidden = false;
    }
    submit.disabled = false;
    window.turnstile?.reset();  // Tokens are single-use.
  });
}
