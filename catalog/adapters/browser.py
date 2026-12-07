"""Bounded Chromium fallback; challenge pages are never source documents."""
import base64
import functools
import os
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from email.message import Message
from urllib.error import HTTPError
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ..http import cooldown, pace, retry_delay
from ..transport import proxy_url, web_url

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
_PROFILE_LOCKS = [threading.Lock() for _ in range(64)]
_BROWSER_SLOTS = threading.BoundedSemaphore(4)


class SourceBlocked(ValueError):
    """The source still denies access after the bounded browser attempt."""


def challenged(body, headers):
    if headers.get('cf-mitigated', '').lower() == 'challenge' or headers.get('x-amzn-waf-action', '').lower() in ('challenge', 'captcha'):
        return True
    if 'html' not in headers.get('Content-Type', '').lower():
        return False
    soup = BeautifulSoup(body, 'html.parser')
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    return bool(re.search(r'^(just a moment|attention required|access denied|request rejected|error 403|403 forbidden|verify you are human|pardon our interruption)\b', title, re.I)
                or (title == 'You are being redirected...' and b'sucuri_cloudproxy_js' in body)
                or soup.select_one('#challenge-form, #cf-challenge-running, #aws-waf-captcha-container, script#anubis_challenge, iframe[src*="/_Incapsula_Resource?"]')
                or (soup.select_one('script[src*="/_Incapsula_Resource?"]') and not soup.get_text(strip=True))
                or (soup.select_one('script[src*="/TSPD/"]') and
                    (not soup.get_text(strip=True) or re.fullmatch(
                        r'Please enable JavaScript to view the page content\.\s*Your support ID is:\s*\d+\.?',
                        soup.get_text(' ', strip=True), re.I)))
                or (soup.select_one('script[src*="awswaf.com"]') and "verify that you're not a robot" in soup.get_text()))


@functools.cache
def chromium_user_agent():
    """The installed Chromium's own Linux identity and version, as a regular (not "HeadlessChrome") browser."""
    version = re.search(r'\d+(?:\.\d+)+', subprocess.run(['chromium', '--version'], capture_output=True, text=True, check=True, timeout=10).stdout)[0]
    return f'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{version} Safari/537.36'


@contextmanager
def chromium_context(playwright, profile):
    """Launch a regular headless Chromium, then attach without Playwright's launch flags."""
    from playwright.sync_api import Error

    # Port 0 changes Chromium's automation behavior. Choose a nonzero local port.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen([
            'chromium', '--headless', '--no-sandbox', '--disable-dev-shm-usage', '--disable-extensions', '--ignore-certificate-errors',
            f'--proxy-server={proxy_url()}', '--proxy-bypass-list=<-loopback>', '--disable-quic',
            '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
            f'--user-data-dir={profile}', f'--remote-debugging-port={port}', '--window-size=1440,1000',
            f'--user-agent={chromium_user_agent()}', 'about:blank',
        ], start_new_session=True, stdout=subprocess.DEVNULL, stderr=log,
            env={**os.environ, 'XDG_CONFIG_HOME': profile, 'XDG_CACHE_HOME': profile})
        def stop():
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)

        # CDP evaluations and browser shutdown have no Playwright timeout. Bound
        # the whole process too, including an unresponsive page or renderer.
        deadline_timer = threading.Timer(120, stop)
        deadline_timer.daemon = True
        deadline_timer.start()
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process.poll() is None:
                # Use this process's endpoint, never another browser that won a port race.
                match = re.search(rb'DevTools listening on (ws://127\.0\.0\.1:\d+/devtools/browser/\S+)',
                                  os.pread(log.fileno(), 65536, 0))
                if match:
                    break
                time.sleep(0.1)
            else:
                raise ValueError('Chromium did not start its debugging endpoint')
            browser = playwright.chromium.connect_over_cdp(match[1].decode(), timeout=10000)
            try:
                yield browser.contexts[0]
            finally:
                with suppress(Error):
                    browser.close()
        finally:
            deadline_timer.cancel()
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            # Children can still be writing the profile after the main process exits.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


def challenge_checkbox(page):
    """Click one visible Cloudflare checkbox, including controls in closed shadow DOM."""
    from playwright.sync_api import Error

    def nodes(node):
        yield node
        for child in node.get('children', []) + node.get('shadowRoots', []):
            yield from nodes(child)

    for frame in page.frames:
        if urlsplit(frame.url).hostname != 'challenges.cloudflare.com':
            continue
        session = None
        try:
            session = page.context.new_cdp_session(frame)
            root = session.send('DOM.getDocument', {'depth': -1, 'pierce': True})['root']
            for node in nodes(root):
                attrs = dict(zip(node.get('attributes', [])[::2], node.get('attributes', [])[1::2]))
                if node.get('nodeName') != 'INPUT' or attrs.get('type') != 'checkbox' or 'disabled' in attrs or 'checked' in attrs:
                    continue
                box = session.send('DOM.getBoxModel', {'backendNodeId': node['backendNodeId']})['model']['border']
                owner = frame.frame_element().bounding_box()
                if not owner or box[2] <= box[0] or box[5] <= box[1]:
                    continue
                x, y = (box[0] + box[2]) / 2, (box[1] + box[5]) / 2
                if not (0 <= x < owner['width'] and 0 <= y < owner['height']):
                    continue
                page.mouse.click(owner['x'] + x, owner['y'] + y)
                return True
        except Error:  # The challenge may replace its frame while we inspect it.
            continue
        finally:
            if session:
                with suppress(Error):
                    session.detach()
    return False


