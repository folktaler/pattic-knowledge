"""Bounded Chromium fallback; challenge pages are never source documents."""
import os
import re
import shutil
from email.message import Message

from bs4 import BeautifulSoup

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
                        document = context.request.get(response.url, timeout=30000)
                        if not document.ok:
                            raise SourceBlocked(f'Browser document HTTP {document.status}: {url}')
                        body, final = document.body(), document.url
                        headers = Message()
                        for key, value in document.headers.items():
                            headers[key] = value
                    if response.status >= 400:
                        raise SourceBlocked(f'Browser HTTP {response.status}: {url}')
                    if len(body) > 30 * 1024 * 1024:
                        raise ValueError(f'Document exceeds 30 MB: {url}')
                    if challenged(body, headers):
                        continue
                    # Rendered HTML has no usable origin validators or content length.
                    return body, {'Content-Type': headers.get('Content-Type', '')}, final
            raise SourceBlocked(f'Browser challenge persisted after two visits: {url}')
        finally:
            context.close()
