import json
import re
from decimal import Decimal
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element

import markdown as md
from django import template
from django.utils import timezone
from django.utils.safestring import mark_safe
from markdown.treeprocessors import Treeprocessor

from catalog import choices as c
from catalog.countries import COUNTRIES

register = template.Library()

SAFE_SCHEMES = ('http://', 'https://', 'mailto:')
COUNTRY_NAMES = dict(COUNTRIES)


class SafeTree(Treeprocessor):
    """Scraped, LLM-extracted Markdown is untrusted: keep only web links, drop images, and nest headings under the page's h2s."""

    def run(self, root):
        for el in root.iter():
            if el.tag == 'a':
                href = el.get('href', '')
                el.attrib.clear()
                if href.lower().startswith(SAFE_SCHEMES):
                    el.set('href', href)
                    el.set('rel', 'nofollow noopener')
            elif el.tag == 'img':
                alt = el.get('alt', '')
                el.attrib.clear()
                el.tag, el.text = 'span', alt
            elif el.tag in ('h1', 'h2', 'h3', 'h4'):
                el.tag = f'h{min(int(el.tag[1]) + 2, 6)}'


class SafeExtension(md.Extension):
    def extendMarkdown(self, m):
        # Raw HTML is escaped instead of passed through.
        m.preprocessors.deregister('html_block')
        m.inlinePatterns.deregister('html')
        m.treeprocessors.register(SafeTree(m), 'safe_tree', 0)


@register.filter
def markdown(text):
    if not text:
        return ''
    return mark_safe(md.markdown(text, extensions=[SafeExtension(), 'sane_lists']))


def _trim(value):
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def _indian_digits(n):
    """12345678 → 1,23,45,678."""
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ','.join([head, *groups, tail]) if head else ','.join([*groups, tail])


def format_amount(value, currency):
    if value is None:
        return ''
    value = Decimal(value)
    if currency == c.Currency.INR:
        if value >= 10_000_000:
            return f'₹{_trim(value / 10_000_000)} crore'
        if value >= 100_000:
            return f'₹{_trim(value / 100_000)} lakh'
        return f'₹{_indian_digits(int(value))}'
    return f'{currency} {int(value):,}' if value == int(value) else f'{currency} {value:,.2f}'


PERIODS = {c.AmountPeriod.PER_MONTH: ' / month', c.AmountPeriod.PER_YEAR: ' / year'}


@register.filter
def amount(scheme):
    """The award value as the institution states it: "₹10 lakh – ₹1 crore / year", "Up to USD 50,000"."""
    lo, hi, cur = scheme.amount_min, scheme.amount_max, scheme.currency
    if lo is None and hi is None:
        return ''
    if lo is not None and hi is not None and lo != hi:
        text = f'{format_amount(lo, cur)} – {format_amount(hi, cur)}'
    elif hi is not None:
        text = format_amount(hi, cur) if lo == hi else f'Up to {format_amount(hi, cur)}'
    else:
        text = f'From {format_amount(lo, cur)}'
    return text + PERIODS.get(scheme.amount_period, '')


@register.filter
def fee(scheme):
    return format_amount(scheme.application_fee, scheme.currency) if scheme.application_fee else ''


@register.filter
def days_until(dt):
    if not dt:
        return None
    return (timezone.localdate(dt) - timezone.localdate()).days


@register.filter
def label_list(values, enum_name):
    """['postdoc', 'senior'], 'CareerStage' → ['Postdoc', 'Senior']."""
    names = dict(getattr(c, enum_name).choices)
    return [str(names.get(v, v)) for v in values or []]


@register.filter
def labels(values, enum_name):
    """['postdoc', 'senior'], 'CareerStage' → 'Postdoc, Senior'."""
    if 'any' in (values or []):
        return 'Any'
    return ', '.join(label_list(values, enum_name))


STAGE_ORDER = [v for v in c.CareerStage.values if v != c.CareerStage.ANY]


@register.filter
def stages(values):
    """Career stages in plain words: a contiguous run of three or more collapses to "Postdoc to Senior".
    Empty when open to any stage."""
    picked = sorted({STAGE_ORDER.index(v) for v in values or [] if v in STAGE_ORDER})
    if not picked or 'any' in (values or []) or len(picked) == len(STAGE_ORDER):
        return ''
    names = [str(c.CareerStage(STAGE_ORDER[i]).label) for i in picked]
    if len(picked) >= 3 and picked[-1] - picked[0] == len(picked) - 1:
        return f'{names[0]} to {names[-1].lower()}'
    return ', '.join(names[:1] + [n.lower() for n in names[1:]])


ACRONYM = re.compile(r'\(([^()]+)\)(\s+—\s+.+)?\s*$')


@register.filter
def short_name(name):
    """'Department of Health Research (DHR)' → 'DHR', '… (USIEF) — Fulbright' → 'USIEF — Fulbright'.
    Names without an acronym stay as they are."""
    match = ACRONYM.search(name or '')
    return match.group(1).strip() + (match.group(2) or '').rstrip() if match else name


@register.filter
def countries(codes):
    return ', '.join(COUNTRY_NAMES.get(code, code) for code in codes or [])


@register.filter
def country(code):
    return COUNTRY_NAMES.get(code, code)


@register.filter
def duration(months):
    if not months:
        return ''
    if months % 12 == 0:
        years = months // 12
        return f'{years} year{"s" if years > 1 else ""}'
    return f'{months} months'


@register.filter
def intcomma(value):
    """Indian digit grouping: 123456 → 1,23,456."""
    try:
        return _indian_digits(int(value))
    except (TypeError, ValueError):
        return value


@register.filter
def is_pdf(url):
    return urlsplit(url or '').path.lower().endswith('.pdf')


@register.filter
def ld_json(data):
    """A JSON-LD <script>, escaped so text in the data cannot close the tag."""
    text = json.dumps(data, ensure_ascii=False).translate({ord('<'): '\\u003c', ord('>'): '\\u003e', ord('&'): '\\u0026'})
    return mark_safe(f'<script type="application/ld+json">{text}</script>')


@register.simple_tag(takes_context=True)
def canonical_url(context):
    """The page's absolute URL without filters or search, keeping only a page number past 1."""
    request = context['request']
    url = request.build_absolute_uri(request.path)
    page = request.GET.get('page', '')
    return f'{url}?page={page}' if page.isdigit() and int(page) > 1 else url


@register.simple_tag(takes_context=True)
def absolute_url(context, path):
    return context['request'].build_absolute_uri(path)