def check_status(url, status, headers):
    if status == 429 or status >= 500:
        cooldown(url, retry_delay(0, headers))
    if status == 403:
        raise SourceBlocked(f'Browser HTTP {status}: {url}')
    if status >= 400:
        raise HTTPError(url, status, f'Browser HTTP {status}', headers, None)



def binary_document(context, target):
    # PDF viewers replace the navigation body. Fetch bytes in the origin context
    # so Chromium's certificate policy and session cookies are reused.
    origin = urlsplit(target)
    page = context.new_page()
    try:
        # A local blank document supplies the origin without running homepage
        # scripts that can navigate away during fetch. The document request
        # below uses the same certificate policy and cookies as navigation.
        root = f'{origin.scheme}://{origin.netloc}/'
        page.route(root, lambda route: route.fulfill(content_type='text/html', body='<html></html>'), times=1)
        page.goto(root, wait_until='domcontentloaded', timeout=30000)
        pace(target)
        result = page.evaluate("""async url => {
            const r = await fetch(url, {signal: AbortSignal.timeout(30000)});
            const headers = Object.fromEntries(r.headers);
            if (!r.ok) return {status: r.status, url: r.url, headers};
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
            return {data: btoa(data), url: r.url, status: r.status, headers};
        }""", target)
        headers = Message()
        for key, value in result['headers'].items():
            headers[key] = value
        check_status(result['url'], result['status'], headers)
        return base64.b64decode(result['data']), headers, result['url']
    finally:
        page.close()


def fetch(url, profile, *, ready_selector=''):
    from playwright.sync_api import Error, sync_playwright

    web_url(url)
    try:
        # Independent sources can render together; never reuse one profile concurrently.
        with _PROFILE_LOCKS[hash(str(profile)) % len(_PROFILE_LOCKS)], _BROWSER_SLOTS, sync_playwright() as playwright, chromium_context(playwright, profile) as context:
            try:
                page = context.pages[0] if context.pages else context.new_page()
                current = []

                def response_received(response):
                    if response.request.is_navigation_request() and response.frame == page.main_frame:
                        current[:] = [response]

                page.on('response', response_received)
                try:
                    pace(url)
                    page.goto(url, wait_until='domcontentloaded', timeout=30000)
                except Error:
                    # Downloads or challenge navigation can interrupt goto; inspect the response.
                    if not current:
                        raise
                clicked = False
                for _ in range(15):
                    page.wait_for_timeout(2000)
                    if not current:
                        continue
                    response = current[0]
                    headers = Message()
                    for key, value in response.headers.items():
                        headers[key] = value
                    # WAF challenges can return 405; inspect HTML before rejecting it.
                    if response.status == 429 or response.status >= 500:
                        check_status(response.url, response.status, headers)
                    if 'html' in headers.get('Content-Type', '').lower():
                        try:
                            document = page.evaluate('({ready: document.readyState, uri: document.documentURI})')
                            if document['uri'].startswith('chrome-error://'):
                                raise ValueError(f'Chromium could not load {url}')
                            if document['ready'] == 'loading':
                                continue
                            body = page.content().encode()
                        except Error:  # Challenge navigation is still in progress.
                            continue
                        if current[0] is not response:
                            continue
                        if challenged(body, headers):
                            if not clicked:
                                clicked = challenge_checkbox(page)
                            continue
                        check_status(response.url, response.status, headers)
                        if ready_selector:
                            page.wait_for_selector(ready_selector, state='attached', timeout=30000)
                            body = page.content().encode()
                            if challenged(body, headers):
                                raise SourceBlocked(f'Browser challenge returned while waiting for source content: {url}')
                        final = page.url
                    else:
                        check_status(response.url, response.status, headers)
                        body, headers, final = binary_document(context, response.url)
                        if challenged(body, headers):
                            raise SourceBlocked(f'Browser document challenge persisted: {url}')
                    if len(body) > 30 * 1024 * 1024:
                        raise ValueError(f'Document exceeds 30 MB: {url}')
                    # Rendered HTML has no usable origin validators or content length.
                    return body, {'Content-Type': headers.get('Content-Type', '')}, final
                raise SourceBlocked(f'Browser challenge persisted: {url}')
            finally:
                with suppress(Error):
                    context.close()
    except Error as error:
        # Transport/TLS failures are not evidence that every URL on the host is blocked.
        raise ValueError(str(error).split('\n', 1)[0]) from None
