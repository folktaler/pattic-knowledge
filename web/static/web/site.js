// Theme: auto → light → dark → auto. No stored value follows the system.
const themes = ['auto', 'light', 'dark'];
const themeSwitch = document.querySelector('[data-theme-switch]');
const labelTheme = (theme) => {
  themeSwitch.title = themeSwitch.ariaLabel = `Theme: ${theme}. Switch theme`;
};
if (themeSwitch) labelTheme(document.documentElement.dataset.theme || 'auto');
themeSwitch?.addEventListener('click', () => {
  const current = document.documentElement.dataset.theme || 'auto';
  const next = themes[(themes.indexOf(current) + 1) % themes.length];
  try {
    if (next === 'auto') localStorage.removeItem('theme'); else localStorage.setItem('theme', next);
  } catch (e) {}
  if (next === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = next;
  labelTheme(next);
});

// Filters apply as soon as a box is ticked. Empty fields stay out of the URL.
const filterForm = document.querySelector('#filters');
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
