"""The four menus of the header. Pages have them in the header, and on a narrow screen in its one menu."""
from datetime import timedelta

from django.contrib.humanize.templatetags.humanize import intcomma
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from web.views import value_counts

from . import choices as c
from . import public

SOON = 30  # Days.
# Icons are files of templates/pattic/lucide/. A law that is not here has the scales.
LAW_ICONS = {'income-tax': 'receipt-indian-rupee', 'epf-esi': 'piggy-bank', 'fcra': 'earth', 'labour-codes': 'hard-hat', 'csr': 'handshake',
             'company-law-and-governance': 'building-2', 'dpdp': 'lock', 'accounting-and-reporting': 'calculator', 'gst': 'percent',
             'posh-and-safeguarding': 'shield-check', 'donor-due-diligence-and-risk': 'file-search'}


def _count():
    today = timezone.localdate()
    listed = public.items().filter(status__in=public.DEFAULT_STATUSES)  # As the Type filter of /browse/.
    areas = public.with_counts(public.law_areas(), 'items__', public.DEFAULT_STATUSES).filter(count__gt=0).order_by('-count', 'name')
    return {
        'kinds': dict(value_counts('kind')(listed)),
        'soon': public.due_dates(listed.filter(kind=c.Kind.DEADLINE)).filter(due_on__range=(today, today + timedelta(days=SOON))).count(),
        'laws': [(area.name, area.get_absolute_url(), area.count) for area in areas],
        'contributors': public.contributors().count(),
    }


def counts():
    """What the menus and the top of the home page count, so that the two agree. Kept for ten minutes, for every page prints it."""
    return cache.get_or_set('pattic-menu', _count, 600)


def groups(path, nav_path=''):
    """The menus, with the page at path marked in them: 'page' for itself, 'true' for the list or the area that it belongs to.
    nav_path is that of the list a view names, for a page whose own address does not say it, eg: /browse/?kind=qa."""
    found = counts()

    def some(kind, text):
        number = found['kinds'].get(kind, 0)
        return f'{intcomma(number)} {text}' if number else text.capitalize()

    menus = [
        ('knowledge', 'book-open', 'Knowledge', 'Answers and explanations', [
            ('circle-question-mark', 'Q&A', reverse('answers'), some(c.Kind.QA, 'questions, with answers from experts')),
            # Not while there are none to read.
            *([('lightbulb', 'Concepts', reverse('concepts'), 'The law in plain words')] if found['kinds'].get(c.Kind.CONCEPT) else []),
            ('graduation-cap', 'Courses and handbooks', reverse('courses'), some(c.Kind.COURSE, 'training sessions, videos and handbooks')),
            ('megaphone', 'Announcements', reverse('updates'), some(c.Kind.ANNOUNCEMENT, 'changes in law and rules')),
        ]),
        ('deadlines', 'calendar-days', 'Calendar', 'What to file, and when', [
            ('calendar', 'Compliance calendar', reverse('deadline-calendar'), f'Month by month: {found["soon"] or "nothing"} due in the next {SOON} days'),
            ('calendar-clock', 'All deadlines', reverse('deadlines'), some(c.Kind.DEADLINE, 'filings, the next due first')),
        ]),
        ('laws', 'scale', 'Laws', 'Everything on one law', [
            *((LAW_ICONS.get(url.split('/')[-2], 'scale'), name, url, f'{intcomma(number)} item{"" if number == 1 else "s"}') for name, url, number in found['laws']),
            ('list', 'All laws', reverse('laws'), 'The full list'),
        ]),
        ('community', 'users', 'Community', 'From the PATTIC community', [
            ('messages-square', 'Forum', 'https://forum.pattic.org/', 'Questions and discussion between non-profits'),
            ('library', 'Library', 'https://library.pattic.org/', 'Handbooks, guides and FAQs'),
            ('newspaper', 'Newsletters', 'https://pattic.org/topic/newsletters/', 'Past issues'),
            ('message-circle', 'WhatsApp channel', 'https://whatsapp.com/channel/0029Vaveemh2phHL8rh4uZ1V', 'Updates on your phone'),
            ('heart-handshake', 'Contributors', reverse('contributors'), f'{intcomma(found["contributors"])} people and organisations credited here'),
        ]),
    ]
    urls = [url for *_, rows in menus for _, _, url, _ in rows]
    here = next((max(above, key=len) for page in (path, nav_path) if (above := [url for url in urls if page.startswith(url)])), '')
    return [{'id': key, 'icon': icon, 'label': label, 'kicker': kicker, 'current': here in [url for _, _, url, _ in rows],
             'rows': [{'icon': sign, 'name': name, 'url': url, 'line': line, 'away': url.startswith('https:'),
                       'current': ('page' if url == path else 'true') if url == here else ''} for sign, name, url, line in rows]}
            for key, icon, label, kicker, rows in menus]
