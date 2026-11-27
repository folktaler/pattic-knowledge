"""RSS for listings: any listing with ?format=rss is a feed of its newest additions, with the same filters."""
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.feedgenerator import Rss201rev2Feed

from .seo import site_name
from .templatetags.web import amount, markdown

FEED_ITEMS = 50
IGNORED = ('page', 'sort', 'format')


def wants_feed(request):
    return request.GET.get('format') == 'rss'


def feed_url(request):
    """The current listing's feed URL: its filters, without paging or sorting."""
    params = request.GET.copy()
    for key in IGNORED:
        params.pop(key, None)
    params['format'] = 'rss'
    return f'{request.path}?{params.urlencode()}'


def _feed(request, title):
    params = request.GET.copy()
    for key in IGNORED:
        params.pop(key, None)
    link = request.build_absolute_uri(request.path + ('?' + params.urlencode() if params else ''))
    return Rss201rev2Feed(title=f'{title} · {site_name(request)}', link=link, description='', language='en')


def _date(dt):
    return f'{timezone.localtime(dt):%-d %b %Y}'


def _response(feed):
    response = HttpResponse(content_type='application/rss+xml; charset=utf-8')
    feed.write(response, 'utf-8')
    return response


def schemes_feed(request, title, schemes):
    feed = _feed(request, title)
    for s in schemes.select_related('organization').order_by('-first_published_at', '-pk')[:FEED_ITEMS]:
        link = request.build_absolute_uri(reverse('grant', args=[s.slug]))
        status = s.availability
        deadline = (f'Opens {_date(s.starts_at)}' if status == 'upcoming' else
                    f'Closed {_date(s.ends_at)}' if status == 'closed' else
                    f'Closes {_date(s.ends_at)}' if s.ends_at else 'Deadline N/A')
        facts = ' · '.join(filter(None, [s.get_grant_type_display(), deadline, amount(s)]))
        feed.add_item(title=s.name, link=link, unique_id=link, pubdate=s.first_published_at,
                      description=f'<p>{escape(facts)}</p>' + (f'<p>{escape(s.excerpt)}</p>' if s.excerpt else ''),
                      author_name=s.organization.name, categories=[s.get_grant_type_display()])
    return _response(feed)


def institutions_feed(request, title, organizations):
    feed = _feed(request, title)
    for o in organizations.order_by('-first_published_at', '-pk')[:FEED_ITEMS]:
        link = request.build_absolute_uri(reverse('institution', args=[o.slug]))
        feed.add_item(title=o.name, link=link, unique_id=link, pubdate=o.first_published_at,
                      description=markdown(o.description), categories=[o.get_type_display()])
    return _response(feed)
