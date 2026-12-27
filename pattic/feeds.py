"""RSS of the latest answers and announcements."""
from django.contrib.syndication.views import Feed
from django.db.models import Q
from django.urls import reverse_lazy

from catalog.models import PipelineSettings

from . import choices as c
from . import public


class LatestFeed(Feed):
    link = reverse_lazy('home')

    def get_object(self, request):
        return PipelineSettings.load(request_or_site=request)

    def title(self, site):
        return f'{site.site_name}: Q&A and announcements'

    def description(self, site):
        return site.hero_description

    def items(self):
        # As the home page lists them: by the date of the answer or announcement. A library question has no such date.
        return public.newest(public.items().filter(status=c.Status.CURRENT).filter(
            Q(kind=c.Kind.ANNOUNCEMENT) | Q(kind=c.Kind.QA, answered_at__isnull=False)))[:30]

    def item_title(self, item):
        return item.title  # Django's own escapes it, and so does the XML.

    def item_description(self, item):
        return item.summary

    def item_pubdate(self, item):
        return item.shown_date and item.shown_date['at']

    def item_categories(self, item):
        return [item.get_kind_display()]
