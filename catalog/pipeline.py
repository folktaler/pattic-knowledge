"""Runs an adapter: fetch → text → LLM → published Scheme revisions, logged on a Job.

Only fields whose extracted value changed since the scheme's last extraction are applied, so editors' corrections
to other fields stay. Pages are fetched one at a time (politeness); LLM calls run in parallel.
"""
import hashlib
import html
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from taggit.models import Tag

from . import choices as c
from . import llm
from .adapters import ADAPTERS
from .models import Category, Extraction, FetchedDocument, Job, Organization, PipelineSettings, Scheme
from .text import normalize, to_text

USER_AGENT = 'IndiaScienceGrantsBot/0.1'
WORKERS = 6
FACTS = ['name', 'slug', 'starts_at', 'ends_at', 'official_url', 'source_url', 'application_url']
RICH_TEXT = ['description', 'eligibility_description', 'application_instructions']
DECIMALS = ['amount_min', 'amount_max', 'application_fee']
EMPTY = (None, '', [], c.CountryRule.ANY)


def ensure_organization(key):
    meta = ADAPTERS[key].ORGANIZATION
    return Organization.objects.filter(slug=meta['slug']).first() or Organization.objects.create(**meta)


def fetch(job, url, clean=None):
    """FetchedDocument for the current content of url. Conditional GET against the last fetch; ≤1 request/s.
    clean(text), from the adapter, removes text that changes on every visit."""
    last, started = FetchedDocument.objects.filter(url=url).first(), time.monotonic()
    headers = {'User-Agent': USER_AGENT}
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
                return last
            if (e.code != 429 and e.code < 500) or attempt == 2:
                raise
            job.write(f'GET {url}: HTTP {e.code}, retrying')
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 2:
                raise
            job.write(f'GET {url}: {e}, retrying')
    if urlsplit(final_url).path != urlsplit(url).path:
        raise RuntimeError(f'{url} redirects to {final_url}; the source link needs fixing')
    content_type, text = info.get('Content-Type', ''), to_text(body, info.get('Content-Type', ''))
    doc, _ = FetchedDocument.objects.update_or_create(
        url=url, sha256=hashlib.sha256(body).hexdigest(),
        defaults={'job': job, 'final_url': final_url, 'content_type': content_type, 'etag': info.get('ETag', ''),
                  'last_modified': info.get('Last-Modified', ''), 'fetched_at': timezone.now(),
                  'text': clean(text) if clean else text})
    job.write(f'GET {url}: {len(body) // 1024} KB, {len(doc.text):,} chars of text in {time.monotonic() - started:.1f}s')
    return doc


def verify(data, text):
    """Unwraps quoted fields, dropping values whose quote is not in the text and combinations the model rejects."""
    source, evidence, notes = normalize(text), {}, []
    for name in llm.QUOTED:
        value, quote = data[name]['value'], data[name]['quote'].strip()
        if value in (None, []):
            pass
        elif quote and normalize(quote) in source:
            evidence[name] = quote
        else:
            notes.append(f'dropped {name}={value!r}: its quote is not in the text')
            value = [] if isinstance(value, list) else None
        data[name] = value
    for rule, countries in [('applicant_rule', 'applicant_countries'), ('work_rule', 'work_countries')]:
        if (data[rule] == c.CountryRule.ANY) != (not data[countries]):
            data[rule], data[countries] = c.CountryRule.ANY, []
    if (data['amount_min'] is not None or data['amount_max'] is not None) and not (data['currency'] and data['amount_period']):
        notes.append('dropped amounts: no currency or period')
        data['amount_min'] = data['amount_max'] = None
    if data['application_fee'] is not None and not data['currency']:
        notes.append('dropped application_fee: no currency')
        data['application_fee'] = None
    return data, evidence, notes


def rich_text(text):
    """Plain lines and "- " items to escaped HTML: the model's output never reaches a page as markup."""
    out, items = [], []
    for line in [*text.splitlines(), '']:
        line = line.strip()
        if line.startswith('- '):
            items.append(f'<li>{html.escape(line[2:])}</li>')
            continue
        if items:
            out.append(f'<ul>{"".join(items)}</ul>')
            items = []
        if line:
            out.append(f'<p>{html.escape(line)}</p>')
    return ''.join(out)


def to_model(name, value):
    """An extraction output value (JSON) as a Scheme field value."""
    if name in ('starts_at', 'ends_at'):
        return value and datetime.fromisoformat(value)
    if name in RICH_TEXT:
        return rich_text(value)
    if name in DECIMALS:
        return None if value is None else Decimal(str(value))
    if name == 'categories':
        return list(Category.objects.filter(slug__in=value))
    if value is None and not Scheme._meta.get_field(name).null:
        return ''
    return value


def current(scheme, name):
    """A Scheme field's value, as to_model() gives it."""
    if name == 'categories':
        return list(scheme.categories.all())
    if name == 'tags':
        return list(scheme.tags.names())
    return getattr(scheme, name)


def prepare(job, org, call, clean, version, tags):
    """Fetches a call's documents and finds its scheme and last extraction (main thread)."""
    docs = [fetch(job, url, clean) for url in call['documents']]
    scheme = Scheme.objects.filter(slug=call['slug']).first()
    last = scheme.extractions.first() if scheme else None
    reuse = (last and last.prompt_version == version
             and sorted(d.text for d in docs) == sorted(last.documents.values_list('text', flat=True)))
    return {'call': call, 'docs': docs, 'scheme': scheme, 'last': last,
            'reuse': reuse and {k: v for k, v in last.output.items() if k not in FACTS},
            'text': f'Funder: {org.name}\nCall: {call["name"]}\nExisting tags: {tags}\n\n' + '\n\n'.join(
                f'--- Document: {d.url} ---\n{d.text}' for d in docs)}


