"""Shared contract for sources read through an authenticated JSON API."""
import http.client
import json
import ssl
import urllib.error
import urllib.request
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from django.conf import settings

from catalog.adapters.base import Adapter
from catalog.http import cooldown, pace, retry_delay
from catalog.text import html_to_text
from catalog.transport import RequiredProxy, proxy_url

MAX_BYTES = 30 * 1024 * 1024


@dataclass(frozen=True)
class Post:
    author: str
    username: str
    created_at: datetime
    accepted: bool = False


@dataclass(kw_only=True)
class Item:
    """One discovered source record. Without a kind, the LLM step picks one of its options; without options either,
    an editor places it, for the reason in review."""
    source: str
    source_id: str
    kind: str
    title: str
    source_url: str
    updated_at: datetime
    published_at: datetime | None = None
    asked_at: datetime | None = None
    answered_at: datetime | None = None
    options: tuple[str, ...] = ()
    review: str = ''
    category: str = ''
    tags: list[str] = field(default_factory=list)
    text: str = ''
    html: str = field(default='', repr=False)  # Kept where links to headings are needed.
    posts: dict[int, Post] = field(default_factory=dict)  # Forum posts by number.
    data: dict = field(default_factory=dict)  # Fields a source provides ready-made.

    @property
    def slug(self):
        """Stable, source-prefixed identity."""
        return f'{self.source}-{self.source_id}'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib repeats request headers on a redirect; credentials must not follow one."""
    def redirect_request(self, *args):
        return None


def urlopen(request, timeout=60):
    """catalog.transport's public-network proxy, with certificates verified because requests carry credentials."""
    return urllib.request.build_opener(
        RequiredProxy({'https': proxy_url()}), NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context())).open(request, timeout=timeout)


class ApiAdapter(Adapter):
    """catalog's downloads and response cache over a read-only API: GET only, one host, no browser fallback."""
    organization = {}
    source = ''
    site_setting = ''
    user_agent = 'Mozilla/5.0 (compatible; knowledge-indexer/1.0)'

    def __init__(self, job):
        super().__init__(job)
        self.base_url = getattr(settings, self.site_setting).rstrip('/')
        if not self.base_url.startswith('https://'):
            raise ValueError(f'{self.site_setting} must be set to an https:// address.')
        self.only = set()  # Source IDs to read; everything when empty.
        self.left_out = Counter()  # Reason: number of source records not yielded.

    def secret(self, name):
        if not (value := getattr(settings, name).strip()):
            raise ValueError(f'{name} is not set.')
        return value

    def credentials(self):
        """Request headers that authenticate. Kept out of download(), whose cache is keyed by headers."""
        raise NotImplementedError

    def wanted(self, source_id):
        return not self.only or source_id in self.only

    def get(self, path):
        return json.loads(self.download(path)[0])

    def anonymous(self, path):
        """Read a page as a visitor. The privileged key cannot show whether the whole site asks for sign-in."""
        return self._request(self.base_url + path, {}, anonymous=True)[0]

    def require_public(self, path):
        try:
            return self.anonymous(path)
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308, 401, 403):
                raise ValueError(f'{urlsplit(self.base_url).netloc} asks visitors to sign in, so nothing on it is public '
                                 f'(HTTP {error.code}).') from error
            raise

    @contextmanager
    def skip_deleted(self):
        """A record deleted during the run is left out; the rest of the source carries on."""
        try:
            yield
        except urllib.error.HTTPError as error:
            if error.code not in (404, 410):
                raise
            self.left_out['deleted during the run'] += 1

    def is_public_item(self, source_id):
        """Whether the source still shows this one item to visitors, asked of the item itself."""
        raise NotImplementedError

    def is_gone(self, source_id, url):
        """Whether the source says clearly that the item was deleted or hidden. Any other answer raises."""
        try:
            return not self.is_public_item(source_id)
        except urllib.error.HTTPError as error:
            if error.code not in (404, 410):
                raise
        # "Not found" is also the answer to a key that has lost its rights, so a visitor must not find it either.
        try:
            self.anonymous(url.removeprefix(self.base_url))
        except urllib.error.HTTPError as error:
            if error.code in (404, 410):
                return True
            raise
        raise ValueError(f'Visitors can read {url}, but the key cannot.')

    def _request(self, url, headers, data=None, use_browser=False, anonymous=False):
        if data is not None:
            raise ValueError('Source APIs are read-only.')
        if not url.startswith(self.base_url + '/'):
            raise ValueError(f'Refusing to send credentials to {urlsplit(url).netloc}.')
        for attempt in range(3):
            pace(url)
            retry_headers = None
            try:
                request = urllib.request.Request(url, headers={
                    'User-Agent': self.user_agent, 'Accept': 'application/json',
                    **({} if anonymous else self.credentials()), **headers})
                with urlopen(request) as response:
                    body = response.read(MAX_BYTES + 1)
                    if len(body) > MAX_BYTES:
                        raise ValueError(f'Document exceeds 30 MB: {url}')
                    return body, response.headers, response.url, False
            except urllib.error.HTTPError as error:
                if (error.code != 429 and error.code < 500) or attempt == 2:
                    raise
                retry_headers = error.headers
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):  # The last: cut off.
                if attempt == 2:
                    raise
            cooldown(url, retry_delay(attempt, retry_headers))

    def markdown(self, html, url):
        """catalog's HTML to Markdown, keeping embedded videos and audio as links."""
        soup = BeautifulSoup(html or '', 'html.parser')
        for frame in soup.find_all('iframe', src=True):
            link = soup.new_tag('a', href=frame['src'])
            link.string = frame['src']
            frame.replace_with(link)
            link.wrap(soup.new_tag('p'))
        return html_to_text(str(soup), url)
