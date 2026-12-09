from functools import wraps

from django.views.decorators.cache import cache_page, never_cache


def anonymous_page_cache(timeout):
    """Cache anonymous HTML in Django, never in browsers or shared proxies."""
    def decorate(view):
        cached_view = cache_page(timeout)(view)

        @never_cache
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            handler = view if request.user.is_authenticated else cached_view
            return handler(request, *args, **kwargs)

        return wrapped
    return decorate
