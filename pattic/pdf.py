"""One record as an A4 PDF: the record page's own details, laid out by typst-service (typst/pattic-card.typ)."""
import hashlib
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings
from django.core.cache import caches
from django.utils import timezone
from django.utils.dateformat import format as date_format

from catalog.models import PipelineSettings

from . import choices as c
from .sources.base import NoRedirect

VERSION = 1  # The shape of the data, named in the template's first line.
TIMEOUT = 15  # Seconds without an answer. A card takes under one, after up to 10 in typst-service's queue (RECEIPT_QUEUE_MS).
KEEP = 60 * 60 * 24 * 30
KEEP_REFUSED = 60 * 60 * 24  # The service may get a font that it lacks now.
KEEP_FAILED = 30  # Seconds before the service is asked again.
DOWN = 'pattic-pdf:down'
# PDFs one web process makes or waits for at once. docker/start.sh gives each process 4 threads, so 2 stay for pages.
SLOTS = threading.BoundedSemaphore(2)
# Part of the cache key, so that a new layout is not hidden behind kept PDFs. Deploy typst-service's copy first.
TEMPLATE = Path(__file__).with_name('typst').joinpath('pattic-card.typ').read_text()
COLOURS = {c.Kind.QA: '#003bb2', c.Kind.ANNOUNCEMENT: '#8a4b00', c.Kind.DEADLINE: '#a3122d', c.Kind.COURSE: '#1f6b3a',
           c.Kind.CONCEPT: '#5b3aa8'}
PASSED = 'Date passed'
# The site prints raw HTML as text, but the card's Markdown reader drops it, so every < is escaped except in code, in an
# <address> that is a link, and where it is escaped already.
NOT_HTML = re.compile(r'\\.|(?<!`)(`+)(?!`)(?:(?!\n\s*\n).)*?(?<!`)\1(?!`)'
                      r'|<(?:(?:https?://|mailto:)[^\s<>]*|[^\s<>@]+@[^\s<>@]+)>|<', re.S | re.I)
DISCLAIMER = ('This content is for educational purposes. Laws change. Check the source and consult a qualified professional '
              'for your own case.')


class PdfError(Exception):
    """No PDF. refused: the service will not lay this record out, so trying again does not help. down: it cannot be reached.
    known: remembered from an earlier request, which logged it."""
    def __init__(self, message, refused=False, down=False, known=False):
        super().__init__(message)
        self.refused, self.down, self.known = refused, down, known


def day(value):
    return date_format(timezone.localtime(value) if hasattr(value, 'hour') else value, 'j M Y') if value else ''


class English:
    """The words of the card as they are. translation.Words has the same methods for another language."""
    language, strings = 'en', None

    def label(self, text, *values):
        return text.format(*values)

    def text(self, text):
        return text

    day = markdown = text


def passed(item):
    return bool(item.last_due and not item.next_due)


def due_dates(item, words):
    today, date, label = timezone.localdate(), words.label('Date'), words.label('For')
    rows = [[words.day(day(due.due_on)), words.text(due.label), words.label(PASSED) if due.due_on < today else ''] for due in item.all_due_dates]
    if not any(mark for *_, mark in rows):
        return {'columns': [date, label], 'rows': [row[:2] for row in rows]}
    return {'columns': [date, label, ''], 'rows': rows}


def card(request, item, status, related, words=English()):
    """The template's data. Nothing here that the record page does not show; item comes from public.with_details. Names of contributors,
    sections of law and addresses are the same in every language."""
    def at(value):
        return words.day(day(value))
    label, status = words.label, words.label(status)
    area = words.text(item.public_law_area.name) if item.public_law_area else ''
    credits = ', '.join(credit.contributor.name for credit in item.public_credits)
    credit_label = label('Answered by' if item.kind == c.Kind.QA else 'Credit')
    source = label(f'PATTIC {item.get_source_display()}'.strip())
    if item.kind == c.Kind.DEADLINE:
        boxes = [(label('Due'), at(item.next_due or item.last_due) or label('No date listed'), label(PASSED) if passed(item) else ''),
                 (label('Applies to'), words.text(item.applies_to) or label('See the original page'), ''),
                 (label('Where to file'), item.portal or label('See the original page'), '')]
    else:
        boxes = []
        if item.sections_cited or area:
            boxes.append((label('Law'), *((item.sections_cited[0], area) if item.sections_cited else (area, ''))))
        if item.kind == c.Kind.CONCEPT:
            if item.applies_to:
                boxes.append((label('Applies to'), words.text(item.applies_to), ''))
        elif item.status != c.Status.AWAITING_ANSWER:
            dated = at(item.shown_date['at']) if item.shown_date and (item.kind != c.Kind.QA or item.answered_at) else ''
            boxes.append((credit_label, credits or source, ', '.join(filter(None, [credits and source, dated]))))
        boxes.append((label('Status'), status, label('Checked {}', at(item.last_verified_at)) if item.last_verified_at else ''))
    sections = []
    if words.strings:
        heading, notice = words.strings['notice']
        sections.append({'heading': heading, 'lines': [notice]})
    if item.kind == c.Kind.QA and item.question:
        sections.append({'heading': label('Question'), 'lines': [words.text(item.question)]})
    if item.body:
        heading = {c.Kind.QA: 'Short answer', c.Kind.CONCEPT: 'In plain words'}.get(item.kind, 'Summary')
        sections.append({'heading': label(heading), 'markdown': NOT_HTML.sub(lambda match: '\\<' if match[0] == '<' else match[0],
                                                                              words.markdown(item.body))})
    if item.kind == c.Kind.DEADLINE and item.all_due_dates:
        sections.append({'heading': label('Due dates'), 'table': due_dates(item, words)})
    sections.append({'heading': label('Details'), 'details': [[name, text] for name, text in [
        (label('Law area'), area), (label('Sections cited'), '; '.join(item.sections_cited)), (credit_label, credits),
        (label('Asked'), at(item.asked_at)), (label('Answered'), at(item.answered_at)),
        (label('Published'), '' if item.asked_at else at(item.published_at)),
        (label('Original last updated'), at(item.source_updated_at)), (label('Status'), status)] if text]})
    if related:
        sections.append({'heading': label('Related'), 'lines': [
            f'{label(row.get_kind_display())}: {words.text(row.title)}'
            + (label(', due {}', at(row.next_due or row.last_due)) if row.kind == c.Kind.DEADLINE and row.last_due else '')
            + (label(f' ({PASSED.lower()})') if row.kind == c.Kind.DEADLINE and passed(row) else '')
            + (label(' (ended)') if row.over else '')
            for row in related]})
    site = PipelineSettings.load(request_or_site=request).site_name
    return {
        'site': site, 'lang': words.language, 'title': words.text(item.title), 'summary': words.text(item.summary), 'area': area,
        'kind': {'name': label(item.get_kind_display()), 'colour': COLOURS[item.kind]},
        'boxes': [dict(zip(('label', 'value', 'note'), box)) for box in boxes], 'sections': sections,
        'foot': [*([{'text': label('Source: '), 'url': item.source_url}] if item.source_url else []),
                 {'text': label('Read the latest version at '), 'url': request.build_absolute_uri(item.get_absolute_url())},
                 {'text': label(DISCLAIMER), 'url': ''}],
    }


