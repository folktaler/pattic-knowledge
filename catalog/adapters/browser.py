"""Bounded Chromium fallback; challenge pages are never source documents."""
import base64
import os
import re
import shutil
from email.message import Message
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ..http import cooldown, pace, retry_delay

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36'
HEADERS = {
    'User-Agent': USER_AGENT,
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Sec-CH-UA': '"Chromium";v="142", "Google Chrome";v="142", "Not_A Brand";v="99"',
    'Sec-CH-UA-Mobile': '?0', 'Sec-CH-UA-Platform': '"Windows"',
    'Sec-Fetch-Dest': 'document', 'Sec-Fetch-Mode': 'navigate',
    'Sec-Fetch-Site': 'none', 'Sec-Fetch-User': '?1', 'Upgrade-Insecure-Requests': '1',
}


class SourceBlocked(ValueError):
    """The source still denies access after the bounded browser attempt."""


def challenged(body, headers):
    if headers.get('cf-mitigated', '').lower() == 'challenge':
        return True
    if 'html' not in headers.get('Content-Type', '').lower():
        return False
    soup = BeautifulSoup(body, 'html.parser')
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    return bool(re.search(r'^(just a moment|attention required|access denied|error 403|403 forbidden|verify you are human)\b', title, re.I)
                or soup.select_one('#challenge-form, #cf-challenge-running'))


def fetch(url, profile, user_agent=USER_AGENT):
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            profile, executable_path=shutil.which('chromium'), headless=True,
            user_agent=user_agent, locale='en-US', accept_downloads=True,
            args=['--disable-dev-shm-usage'],
            env={**os.environ, 'XDG_CONFIG_HOME': profile, 'XDG_CACHE_HOME': profile})
        try:
            page = context.pages[0] if context.pages else context.new_page()
            session = context.new_cdp_session(page)
            session.send('Network.setUserAgentOverride', {
                'userAgent': user_agent, 'acceptLanguage': 'en-US,en;q=0.9', 'platform': 'Win32',
                'userAgentMetadata': {'brands': [{'brand': 'Chromium', 'version': '142'},
                                               {'brand': 'Google Chrome', 'version': '142'}],
                                     'fullVersion': '142.0.0.0', 'platform': 'Windows',
                                     'platformVersion': '15.0.0', 'architecture': 'x86', 'model': '', 'mobile': False}})
            current = []

            def response_received(response):
                if response.request.is_navigation_request() and response.frame == page.main_frame:
                    current[:] = [response]

            page.on('response', response_received)
            for _ in range(2):
                current.clear()
                try:
                    pace(url)
                    page.goto(url, wait_until='domcontentloaded', timeout=30000)
                except Error:
                    # A download or a slow challenge can interrupt navigation; inspect its response.
                    if not current:
                        raise
                for _ in range(6):
                    page.wait_for_timeout(2000)
                    if not current:
                        continue
                    response = current[0]
                    headers = Message()
                    for key, value in response.headers.items():
                        headers[key] = value
                    if response.status == 429 or response.status >= 500:
                        cooldown(url, retry_delay(0, response.headers))
                    if response.status >= 400:
                        raise SourceBlocked(f'Browser HTTP {response.status}: {url}')
                    if 'html' in headers.get('Content-Type', '').lower():
                        try:
                            body = page.content().encode()
                        except Error:  # Challenge navigation is still in progress.
                            continue
                        if challenged(body, headers):
                            continue
                        final = page.url
                    else:
                        # Downloads and JSON must retain their original bytes, not Chrome's viewer DOM.
                        # PDF viewers replace the navigation body. Fetch in the browser's
                        # origin context so Chromium's verified certificate chain is reused.
                        target = response.url
                        origin = urlsplit(target)
                        binary = context.new_page()
                        try:
                            pace(target)
                            binary.goto(f'{origin.scheme}://{origin.netloc}/', wait_until='domcontentloaded', timeout=30000)
                            pace(target)
                            result = binary.evaluate("""async url => {
                                const r = await fetch(url, {signal: AbortSignal.timeout(30000)});
                                if (!r.ok) throw new Error(`Document HTTP ${r.status}`);
                                const reader = r.body.getReader(), chunks = []; let size = 0;
                                for (;;) {
                                    const {done, value} = await reader.read(); if (done) break;
                                    size += value.length;
                                    if (size > 30 * 1024 * 1024) { await reader.cancel(); throw new Error('Document exceeds 30 MB'); }
                                    chunks.push(value);
                                }
                                let data = '';
                                for (const chunk of chunks)
                                    for (let i = 0; i < chunk.length; i += 8192)
                                        data += String.fromCharCode(...chunk.subarray(i, i + 8192));
                                return {data: btoa(data), url: r.url, type: r.headers.get('content-type')};
                            }""", target)
                            body, final = base64.b64decode(result['data']), result['url']
                            headers = {'Content-Type': result['type'] or ''}
                        finally:
                            binary.close()

                    if len(body) > 30 * 1024 * 1024:
                        raise ValueError(f'Document exceeds 30 MB: {url}')
                    if challenged(body, headers):
                        continue
                    # Rendered HTML has no usable origin validators or content length.
                    return body, {'Content-Type': headers.get('Content-Type', '')}, final
            raise SourceBlocked(f'Browser challenge persisted after two visits: {url}')
        except Error as error:
            raise SourceBlocked(str(error).split('\n', 1)[0]) from None
        finally:
            context.close()
