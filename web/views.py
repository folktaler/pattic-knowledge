import calendar as cal
from collections import Counter
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.core.paginator import Paginator
from django.http import HttpResponseBadRequest
from django.db.models import Case, CharField, Count, F, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from catalog import choices as c
from catalog.countries import COUNTRIES
from catalog.currency import current_rates, input_rate, with_inr_amount
from catalog.models import Category, ExchangeRates, Organization, PipelineSettings, Scheme

from . import feeds, search, seo
from .cache import anonymous_page_cache

PER_PAGE = 30

STATUSES = [
    ('active', 'Active'),
    ('open', 'Open'),
    ('upcoming', 'Upcoming'),
    ('closed', 'Closed'),
    ('all', 'All'),
]
SORTS = [
    ('deadline', 'Deadline'),
    ('amount', 'Highest funding'),
    ('recent', 'Recently added'),
    ('name', 'Name'),
]
COUNTRY_OPTIONS = [('india', 'India'), ('intl', 'International')]
INDIA_OPTIONS = [('applicant', 'Indian applicants eligible'), ('work', 'Work can be done in India')]


def status_q(*statuses, prefix=''):
    """Schemes in any of the given statuses; active means open or upcoming; 'all' or none matches everything."""
    now = timezone.now()
    p = prefix
    started = Q(**{f'{p}starts_at__isnull': True}) | Q(**{f'{p}starts_at__lte': now})
    not_ended = Q(**{f'{p}ends_at__isnull': True}) | Q(**{f'{p}ends_at__gte': now})
    by_status = {
        'open': started & not_ended,
        'upcoming': Q(**{f'{p}starts_at__gt': now}),
        'closed': Q(**{f'{p}ends_at__lt': now}),
        'none': Q(pk__in=[]),
    }
    by_status['active'] = by_status['open'] | by_status['upcoming']
    if not statuses or 'all' in statuses:
        return Q()
    q = Q()
    for status in statuses:
        q |= by_status[status]
    return q


def parse_statuses(request, default='active'):
    """Accept multiple statuses and preserve an explicitly empty checkbox selection."""
    values = request.GET.getlist('status')
    return [s for s in values if s in dict(STATUSES)] or (['none'] if 'none' in values else [default])


def country_rule_q(prefix, code='IN'):
    """Rows whose `<prefix>_rule` / `<prefix>_countries` admit the country."""
    rule, countries = f'{prefix}_rule', f'{prefix}_countries'
    return (Q(**{rule: c.CountryRule.ANY})
            | Q(**{rule: c.CountryRule.ONLY, f'{countries}__contains': [code]})
            | (Q(**{rule: c.CountryRule.EXCEPT}) & ~Q(**{f'{countries}__contains': [code]})))


def parse_amount(value):
    if not value:
        return None
    try:
        amount = Decimal(value.replace(',', ''))
        if not amount.is_finite() or not 0 <= amount <= Decimal('1e16'):
            raise InvalidOperation
        return amount
    except InvalidOperation:
        raise ValueError('Amount must be a finite non-negative number at most 1e16.') from None


class Facet:
    """A checkbox group. Options OR together; counts apply every other active filter (disjunctive facets)."""

    def __init__(self, key, label, options, selected, q, count, open=True, search=False):
        self.key, self.label, self.selected, self.open, self.search = key, label, selected, open, search
        self._options, self._q, self._count = options, q, count

    def filter(self, qs):
        return qs.filter(self._q(self.selected)) if self.selected else qs

    def resolve(self, qs):
        counts = self._count(qs)
        self.options = [{'value': v, 'label': label, 'count': counts.get(v, 0), 'children': children}
                        for v, label, children in self._options
                        if counts.get(v, 0) or v in self.selected or self.key == 'country']
        for opt in self.options:
            opt['children'] = [{'value': v, 'label': label, 'count': counts.get(v, 0)}
                               for v, label in opt['children'] if counts.get(v, 0) or v in self.selected]


def value_counts(field):
    return lambda qs: Counter(qs.values_list(field, flat=True))


def array_counts(field, enum, wildcard=None):
    """Counts per array element. Rows holding the wildcard ('any') count towards every option."""
    def count(qs):
        counter, wild = Counter(), 0
        for values in qs.values_list(field, flat=True):
            if wildcard and wildcard in values:
                wild += 1
            else:
                counter.update(values)
        return {v: counter[v] + wild for v, _ in enum.choices}
    return count


