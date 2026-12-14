import json
import re
from datetime import date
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


MONTHS = {m.lower(): i for i, names in enumerate(zip(
    ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'),
    ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')), 1) for m in names} | {'sept': 9}
_MONTH = '|'.join(sorted(MONTHS, key=len, reverse=True))
_WEEKDAY = r'(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?'
_ORD = r'(?:st|nd|rd|th)?'
# All-numeric dates (03/04/2026) are left alone: day-month order is ambiguous. \x02/\x03 delimit Markdown placeholders.
TOKEN = re.compile(
    rf'(?P<url>\b(?:https?://|www\.)[^\s<>"\x02\x03]+)'
    rf'|(?P<email>\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+)'
    rf'|\b{_WEEKDAY}(?:(?P<d1>\d{{1,2}}){_ORD}\s+(?:of\s+)?(?P<m1>{_MONTH})\.?,?\s+(?P<y1>\d{{4}})'
    rf'|(?P<m2>{_MONTH})\.?\s+(?P<d2>\d{{1,2}}){_ORD},?\s+(?P<y2>\d{{4}})'
    rf'|(?P<y3>\d{{4}})-(?P<m3>\d{{2}})-(?P<d3>\d{{2}}))\b', re.I)
# The second half of a range ("1–15 July 2026", "13 and 14 Nov") can't be reformatted alone.
RANGE = re.compile(rf'(?<!\d)\d{{1,2}}{_ORD}\s*(?:[-–—]|to|and|&)\s*$', re.I)


def _date(m):
    for i in '123':
        if m[f'y{i}']:
            month = m[f'm{i}']
            try:
                d = date(int(m[f'y{i}']), int(month) if month.isdigit() else MONTHS[month.lower()], int(m[f'd{i}']))
            except ValueError:
                return None
            return f'{d:%a}, {d.day} {d:%b %Y}'


def _link(href, text):
    a = Element('a', {'href': href, 'rel': 'nofollow noopener'})
    a.text = text
    return a


def _segments(text):
    """Text → [leading text, <a>, <a>, ...] with each link's tail holding the text after it."""
    out, pos = [''], 0
    for m in TOKEN.finditer(text):
        before = text[pos:m.start()]
        if m['url'] or m['email']:
            value = m[0]
            if m['url']:
                value = value.rstrip('.,;:!?\'"')
                while value.endswith(')') and value.count(')') > value.count('('):
                    value = value[:-1]
                href = value if '://' in value else 'https://' + value
            else:
                value = value.rstrip('.')
                href = 'mailto:' + value
            link = _link(href, value)
            if len(out) == 1:
                out[0] += before
            else:
                out[-1].tail = (out[-1].tail or '') + before
            link.tail = text[m.start() + len(value):m.end()]
            out.append(link)
        else:
            formatted = None if RANGE.search(text[:m.start()]) else _date(m)
            chunk = before + (formatted or m[0])
            if len(out) == 1:
                out[0] += chunk
            else:
                out[-1].tail = (out[-1].tail or '') + chunk
        pos = m.end()
    if len(out) == 1:
        out[0] += text[pos:]
    else:
        out[-1].tail = (out[-1].tail or '') + text[pos:]
    return out


class AutoTree(Treeprocessor):
    """Link bare URLs and e-mails, and write unambiguous dates as `Mon, 13 Nov 2026`, outside links and code."""

    def fill(self, parent, index, text):
        head, *links = _segments(text)
        for i, link in enumerate(links):
            parent.insert(index + i, link)
        return head

    def walk(self, el, skip=False):
        skip = skip or el.tag in ('a', 'code', 'pre')
        children = list(el)
        if not skip and el.text:
            el.text = self.fill(el, 0, el.text)
        for child in children:
            self.walk(child, skip)
            if not skip and child.tail:
                child.tail = self.fill(el, list(el).index(child) + 1, child.tail)

    def run(self, root):
        self.walk(root)


class SafeExtension(md.Extension):
    def extendMarkdown(self, m):
        # Raw HTML is escaped instead of passed through.
        m.preprocessors.deregister('html_block')
        m.inlinePatterns.deregister('html')
        m.treeprocessors.register(SafeTree(m), 'safe_tree', 0)
        # After 'unescape' (0), so backslash-escape placeholders are already resolved.
        m.treeprocessors.register(AutoTree(m), 'auto_tree', -1)


@register.filter
def startswith(value, prefix):
    return bool(prefix) and str(value).startswith(prefix)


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


CURRENCY_SYMBOLS = {c.Currency.INR: '₹', c.Currency.EUR: '€', c.Currency.USD: '$', c.Currency.GBP: '£'}


def format_amount(value, currency, *, show_currency=True):
    if value is None:
        return ''
    value = Decimal(value)
    prefix = CURRENCY_SYMBOLS.get(currency, f'{currency} ' if show_currency else '')
    if currency == c.Currency.INR:
        if value >= 10_000_000:
            return f'{prefix}{_trim(value / 10_000_000)} crore'
        if value >= 100_000:
            return f'{prefix}{_trim(value / 100_000)} lakh'
        return f'{prefix}{_indian_digits(int(value))}'
    if value >= 1_000_000:
        return f'{prefix}{_trim(value / 1_000_000)}M'
    if value >= 100_000:
        return f'{prefix}{_trim(value / 1_000)}K'
    return f'{prefix}{int(value):,}' if value == int(value) else f'{prefix}{value:,.2f}'


PERIODS = {c.AmountPeriod.PER_MONTH: ' / month', c.AmountPeriod.PER_YEAR: ' / year'}


@register.filter
def amount(scheme, *, show_bounds=True):
    """The award value as the institution states it: "₹10 lakh – ₹1 crore / year", "Up to $50,000", "$250K – $1.5M"."""
    lo, hi, cur = scheme.amount_min, scheme.amount_max, scheme.currency
    if lo is None and hi is None:
        return ''
    if lo is not None and hi is not None and lo != hi:
        low, high = format_amount(lo, cur), format_amount(hi, cur, show_currency=False)
        for unit in (' crore', ' lakh', 'M', 'K'):
            if low.endswith(unit) and high.endswith(unit):
                low = low.removesuffix(unit)
                break
        text = f'{low} – {high}'
    elif hi is not None:
        text = format_amount(hi, cur) if lo == hi or not show_bounds else f'Up to {format_amount(hi, cur)}'
    else:
        text = f'From {format_amount(lo, cur)}' if show_bounds else format_amount(lo, cur)
    return text + PERIODS.get(scheme.amount_period, '')


@register.filter
def fee(scheme):
    return format_amount(scheme.application_fee, scheme.currency) if scheme.application_fee else ''


@register.filter
def inr_amount(scheme, exchange_rates):
    from types import SimpleNamespace

    rate = exchange_rates.rates.get(scheme.currency) if exchange_rates else None
    if not rate or scheme.currency == c.Currency.INR:
        return ''
    rate = Decimal(rate)
    return amount(SimpleNamespace(
        amount_min=scheme.amount_min * rate if scheme.amount_min is not None else None,
        amount_max=scheme.amount_max * rate if scheme.amount_max is not None else None,
        currency=c.Currency.INR, amount_period=scheme.amount_period), show_bounds=False)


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


def _or(items, conj='or'):
    """['a', 'b', 'c'] → 'a, b or c'."""
    items = list(items)
    return f'{", ".join(items[:-1])} {conj} {items[-1]}' if len(items) > 1 else ''.join(items)


THE_COUNTRIES = {'US', 'GB', 'NL', 'AE', 'PH'}


def _places(codes):
    return _or(('the ' if code in THE_COUNTRIES else '') + COUNTRY_NAMES.get(code, code) for code in codes or [])


def _a(phrase):
    return ('an ' if phrase[:1].lower() in 'aeiou' else 'a ') + phrase


STAGE_NOUNS = {
    c.CareerStage.SCHOOL: 'school student', c.CareerStage.UNDERGRADUATE: 'undergraduate student',
    c.CareerStage.POSTGRADUATE: 'postgraduate student', c.CareerStage.DOCTORAL_CANDIDATE: 'doctoral candidate',
    c.CareerStage.POSTDOC: 'postdoc', c.CareerStage.EARLY_CAREER_RESEARCHER: 'early-career researcher',
    c.CareerStage.MID_CAREER: 'mid-career researcher', c.CareerStage.SENIOR: 'senior researcher',
}
QUALIFICATIONS = {
    c.Qualification.SECONDARY: 'Have completed secondary school',
    c.Qualification.BACHELORS: "Hold at least a bachelor's degree",
    c.Qualification.MASTERS: "Hold at least a master's degree",
    c.Qualification.DOCTORATE: 'Hold a doctorate',
}
GROUPS = {
    c.RestrictedTo.WOMEN: 'be a woman', c.RestrictedTo.DISABILITY: 'be a person with a disability',
    c.RestrictedTo.CAREER_BREAK: 'be returning from a career break',
    c.RestrictedTo.UNDERREPRESENTED: 'belong to an underrepresented group', c.RestrictedTo.INDIGENOUS: 'be Indigenous',
}


@register.simple_tag
def requirements(scheme):
    """A scheme's structured eligibility as sentences that complete "To apply, you must …", plus the
    dimensions left open: {'must': ['Be 45 or younger', …], 'open': ['career stage', …]}."""
    must, open_ = [], []
    if scheme.applicant_type:
        must.append(f'Apply as {_a(scheme.get_applicant_type_display().lower())}')

    stages = [STAGE_NOUNS[s] for s in STAGE_ORDER if s in (scheme.career_stages or [])]
    if stages and 'any' not in scheme.career_stages and len(stages) < len(STAGE_ORDER):
        must.append('Be ' + _a(_or(stages)))
    else:
        open_.append('career stage')

    if scheme.min_qualification:
        must.append(QUALIFICATIONS[scheme.min_qualification])
    if scheme.max_years_since_phd:
        n = scheme.max_years_since_phd
        must.append(f'Have completed your PhD within the last {n} year{"s" if n > 1 else ""}')
    if scheme.age_min and scheme.age_max:
        must.append(f'Be aged {scheme.age_min}–{scheme.age_max}')
    elif scheme.age_max:
        must.append(f'Be {scheme.age_max} or younger')
    elif scheme.age_min:
        must.append(f'Be {scheme.age_min} or older')
    if scheme.restricted_to:
        text = ', or '.join(GROUPS[g] for g in scheme.restricted_to if g in GROUPS)
        must.append(text[:1].upper() + text[1:])

    hosts = [] if 'any' in (scheme.host_institution_types or []) else label_list(scheme.host_institution_types, 'HostInstitutionType')
    host = _a(_or(h.lower() for h in hosts)) if hosts else ''
    if scheme.employment_requirement == c.EmploymentRequirement.PERMANENT:
        must.append('Hold a permanent position' + (f' at {host}' if host else ''))
    elif scheme.employment_requirement == c.EmploymentRequirement.AFFILIATED:
        must.append(f'Be affiliated with {host or "an eligible host institution"}')
    elif host:
        must.append(f'Be based at {host}')

    # Nationality isn't shown: sources rarely state it, and "any nationality" misleads on schemes implicitly for Indians.
    names = _places(scheme.work_countries)
    if scheme.work_rule == c.CountryRule.ONLY:
        must.append(f'Do the work in {names}')
    elif scheme.work_rule == c.CountryRule.EXCEPT:
        must.append(f'Do the work outside {names}')
    else:
        open_.append('work location')
    return {'must': must, 'open': _or(open_, 'and')}


@register.filter
def documentation_markdown(text):
    """Public documentation supports fenced examples alongside the usual safe Markdown."""
    return mark_safe(md.markdown(text or '', extensions=[SafeExtension(), 'sane_lists', 'fenced_code', 'tables']))


@register.filter
def page_range(page):
    """Page numbers around the current page, with Paginator.ELLIPSIS for elided gaps."""
    return page.paginator.get_elided_page_range(page.number, on_each_side=2, on_ends=1)
