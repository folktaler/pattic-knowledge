"""Small, declarative adapters for official HTML listings and programme pages."""
import hashlib
import re
import urllib.error
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ..text import clean_title
from ..health import SourceError, observe
from .base import Adapter, Call
from .browser import SourceBlocked

DOCUMENT = re.compile(r'\.(pdf|docx?)(?:$|[?#])', re.I)
NOISE = re.compile(r'\b(results?|shortlists?|selected candidates|awardees|recipients|recruitment|tender|corrigendum)\b', re.I)


def absolute(base, href):
    url = urlsplit(urljoin(base, href.strip()))
    if url.scheme not in ('http', 'https'):
        return ''
    return quote(urlunsplit(url._replace(fragment='')), safe="/:?[]@!$&'()*+,;=%")


@dataclass(frozen=True)
class Listing:
    url: str
    items: str
    link: str = ''  # Empty when the item is itself an anchor.
    title: str = ''
    include: str = ''
    exclude: str = ''
    next_page: str = ''
    pages: int = 1
    name: str = ''
    heading: str = ''  # The call page's full title, when the listing truncates it.


@dataclass(frozen=True)
class Programme:
    name: str
    url: str
    documents: tuple = ()
    key: str = ''


class ListingAdapter(Adapter):
    listings = ()
    programmes = ()
    # Restrict attachment discovery and HTML extraction to the call body.
    content = 'main, article, #content, .region-content'
    # Outcomes and post-award paperwork say nothing about applying, and can dwarf the call itself.
    attachment_exclude = (r'results?|selected|sanctioned|ongoing|members|approved.list|annual.report|utili[sz]ation|completion.report|'
                          r'progress.report|audit|conditions.of.(?:award|grant)|standard.conditions|terms.(?:and|&).conditions|'
                          r'(?:grant|award).agreement')
    attachment_hosts = ()
    attachment_include = ''
    rendered = False

    def page(self, url):
        body, _, final = self.download(url)
        soup = BeautifulSoup(body, 'html.parser')
        if self.content == 'body' and not soup.body:
            soup = BeautifulSoup(b'<html><body>' + body + b'</body></html>', 'html.parser')
        title = soup.title.get_text(' ', strip=True) if soup.title else ''
        if re.search(r'^(?:Error\b|Access Denied|Just a moment|FASTPANEL)', title, re.I):
            raise ValueError(f'Source returned an error page: {final}')
        return soup, final

    def make_call(self, name, url, source, documents=()):
        key = self.organization['slug']
        # URL identities survive title edits and deadline extensions. Query parameters are significant.
        identity = hashlib.sha256(url.encode()).hexdigest()[:16]
        return Call(name=clean_title(name)[:500], slug=f'{key}-{identity}',
                    official_url=url, source_url=source, dates_from_documents=True, documents=list(dict.fromkeys([url, *documents])))

    def calls(self):
        seen = set()
        for programme in self.programmes:
            url = absolute(self.base_url, programme.url)
            identity = (url, programme.key)
            if identity not in seen:
                seen.add(identity)
                seen.add(url)
                call = self.make_call(programme.name, url, url,
                                      [absolute(url, doc) for doc in programme.documents])
                if programme.key:
                    call.slug += '-' + programme.key
                yield call
        for listing in self.listings:
            url, visited = absolute(self.base_url, listing.url), set()
            for _ in range(listing.pages):
                if url in visited:
                    break
                visited.add(url)
                soup, final = self.page(url)
                items = soup.select(listing.items)
                if not items:
                    raise SourceError('selector_missing', f'Listing selector {listing.items!r} matched nothing at {final}', final)
                if self.job:
                    self.job.health['listing_items'] = self.job.health.get('listing_items', 0) + len(items)
                for item in items:
                    link = item.select_one(listing.link) if listing.link else item
                    title = item.select_one(listing.title) if listing.title else link
                    if link is None or title is None or not link.get('href'):
                        continue
                    name = title.get_text(' ', strip=True)
                    target = absolute(final, link['href'])
                    if not target or target in seen or not name or NOISE.search(name):
                        continue
                    if listing.include and not re.search(listing.include, name, re.I):
                        continue
                    if listing.exclude and re.search(listing.exclude, name, re.I):
                        continue
                    seen.add(target)
                    if listing.heading:
                        try:
                            heading = self.page(target)[0].select_one(listing.heading)
                            name = heading.get_text(' ', strip=True) if heading else name
                        except (OSError, ValueError, SourceBlocked):
                            pass
                    attachments = [absolute(final, a['href']) for a in item.select('a[href]')
                                   if DOCUMENT.search(a['href'])]
                    yield self.make_call(listing.name or name, target, final, attachments)
                next_link = soup.select_one(listing.next_page) if listing.next_page else None
                if not next_link:
                    break
                url = absolute(final, next_link.get('href', ''))
                if urlsplit(url).netloc != urlsplit(final).netloc:
                    raise ValueError(f'Pagination leaves source host: {url}')
            else:
                if listing.next_page and self.job:
                    observe(self.job, SourceError('pagination_limit', 'More pages exist beyond the configured limit.', url), 'discovery', warning=True)

    def documents(self, call):
        """Fetch the call and its explicitly linked documents, one level deep."""
        urls = list(call.documents)
        body, info, final = self.download(call.official_url)
        if not (DOCUMENT.search(call.official_url) or body.startswith(b'%PDF-') or
                'pdf' in info.get('Content-Type', '') or 'word' in info.get('Content-Type', '')):
            soup, final = self.page(call.official_url)
            roots = soup.select(self.content)
            if not roots:
                raise SourceError('selector_missing', f'Call content selector {self.content!r} matched nothing at {final}', final, 'parse')
            host = urlsplit(final).hostname
            hosts = {host, host.removeprefix('www.'), 'www.' + host.removeprefix('www.'), *self.attachment_hosts}
            for root in roots:
                for link in root.select('a[href]'):
                    url = absolute(final, link['href'])
                    label = link.get_text(' ', strip=True) + ' ' + url
                    if (DOCUMENT.search(url) and urlsplit(url).hostname in hosts
                            and ((self.attachment_include and re.search(self.attachment_include, label, re.I))
                                 or not re.search(self.attachment_exclude, label, re.I))):
                        urls.append(url)
        if len(set(urls)) > 30:
            raise ValueError(f'Too many attachments at {call.official_url}; narrow the content selector')
        documents = []
        for url in dict.fromkeys(urls):
            try:
                documents.append(self.fetch(url))
            except (urllib.error.HTTPError, SourceBlocked) as error:
                if url in call.documents or (isinstance(error, urllib.error.HTTPError) and error.code not in (403, 404, 410)):
                    raise
                if self.job:
                    self.job.write(f'Optional attachment unavailable {url}: {error}')
                    observe(self.job, SourceError('optional_document', str(error), url, 'fetch'), 'fetch', warning=True)
        return documents