def choice_options(enum, exclude=()):
    return [(v, label, []) for v, label in enum.choices if v not in exclude]


def field_relations(fields):
    """slug → the tags that place a scheme in it: a broad field covers its subfields, and a scheme tagged with a
    broad field funds all of it, so it is in every subfield too."""
    related = {}
    for parent, _, children in fields:
        related[parent] = {parent, *[s for s, _ in children]}
        for child, _ in children:
            related[child] = {child, parent}
    return related


def count_fields(qs, related):
    tagged = {}
    for pk, slug in qs.filter(categories__isnull=False).values_list('pk', 'categories__slug'):
        tagged.setdefault(slug, set()).add(pk)
    return {slug: len(set().union(*(tagged.get(s, set()) for s in tags))) for slug, tags in related.items()}


def build_facets(request, organization=None):
    get = request.GET.getlist
    fields = [(cat.slug, cat.name, [(child.slug, child.name) for child in cat.children.all()])
                for cat in Category.objects.filter(parent=None).prefetch_related('children')]
    related = field_relations(fields)

    def field_q(slugs):
        expanded = {s for slug in slugs for s in related.get(slug, {slug})}
        return Q(pk__in=Scheme.objects.filter(categories__slug__in=expanded).values('pk'))

    def field_counts(qs):
        return count_fields(qs, related)

    facets = [
        Facet('type', 'Grant type', choice_options(c.GrantType), get('type'),
              lambda v: Q(grant_type__in=v), value_counts('grant_type')),
        Facet('field', 'Field', fields, get('field'), field_q, field_counts),
        Facet('country', 'Country', [(v, label, []) for v, label in COUNTRY_OPTIONS], get('country'),
              lambda v: ((Q(organization__country='IN') if 'india' in v else Q(pk__in=[]))
                         | (~Q(organization__country='IN') if 'intl' in v else Q(pk__in=[]))),
              lambda qs: {'india': qs.filter(organization__country='IN').count(),
                          'intl': qs.exclude(organization__country='IN').count()}),
        Facet('stage', 'Career stage', choice_options(c.CareerStage, exclude=['any']), get('stage'),
              lambda v: Q(career_stages__overlap=[*v, c.CareerStage.ANY]),
              array_counts('career_stages', c.CareerStage, wildcard=c.CareerStage.ANY)),
        Facet('applicant', 'Who applies', choice_options(c.ApplicantType), get('applicant'),
              lambda v: Q(applicant_type__in=v), value_counts('applicant_type'), open=False),
        Facet('for', 'Exclusively for', choice_options(c.RestrictedTo), get('for'),
              lambda v: Q(restricted_to__overlap=v), array_counts('restricted_to', c.RestrictedTo), open=False),
    ]
    if not organization:
        orgs = Organization.objects.filter(live=True).only('slug', 'name')
        facets += [
            Facet('institution', 'Institution', [(o.slug, o.name, []) for o in orgs], get('institution'),
                  lambda v: Q(organization__slug__in=v), value_counts('organization__slug'), open=False, search=True),
            Facet('institution_type', 'Institution type', choice_options(c.OrganizationType), get('institution_type'),
                  lambda v: Q(organization__type__in=v), value_counts('organization__type'), open=False),
        ]
    order = ['type', 'field', 'institution', 'country', 'stage', 'applicant', 'for', 'institution_type']
    facets.sort(key=lambda facet: order.index(facet.key))
    # Keep existing eligibility URLs and API clients working without showing the old sidebar box.
    if get('india'):
        facets.append(Facet('india', 'India', [(v, label, []) for v, label in INDIA_OPTIONS], get('india'),
                            lambda v: (country_rule_q('applicant') if 'applicant' in v else Q())
                            & (country_rule_q('work') if 'work' in v else Q()),
                            lambda qs: {}))
    return facets


