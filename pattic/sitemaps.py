"""sitemap.xml for the knowledge pages."""
from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from . import choices as c
from . import public


class PageSitemap(Sitemap):
    def items(self):
        kinds = set(public.items().values_list('kind', flat=True))
        return ['home', 'browse', *[path for kind, path in c.KIND_PATHS.items() if kind in kinds],
                'deadline-calendar', 'laws', 'contributors', 'not-for-profit', 'contact', 'ask']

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
