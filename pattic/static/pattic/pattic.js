// Beside the India Grants site.js: the AI prompt, a Share fallback and the language list.
const toast = (text, variant) => ot.toast(text, '', {variant, placement: 'top-center'});

// Links to Ghost's own windows, eg: pattic.org/#/portal/account, lead to the home page. Once that is this site's, Ghost has them elsewhere.
const portal = document.querySelector('[data-portal]');
if (portal && ['#/portal', '#/search', '#/feedback/'].some(start => location.hash.startsWith(start))) location.replace(portal.dataset.portal + location.hash);

// The address of the AI line copies the prompt, and says so in its own place for two seconds.
const agentUrl = document.querySelector('[data-agent-url]'), copyAgent = document.querySelector('[data-copy-agent]');
let copiedTimer;
const showCopied = (on) => {
  copyAgent.classList.toggle('copied', on);
  document.querySelector('[data-copy-status]').textContent = on ? 'Copied' : '';
};
copyAgent?.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(`Quickly study this API/MCP so that we can explore compliance for Indian non-profits. Once ready, prompt me as a compliance research assistant: ${agentUrl.textContent.trim()}`);
    showCopied(true);
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(showCopied, 2000, false);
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

// A menu of the header closes once the keyboard leaves it, so that it does not stay open over the page.
for (const menu of document.querySelectorAll('.nav-menu, .search-menu, .site-menu')) {
  menu.addEventListener('focusout', (event) => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.querySelector('[popover]').hidePopover();
  });
}

// The theme, kept where site.js and the script in the head of the page look for it. Auto keeps nothing and follows the device.
const themeButtons = document.querySelectorAll('[data-theme-set]');
const setTheme = (theme) => {
  const root = document.documentElement;
  if (theme === 'auto') delete root.dataset.theme; else root.dataset.theme = theme;
  try {
    if (theme === 'auto') localStorage.removeItem('theme'); else localStorage.setItem('theme', theme);
  } catch { /* Without storage the choice holds for this page. */ }
  for (const button of themeButtons) button.ariaPressed = String(button.dataset.themeSet === theme);
};
for (const button of themeButtons) button.addEventListener('click', () => setTheme(button.dataset.themeSet));
setTheme(document.documentElement.dataset.theme || 'auto');

// Google Translate remembers the language in this cookie, eg: /en/ta.
const current = () => decodeURIComponent(document.cookie.match(/(?:^|; )googtrans=([^;]*)/)?.[1] || '').split('/')[2] || 'en';
const languages = document.getElementById('languages'), myPattic = document.getElementById('my-pattic');
const showLanguage = (code) => {
  const button = languages.querySelector(`[data-language="${CSS.escape(code)}"]`) || languages.querySelector('[data-language="en"]');
  document.querySelector('[data-language-name]').textContent = button.textContent;
  for (const each of languages.querySelectorAll('[data-language]')) each.ariaCurrent = each === button ? 'true' : null;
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
    myPattic.hidePopover();
    if (button.dataset.language !== current()) translate(button.dataset.language);
  });
}
showLanguage(current());
// The buttons down the page that lead to all languages.
for (const button of document.querySelectorAll('[data-open-languages]')) {
  button.addEventListener('click', () => {
    languages.open = true;
    myPattic.showPopover();
    languages.querySelector('summary').focus();
  });
}

// The form on the Ask a question page, as Tally documents it: https://developers.tally.so/widgets/embeds
const ask = document.querySelector('[data-ask]');
if (ask) {
  const plain = (on) => ask.classList.toggle('plain', on);
  // Tally reports when the form is there. Until then nobody knows, so after 10 seconds the link to pattic.org is shown instead.
  const wait = setTimeout(plain, 10000, true);
  addEventListener('message', (event) => {
    if (event.origin !== 'https://tally.so' || !String(event.data).includes('Tally.FormLoaded')) return;
    clearTimeout(wait);
    plain(false);
  });
  const script = document.createElement('script');
  script.src = 'https://tally.so/widgets/embed.js';
  script.onload = () => Tally.loadEmbeds();
  script.onerror = () => plain(true);
  document.head.append(script);
}

// What the server says about a question that was sent: the thanks, or the first thing that is wrong. The page is new, so it takes the focus.
document.querySelector('.question-form :is([role=alert], [aria-invalid=true]), [data-sent]')?.focus();

// The newsletter box and the form in Wagtail on the Ask a question page. Cloudflare's widget stands in the form, as its documentation has it: it
// tries again and renews itself, puts its token in a field of the form and calls the functions that its data attributes name. The button
// is disabled while there is no token, and a token works once.
const checked = document.querySelector('[data-newsletter], [data-question]');
if (checked) {
  const form = checked.querySelector('form'), button = form.querySelector('button'), label = button.textContent;
  const message = checked.querySelector('[role=status]'), box = form.querySelector('.cf-turnstile');
  const MESSAGES = {
    sent: 'Great! Check your inbox and click the link to confirm your subscription.',
    email: 'That address did not work — check it for a typo.',
    check: 'Security check failed. Try again.',
    failed: 'That did not go through. Trying again is safe.',
    busy: 'Too many sign-ups here at the moment. Subscribe on pattic.org, or try again later.',
  };
  let sending = false, timer;

  // With the class "broken" or "busy" the link to pattic.org stands under the form.
  const broken = (on) => checked.classList.toggle('broken', on);
  // For a token. A script or a check that hangs says nothing, so after 10 seconds the link is shown.
  const waiting = () => { button.disabled = true; clearTimeout(timer); timer = setTimeout(broken, 10000, true); };
  window.checkPassed = () => { clearTimeout(timer); button.disabled = sending; broken(false); };
  window.checkExpired = waiting;
  window.checkFailed = () => { broken(true); return true; };  // True: it is dealt with.
  waiting();  // A browser may have brought back the button as it was before a reload.
  box.dataset.theme = document.documentElement.dataset.theme || 'auto';
  box.dataset.size = box.clientWidth < 300 ? 'compact' : 'flexible';
  document.head.append(Object.assign(document.createElement('script'), {
    src: 'https://challenges.cloudflare.com/turnstile/v0/api.js', async: true, onerror: window.checkFailed}));

  // The next token enables the button.
  const answered = () => { sending = false; button.textContent = label; waiting(); window.turnstile?.reset(); };

  // The server sends the confirmation email through pattic.org.
  const subscribe = async () => {
    let result = 'failed';
    try {
      const body = new URLSearchParams({email: form.email.value, token: form.elements['cf-turnstile-response'].value});
      const response = await fetch(form.action, {method: 'POST', body, signal: AbortSignal.timeout(20000)});
      result = (await response.json()).result;
    } catch { /* No connection, or an answer that is not ours. */ }
    if (result !== 'sent') answered();
    form.hidden = result === 'sent';
    checked.classList.toggle('busy', result === 'busy');
    message.textContent = MESSAGES[result] || MESSAGES.failed;
    message.hidden = false;
    if (result === 'email') form.email.focus(); else message.focus();
  };

  // A question goes the way of any form, and the server answers with a page.
  form.addEventListener('submit', (event) => {
    if (!form.elements['cf-turnstile-response']?.value) { event.preventDefault(); return; }
    sending = button.disabled = true;
    button.textContent = 'Sending…';
    message.hidden = true;
    if (!checked.matches('[data-newsletter]')) return;
    event.preventDefault();
    subscribe();
  });
  // Back from the next page.
  addEventListener('pageshow', (event) => { if (event.persisted && sending) answered(); });
}