def filtered_schemes(request, organization=None, *, default_status='active', date_range=None):
    """Shared grant filters and disjunctive counts for listings and the calendar."""
    query = request.GET.get('q', '').strip()
    statuses = parse_statuses(request, default_status)
    selected = set(statuses)
    if 'all' in selected:
        selected = {'open', 'upcoming', 'closed'}
    elif 'active' in selected:
        selected = (selected - {'active'}) | {'open', 'upcoming'}
    selected.discard('none')
    default_selected = {'open', 'upcoming', 'closed'} if default_status == 'all' else {'open', 'upcoming'}
    min_amount, max_amount = parse_amount(request.GET.get('min')), parse_amount(request.GET.get('max'))
    sort = request.GET.get('sort') or ('relevance' if query else 'deadline')
    rates = current_rates()
    currency = request.GET.get('currency', 'INR').upper()
    rate = input_rate(currency, rates)

    base = Scheme.objects.filter(live=True, organization__live=True)
    if date_range:
        start, end = date_range
        base = base.filter(Q(starts_at__gte=start, starts_at__lt=end) | Q(ends_at__gte=start, ends_at__lt=end))
    if min_amount is not None or max_amount is not None or sort == 'amount':
        base = with_inr_amount(base, rates)
    if organization:
        base = base.filter(organization=organization)
    if query:
        base = search.search(base, query)
    if min_amount is not None:
        base = base.filter(amount_inr__gte=min_amount * rate)
    if max_amount is not None:
        base = base.filter(amount_inr__lte=max_amount * rate)

    facets = build_facets(request, organization)

    def apply(qs, skip=None):
        for facet in facets:
            if facet is not skip:
                qs = facet.filter(qs)
        return qs

    base_status = base.filter(status_q(*statuses))
    results = apply(base_status).select_related('organization__icon')
    # Feeds and autocomplete don't need sidebar counts.
    if feeds.wants_feed(request) or search.wants_suggestions(request):
        return results, {'query': query, 'sort': sort}
    status_counts = {key: apply(base).filter(status_q(key)).count() for key, _ in STATUSES}
    for facet in facets:
        facet.resolve(apply(base_status, skip=facet))

    sorts = ([('relevance', 'Relevance')] if query else []) + SORTS
    return results, {
        'query': query, 'facets': facets, 'sort': sort, 'sorts': sorts,
        'selected_statuses': selected,
        'statuses': [(k, label, status_counts[k]) for k, label in STATUSES if k in {'open', 'upcoming', 'closed'}],
        'min_amount': request.GET.get('min', ''), 'max_amount': request.GET.get('max', ''),
        'currency': currency,
        'exchange_rates': ExchangeRates.load(),
        'currencies': ['INR'] + [code for code in c.Currency.values if code != 'INR' and code in rates],
        'filtered': any(f.selected for f in facets) or query or selected != default_selected or min_amount or max_amount,
        'feed_url': feeds.feed_url(request),
    }


def scheme_list(request, organization=None, template='web/grants.html', extra=None):
    try:
        results, context = filtered_schemes(request, organization)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    query, sort = context['query'], context['sort']
    statuses = parse_statuses(request)
    if feeds.wants_feed(request):
        return feeds.schemes_feed(request, organization.name if organization else query or 'Grants', results)
    if search.wants_suggestions(request):
        return search.respond(search.scheme_suggestions(results, query) if query else [])

    now = timezone.now()
    if sort == 'relevance' and query:
        results = search.ranked(results, query)
    elif sort == 'amount':
        results = results.order_by(F('amount_inr').desc(nulls_last=True), 'ends_at')
    elif sort == 'recent':
        results = results.order_by('-pk')
    elif sort == 'name':
        results = results.order_by('name')
    else:
        sort = 'deadline'
        # Closed calls read newest first; open ones soonest first, those without a deadline last.
        if statuses == ['closed']:
            results = results.order_by('-ends_at')
        else:
            results = results.order_by(Case(When(ends_at__lt=now, then=1), default=0), 'ends_at', 'name')

    page = Paginator(results, PER_PAGE).get_page(request.GET.get('page'))
    return render(request, template, {**context, 'results': page, 'sort': sort, **(extra or {})})


def grants(request):
    return scheme_list(request)


@anonymous_page_cache(600)
def home(request):
    live = Scheme.objects.filter(live=True, organization__live=True)
    now = timezone.now()
    open_q = status_q('open')
    closing = live.filter(open_q, ends_at__isnull=False).select_related('organization__icon').order_by('ends_at')[:8]
    types = (live.filter(open_q).values('grant_type').annotate(n=Count('id')).order_by('-n'))
    type_labels = dict(c.GrantType.choices)
    stage_counts = array_counts('career_stages', c.CareerStage, wildcard=c.CareerStage.ANY)(live.filter(open_q))
    return render(request, 'web/home.html', {
        'closing': closing,
        'exchange_rates': ExchangeRates.load(),
        'upcoming': live.filter(starts_at__gt=now).select_related('organization__icon').order_by('starts_at')[:5],
        'counts': {'open': live.filter(open_q).count(), 'upcoming': live.filter(starts_at__gt=now).count(),
                   'institutions': Organization.objects.filter(live=True).count()},
        'types': [{'key': t['grant_type'], 'label': type_labels.get(t['grant_type']), 'count': t['n']} for t in types],
        'fields': sorted(field_tree(live.filter(open_q)), key=lambda field: field['count'], reverse=True),
        'stages': [{'key': k, 'label': label, 'count': stage_counts[k]}
                   for k, label in c.CareerStage.choices if k != c.CareerStage.ANY and stage_counts[k]],
        'ld': seo.website(request),
    })


