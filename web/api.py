"""Anonymous, read-only public catalogue. Explicit field lists keep editorial data private."""
from functools import wraps
from decimal import Decimal, InvalidOperation

from django.core.paginator import Paginator, InvalidPage
from django.db.models import F
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse

from catalog import choices as c
from catalog.currency import current_rates, input_rate, with_inr_amount
from catalog.models import Category, Organization, Scheme
from . import search, views


def endpoint(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            response = JsonResponse({'error': 'Read-only endpoint'}, status=405)
            response['Allow'] = 'GET, HEAD, OPTIONS'
        elif request.method == 'OPTIONS':
            response = JsonResponse({})
        else:
            try:
                response = JsonResponse(view(request, *args, **kwargs), json_dumps_params={'ensure_ascii': False})
            except Http404:
                response = JsonResponse({'error': 'Not found'}, status=404)
            except ValueError as exc:
                response = JsonResponse({'error': str(exc)}, status=400)
        response['Access-Control-Allow-Origin'] = '*'
        response['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
        response['Cache-Control'] = 'public, max-age=60' if response.status_code == 200 else 'no-store'
        return response
    return wrapped


def absolute(request, url):
    return request.build_absolute_uri(url) if url else None


def public_grants():
    return Scheme.objects.filter(live=True, organization__live=True).select_related('organization').prefetch_related('categories')


def public_institutions():
    return Organization.objects.filter(live=True).select_related('parent', 'logo', 'icon')


def ref(request, obj, kind):
    return {'id': obj.pk, 'slug': obj.slug, 'name': obj.name,
            'url': absolute(request, obj.get_absolute_url() if kind == 'grants' else reverse('institution', args=[obj.slug])),
            'api_url': absolute(request, f'/api/{kind}/{obj.slug}/')}


def institution_data(request, org, detail=False):
    data = {**ref(request, org, 'institutions'), 'type': org.type, 'country': org.country,
            'homepage': org.url, 'logo': absolute(request, org.logo.file.url) if org.logo else None,
            'icon': absolute(request, org.icon.file.url) if org.icon else None,
            'grants_url': absolute(request, f'/api/grants/?institution={org.slug}&status=all')}
    if detail:
        data.update(description=org.description,
                    parent=ref(request, org.parent, 'institutions') if org.parent and org.parent.live else None,
                    children=[ref(request, child, 'institutions') for child in org.children.filter(live=True)])
    return data


SUMMARY_FIELDS = ('excerpt', 'grant_type', 'starts_at', 'ends_at', 'amount_min', 'amount_max', 'currency',
                  'amount_period', 'duration_months', 'career_stages', 'applicant_type', 'last_verified_at')
DETAIL_FIELDS = ('description', 'eligibility_description', 'application_instructions', 'official_url', 'application_url',
                 'min_qualification', 'age_min', 'age_max', 'max_years_since_phd', 'employment_requirement',
                 'restricted_to', 'host_institution_types', 'applicant_rule', 'applicant_countries', 'work_rule',
                 'work_countries', 'covered_costs', 'application_fee', 'application_mode', 'requires_endorsement')


def grant_data(request, grant, detail=False):
    data = {**ref(request, grant, 'grants'), **{key: getattr(grant, key) for key in SUMMARY_FIELDS},
            'status': grant.availability, 'institution': ref(request, grant.organization, 'institutions'),
            'fields': [{'slug': cat.slug, 'name': cat.name} for cat in grant.categories.all()]}
    if detail:
        data.update({key: getattr(grant, key) for key in DETAIL_FIELDS})
        previous = public_grants().filter(pk=grant.previous_id).first() if grant.previous_id else None
        data['previous_round'] = ref(request, previous, 'grants') if previous else None
        data['next_rounds'] = [ref(request, row, 'grants') for row in public_grants().filter(previous=grant)]
    return data


def paginate(request, rows, serialize):
    try:
        page_size = int(request.GET.get('per_page', 30))
        number = int(request.GET.get('page', 1))
    except (ValueError, TypeError):
        raise ValueError('page and per_page must be integers')
    if not 1 <= page_size <= 100 or number < 1:
        raise ValueError('page must be positive; per_page must be between 1 and 100')
    try:
        page = Paginator(rows, page_size).page(number)
    except InvalidPage:
        raise Http404
    def link(n):
        params = request.GET.copy()
        params['page'] = n
        return absolute(request, '?' + params.urlencode())
    return {'total': page.paginator.count, 'page': number, 'pages': page.paginator.num_pages, 'per_page': page_size,
            'next': link(number + 1) if page.has_next() else None,
            'previous': link(number - 1) if page.has_previous() else None,
            'results': [serialize(request, obj) for obj in page]}


@endpoint
def index(request):
    return {'version': 1, 'grants': absolute(request, '/api/grants/'),
            'institutions': absolute(request, '/api/institutions/'), 'filters': absolute(request, '/api/filters/'),
            'documentation': absolute(request, '/api-mcp/'), 'mcp': absolute(request, '/mcp/')}


@endpoint
def grants(request):
    rows = public_grants()
    rates = current_rates()
    rate = input_rate(request.GET.get('currency', 'INR').upper(), rates)
    if 'min' in request.GET or 'max' in request.GET or request.GET.get('sort') == 'amount':
        rows = with_inr_amount(rows, rates)
    query = request.GET.get('q', '').strip()
    if query:
        rows = search.search(rows, query[:300])
    statuses = request.GET.getlist('status') or ['active']
    if any(s not in dict(views.STATUSES) for s in statuses):
        raise ValueError('Unknown status; use active, open, upcoming, closed or all')
    rows = rows.filter(views.status_q(*statuses))
    for facet in views.build_facets(request):
        rows = facet.filter(rows)
    for key, lookup in [('min', 'amount_inr__gte'), ('max', 'amount_inr__lte')]:
        if key in request.GET:
            try:
                amount = Decimal(request.GET[key])
                if not amount.is_finite() or amount < 0 or amount > Decimal('1e16'):
                    raise InvalidOperation
            except InvalidOperation:
                raise ValueError(f'{key} must be a finite non-negative amount below 1e16')
            rows = rows.filter(**{lookup: amount * rate})
    sort = request.GET.get('sort', 'relevance' if query else 'deadline')
    if sort == 'relevance' and query:
        rows = search.ranked(rows, query[:300])
        rows = rows.order_by(*rows.query.order_by, 'pk')
    elif sort == 'deadline':
        rows = rows.order_by(F('ends_at').desc(nulls_last=True) if statuses == ['closed']
                             else F('ends_at').asc(nulls_last=True), 'pk')
    elif sort in ('amount', 'recent', 'name'):
        ordering = {'amount': F('amount_inr').desc(nulls_last=True), 'recent': '-pk', 'name': 'name'}
        rows = rows.order_by(ordering[sort], 'pk')
    else:
        raise ValueError('Unknown sort (relevance requires q)')
    return paginate(request, rows, grant_data)


@endpoint
def grant(request, slug):
    return grant_data(request, get_object_or_404(public_grants(), slug=slug), detail=True)


@endpoint
def institutions(request):
    rows = public_institutions()
    if query := request.GET.get('q', '').strip():
        rows = search.search(rows, query[:300])
    if types := request.GET.getlist('type'):
        rows = rows.filter(type__in=types)
    if country := request.GET.get('country'):
        rows = rows.filter(country=country.upper())
    return paginate(request, rows.order_by('name', 'pk'), institution_data)


@endpoint
def institution(request, slug):
    return institution_data(request, get_object_or_404(public_institutions(), slug=slug), detail=True)


@endpoint
def filters(request):
    def choices(enum):
        return [{'value': value, 'label': label} for value, label in enum.choices]
    return {'status': [{'value': v, 'label': label} for v, label in views.STATUSES],
            'type': choices(c.GrantType), 'stage': choices(c.CareerStage), 'applicant': choices(c.ApplicantType),
            'for': choices(c.RestrictedTo), 'institution_type': choices(c.OrganizationType),
            'country': [{'value': v, 'label': label} for v, label in views.COUNTRY_OPTIONS],
            'india': [{'value': v, 'label': label} for v, label in views.INDIA_OPTIONS],
            'fields': list(Category.objects.order_by('name', 'pk').values('slug', 'name', 'parent__slug')),
            'base_currency': 'INR'}
