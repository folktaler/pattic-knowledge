// Beside the India Grants site.js: the AI prompt, a Share fallback and the language list.
const toast = (text, variant) => ot.toast(text, '', {variant, placement: 'top-center'});

// Links to Ghost's own windows, eg: pattic.org/#/portal/account, lead to the home page. Once that is this site's, Ghost has them elsewhere.
const portal = document.querySelector('[data-portal]');
if (portal && ['#/portal', '#/search', '#/feedback/'].some(start => location.hash.startsWith(start))) location.replace(portal.dataset.portal + location.hash);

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

// Cloudflare's check of whoever uses the form in root, which gets the class "plain" while its script or its check cannot run. arrived: called
// when the script is there, and when a check that could not run has passed after all.
const turnstileCheck = (root, sitekey, arrived) => {
  const box = root.querySelector('[data-turnstile]');
  let widget, token = '', asking = false, broken = false, give = () => {};
  const plain = () => { broken = true; root.classList.add('plain'); give(''); };
  // Only the class that this check gave: the newsletter box also gives it when pattic.org is busy.
  const mended = () => { if (broken) { broken = false; root.classList.remove('plain'); arrived(); } };
  const start = () => {
    if (start.done) return;
    start.done = true;
    const script = document.createElement('script');
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
    script.onerror = plain;
    script.onload = () => {
      // It may come after the wait was over.
      broken = false;
      root.classList.remove('plain');
      arrived();
      widget = turnstile.render(box, {
        sitekey,
        appearance: 'interaction-only',  // Most readers never see it.
        size: box.clientWidth < 300 ? 'compact' : 'flexible',
        theme: document.documentElement.dataset.theme || 'auto',
        'response-field': false,
        // Cloudflare tries again by itself after an error, so this may come after one.
        callback: (value) => { token = value; asking = false; mended(); give(value); },
        'expired-callback': () => { token = ''; turnstile.reset(widget); },
        'before-interactive-callback': () => { asking = true; },
        'after-interactive-callback': () => { asking = false; },
        'timeout-callback': () => { asking = false; give(''); },
        'error-callback': () => { plain(); return true; },
      });
    };
    document.head.append(script);
  };
  // Waits 20 seconds for a token, for Cloudflare's script and check can be slow to arrive, or for as long as Cloudflare is
  // asking the reader something. Without an answer by then it is null: no check has failed.
  const ready = () => token || new Promise((resolve) => {
    const timer = setInterval(() => { if (!asking) give(null); }, 20000);
    give = (value) => { clearInterval(timer); resolve(value); };
  });
  // A token works once.
  const used = (again) => {
    token = '';
    if (again && widget !== undefined) turnstile.reset(widget);
  };
  return {start, ready, used, token: () => token, arrived: () => widget !== undefined};
};

// The newsletter box. The server checks Cloudflare's token and asks pattic.org to send its confirmation email. Nothing is
// fetched from Cloudflare until a reader starts to use the box.
const newsletter = document.querySelector('[data-newsletter]');
if (newsletter) {
  const form = newsletter.querySelector('form'), button = form.querySelector('button'), label = button.textContent;
  const message = document.getElementById('newsletter-message');
  const MESSAGES = {
    sent: 'Great! Check your inbox and click the link to confirm your subscription.',
    email: 'That address did not work — check it for a typo.',
    check: 'Security check failed. Try again.',
    failed: 'That did not go through. Trying again is safe.',
    // The link to pattic.org follows these two.
    busy: 'Too many sign-ups here at the moment. Subscribe on pattic.org, or try again later.',
    stalled: 'That did not go through. Subscribe on pattic.org, or try again later.',
  };
  const check = turnstileCheck(newsletter, newsletter.dataset.newsletter, () => { message.hidden = true; });
  form.addEventListener('focusin', check.start);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (button.ariaDisabled) return;
    check.start();
    message.hidden = true;
    button.ariaDisabled = 'true';
    button.textContent = 'Sending…';
    let result = 'failed', given = null;
    try {
      given = await check.ready();
      if (newsletter.classList.contains('plain')) return;
      if (given === null) {
        if (!check.arrived()) result = 'stalled';
      } else {
        const body = new URLSearchParams({email: form.email.value, token: given});
        const response = await fetch(form.action, {method: 'POST', body, signal: AbortSignal.timeout(20000)});
        result = (await response.json()).result;
      }
    } catch {
      // No connection, or an answer that is not ours.
    } finally {
      button.ariaDisabled = null;
      button.textContent = label;
    }
    message.textContent = MESSAGES[result] || MESSAGES.failed;
    message.hidden = false;
    form.hidden = result === 'sent';
    newsletter.classList.toggle('plain', result === 'busy' || result === 'stalled');
    if (result === 'email') form.email.focus(); else message.focus();
    // A check that is still running goes on.
    if (given !== null) check.used(result !== 'sent');
  });
}

// The form in Wagtail on the Ask a question page. The server checks the same token and answers with a page.
const question = document.querySelector('[data-question]');
if (question) {
  const form = question.querySelector('form'), button = form.querySelector('button'), label = button.textContent;
  const message = question.querySelector('[data-message]');
  const check = turnstileCheck(question, question.dataset.question, () => { message.hidden = true; });
  const free = () => { button.ariaDisabled = null; button.textContent = label; };
  // With the class "typed" the form stays in sight whatever happens to the check. The server gives it to a form that it sends back.
  const typed = () => question.classList.add('typed');
  form.addEventListener('input', typed);
  check.start();
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (button.ariaDisabled) return;
    message.hidden = true;
    button.ariaDisabled = 'true';
    button.textContent = 'Sending…';
    const token = check.token() || (question.classList.contains('plain') ? '' : await check.ready());
    if (token) {
      form.elements['cf-turnstile-response'].value = token;
      form.submit();
      return;
    }
    free();
    if (!check.arrived()) question.classList.add('plain');
    message.textContent = question.classList.contains('plain') ? 'That did not go through. Ask on pattic.org, or try again later.'
      : token === null ? 'That did not go through. Trying again is safe.' : 'Security check failed. Try again.';
    message.hidden = false;
    message.focus();
    if (token === '') check.used(true);
  });
  addEventListener('pageshow', (event) => {
    // What the browser filled in again after a reload.
    if ([...form.elements].some((field) => 'defaultValue' in field && field.value !== field.defaultValue)) typed();
    // Back from the next page, eg: when there was no connection.
    if (!event.persisted) return;
    free();
    check.used(true);
  });
}
