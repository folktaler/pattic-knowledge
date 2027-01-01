"""Public pages for the knowledge records, built on web.views, web.search and the web templates."""
import calendar as cal
import logging
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace

from django.conf import settings
from django.contrib.postgres.search import SearchRank
from django.core.cache import caches
from django.core.paginator import Paginator
from django.db.models import Case, Q, TextField, Value, When
from django.db.models.functions import Concat
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from web import search
from web.cache import anonymous_page_cache
from web.views import PER_PAGE, Facet, value_counts

from . import choices as c
from . import documents, menu, newsletter, pdf, public, seo, translation
from .models import AskPage, JobListing, KnowledgeItem, LawArea
from .public import DEFAULT_STATUSES
from .templatetags.pattic import LANGUAGES

logger = logging.getLogger(__name__)
# A law area that is not published must not be findable either.
LIVE_LAW = Case(When(law_area__live=True, then=Concat('law_area__name', Value(' '), search._lines('law_area__aliases'),
                                                           output_field=TextField())),
                default=Value(''), output_field=TextField())
search.VECTORS[LawArea] = search._vector('name', weight='A') + search._vector(search._lines('aliases'), weight='B')
search.VECTORS[public.Contributor] = search.VECTORS[LawArea]
search.VECTORS[KnowledgeItem] = (
    search._vector('title', weight='A')
    + search._vector(search._lines('sections_cited'), LIVE_LAW, weight='B')
    + search._vector('summary', 'applies_to', weight='C') + search._vector('question', 'body', weight='D'))

# Plural name, and what the kind holds.
KINDS = {
    c.Kind.QA: ('Q&A', 'Questions answered by experts'),
    c.Kind.ANNOUNCEMENT: ('Announcements', 'Changes in law and rules'),
    c.Kind.DEADLINE: ('Deadlines', 'What to file, and when'),
    c.Kind.COURSE: ('Courses', 'Training sessions and videos'),
    c.Kind.CONCEPT: ('Concepts', 'The law in plain words'),
}
# The owner's words for the counts under the home page's search.
HERO_COUNTS = {c.Kind.QA: 'Q&As', c.Kind.ANNOUNCEMENT: 'Announcements', c.Kind.COURSE: 'Courses and handbooks'}
INTROS = {c.Kind.QA: 'Compliance questions from non-profits, answered by experts on the PATTIC forum and in the library.'}
STATUS_LABELS = {c.Status.CURRENT: 'Current', c.Status.AWAITING_ANSWER: 'Awaiting an answer',
                 c.Status.SUPERSEDED: 'Superseded by a newer law'}


def status_label(item):
    return 'Ended' if item.over and item.status == c.Status.CURRENT else STATUS_LABELS[item.status]


def ranked(rows, text):
    """As web.search.ranked, for records that have a title rather than a name."""
    rank = SearchRank(search.VECTORS[KnowledgeItem], search._query(text), normalization=Value(1))
    return rows.annotate(rank=rank).order_by('-rank', '-pk') if search._query(text) is not None else rows


def item_suggestions(rows, text, limit=10):
    return [{'title': item.title, 'badge': '', 'icon': '', 'url': item.get_absolute_url(),
             'subtitle': ' · '.join(filter(None, [item.get_kind_display(), item.public_law_area and item.public_law_area.name, item.over and 'Ended']))}
            for item in ranked(search.search(rows, text), text).select_related('law_area')[:limit]]


@cache_control(public=True, max_age=300)
def suggest(request):
    """Type-ahead for the header and home page boxes: law areas and contributors, then records."""
    text = request.GET.get('q', '').strip()[:100]
    if len(text) < search.MIN_LENGTH:
        return search.respond([])
    named = [{'title': row.name, 'subtitle': label, 'badge': '', 'icon': '', 'url': row.get_absolute_url()}
             for rows, label in [(public.law_areas(), 'Law'), (public.contributors(), 'Contributor')]
             for row in search.ranked(search.search(rows, text), text)[:2]]
    return search.respond(named + item_suggestions(public.items().filter(status__in=DEFAULT_STATUSES), text, 8))


