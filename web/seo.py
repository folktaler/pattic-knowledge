"""schema.org JSON-LD for the public pages."""
from django.urls import reverse

from catalog import choices as c
from catalog.models import PipelineSettings

ORG_TYPES = {
    c.OrganizationType.NATIONAL_GOVT: 'GovernmentOrganization',
    c.OrganizationType.SUBNATIONAL_GOVT: 'GovernmentOrganization',
    c.OrganizationType.UNIVERSITY: 'CollegeOrUniversity',
    c.OrganizationType.RESEARCH_INSTITUTE: 'ResearchOrganization',
    c.OrganizationType.CORPORATE: 'Corporation',
}


def site_name(request):
    return PipelineSettings.load(request_or_site=request).site_name


def _url(request, name, *args):
    return request.build_absolute_uri(reverse(name, args=args))


def breadcrumbs(request, *trail):
    """trail: (label, url name, *url args) after Home."""
    items = [('Home', _url(request, 'home'))] + [(label, _url(request, *route)) for label, *route in trail]
    return {
        '@context': 'https://schema.org', '@type': 'BreadcrumbList',
        'itemListElement': [{'@type': 'ListItem', 'position': i, 'name': name, 'item': url}
                            for i, (name, url) in enumerate(items, 1)],
    }


def website(request):
    return {
        '@context': 'https://schema.org', '@type': 'WebSite', 'name': site_name(request), 'url': _url(request, 'home'),
        'potentialAction': {
            '@type': 'SearchAction',
            'target': {'@type': 'EntryPoint', 'urlTemplate': _url(request, 'grants') + '?q={search_term_string}'},
            'query-input': 'required name=search_term_string',
        },
    }


def organization(request, org):
    data = {
        '@context': 'https://schema.org', '@type': ORG_TYPES.get(org.type, 'Organization'),
        'name': org.name, 'url': _url(request, 'institution', org.slug),
    }
    if org.aliases:
        data['alternateName'] = org.aliases
    if org.url:
        data['sameAs'] = org.url
    if org.country:
        data['address'] = {'@type': 'PostalAddress', 'addressCountry': org.country}
    if org.logo and not org.logo.is_svg():
        data['logo'] = request.build_absolute_uri(org.logo.file.url)
    if org.parent and org.parent.live:
        data['parentOrganization'] = {'@type': 'Organization', 'name': org.parent.name,
                                      'url': _url(request, 'institution', org.parent.slug)}
    return data


def grant(request, scheme):
    org = scheme.organization
    data = {
        '@context': 'https://schema.org', '@type': 'MonetaryGrant',
        'name': scheme.name, 'url': request.build_absolute_uri(scheme.get_absolute_url()),
        'funder': {'@type': ORG_TYPES.get(org.type, 'Organization'), 'name': org.name,
                   'url': _url(request, 'institution', org.slug)},
    }
    if scheme.excerpt:
        data['description'] = scheme.excerpt
    if scheme.official_url:
        data['sameAs'] = scheme.official_url
    if scheme.currency and (scheme.amount_min is not None or scheme.amount_max is not None):
        amount = {'@type': 'MonetaryAmount', 'currency': scheme.currency}
        if scheme.amount_min is not None:
            amount['minValue'] = float(scheme.amount_min)
        if scheme.amount_max is not None:
            amount['maxValue'] = float(scheme.amount_max)
        data['amount'] = amount
    return data
