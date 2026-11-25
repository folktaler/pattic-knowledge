"""Shared source contract and fetching. Adapters only implement discovery and source-specific parsing."""
import hashlib
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime
from urllib.parse import urljoin

from django.utils import timezone

from ..text import to_text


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

    @property
    def facts(self):
        return {name: value.isoformat() if isinstance(value, datetime) else value
                for name, value in asdict(self).items() if name not in ('documents', 'series')}


class Adapter(ABC):
    organization: dict
    base_url = ''
    user_agent = 'IndiaScienceGrantsBot/0.1'
    workers = 6

    def __init__(self, job):
        self.job = job
        self._documents = {}

    @abstractmethod
    def calls(self):
        """Yield Calls with stable, source-prefixed slugs (one per round)."""

    def to_text(self, body, content_type, url=''):
        """Override for source-specific cleanup or document formats such as PDF/OCR."""
        return to_text(body, content_type, url)

    def fetch(self, url):
        """Fetch once per run, with conditional GET, retries and a one-second request interval.

        Text snapshots are keyed by extracted text so changing a parser cannot rewrite old evidence.
        """
        url = urljoin(self.base_url, url)
        if url in self._documents:
            return self._documents[url]
        from ..models import FetchedDocument

        job = self.job
        last, started = FetchedDocument.objects.filter(url=url).first(), time.monotonic()
        headers = {'User-Agent': self.user_agent}
        if last and last.etag:
            headers['If-None-Match'] = last.etag
        if last and last.last_modified:
            headers['If-Modified-Since'] = last.last_modified
        for attempt in range(3):
            time.sleep(10 * attempt or 1)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                    body, info, final_url = response.read(), response.headers, response.url
                break
            except urllib.error.HTTPError as e:
                if e.code == 304 and last:
                    job.write(f'GET {url}: not modified')
                    self._documents[url] = last
                    return last
                if (e.code != 429 and e.code < 500) or attempt == 2:
                    raise
                job.write(f'GET {url}: HTTP {e.code}, retrying')
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt == 2:
                    raise
                job.write(f'GET {url}: {e}, retrying')
        content_type = info.get('Content-Type', '')
        text = self.to_text(body, content_type, final_url)
        doc, _ = FetchedDocument.objects.update_or_create(
            url=url, sha256=hashlib.sha256(text.encode()).hexdigest(),
            defaults={'job': job, 'final_url': final_url, 'content_type': content_type, 'etag': info.get('ETag', ''),
                      'last_modified': info.get('Last-Modified', ''), 'fetched_at': timezone.now(),
                      'text': text})
        job.write(f'GET {url}: {len(body) // 1024} KB, {len(doc.text):,} chars of text in {time.monotonic() - started:.1f}s')
        self._documents[url] = doc
        return doc


    def run(self):
        """Shared runner: fetch serially, extract concurrently, publish on the calling thread."""
        from taggit.models import Tag

        from .. import choices as c, llm, pipeline
        from ..models import Category, PipelineSettings

        job, started = self.job, time.monotonic()

        def fail(call, error):
            job.failed += 1
            job.write(f'{call.slug}: failed: {error!r}')
            job.save()

        def publish(call, docs, fields, evidence):
            result = pipeline.apply(job.organization, call, docs, fields, evidence, settings, version)
            if result != 'unchanged':
                setattr(job, result, getattr(job, result) + 1)
            job.write(f'{call.slug}: {result}')
            job.save()

        try:
            settings = PipelineSettings.load()
            if not settings.openai_api_key:
                raise RuntimeError('No OpenAI API key in Settings → System.')
            job.organization = pipeline.ensure_organization(job.adapter)
            schema = llm.schema(list(Category.objects.values_list('slug', flat=True)))
            prompt = settings.prompt_for(job.adapter)
            version = llm.prompt_version(settings.model + prompt, schema)
            tags = ', '.join(Tag.objects.order_by('name').values_list('name', flat=True))
            calls = list(self.calls())
            if not calls:
                raise RuntimeError('The source listed no calls; the adapter may need updating.')
            if len({call.slug for call in calls}) != len(calls):
                raise ValueError('The source listed duplicate call slugs.')
            job.found = len(calls)
            job.write(f'{job.adapter}: {job.found} calls, {self.workers} extraction workers '
                      f'(model {settings.model}, prompt version {version})')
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
                        text = '\n\n'.join(f'--- Document: {d.url} ---\n{d.text}' for d in docs)
                        context = f'Funder: {job.organization.name}\nCall: {call.name}\nExisting tags: {tags}\n\n{text}'
                        future = pool.submit(llm.extract, settings.openai_api_key, settings.model,
                                             prompt, schema, context)
                        pending[future] = call, docs, text
                    except Exception as error:
                        fail(call, error)
                for future in as_completed(pending):
                    call, docs, text = pending[future]
                    try:
                        data, _ = future.result()
                        fields, evidence, notes = pipeline.verify(data, text)
                        for note in notes:
                            job.write(f'{call.slug}: {note}')
                        publish(call, docs, fields, evidence)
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
