"""Shared source contract and fetching. Adapters only implement discovery and source-specific parsing."""
import hashlib
import ssl
import time
import tempfile
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime
from urllib.parse import quote, urljoin, urlsplit

from django.utils import timezone

from ..text import VERSION as TEXT_VERSION, document_context, to_text
from ..http import cooldown, pace, retry_delay
from . import browser


@dataclass(kw_only=True)
class Call:
    """Stable identity, authoritative facts and document URLs for one funding round."""
    name: str
    slug: str
    documents: list[str]
    official_url: str
    source_url: str = ''
    application_url: str = ''
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    series: str = ''
    dates_from_documents: bool = False

    @property
    def facts(self):
        return {name: value.isoformat() if isinstance(value, datetime) else value
                for name, value in asdict(self).items() if name not in ('documents', 'series', 'dates_from_documents')
                and not (self.dates_from_documents and name in ('starts_at', 'ends_at') and value is None)}


class Adapter(ABC):
    organization: dict
    base_url = ''
    user_agent = browser.USER_AGENT
    rendered = False
    empty_message = ''
    workers = 6

    def __init__(self, job):
        self.job = job
        self._documents = {}
        self._responses = {}
        self._blocked_hosts = {}
        self._browser_hosts = set()

    @abstractmethod
    def calls(self):
        """Yield Calls with stable, source-prefixed slugs (one per round)."""

    def to_text(self, body, content_type, url=''):
        """Override for source-specific cleanup or document formats such as PDF/OCR."""
        return to_text(body, content_type, url, content=getattr(self, 'content', ''))

    def browser_download(self, url):
        host = urlsplit(url).netloc
        if host in self._blocked_hosts:
            raise browser.SourceBlocked(self._blocked_hosts[host])
        if not hasattr(self, '_browser_profile'):
            self._browser_profile = tempfile.TemporaryDirectory(prefix='grant-browser-')
        if self.job:
            self.job.write(f'GET {url}: trying Chromium (at most two visits)')
        try:
            return browser.fetch(url, self._browser_profile.name, self.user_agent)
        except browser.SourceBlocked as error:
            self._blocked_hosts[host] = str(error)
            raise

    def download(self, url, headers=None):
        """Shared bounded HTTP transport; preserve HTML for listing parsers."""
        url = quote(urljoin(self.base_url, url), safe="/:?[]@!$&'()*+,;=%")
        if url in self._responses:
            return self._responses[url]
        host = urlsplit(url).netloc
        if host in self._blocked_hosts:
            raise browser.SourceBlocked(self._blocked_hosts[host])
        if host in self._browser_hosts:
            result = self.browser_download(url)
            self._responses[url] = result
            return result
        for attempt in range(3):
            pace(url)
            retry_headers = None
            try:
                request = urllib.request.Request(url, headers={**browser.HEADERS, 'User-Agent': self.user_agent, **(headers or {})})
                with urllib.request.urlopen(request, timeout=60) as response:
                    body = response.read(30 * 1024 * 1024 + 1)
                    if len(body) > 30 * 1024 * 1024:
                        raise ValueError(f'Document exceeds 30 MB: {url}')
                    result = body, response.headers, response.url
                if browser.challenged(body, response.headers) or (self.rendered and 'html' in response.headers.get('Content-Type', '')):
                    result = self.browser_download(url)
                self._responses[url] = result
                return result
            except urllib.error.HTTPError as error:
                retry_headers = error.headers
                if error.code == 429 or error.code >= 500:
                    cooldown(url, retry_delay(attempt, retry_headers))
                if error.code == 403:
                    result = self.browser_download(url)
                    self._responses[url] = result
                    return result
                if error.code == 304 or (error.code != 429 and error.code < 500) or attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError) as error:
                if isinstance(getattr(error, 'reason', None), ssl.SSLCertVerificationError):
                    # Chromium can build incomplete issuer chains; it still verifies TLS and hostnames.
                    result = self.browser_download(url)
                    self._browser_hosts.add(host)
                    self._responses[url] = result
                    return result
                if attempt == 2:
                    raise
            if self.job:
                self.job.write(f'GET {url}: retrying')
            cooldown(url, retry_delay(attempt, retry_headers))

    def documents(self, call):
        return [self.fetch(url) for url in call.documents]

    def fetch(self, url):
        """Fetch once per run; retain immutable text snapshots and HTTP validators."""
        url = quote(urljoin(self.base_url, url), safe="/:?[]@!$&'()*+,;=%")
        if url in self._documents:
            return self._documents[url]
        from ..models import FetchedDocument

        job = self.job
        last, started = FetchedDocument.objects.filter(url=url).first(), time.monotonic()
        headers = {}
        if last and last.parser_version == TEXT_VERSION and last.etag:
            headers['If-None-Match'] = last.etag
        if last and last.parser_version == TEXT_VERSION and last.last_modified:
            headers['If-Modified-Since'] = last.last_modified
        try:
            body, info, final_url = self.download(url, headers)
        except urllib.error.HTTPError as error:
            if error.code != 304 or not last:
                raise
            job.write(f'GET {url}: not modified')
            self._documents[url] = last
            return last
        content_type = info.get('Content-Type', '')
        text = self.to_text(body, content_type, final_url)
        doc, _ = FetchedDocument.objects.update_or_create(
            url=url, sha256=hashlib.sha256(text.encode()).hexdigest(),
            defaults={'job': job, 'final_url': final_url, 'content_type': content_type, 'parser_version': TEXT_VERSION, 'etag': info.get('ETag', ''),
                      'last_modified': info.get('Last-Modified', ''), 'fetched_at': timezone.now(),
                      'text': text})
        job.write(f'GET {url}: {len(body) // 1024} KB, {len(doc.text):,} chars of text in {time.monotonic() - started:.1f}s')
        self._documents[url] = doc
        return doc


    def run(self):
        """Shared runner: fetch serially, extract concurrently, publish on the calling thread."""
        from taggit.models import Tag

        from .. import choices as c, evidence, llm, pipeline
        from ..models import Category, Extraction, PipelineSettings, Scheme

        job, started = self.job, time.monotonic()

        def fail(call, error):
            job.failed += 1
            job.write(f'{call.slug}: failed: {error!r}')
            job.save()

        def publish(call, docs, fields, checked, raw_output=None):
            result = pipeline.apply(job.organization, call, docs, fields, checked, settings, version, raw_output)
            if result != 'unchanged':
                setattr(job, result, getattr(job, result) + 1)
            job.write(f'{call.slug}: {result}')
            job.save()

        try:
            settings = PipelineSettings.load()
            if not settings.llm_secret:
                raise RuntimeError('No LLM API key in Settings → System.')
            job.organization = pipeline.ensure_organization(job.adapter)
            schema = llm.schema(list(Category.objects.values_list('slug', flat=True)))
            prompt = settings.prompt_for(job.adapter)
            version = llm.prompt_version(settings.model + prompt, schema)
            tags = ', '.join(Tag.objects.order_by('name').values_list('name', flat=True))
            calls = list(self.calls())
            if not calls:
                if not self.empty_message:
                    raise RuntimeError('The source listed no calls; the adapter may need updating.')
                job.write(self.empty_message)
            if len({call.slug for call in calls}) != len(calls):
                raise ValueError('The source listed duplicate call slugs.')
            job.found = len(calls)
            job.write(f'{job.adapter}: {job.found} calls, {self.workers} extraction workers '
                      f'({settings.llm_provider} {settings.model}, prompt version {version})')
            job.save()
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                pending = {}
                for call in calls:
                    try:
                        docs, cached = pipeline.prepare(self, call, version)
                        if cached is not None:
                            job.write(f'{call.slug}: reusing extraction')
                            publish(call, docs, *cached)
                            continue
                        text = document_context(docs)
                        context = f'Funder: {job.organization.name}\nCall: {call.name}\nExisting tags: {tags}\n\n{text}'
                        future = pool.submit(llm.extract, settings.llm_provider, settings.llm_secret,
                                             settings.model, prompt, schema, context)
                        pending[future] = call, docs, text
                    except pipeline.WithdrawnCall as error:
                        job.write(f'{call.slug}: skipped withdrawn call: {error}')
                        job.save()
                    except Exception as error:
                        fail(call, error)
                for future in as_completed(pending):
                    call, docs, text = pending[future]
                    try:
                        data, _ = future.result()
                        fields, checked, notes = pipeline.verify(data, docs)
                        for note in notes:
                            job.write(f'{call.slug}: {note}')
                        if any(checked[name]['status'] == 'rejected' for name in evidence.CRITICAL if name not in call.facts):
                            extraction = Extraction.objects.create(
                                scheme=Scheme.objects.filter(slug=call.slug).first(), model=settings.model,
                                prompt_version=version, doc_kind=c.DocKind.NEW_CALL, output={**fields, **call.facts},
                                raw_output=data, evidence=checked, status=c.ExtractionStatus.NEEDS_SOURCE)
                            extraction.documents.set(docs)
                            raise ValueError(f'Evidence needs review (extraction {extraction.pk}); publication withheld.')
                        publish(call, docs, fields, checked, data)
                    except Exception as error:
                        fail(call, error)
            job.status = (c.JobStatus.SUCCESS if not job.failed else
                          c.JobStatus.PARTIAL if job.failed < job.found else c.JobStatus.FAILED)
        except Exception as error:
            job.write(f'failed: {error!r}')
            job.status = c.JobStatus.FAILED
        job.finished_at = timezone.now()
        job.write(f'{job.status} in {time.monotonic() - started:.0f}s: {job.found} found, {job.created} created, '
                  f'{job.updated} updated, {job.failed} failed')
        job.save()
        return job
