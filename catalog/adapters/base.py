"""Shared source contract and fetching. Adapters only implement discovery and source-specific parsing."""
import hashlib
import gzip
import io
import json
import re
import ssl
import time
import tempfile
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime
from email.message import Message
from urllib.parse import quote, urljoin, urlsplit

from django.db import connections
from django.utils import timezone
from django.utils.datastructures import CaseInsensitiveMapping

from ..text import VERSION as TEXT_VERSION, document_context, to_text
from ..http import cooldown, pace, retry_delay
from ..transport import urlopen
from .. import health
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
    categories: list | None = None  # Set from the adapter's remit when it is a single category.

    @property
    def facts(self):
        return {name: value.isoformat() if isinstance(value, datetime) else value
                for name, value in asdict(self).items() if name not in ('documents', 'series', 'dates_from_documents')
                and not (self.dates_from_documents and name in ('starts_at', 'ends_at') and value is None)
                and not (name == 'categories' and value is None)}


class Adapter(ABC):
    organization: dict
    base_url = ''
    user_agent = browser.USER_AGENT
    rendered = False
    browser_ready = ()  # (URL regex, CSS selector) for asynchronously populated pages.
    empty_message = ''
    context_limit = None  # Optional source-specific character budget; defaults to text.MAX_CONTEXT.
    # Subject remit (Category slugs) and per-call overrides as ((call name regex, slugs), ...); see catalog.categories.
    fields = ()
    field_rules = ()

    def __init__(self, job):
        self.job = job
        self._documents = {}
        self._responses = {}
        self._blocked_hosts = {}
        self._browser_hosts = set()

    @property
    def llm_only(self):
        return bool(self.job and self.job.llm_only)

    def fields_for(self, name):
        return next((fields for pattern, fields in self.field_rules if re.search(pattern, name, re.I)), self.fields)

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
            self.job.write(f'GET {url}: trying Chromium')
        try:
            selector = next((selector for pattern, selector in self.browser_ready if re.search(pattern, url)), '')
            return browser.fetch(url, self._browser_profile.name, **({'ready_selector': selector} if selector else {}))
        except browser.SourceBlocked as error:
            self._blocked_hosts[host] = str(error)
            raise

    @property
    def parser_version(self):
        # Bump TEXT_VERSION for parsing code changes; selector changes invalidate automatically.
        identity = [TEXT_VERSION, type(self).__module__, type(self).__qualname__, getattr(self, 'content', '')]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]

    def download(self, url, headers=None, data=None):
        """Revalidate saved responses before discovery or parsing; never serve stale on error."""
        url = quote(urljoin(self.base_url, url), safe="/:?[]@!$&'()*+,;=%")
        request_headers = dict(headers or {})
        key = hashlib.sha256(json.dumps([url, data.hex() if data is not None else None,
                                        sorted((k.lower(), v) for k, v in request_headers.items()),
                                        self.rendered]).encode()).hexdigest()
        if key in self._responses:
            return self._responses[key]
        # --discover remains database-free. Normal jobs share a persistent response cache.
        from ..models import SourceResource
        cached = SourceResource.objects.filter(pk=key).first() if self.job else None
        if self.llm_only:
            if cached is None:
                raise ValueError(f'No cached response for {url}; run the full pipeline first.')
            result = bytes(cached.body), CaseInsensitiveMapping(cached.headers), cached.final_url
            self._responses[key] = result
            return result
        saved_headers = Message()
        if cached:
            for name, value in cached.headers.items():
                saved_headers[name] = value
        # Browser DOMs and POST responses cannot be validated against an origin GET.
        if cached and not cached.rendered and data is None and not saved_headers.get('Content-Encoding'):
            if saved_headers.get('ETag'):
                request_headers['If-None-Match'] = saved_headers['ETag']
            if saved_headers.get('Last-Modified'):
                request_headers['If-Modified-Since'] = saved_headers['Last-Modified']
        try:
            body, info, final_url, rendered = self._request(
                url, request_headers, data, use_browser=bool(cached and cached.rendered))
        except urllib.error.HTTPError as error:
            if error.code != 304 or cached is None or cached.rendered or data is not None:
                raise
            for name, value in error.headers.items():
                if name in saved_headers:
                    del saved_headers[name]
                saved_headers[name] = value
            body, info, final_url, rendered = bytes(cached.body), saved_headers, error.url, False
            self.job.write(f'GET {url}: 304, reusing cached response')
        normalized = Message()
        for name, value in info.items():
            # Cookies belong to the browser session, not the persistent response cache.
            if name.lower() != 'set-cookie':
                normalized[name] = value
        if self.job:
            digest = hashlib.sha256(body).hexdigest()
            metadata = {'url': url, 'final_url': final_url, 'headers': dict(normalized.items()),
                        'rendered': rendered, 'checked_at': timezone.now()}
            if cached and cached.sha256 == digest:
                SourceResource.objects.filter(pk=key).update(**metadata)
            else:
                SourceResource.objects.update_or_create(pk=key, defaults={**metadata, 'body': body, 'sha256': digest})
        result = body, CaseInsensitiveMapping(dict(normalized.items())), final_url
        self._responses[key] = result
        return result

    def _request(self, url, headers, data=None, use_browser=False):
        """Bounded HTTP/browser transport; only successful responses enter the cache."""
        host = urlsplit(url).netloc
        if host in self._blocked_hosts:
            raise browser.SourceBlocked(self._blocked_hosts[host])
        if data is None and (use_browser or host in self._browser_hosts):
            return *self.browser_download(url), True
        for attempt in range(3):
            pace(url)
            retry_headers = None
            try:
                request = urllib.request.Request(url, data=data, headers={**browser.HEADERS, 'User-Agent': self.user_agent, **headers})
                with urlopen(request, timeout=60, context=ssl._create_unverified_context()) as response:
                    body = response.read(30 * 1024 * 1024 + 1)
                    info = response.headers
                    if info.get('Content-Encoding', '').lower() == 'gzip':
                        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                            body = stream.read(30 * 1024 * 1024 + 1)
                        del info['Content-Encoding']
                        del info['Content-Length']
                    if len(body) > 30 * 1024 * 1024:
                        raise ValueError(f'Document exceeds 30 MB: {url}')
                    result = body, info, response.url
                if browser.challenged(body, info) or (self.rendered and 'html' in info.get('Content-Type', '')):
                    if data is not None:
                        raise browser.SourceBlocked(f'Challenge returned by POST endpoint: {url}')
                    return *self.browser_download(url), True
                return *result, False
            except urllib.error.HTTPError as error:
                retry_headers = error.headers
                if error.code == 429 or error.code >= 500:
                    cooldown(url, retry_delay(attempt, retry_headers))
                if data is None and (error.code == 403 or browser.challenged(b'', error.headers)
                                     or (error.code == 307 and error.headers.get('X-Sucuri-ID'))):
                    return *self.browser_download(url), True
                if error.code == 304 or (error.code != 429 and error.code < 500) or attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if data is None and attempt == 2:
                    # Chromium can recover from HTTP-stack failures.
                    result = self.browser_download(url)
                    self._browser_hosts.add(host)
                    return *result, True
                if attempt == 2:
                    raise
            if self.job:
                self.job.write(f'GET {url}: retrying')
            cooldown(url, retry_delay(attempt, retry_headers))

    def documents(self, call):
        return [self.fetch(url) for url in call.documents]

    def fetch(self, url):
        """Reuse parsed text when response bytes and parsing inputs are unchanged."""
        url = quote(urljoin(self.base_url, url), safe="/:?[]@!$&'()*+,;=%")
        if url in self._documents:
            return self._documents[url]
        from ..models import FetchedDocument

        if self.llm_only:
            doc = FetchedDocument.objects.filter(url=url).first()
            if doc is None:
                raise ValueError(f'No cached document for {url}; run the full pipeline first.')
            self._documents[url] = doc
            return doc

        job = self.job
        started = time.monotonic()
        body, info, final_url = self.download(url)
        content_type = info.get('Content-Type', '')
        digest = hashlib.sha256(body).hexdigest()
        last = (FetchedDocument.objects.filter(url=url, body_sha256=digest, parser_version=self.parser_version,
                                                content_type=content_type, final_url=final_url).first() if job else None)
        if last:
            if job:
                job.write(f'GET {url}: unchanged response, reusing parsed text')
            self._documents[url] = last
            return last
        try:
            text = self.to_text(body, content_type, final_url)
        except Exception as error:
            raise health.SourceError('parse_failed', str(error), url, 'parse') from error
        identity = {'url': url, 'sha256': hashlib.sha256(text.encode()).hexdigest()}
        values = {'job': job, 'final_url': final_url, 'content_type': content_type,
                  'parser_version': self.parser_version, 'body_sha256': digest,
                  'etag': info.get('ETag', ''), 'last_modified': info.get('Last-Modified', ''),
                  'fetched_at': timezone.now(), 'text': text}
        if job:
            doc, _ = FetchedDocument.objects.update_or_create(**identity, defaults=values)
        else:
            doc = FetchedDocument(**identity, **values)
        if job:
            job.write(f'GET {url}: {len(body) // 1024} KB, {len(doc.text):,} chars of text in {time.monotonic() - started:.1f}s')
        self._documents[url] = doc
        return doc


    def extract_call(self, settings, prompt, schema, call, context, cached=None):
        """(fields, usage, None) from a new extraction, or (None, usage, (fields, evidence)) reclassifying a cached one.
        Categories come from a separate request unless the adapter fixes them."""
        from .. import categories, llm
        data, usage = (None, {}) if cached else llm.extract(
            settings.llm_provider, settings.llm_secret, settings.model, prompt, schema, context, cache=True, force=self.llm_only)
        if call.categories:
            return data, usage, cached
        summary = dict(cached[0]) if cached else data
        if cached:
            from ..models import Extraction
            last = Extraction.objects.filter(scheme__slug=call.slug, status='applied').first()
            summary['subjects'] = last.raw_output.get('subjects', []) if last else []
        slugs, record, more = categories.classify(settings, self, call.name, summary)
        usage = {key: usage.get(key, 0) + more.get(key, 0) for key in {*usage, *more}}
        if cached:
            return None, usage, ({**cached[0], 'categories': slugs}, {**cached[1], 'categories': record})
        data.update(categories=slugs, categories_evidence=record)
        return data, usage, None

    def run(self):
        """Shared runner: fetch serially, extract concurrently, publish on the calling thread."""
        from .. import categories, choices as c, evidence, llm, pipeline
        from ..models import Extraction, PipelineSettings, Scheme

        job, started = self.job, time.monotonic()

        def extract(call, context, cached):
            with llm.extraction_slot(settings.llm_concurrency):
                try:
                    return self.extract_call(settings, prompt, schema, call, context, cached)
                finally:
                    # Release connections before another extraction takes this slot.
                    connections.close_all()

        def fail(call, error, stage):
            health.observe(job, error, stage, call.official_url, call.slug)
            job.failed += 1
            job.write(f'{call.slug}: failed: {error!r}')
            job.save()

        def publish(call, docs, fields, checked, raw_output=None, usage=None):
            # LLMRequest owns new usage, including attempts that never reach publication.
            result = pipeline.apply(job.organization, call, docs, fields, checked, settings, version, raw_output)
            if result != 'unchanged':
                setattr(job, result, getattr(job, result) + 1)
            job.write(f'{call.slug}: {result}')
            job.save()

        stage = 'configuration'
        job.health = {'parser_version': self.parser_version}
        try:
            settings = PipelineSettings.load()
            workers = settings.llm_concurrency
            if not settings.llm_secret:
                raise RuntimeError('No LLM API key in Settings → Portal.')
            job.organization = pipeline.ensure_organization(job.adapter)
            schema = llm.schema()
            prompt = settings.prompt_for(job.adapter)
            version = llm.prompt_version(settings.llm_provider + settings.model + prompt, schema)
            stage = 'discovery'
            calls = list(self.calls())
            if not calls:
                if not self.empty_message:
                    raise health.SourceError('selector_missing', 'The source listed no calls; the adapter may need updating.', self.base_url)
                job.write(self.empty_message)
            if len({call.slug for call in calls}) != len(calls):
                raise ValueError('The source listed duplicate call slugs.')
            job.health['discovery_ok'] = True
            job.found = len(calls)
            job.write(f'{job.adapter}: {job.found} calls, {workers} extraction workers '
                      f'({settings.llm_provider} {settings.model}, prompt version {version})')
            job.save()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pending = {}
                for call in calls:
                    try:
                        stage = 'prepare'
                        call.categories = categories.fixed(self, call.name)
                        docs, cached = pipeline.prepare(self, call, version)
                        context = f'Funder: {job.organization.name}\nCall: {call.name}\n\n{document_context(docs)}'
                        if cached is not None:
                            fields, checked = cached
                            if call.categories or (checked.get('categories') or {}).get('version') == \
                                    categories.signature(self, call.name, settings.model):
                                job.write(f'{call.slug}: reusing extraction')
                                stage = 'publication'
                                publish(call, docs, fields, checked)
                                continue
                            job.write(f'{call.slug}: reusing extraction; reclassifying categories')
                        future = pool.submit(extract, call, context, cached)
                        pending[future] = call, docs
                    except pipeline.WithdrawnCall as error:
                        job.write(f'{call.slug}: skipped withdrawn call: {error}')
                        job.save()
                    except Exception as error:
                        fail(call, error, stage)
                for future in as_completed(pending):
                    call, docs = pending[future]
                    try:
                        stage = 'extraction'
                        data, usage, cached = future.result()
                        if cached:
                            stage = 'publication'
                            publish(call, docs, *cached, usage=usage)
                            continue
                        stage = 'evidence'
                        record = data.pop('categories_evidence', None)
                        fields, checked, notes = pipeline.verify(data, docs)
                        if record:
                            checked['categories'] = record
                        for note in notes:
                            job.write(f'{call.slug}: {note}')
                        scheme = Scheme.objects.filter(slug=call.slug).first()
                        protected = set(scheme.protected_fields) if scheme else set()
                        if any(checked[name]['status'] == 'rejected' for name in evidence.CRITICAL
                               if name not in call.facts and name not in protected):
                            extraction = Extraction.objects.create(
                                scheme=scheme, model=settings.model,
                                prompt_version=version, doc_kind=c.DocKind.NEW_CALL, output={**fields, **call.facts},
                                raw_output=data, evidence=checked, status=c.ExtractionStatus.NEEDS_SOURCE)
                            extraction.documents.set(docs)
                            from ..review import attach_held
                            attach_held(extraction, job.organization)
                            raise health.SourceError('evidence_rejected', f'Evidence needs review (extraction {extraction.pk}); publication withheld.', call.official_url, 'evidence')
                        stage = 'publication'
                        publish(call, docs, fields, checked, data, usage)
                    except Exception as error:
                        fail(call, error, stage)
            job.status = (c.JobStatus.SUCCESS if not job.failed else
                          c.JobStatus.PARTIAL if job.failed < job.found else c.JobStatus.FAILED)
        except Exception as error:
            health.observe(job, error, stage, self.base_url)
            job.write(f'failed: {error!r}')
            job.status = c.JobStatus.FAILED
        health.finish(job, self._documents.values())
        job.finished_at = timezone.now()
        job.write(f'{job.status} in {time.monotonic() - started:.0f}s: {job.found} found, {job.created} created, '
                  f'{job.updated} updated, {job.failed} failed')
        job.save()
        return job