def build_facets(request, kind='', skip=()):
    def chosen(key, default=()):
        return [v for v in request.GET.getlist(key) if '\0' not in v] or list(default)

    kinds = chosen('kind', [kind] if kind else [])
    facets = [
        Facet('kind', 'Type', [(k, plural, []) for k, (plural, _) in KINDS.items()], kinds,
              lambda v: Q(kind__in=v), value_counts('kind')),
        Facet('law', 'Law', [(area.slug, area.name, []) for area in public.law_areas()], chosen('law'),
              lambda v: Q(law_area__slug__in=v, law_area__live=True), value_counts('law_area__slug')),
        Facet('status', 'Status', [(k, label, []) for k, label in STATUS_LABELS.items()],
              chosen('status', DEFAULT_STATUSES), lambda v: Q() if 'all' in v else Q(status__in=v), value_counts('status')),
        Facet('source', 'Source', [(k, 'Library FAQ' if k == c.Source.LIBRARY and kinds == [c.Kind.QA] else label, [])
                                   for k, label in c.Source.choices], chosen('source'),
              lambda v: Q(source__in=v), value_counts('source')),
        Facet('contributor', 'Contributor', [(row.slug, row.name, []) for row in public.contributors()], chosen('contributor'),
              # A subquery, so that a record credited to two of them is not listed twice.
              lambda v: Q(pk__in=public.items().filter(credits__contributor__in=public.contributors().filter(slug__in=v)).values('pk')),
              value_counts('credits__contributor__slug'), open=False, search=True),
    ]
    return [facet for facet in facets if facet.key not in skip]


def filtered_items(request, base, kind='', skip=()):
    """Records matching the search and filters, with counts for the sidebar, as web.views.filtered_schemes."""
    query = request.GET.get('q', '').strip()[:300]
    rows = search.search(base, query) if query else base
    facets = build_facets(request, kind, skip)

    def apply(qs, without=None):
        for facet in facets:
            if facet is not without:
                qs = facet.filter(qs)
        return qs

    results = apply(rows)
    if not search.wants_suggestions(request):
        for facet in facets:
            facet.resolve(apply(rows, facet))
    selected = {facet.key: facet.selected for facet in facets}
    changed = set(selected.pop('status', DEFAULT_STATUSES)) != set(DEFAULT_STATUSES)
    if kind:
        changed = changed or selected.pop('kind') != [kind]
    return results, {'query': query, 'facets': facets, 'filtered': bool(query or changed or any(selected.values()))}


def item_list(request, base, *, kind='', skip=(), template='pattic/browse.html', extra=None, first=dict):
    """first: gives what only the first page of the whole list has, without a search or a filter."""
    results, context = filtered_items(request, base, kind, skip)
    query = context['query']
    if search.wants_suggestions(request):
        return search.respond(item_suggestions(results, query) if query else [])
    selected = {facet.key: facet.selected for facet in context['facets']}
    kinds = selected.get('kind', [])
    shown = kinds[0] if len(kinds) == 1 and kinds[0] in KINDS else ''
    sorts = ([('relevance', 'Relevance')] if query else []) + [('newest', 'Newest')]
    if shown == c.Kind.DEADLINE:
        sorts.insert(-1, ('due', 'Due date'))
    elif shown == c.Kind.COURSE:
        sorts.insert(-1, ('open', 'Not ended first'))
    sort = request.GET.get('sort')
    sort = sort if sort in dict(sorts) else sorts[0][0]
    results = public.with_details(results)
    results = {'relevance': lambda: ranked(results, query), 'due': lambda: public.by_due_date(results),
               'open': lambda: public.over_last(results), 'newest': lambda: public.newest(results)}[sort]()
    plural, text = KINDS.get(shown, ('Browse', 'Answers, announcements, deadlines, courses and concepts.'))
    results = Paginator(results, PER_PAGE).get_page(request.GET.get('page'))
    return render(request, template, {
        **context, 'kind': shown, 'heading': plural, 'intro': INTROS.get(shown, text if not shown else text + '.'),
        'nav_path': reverse(c.KIND_PATHS[shown]) if shown else '',
        'form_action': reverse('browse') if kind else '',
        'default_sort': sorts[0][0], 'sort': sort, 'sorts': sorts,
        'default_statuses': set(selected['status']) == set(DEFAULT_STATUSES),
        'results': results, **(extra or {}), **(first() if results.number == 1 and not context['filtered'] else {})})


