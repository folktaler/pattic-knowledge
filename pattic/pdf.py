"""One record as an A4 PDF: the record page's own details, laid out by typst-service (typst/pattic-card.typ)."""
import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.dateformat import format as date_format

from catalog.models import PipelineSettings

from . import choices as c
from .sources.base import NoRedirect

VERSION = 1  # The shape of the data, named in the template's first line.
TIMEOUT = 20  # Seconds without an answer. A card takes under one second; the service gives up its own queue after 10.
KEEP = 60 * 60 * 24 * 30
# Part of the cache key, so that a new layout is not hidden behind kept PDFs. Deploy typst-service's copy first.
TEMPLATE = Path(__file__).with_name('typst').joinpath('pattic-card.typ').read_text()
COLOURS = {c.Kind.QA: '#003bb2', c.Kind.ANNOUNCEMENT: '#8a4b00', c.Kind.DEADLINE: '#a3122d', c.Kind.COURSE: '#1f6b3a',
           c.Kind.CONCEPT: '#5b3aa8'}
DISCLAIMER = ('This content is for educational purposes. Laws change. Check the source and consult a qualified professional '
              'for your own case.')


class PdfError(Exception):
    """No PDF. refused: the service will not lay this record out, so trying again does not help."""
    def __init__(self, message, refused=False):
        super().__init__(message)
        self.refused = refused


def day(value):
    return date_format(timezone.localtime(value) if hasattr(value, 'hour') else value, 'j M Y') if value else ''


def card(request, item, status, related):
    """The template's data. Nothing here that the record page does not show; item comes from public.with_details."""
    area = item.public_law_area.name if item.public_law_area else ''
    credits = ', '.join(credit.contributor.name for credit in item.public_credits)
    credit_label = 'Answered by' if item.kind == c.Kind.QA else 'Credit'
    source = f'PATTIC {item.get_source_display()}'.strip()
    if item.kind == c.Kind.DEADLINE:
        boxes = [('Due', day(item.next_due or item.last_due) or 'No date listed', ''),
                 ('Applies to', item.applies_to or 'See the original page', ''),
                 ('Where to file', item.portal or 'See the original page', '')]
    else:
        boxes = []
        if item.sections_cited or area:
            boxes.append(('Law', *((item.sections_cited[0], area) if item.sections_cited else (area, ''))))
        if item.kind == c.Kind.CONCEPT:
            if item.applies_to:
                boxes.append(('Applies to', item.applies_to, ''))
        elif item.status != c.Status.AWAITING_ANSWER:
            dated = day(item.shown_date['at']) if item.shown_date and (item.kind != c.Kind.QA or item.answered_at) else ''
            boxes.append((credit_label, credits or source, ', '.join(filter(None, [credits and source, dated]))))
        boxes.append(('Status', status, f'Checked {day(item.last_verified_at)}' if item.last_verified_at else ''))
    sections = []
    if item.kind == c.Kind.QA and item.question:
        sections.append({'heading': 'Question', 'lines': [item.question]})
    if item.body:
        heading = {c.Kind.QA: 'Short answer', c.Kind.CONCEPT: 'In plain words'}.get(item.kind, 'Summary')
        sections.append({'heading': heading, 'markdown': item.body})
    if item.kind == c.Kind.DEADLINE and item.all_due_dates:
        sections.append({'heading': 'Due dates', 'table': {
            'columns': ['Date', 'For'], 'rows': [[day(due.due_on), due.label] for due in item.all_due_dates]}})
    sections.append({'heading': 'Details', 'details': [[label, text] for label, text in [
        ('Law area', area), ('Sections cited', '; '.join(item.sections_cited)), (credit_label, credits),
        ('Asked', day(item.asked_at)), ('Answered', day(item.answered_at)),
        ('Published', '' if item.asked_at else day(item.published_at)),
        ('Original last updated', day(item.source_updated_at)), ('Status', status)] if text]})
    if related:
        sections.append({'heading': 'Related', 'lines': [
            f'{row.get_kind_display()}: {row.title}'
            + (f', due {day(row.next_due or row.last_due)}' if row.kind == c.Kind.DEADLINE and row.last_due else '')
            for row in related]})
    site = PipelineSettings.load(request_or_site=request).site_name
    return {
        'site': site, 'title': item.title, 'summary': item.summary, 'area': area,
        'kind': {'name': item.get_kind_display(), 'colour': COLOURS[item.kind]},
        'boxes': [dict(zip(('label', 'value', 'note'), box)) for box in boxes], 'sections': sections,
        'foot': [*([{'text': 'Source: ', 'url': item.source_url}] if item.source_url else []),
                 {'text': 'Read the latest version at ', 'url': request.build_absolute_uri(item.get_absolute_url())},
                 {'text': DISCLAIMER, 'url': ''}],
    }


def lay_out(data):
    if not settings.PATTIC_TYPST_KEY:
        raise PdfError('PATTIC_TYPST_KEY is not set.')
    # Cloudflare refuses urllib's own User-Agent.
    request = urllib.request.Request(
        f'{settings.PATTIC_TYPST_URL}/pattic-card', json.dumps({'version': VERSION, 'data': data}).encode(),
        {'Content-Type': 'application/json', 'User-Agent': 'pdf-card/1', 'X-Pattic-Key': settings.PATTIC_TYPST_KEY})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=TIMEOUT) as response:
            pdf = response.read()
    except urllib.error.HTTPError as error:
        with error:
            raise PdfError(f'{error.code}: {error.read(500).decode(errors="replace")}', error.code in (400, 413, 422)) from error
    except (OSError, ValueError, urllib.error.URLError) as error:  # Unreachable, too slow, or cut off.
        raise PdfError(repr(error)) from error
    if not pdf.startswith(b'%PDF'):
        raise PdfError('The answer is not a PDF.')
    return pdf


def render(request, item, status, related):
    """The PDF, kept until something printed on it changes, which includes a credited name or the next due date."""
    data = card(request, item, status, related)
    printed = json.dumps([VERSION, TEMPLATE, settings.PATTIC_TYPST_URL, data], sort_keys=True).encode()
    key = f'pattic-pdf:{hashlib.sha256(printed).hexdigest()}'
    pdf = cache.get(key)
    if pdf is None:
        pdf = lay_out({**data, 'made': f'{request.get_host()} · PDF made {day(timezone.now())}'})
        cache.set(key, pdf, KEEP)
    return pdf