LOST = (OSError, ValueError, http.client.HTTPException)  # Unreachable, too slow, or cut off.


def lay_out(data):
    # Cloudflare refuses urllib's own User-Agent.
    request = urllib.request.Request(
        f'{settings.PATTIC_TYPST_URL}/pattic-card', json.dumps({'version': VERSION, 'data': data}).encode(),
        {'Content-Type': 'application/json', 'User-Agent': 'pdf-card/1', 'X-Pattic-Key': settings.PATTIC_TYPST_KEY})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=TIMEOUT) as response:
            pdf = response.read()
    except urllib.error.HTTPError as error:
        with error:
            try:
                reason = error.read(500).decode(errors='replace')
            except LOST as lost:
                reason = repr(lost)
        raise PdfError(f'{error.code}: {reason}', refused=error.code in (400, 413, 422)) from error
    except LOST as error:
        # urllib wraps a failed connection only. A service that was reached and is slow can still serve other records.
        raise PdfError(repr(error), down=isinstance(error, urllib.error.URLError)) from error
    if not pdf.startswith(b'%PDF'):
        raise PdfError('The answer is not a PDF.')
    return pdf


def cache_key(data):
    printed = json.dumps([VERSION, TEMPLATE, settings.PATTIC_TYPST_URL, data], sort_keys=True).encode()
    return f'pattic-pdf:{hashlib.sha256(printed).hexdigest()}'


def refused(request, item, status, related, words=English()):
    """Whether the service has said that it cannot lay this record out as it is now."""
    return caches['pdf'].get(f'{cache_key(card(request, item, status, related, words))}:failed') == 'refused'


def kept(key):
    """The PDF or None. A failure that is still remembered is raised again."""
    if pdf := caches['pdf'].get(key):
        return pdf
    if failed := caches['pdf'].get(f'{key}:failed') or caches['pdf'].get(DOWN):
        raise PdfError(f'Remembered: {failed}', refused=failed == 'refused', known=True)


def make(key, data):
    try:
        pdf = lay_out(data)
    except PdfError as error:
        caches['pdf'].set(DOWN if error.down else f'{key}:failed', 'refused' if error.refused else 'failed',
                          KEEP_REFUSED if error.refused else KEEP_FAILED)
        raise
    caches['pdf'].set(key, pdf, KEEP)
    return pdf


def render(request, item, status, related, words=English()):
    """The PDF, kept until something printed on it changes, which includes a credited name or the next due date."""
    if not settings.PATTIC_TYPST_KEY:
        raise PdfError('PATTIC_TYPST_KEY is not set.')
    data = card(request, item, status, related, words)
    key = cache_key(data)
    if pdf := kept(key):
        return pdf
    if not SLOTS.acquire(blocking=False):
        raise PdfError('Too many PDFs are being made.')
    try:
        # One request makes the PDF, in whichever web process; others for the same record wait for it.
        making, until = f'{key}:making', time.monotonic() + TIMEOUT
        while not caches['pdf'].add(making, 1, 2 * TIMEOUT):
            if time.monotonic() > until:
                raise PdfError('Another request is still making this PDF.')
            time.sleep(0.2)
            if pdf := kept(key):
                return pdf
        try:
            return kept(key) or make(key, {**data, 'made': f'{request.get_host()} · {words.label("PDF made {}", words.day(day(timezone.now())))}'})
        finally:
            caches['pdf'].delete(making)
    finally:
        SLOTS.release()