def ask_page():
    """The form in Wagtail once the two keys of Turnstile are set, or else nothing: PATTIC's Tally form then takes its place."""
    return AskPage.objects.live().first() if newsletter.site_key() else None


def browse(request, kind=''):
    def ask_first():
        page = ask_page()
        return {'ask_here': True, 'ask_page': page, 'ask_form': page and page.get_form(page=page, user=request.user),
                'turnstile_site_key': newsletter.site_key()}
    return item_list(request, public.items(), kind=kind, first=ask_first if kind == c.Kind.QA else dict)


@anonymous_page_cache(600)
def home(request):
    items = public.items()
    current = public.with_details(items.filter(status=c.Status.CURRENT))
    counts = menu.counts()['kinds']
    return render(request, 'pattic/home.html', {
        'due': public.by_due_date(current.filter(kind=c.Kind.DEADLINE, next_due__isnull=False))[:5],
        'answers': public.newest(current.filter(kind=c.Kind.QA, answered_at__isnull=False))[:4],
        'announcements': public.newest(current.filter(kind=c.Kind.ANNOUNCEMENT))[:3],
        'counts': [{'url': reverse(c.KIND_PATHS[k]), 'label': label, 'number': counts.get(k, 0)} for k, label in HERO_COUNTS.items()],
        'languages': len(LANGUAGES),
        'kinds': [{'url': reverse(c.KIND_PATHS[k]), 'label': plural, 'text': text} for k, (plural, text) in KINDS.items()],
        'laws': public.with_counts(public.law_areas(), 'items__', DEFAULT_STATUSES).filter(count__gt=0).order_by('-count', 'name')[:6],
        'turnstile_site_key': newsletter.site_key(), 'sign_up_page': newsletter.sign_up_page(), 'portal': newsletter.portal(),
        'ld': seo.website(request),
    })


SOURCE_BUTTONS = {c.Source.FORUM: 'Read the full post on the forum', c.Source.LIBRARY: 'Read it in the PATTIC Library',
                  c.Source.NEWSLETTER: 'Read the newsletter'}


def source_button(item):
    if item.source == c.Source.FORUM and item.kind == c.Kind.QA:
        return ('Read the question on the forum' if item.status == c.Status.AWAITING_ANSWER
                else 'Read the full answer on the forum')
    return SOURCE_BUTTONS.get(item.source, 'Read the original')


def related(item):
    """Other current records on the same law, the same kind last so that a page leads on to something new."""
    if not item.public_law_area:
        return []
    rows = public.with_details(public.items().filter(status=c.Status.CURRENT, law_area=item.law_area).exclude(pk=item.pk))

    def of(kind, limit):
        found = rows.filter(kind=kind)
        return (public.by_due_date(found) if kind == c.Kind.DEADLINE else public.over_last(found))[:limit]
    return [*(row for k in KINDS if k != item.kind for row in of(k, 1)), *of(item.kind, 3)][:3]


