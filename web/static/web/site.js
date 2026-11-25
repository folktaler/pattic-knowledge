// Theme: auto → light → dark → auto. No stored value follows the system.
const themes = ['auto', 'light', 'dark'];
document.querySelector('[data-theme-switch]')?.addEventListener('click', () => {
  const current = document.documentElement.dataset.theme || 'auto';
  const next = themes[(themes.indexOf(current) + 1) % themes.length];
  try {
    if (next === 'auto') localStorage.removeItem('theme'); else localStorage.setItem('theme', next);
  } catch (e) {}
  if (next === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = next;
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