def record_tools(request, obj):
    """An edit link for editors and the correction form's site key, when spam protection is set up."""
    model = obj._meta.model_name
    config = PipelineSettings.load(request_or_site=request)
    return {
        'edit_url': reverse(f'wagtailsnippets_catalog_{model}:edit', args=[obj.pk])
                    if request.user.has_perm(f'catalog.change_{model}') else '',
        'turnstile_site_key': config.turnstile_site_key if config.turnstile_enabled else '',
    }


def grant(request, org_slug, pk, slug):
    scheme = get_object_or_404(
        Scheme.objects.filter(live=True, organization__live=True).select_related('organization__icon', 'organization__logo', 'previous__organization'),
        pk=pk)
    canonical_url = scheme.get_absolute_url()
    if request.path != canonical_url:
        return redirect(canonical_url, permanent=True)
    org = scheme.organization
    return render(request, 'web/grant.html', {
        'scheme': scheme,
        'exchange_rates': ExchangeRates.load() if scheme.currency != c.Currency.INR else None,
        'ld': seo.grant(request, scheme),
        'breadcrumbs': seo.breadcrumbs(request, (org.name, 'institution', org.slug), (scheme.name, 'grant', org.slug, scheme.pk, scheme.url_slug)),
        'categories': scheme.categories.select_related('parent'),
        'documents': scheme.documents.select_related('document'),
        'next_rounds': scheme.next_rounds.filter(live=True).select_related('organization'),
        'previous': scheme.previous if scheme.previous and scheme.previous.live else None,
        **record_tools(request, scheme),
    })


ORG_SORTS = [('active', 'Most active grants'), ('-active', 'Fewest active grants'),
             ('name', 'Name'), ('-name', 'Name (Z–A)'),
             ('country', 'Country'), ('-country', 'Country (Z–A)'),
             ('type', 'Type'), ('-type', 'Type (Z–A)')]


def by_label(field, choices):
    """Order a coded field by its display label, not its stored code."""
    return Case(*[When(**{field: code}, then=Value(label)) for code, label in choices],
                default=Value(''), output_field=CharField())


def institutions(request):
    query = request.GET.get('q', '').strip()
    selected_types, region = request.GET.getlist('type'), request.GET.get('region', '')
    country = request.GET.get('country', '').upper()
    sort = request.GET.get('sort', 'active')
    sort = {'open': 'active', '-open': '-active'}.get(sort, sort)
    sort = sort if sort in dict(ORG_SORTS) else 'active'
    sort_key = sort.removeprefix('-')
    descending = sort.startswith('-')

    orgs = Organization.objects.filter(live=True)
    if query:
        orgs = search.search(orgs, query)
    if country:
        orgs = orgs.filter(country=country)
    regioned = {'india': orgs.filter(country='IN'), 'intl': orgs.exclude(country='IN')}.get(region, orgs)
    type_counts = Counter(regioned.values_list('type', flat=True))
    typed = orgs.filter(type__in=selected_types) if selected_types else orgs
    region_counts = {'india': typed.filter(country='IN').count(), 'intl': typed.exclude(country='IN').count(),
                     '': typed.count()}

    live = Q(schemes__live=True)
    active_now = live & status_q('active', prefix='schemes__')
    filtered = regioned.filter(type__in=selected_types) if selected_types else regioned
    if feeds.wants_feed(request):
        return feeds.institutions_feed(request, query or 'Institutions', filtered)
    if search.wants_suggestions(request):
        return search.respond(search.organization_suggestions(filtered, query) if query else [])

    results = filtered.annotate(
        total=Count('schemes', filter=live, distinct=True),
        active_count=Count('schemes', filter=active_now, distinct=True),
    ).select_related('parent', 'icon')
    by_active = ('-active_count', '-total', 'name')
    if sort_key == 'name':
        results = results.order_by('-name' if descending else 'name')
    elif sort_key == 'country':
        # Bodies without a country (international) go last.
        results = results.order_by(Case(When(Q(country='') | Q(country__isnull=True), then=1), default=0),
                                   by_label('country', COUNTRIES).desc() if descending else by_label('country', COUNTRIES).asc(), *by_active)
    elif sort_key == 'type':
        label = by_label('type', c.OrganizationType.choices)
        results = results.order_by(label.desc() if descending else label.asc(), *by_active)
    else:
        results = results.order_by('active_count', 'total', 'name') if descending else results.order_by(*by_active)

    return render(request, 'web/institutions.html', {
        'results': Paginator(results, 60).get_page(request.GET.get('page')),
        'query': query, 'sort': sort, 'sorts': ORG_SORTS, 'region': region, 'country': country,
        'sort_headers': [
            {'key': key, 'label': label, 'next': '-' + key if sort == key else key,
             'direction': ('descending' if (key == 'active') != descending else 'ascending') if sort_key == key else ''}
            for key, label in [('name', 'Institution'), ('type', 'Type'), ('country', 'Country'), ('active', 'Grants')]],
        'regions': [('', 'Anywhere', region_counts['']), ('india', 'India', region_counts['india']),
                    ('intl', 'International', region_counts['intl'])],
        'types': [{'value': v, 'label': label, 'count': type_counts.get(v, 0)}
                  for v, label in c.OrganizationType.choices if type_counts.get(v) or v in selected_types],
        'selected_types': selected_types,
        'filtered': query or selected_types or region or country,
        'feed_url': feeds.feed_url(request),
    })


