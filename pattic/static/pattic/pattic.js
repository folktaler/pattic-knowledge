// Beside the India Grants site.js: the AI prompt, a Share fallback and the language list.
const toast = (text, variant) => ot.toast(text, '', {variant, placement: 'top-center'});

const agentUrl = document.querySelector('[data-agent-url]');
agentUrl?.addEventListener('focus', () => agentUrl.select());
document.querySelector('[data-copy-agent]')?.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(`Quickly study this API/MCP so that we can explore compliance for Indian non-profits. Once ready, prompt me as a compliance research assistant: ${agentUrl.value.trim()}`);
    toast('Prompt copied. Paste into your AI agent', 'success');
  } catch {
    toast('Could not copy the prompt. Please try again.', 'error');
  }
});

// site.js shows Share only where the browser has its own share menu. Elsewhere it copies the link.
if (typeof navigator.share !== 'function') {
  for (const button of document.querySelectorAll('[data-share]')) {
    button.hidden = false;
    button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(location.href);
        toast('Link copied', 'success');
      } catch {
        toast('Could not copy the link. Please copy it from the address bar.', 'error');
      }
    });
  }
}

// Google Translate remembers the language in this cookie, eg: /en/ta.
const current = () => decodeURIComponent(document.cookie.match(/(?:^|; )googtrans=([^;]*)/)?.[1] || '').split('/')[2] || 'en';
const showLanguage = (code) => {
  const button = document.querySelector(`#languages [data-language="${CSS.escape(code)}"]`);
  document.querySelector('[data-language-name]').textContent = (button || document.querySelector('#languages [data-language="en"]')).textContent;
};
const translate = (code) => {
  const select = document.querySelector('#google_translate_element select');
  if (code === 'en') {
    // The widget has no way back to the original, so forget the choice and load the page again.
    const parts = location.hostname.split('.');
    for (const domain of ['', ...parts.map((_, i) => `; domain=.${parts.slice(i).join('.')}`)]) {
      document.cookie = `googtrans=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/${domain}`;
    }
    location.reload();
  } else if (![...(select?.options || [])].some((option) => option.value === code)) {
    toast('Google Translate is not available right now.', 'error');
  } else {
    select.value = code;
    select.dispatchEvent(new Event('change'));
    showLanguage(code);
  }
};
for (const button of document.querySelectorAll('[data-language]')) {
  button.addEventListener('click', () => {
    document.getElementById('languages').hidePopover();
    if (button.dataset.language !== current()) translate(button.dataset.language);
  });
}
showLanguage(current());
