"""The sitemap of the knowledge pages, and robots.txt."""
from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.contrib.sitemaps.views import sitemap
from django.http import Http404, HttpResponse
from django.urls import reverse

from . import choices as c
from . import public


class PageSitemap(Sitemap):
    def items(self):
        kinds = set(public.items().values_list('kind', flat=True))
        return ['home', 'browse', *[path for kind, path in c.KIND_PATHS.items() if kind in kinds],
                'deadline-calendar', 'laws', 'contributors', 'jobs', 'not-for-profit', 'contact', 'ask']

    def location(self, name):
        return reverse(name)


class RecordSitemap(Sitemap):
    """Records, law areas or contributors: whatever public query it is given."""
    limit = 5000

    def __init__(self, rows):
        self.rows = rows

    def items(self):
        return self.rows().order_by('pk')

    def lastmod(self, row):
        return row.last_published_at


SITEMAPS = {'pages': PageSitemap, 'records': RecordSitemap(public.items), 'laws': RecordSitemap(public.law_areas),
            'contributors': RecordSitemap(public.contributors)}

# At the official host this file takes the place of Ghost's own, so it repeats Ghost's rules and its sitemap.
ROBOTS = '''User-agent: *
Allow: /
Disallow: /ghost/
Disallow: /email/
Disallow: /members/api/comments/counts/
Disallow: /r/
Disallow: /webmentions/receive/
Disallow: /.ghost/analytics/api/

Sitemap: https://{host}/sitemap.xml
Sitemap: https://{host}/knowledge-sitemap.xml
'''


def robots(request):
    if not settings.PATTIC_INDEXING:
        raise Http404
    return HttpResponse(ROBOTS.format(host=settings.PATTIC_PUBLIC_HOST), content_type='text/plain; charset=utf-8')


def knowledge_sitemap(request):
    """sitemap.xml under a name of its own: at the official host, /sitemap.xml is Ghost's."""
    if not settings.PATTIC_PUBLIC_HOST:
        raise Http404
    return sitemap(request, SITEMAPS)