def extract(settings, schema, p):
    """Returns (fields, evidence, notes, summary). Runs in a worker thread, so no database access."""
    if p['reuse']:
        return p['reuse'], p['last'].evidence, [], 'documents, prompt and model unchanged: reusing the last extraction'
    started = time.monotonic()
    data, usage = llm.extract(settings.openai_api_key, settings.model, settings.extraction_prompt, schema, p['text'])
    return (*verify(data, p['text']), f'{settings.model}: {usage.get("input_tokens")} → {usage.get("output_tokens")} '
                                      f'tokens in {time.monotonic() - started:.1f}s')


def apply(job, org, p, fields, evidence, settings, version):
    """Publishes the fields that changed since the last extraction. Returns (created/updated/unchanged, fields)."""
    call, scheme, last, now = p['call'], p['scheme'], p['last'], timezone.now()
    output = {**fields, **{name: call[name].isoformat() if isinstance(call[name], datetime) else call[name]
                           for name in FACTS}}
    if last and last.output == output:
        Scheme.objects.filter(pk=scheme.pk).update(last_verified_at=now)
        return 'unchanged', []

    changed = [name for name, value in output.items() if not last or last.output.get(name) != value]
    created = scheme is None
    if created:
        previous = call['starts_at'] and Scheme.objects.filter(
            slug__startswith=call['series'] + '-', starts_at__lt=call['starts_at']).order_by('-starts_at').first()
        scheme = Scheme(organization=org, previous=previous)
    for name in changed:
        value = to_model(name, output[name])
        if created and scheme.previous and name not in FACTS and value in EMPTY:
            value = current(scheme.previous, name)  # Carry forward what this round's page doesn't restate.
        scheme.tags.set(value) if name == 'tags' else setattr(scheme, name, value)
    scheme.last_verified_at = now
    scheme.amount_max_base = scheme.amount_max if scheme.currency == c.Currency.INR else None  # Site base: INR.
    if created:
        scheme.save()
    revision = scheme.save_revision(clean=False)
    revision.publish()
    Extraction.objects.create(
        scheme=scheme, doc_kind=c.DocKind.NEW_CALL, model=settings.model, prompt_version=version, output=output,
        evidence=evidence, status=c.ExtractionStatus.APPLIED, applied_revision=revision).documents.set(p['docs'])
    try:
        scheme.clean()
    except ValidationError as e:
        job.write(f'{call["slug"]}: needs review: {"; ".join(e.messages)}')
    return 'created' if created else 'updated', changed


def run(key):
    """Run one adapter and return its Job."""
    adapter, org, started = ADAPTERS[key], ensure_organization(key), time.monotonic()
    job = Job.objects.create(adapter=key, organization=org)
    settings = PipelineSettings.load()

    def fail(call, e):
        job.failed += 1
        job.write(f'{call["slug"]}: failed: {e!r}')

    try:
        if not settings.openai_api_key:
            raise RuntimeError('No OpenAI API key in Settings → Pipeline.')
        schema = llm.schema(list(Category.objects.values_list('slug', flat=True)))
        version = llm.prompt_version(settings.model + settings.extraction_prompt, schema)
        clean = getattr(adapter, 'clean', None)
        job.write(f'{key}: listing calls (model {settings.model}, prompt version {version})')
        calls = adapter.calls(lambda url: fetch(job, url, clean))
        if not calls:
            raise RuntimeError('The source listed no calls; the adapter may need updating.')
        job.found = len(calls)
        job.write(f'{len(calls)} calls listed; fetching their documents')
        tags = ', '.join(Tag.objects.order_by('name').values_list('name', flat=True))
        pending = []
        for call in calls:
            try:
                pending.append(prepare(job, org, call, clean, version, tags))
            except Exception as e:
                fail(call, e)
        job.save()

        job.write(f'extracting {len(pending)} calls, {WORKERS} at a time')
        with ThreadPoolExecutor(WORKERS) as pool:
            futures = {pool.submit(extract, settings, schema, p): p for p in pending}
            for future in as_completed(futures):
                slug = futures[future]['call']['slug']
                try:
                    fields, evidence, notes, summary = future.result()
                    job.write(f'{slug}: {summary}')
                    for note in notes:
                        job.write(f'{slug}: {note}')
                    with transaction.atomic():
                        result, changed = apply(job, org, futures[future], fields, evidence, settings, version)
                    if result != 'unchanged':
                        setattr(job, result, getattr(job, result) + 1)
                    job.write(f'{slug}: {result}{": " + ", ".join(changed) if changed else ""}')
                except Exception as e:
                    fail(futures[future]['call'], e)
                job.save()
        job.status = (c.JobStatus.SUCCESS if not job.failed else
                      c.JobStatus.PARTIAL if job.failed < job.found else c.JobStatus.FAILED)
    except Exception as e:
        job.write(f'failed: {e!r}')
        job.status = c.JobStatus.FAILED
    job.finished_at = timezone.now()
    job.write(f'{job.status} in {time.monotonic() - started:.0f}s: {job.found} found, {job.created} created, '
              f'{job.updated} updated, {job.failed} failed')
    job.save()
    return job