def institution(request, slug):
    organization = get_object_or_404(Organization.objects.filter(live=True).select_related('parent__icon', 'logo'), slug=slug)
    return scheme_list(request, organization, template='web/institution.html', extra={
        'organization': organization,
        'ld': seo.organization(request, organization),
        'breadcrumbs': seo.breadcrumbs(request, ('Institutions', 'institutions'),
                                       (organization.name, 'institution', organization.slug)),
        'children': organization.children.filter(live=True).select_related('icon'),
        **record_tools(request, organization),
    })


def field_tree(schemes):
    tops = Category.objects.filter(parent=None).prefetch_related('children')
    counts = count_fields(schemes, field_relations([(cat.slug, cat.name, [(ch.slug, ch.name) for ch in cat.children.all()]) for cat in tops]))
    return [{'slug': cat.slug, 'name': cat.name, 'count': counts.get(cat.slug, 0),
             'children': [{'slug': ch.slug, 'name': ch.name, 'count': counts.get(ch.slug, 0)} for ch in cat.children.all()]}
            for cat in tops]


def fields(request):
    return render(request, 'web/fields.html', {
        'fields': field_tree(Scheme.objects.filter(live=True, organization__live=True).filter(status_q('open'))),
    })


def calendar(request):
    """A Sunday-first month grid of grants on the days they open and close."""
    today = timezone.localdate()
    try:
        month = datetime.strptime(request.GET.get('month', ''), '%Y-%m').date()
    except ValueError:
        month = today.replace(day=1)
    weeks = cal.Calendar(cal.SUNDAY).monthdatescalendar(month.year, month.month)
    tz = timezone.get_current_timezone()
    start = datetime.combine(weeks[0][0], time.min, tz)
    end = datetime.combine(weeks[-1][-1] + timedelta(days=1), time.min, tz)

    try:
        live, context = filtered_schemes(request, default_status='all', date_range=(start, end))
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    if feeds.wants_feed(request):
        return feeds.schemes_feed(request, month.strftime('Grants · %B %Y'), live)
    if search.wants_suggestions(request):
        return search.respond(search.scheme_suggestions(live, context['query']) if context['query'] else [])

    events = {}
    for kind, field in (('opens', 'starts_at'), ('closes', 'ends_at')):
        for scheme in live.filter(**{f'{field}__gte': start, f'{field}__lt': end}).order_by(field, 'name'):
            events.setdefault(timezone.localtime(getattr(scheme, field)).date(), []).append((kind, scheme))

    return render(request, 'web/calendar.html', {
        **context,
        'clear_filters_url': reverse('calendar') + '?month=' + month.strftime('%Y-%m'),
        'month': month, 'today': today,
        'prev': (month - timedelta(days=1)).replace(day=1), 'next': (month + timedelta(days=32)).replace(day=1),
        'weeks': [[(d, events.get(d, [])) for d in week] for week in weeks],
        'counts': Counter(k for d, v in events.items() if d.month == month.month for k, _ in v),
    })
