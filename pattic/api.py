"""Read-only API for the knowledge records, following web.api. Explicit field lists keep editorial data private."""
from datetime import date

from django.shortcuts import get_object_or_404
from django.utils import timezone

from web import api as grants_api
from web import search
from web.api import absolute, endpoint, paginate

from . import choices as c
from . import public, views

SORTS = ('newest', 'due', 'relevance')
FIELDS = ('kind', 'summary', 'sections_cited', 'status', 'applies_to', 'portal', 'source', 'source_url', 'asked_at',
          'answered_at', 'published_at', 'last_verified_at')


def ref(request, row, path):
    return {'id': row.pk, 'slug': row.slug, 'name': row.name, 'url': absolute(request, row.get_absolute_url()),
            'api_url': absolute(request, f'/api/{path}/{row.slug}/')}


def record_ref(request, item):
    return {'id': item.pk, 'slug': item.slug, 'title': item.title, 'url': absolute(request, item.get_absolute_url()),
            'api_url': absolute(request, f'/api/knowledge/{item.slug}/')}


def record_data(request, item, detail=False):
    area = item.public_law_area
    data = {**record_ref(request, item), **{name: getattr(item, name) for name in FIELDS},
            'law_area': ref(request, area, 'law-areas') if area else None,
            'credits': [ref(request, credit.contributor, 'contributors') for credit in item.public_credits],
            'over': item.over,
            'due_dates': [{'due_on': due.due_on, 'label': due.label} for due in item.all_due_dates]}
    if detail:
        data.update(question=item.question, body=item.body)
    return data


def contributor_data(request, row, detail=False):
    data = {**ref(request, row, 'contributors'), 'kind': row.kind, 'homepage': row.url, 'records': row.count,
            'records_url': absolute(request, f'/api/knowledge/?contributor={row.slug}&status=all')}
    if detail:
        parent = public.contributors().filter(pk=row.parent_id).first()
        data.update(description=row.description, parent=ref(request, parent, 'contributors') if parent else None,
                    members=[ref(request, member, 'contributors') for member in public.contributors().filter(parent=row)])
    return data


def law_area_data(request, row, detail=False):
    data = {**ref(request, row, 'law-areas'), 'aliases': row.aliases, 'records': row.count,
            'records_url': absolute(request, f'/api/knowledge/?law={row.slug}&status=all')}
    if detail:
        data['description'] = row.description
    return data


@endpoint
def index(request):
    base = grants_api.index.__wrapped__(request)
    return {**base, **{key: absolute(request, f'/api/{path}/') for key, path in [
        ('knowledge', 'knowledge'), ('deadlines', 'deadlines'), ('contributors', 'contributors'), ('law_areas', 'law-areas')]},
        'knowledge_mcp': absolute(request, '/mcp/knowledge/')}


def filtered(request, rows, skip=()):
    for key, allowed in [('kind', c.Kind.values), ('source', c.Source.values), ('status', [*public.STATUSES, 'all'])]:
        if key not in skip and (unknown := set(request.GET.getlist(key)) - set(allowed)):
            raise ValueError(f'Unknown {key}: {", ".join(sorted(unknown))}. Use {", ".join(allowed)}.')
    if query := request.GET.get('q', '').strip()[:300]:
        rows = search.search(rows, query)
    for facet in views.build_facets(request, skip=skip):
        rows = facet.filter(rows)
    return rows, query


@endpoint
def knowledge(request):
    rows, query = filtered(request, public.items())
    rows = public.with_details(rows)
    sort = request.GET.get('sort') or ('relevance' if query else 'newest')
    if sort not in SORTS or sort == 'relevance' and not query:
        raise ValueError(f'Unknown sort. Use {", ".join(SORTS)}; relevance needs q.')
    rows = {'relevance': lambda: views.ranked(rows, query), 'due': lambda: public.by_due_date(rows),
            'newest': lambda: public.newest(rows)}[sort]()
    return paginate(request, rows, record_data)


@endpoint
def record(request, slug):
    return record_data(request, get_object_or_404(public.with_details(public.items()), slug=slug), detail=True)


def _day(request, key, default=None):
    value = request.GET.get(key)
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        raise ValueError(f'{key} must be a date, eg: 2027-01-31') from None


@endpoint
def deadlines(request):
    """One result per due date, soonest first, from today unless `from` says otherwise."""
    rows, _ = filtered(request, public.items().filter(kind=c.Kind.DEADLINE), skip=['kind'])
    dates = public.DueDate.objects.filter(item__in=rows, due_on__gte=_day(request, 'from', timezone.localdate()))
    if until := _day(request, 'to'):
        dates = dates.filter(due_on__lte=until)

    def serialize(request, due):
        area = due.item.public_law_area
        return {'due_on': due.due_on, 'label': due.label, 'applies_to': due.item.applies_to, 'portal': due.item.portal,
                'law_area': ref(request, area, 'law-areas') if area else None, 'record': record_ref(request, due.item)}
    return paginate(request, dates.select_related('item__law_area').order_by('due_on', 'item__title', 'pk'), serialize)


def _named(request, rows):
    return search.search(rows, query[:300]) if (query := request.GET.get('q', '').strip()) else rows


def _contributors():
    return public.with_counts(public.contributors(), 'credits__item__', public.STATUSES)


def _law_areas():
    return public.with_counts(public.law_areas(), 'items__', public.STATUSES)


@endpoint
def contributors(request):
    return paginate(request, _named(request, _contributors()).order_by('name', 'pk'), contributor_data)


@endpoint
def contributor(request, slug):
    return contributor_data(request, get_object_or_404(_contributors(), slug=slug), detail=True)


@endpoint
def law_areas(request):
    return paginate(request, _named(request, _law_areas()).order_by('name', 'pk'), law_area_data)


@endpoint
def law_area(request, slug):
    return law_area_data(request, get_object_or_404(_law_areas(), slug=slug), detail=True)
