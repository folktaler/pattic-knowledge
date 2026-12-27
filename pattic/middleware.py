"""The official address of the site, whichever address a request came in by."""
from django.conf import settings


class PublicHost:
    """With PATTIC_PUBLIC_HOST set, every request counts as one for that host. So all the addresses that a page, a feed, the sitemap, the
    API or a PDF gives in full name it, also when Cloudflare fetched the page under the server's own name. Without it, nothing changes."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.PATTIC_PUBLIC_HOST:
            request.get_host()  # Refuses a host that is not in ALLOWED_HOSTS, as ever.
            request.META['HTTP_HOST'] = settings.PATTIC_PUBLIC_HOST
        return self.get_response(request)