def translated_pdfs(request, item, status, rows):
    """The PDFs in other languages, for a record whose translation is complete. Checking them all takes time, so the answer is kept for a day."""
    known = translation.names()
    key = translation.offer_key(item, known)
    languages = caches['pdf'].get(key)
    if languages is None:
        found = translation.words(translation.OFFERED, item, rows, known)
        translated = [language for language, words in found.items() if words]
        languages = [language for language in translated if not pdf.refused(request, item, status, rows, found[language])]
        if languages == translated:  # A refusal may end sooner, with a change to the card.
            caches['pdf'].set(key, languages, pdf.KEEP_REFUSED)
    return [{'url': reverse(f'{c.KIND_PATHS[item.kind]}-pdf-{language}', args=[item.slug]), 'name': translation.LANGUAGES[language]['name'],
             'language': language} for language in languages]


def record(request, kind, slug):
    item = get_object_or_404(public.with_details(public.items()), slug=slug)
    url = item.get_absolute_url()
    if item.kind != kind:
        return redirect(url)  # Not permanent: browsers would keep it after the kind is changed back.
    plural, _ = KINDS[item.kind]
    area = item.public_law_area
    trail = [(area.name, 'law', area.slug)] if area else [(plural, c.KIND_PATHS[item.kind])]
    status, rows = status_label(item), related(item)
    has_pdf = settings.PATTIC_TYPST_KEY and not pdf.refused(request, item, status, rows)
    return render(request, 'pattic/record.html', {
        'item': item, 'status_label': status, 'source_button': source_button(item),
        'pdf_url': reverse(f'{c.KIND_PATHS[item.kind]}-pdf', args=[item.slug]) if has_pdf else '',
        'translated_pdfs': translated_pdfs(request, item, status, rows) if settings.PATTIC_TYPST_KEY else [],
        'nav_path': reverse(c.KIND_PATHS[item.kind]),
        'crumb': {'label': trail[0][0], 'url': reverse(trail[0][1], args=trail[0][2:])},
        'related': rows,
        'edit_url': reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[item.pk])
                    if request.user.has_perm('pattic.change_knowledgeitem') else '',
        'ld': seo.record(request, item),
        'breadcrumbs': seo.breadcrumbs(request, *trail, (item.title, f'{c.KIND_PATHS[item.kind]}-record', item.slug)),
    })


@never_cache
def record_pdf(request, kind, slug, language=''):
    """The record as a PDF, for exactly the records that have a page. In another language: for those with a complete translation."""
    item = get_object_or_404(public.with_details(public.items()), slug=slug)
    suffix = f'-{language}' if language else ''
    if item.kind != kind:
        return redirect(f'{c.KIND_PATHS[item.kind]}-pdf{suffix}', item.slug)
    rows = related(item)
    known = translation.names() if language else []
    words = translation.words([language], item, rows, known)[language] if language else pdf.English()
    if not words:
        caches['pdf'].delete(translation.offer_key(item, known))
        raise Http404
    try:
        content = pdf.render(request, item, status_label(item), rows, words)
    except pdf.PdfError as error:
        if not error.known:
            logger.error('No PDF for %s: %s', item.slug, error)
        if language and error.refused:
            caches['pdf'].delete(translation.offer_key(item, known))
        return render(request, 'pattic/pdf_error.html', {'item': item, 'refused': error.refused},
                      status=404 if error.refused else 503)
    return HttpResponse(content, content_type='application/pdf', headers={
        'Content-Disposition': f'attachment; filename="{item.slug}{suffix}.pdf"',
        # Search engines should list the page rather than its PDF.
        'Link': f'<{request.build_absolute_uri(item.get_absolute_url())}>; rel="canonical"'})


def contributors(request):
    rows = public.with_counts(public.contributors(), 'credits__item__', DEFAULT_STATUSES).select_related('parent')
    return render(request, 'pattic/contributors.html', {
        'groups': [(label, [row for row in rows if row.kind == kind])
                   for kind, label in [(c.ContributorKind.ORGANISATION, 'Organisations'), (c.ContributorKind.PERSON, 'People')]]})


