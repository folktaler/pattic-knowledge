"""The PATTIC site: knowledge pages first, then everything India Grants serves (admin, documents, its API, pages)."""
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path

from . import api, corrections, mcp, translation, views
from .choices import KIND_PATHS
from .feeds import LatestFeed
from .sitemaps import SITEMAPS, knowledge_sitemap, robots

urlpatterns = [
    path('', views.home, name='home'),
    path('browse/', views.browse, name='browse'),
    path('browse/suggest/', views.suggest, name='browse-suggest'),
    *[path(f'{route}/', views.browse, {'kind': kind}, name=route) for kind, route in KIND_PATHS.items()],
    *[path(f'{route}/<slug:slug>/', views.record, {'kind': kind}, name=f'{route}-record')
      for kind, route in KIND_PATHS.items()],
    *[path(f'{route}/<slug:slug>.pdf', views.record_pdf, {'kind': kind}, name=f'{route}-pdf')
      for kind, route in KIND_PATHS.items()],
    # A slug has no dot, so this is no other record's address.
    *[path(f'{route}/<slug:slug>.{language}.pdf', views.record_pdf, {'kind': kind, 'language': language}, name=f'{route}-pdf-{language}')
      for kind, route in KIND_PATHS.items() for language in translation.OFFERED],
    *[path(f'{route}/<slug:slug>/corrections/', corrections.submit, name=f'{route}-correction') for route in KIND_PATHS.values()],
    # Not below /deadlines/, where a record could have the same slug.
    path('compliance-calendar/', views.calendar, name='deadline-calendar'),
    path('law/', views.laws, name='laws'),
    path('law/<slug:slug>/', views.law, name='law'),
    path('contributors/', views.contributors, name='contributors'),
    path('contributors/<slug:slug>/', views.contributor, name='contributor'),
    path('jobs/', views.jobs, name='jobs'),
    path('saved/', views.saved, name='saved'),
    path('proudly-not-for-profit/', views.not_for_profit, name='not-for-profit'),
    path('contact/', views.contact, name='contact'),
    path('ask/', views.ask, name='ask'),
    path('newsletter/', views.newsletter_sign_up, name='newsletter'),
    path('knowledge-feed/', LatestFeed(), name='feed'),
    path('sitemap.xml', sitemap, {'sitemaps': SITEMAPS}, name='sitemap'),
    path('knowledge-sitemap.xml', knowledge_sitemap, name='knowledge-sitemap'),
    path('robots.txt', robots, name='robots'),
    path('api/', api.index, name='api-index'),
    path('api/knowledge/', api.knowledge, name='api-knowledge'),
    path('api/knowledge/<slug:slug>/', api.record, name='api-record'),
    path('api/deadlines/', api.deadlines, name='api-deadlines'),
    path('api/contributors/', api.contributors, name='api-contributors'),
    path('api/contributors/<slug:slug>/', api.contributor, name='api-contributor'),
    path('api/law-areas/', api.law_areas, name='api-law-areas'),
    path('api/law-areas/<slug:slug>/', api.law_area, name='api-law-area'),
    path('mcp/knowledge/', mcp.mcp, name='mcp-knowledge'),
    path('', include('grants.urls')),
]

# The first part of each address that is this site's at the official host, where every other one is Ghost's. deploy/README.md has the whole list.
OURS = {str(pattern.pattern).split('/')[0] for pattern in urlpatterns} - {'newsletter', 'sitemap.xml'} | {'static', 'api-mcp'}


def is_ours(path):
    return path.lstrip('/').split('/')[0] in OURS
