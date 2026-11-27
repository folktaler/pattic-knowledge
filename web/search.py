"""Postgres full-text search over grant names and institution names with their aliases (acronyms, former names).
Every word must match, each as a prefix, so partial words work while typing: 'insp fell' finds INSPIRE Fellowship.
Listings take ?format=json for type-ahead suggestions under the same filters, as they take ?format=rss for feeds."""
import re

from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db.models import F, Func, TextField, Value
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import cache_control

from catalog.models import Organization, Scheme

from .templatetags.web import short_name

WORDS = re.compile(r'[^\W_]+')
MIN_LENGTH = 2


# Each text is indexed stemmed ('fellowships' finds Fellowship) and as is ('nationa' finds National, stemmed 'nation').
def _vector(*fields, weight):
    return SearchVector(*fields, weight=weight, config='english') + SearchVector(*fields, weight=weight, config='simple')


def _lines(field):
    return Func(F(field), Value(' '), function='array_to_string', output_field=TextField())


VECTORS = {
    Scheme: _vector('name', weight='A') + _vector('organization__name', _lines('organization__aliases'), weight='B'),
    Organization: _vector('name', weight='A') + _vector(_lines('aliases'), weight='B'),
}


def _query(text):
    """Every word, as a prefix, in either form."""
    query = None
    for word in WORDS.findall(text.lower())[:10]:
        term = (SearchQuery(f'{word}:*', search_type='raw', config='english')
                | SearchQuery(f'{word}:*', search_type='raw', config='simple'))
        query = term if query is None else query & term
    return query


def search(qs, text):
    """qs narrowed to rows matching text. A subquery keeps the queryset free of annotations for facet counts."""
    query = _query(text)
    if query is None:
        return qs.none()
    model = qs.model
    return qs.filter(pk__in=model.objects.annotate(match=VECTORS[model]).filter(match=query).values('pk'))


def ranked(qs, text):
    """qs annotated with `rank`, best first. Title matches outrank institution-only matches."""
    query = _query(text)
    if query is None:
        return qs
    # Normalisation 1 favours shorter documents, so tight title matches rise.
    return qs.annotate(rank=SearchRank(VECTORS[qs.model], query, normalization=Value(1))).order_by('-rank', 'name')


def wants_suggestions(request):
    return request.GET.get('format') == 'json'


def _icon(org):
    return org.icon.file.url if org.icon else ''


def scheme_suggestions(qs, text, limit=10):
    rows = ranked(search(qs, text), text).select_related('organization__icon')[:limit]
    status = {'closed': 'Closed', 'upcoming': 'Opening soon'}
    return [{'title': s.name, 'subtitle': f'{short_name(s.organization.name)} · {s.get_grant_type_display()}',
             'badge': status.get(s.availability, ''), 'icon': _icon(s.organization),
             'url': reverse('grant', args=[s.slug])} for s in rows]


def organization_suggestions(qs, text, limit=10, label=''):
    return [{'title': o.name, 'subtitle': ' · '.join(filter(None, [label, o.get_type_display()])), 'badge': '',
             'icon': _icon(o), 'url': reverse('institution', args=[o.slug])}
            for o in ranked(search(qs, text), text).select_related('icon')[:limit]]


def respond(items):
    return JsonResponse(items, safe=False)


@cache_control(public=True, max_age=300)
def suggest(request):
    """Site-wide type-ahead for the header and home page boxes: institutions, then open and upcoming grants."""
    text = request.GET.get('q', '').strip()[:100]
    if len(text) < MIN_LENGTH:
        return respond([])
    orgs = organization_suggestions(Organization.objects.filter(live=True), text, 3, 'Institution')
    return respond(orgs + scheme_suggestions(Scheme.objects.filter(live=True, organization__live=True)
                                         .exclude(ends_at__lt=timezone.now()), text, 8))