def contributor(request, slug):
    row = get_object_or_404(public.contributors().select_related('parent'), slug=slug)
    parent = row.parent if row.parent and row.parent.live and not row.parent.needs_review else None
    return item_list(request, public.items().filter(credits__contributor=row), skip=['contributor'],
                     template='pattic/contributor.html', extra={
        'contributor': row, 'parent': parent, 'members': public.contributors().filter(parent=row),
        'ld': seo.contributor(request, row, parent),
        'breadcrumbs': seo.breadcrumbs(request, ('Contributors', 'contributors'), (row.name, 'contributor', row.slug))})


def laws(request):
    return render(request, 'pattic/laws.html', {'laws': public.with_counts(public.law_areas(), 'items__', DEFAULT_STATUSES)})


def law(request, slug):
    area = get_object_or_404(public.law_areas(), slug=slug)
    return item_list(request, public.items().filter(law_area=area), skip=['law'], template='pattic/law.html', extra={
        'law': area, 'breadcrumbs': seo.breadcrumbs(request, ('Laws', 'laws'), (area.name, 'law', area.slug))})


def jobs(request):
    return render(request, 'pattic/jobs.html', {'jobs': JobListing.open_now()})


def saved(request):
    return render(request, 'pattic/saved.html')


def not_for_profit(request):
    return render(request, 'pattic/not_for_profit.html', {'about': documents.load(), 'source': documents.SOURCE})


def contact(request):
    return render(request, 'pattic/contact.html', {'about': documents.load()})


# Without a CSRF token, as below: Turnstile's token does that work, and nothing depends on who is signed in.
@csrf_exempt
def ask(request):
    page = ask_page()
    return page.serve(request) if page else render(request, 'pattic/ask.html')


# Without a CSRF token: the home page is kept for all visitors, and Turnstile's token does that work. Nothing here depends on
# who is signed in.
@csrf_exempt
@require_POST
def newsletter_sign_up(request):
    if not newsletter.site_key():
        raise Http404
    return JsonResponse({'result': newsletter.subscribe(request.POST.get('email', '').strip(), request.POST.get('token', ''))})


def calendar(request):
    """web.views.calendar for due dates: a Sunday-first month grid."""
    today = timezone.localdate()
    try:
        month = datetime.strptime(request.GET.get('month', ''), '%Y-%m').date()
        month - timedelta(days=40), month + timedelta(days=80)  # The first and last years have no month beside them.
    except (ValueError, OverflowError):
        month = today.replace(day=1)
    weeks = cal.Calendar(cal.SUNDAY).monthdatescalendar(month.year, month.month)
    rows, context = filtered_items(request, public.items().filter(kind=c.Kind.DEADLINE), skip=['kind'])
    if search.wants_suggestions(request):
        return search.respond(item_suggestions(rows, context['query']) if context['query'] else [])
    events = {}
    for due in public.due_dates(rows).filter(due_on__range=(weeks[0][0], weeks[-1][-1])).order_by('item__title'):
        # The India Grants grid prints a scheme and its organization; here they are the deadline and its law.
        area = due.item.public_law_area
        events.setdefault(due.due_on, []).append(('due', SimpleNamespace(
            name=due.item.title, get_absolute_url=due.item.get_absolute_url(),
            organization=SimpleNamespace(name=area.name if area else 'Deadline'))))
    return render(request, 'pattic/calendar.html', {
        **context, 'month': month, 'today': today, 'nav_path': reverse('deadlines'),
        'clear_filters_url': reverse('deadline-calendar') + '?month=' + month.strftime('%Y-%m'),
        'prev': (month - timedelta(days=1)).replace(day=1), 'next': (month + timedelta(days=32)).replace(day=1),
        'weeks': [[(d, events.get(d, [])) for d in week] for week in weeks],
        'count': sum(Counter({d: len(v) for d, v in events.items() if d.month == month.month}).values()),
    })
