from django.conf import settings
from django.http import HttpResponse
from django.urls import include, path, re_path
from django.views.static import serve
from django.views.decorators.csp import csp_override
from wagtail.admin import urls as admin_urls
from wagtail.documents import urls as docs_urls
from wagtail import urls as wagtail_urls

image_serve = csp_override({'default-src': ["'none'"], 'style-src': ["'unsafe-inline'"],
                          'sandbox': True})(serve)

urlpatterns = [
    path('admin/', include(admin_urls)),
    path('documents/', include(docs_urls)),
    # Organization cover images and their renditions. Low volume; move to object storage or a proxy when needed.
    re_path(r'^media/images/(?P<path>.*)$', image_serve, {'document_root': settings.MEDIA_ROOT / 'images'}),
    re_path(r'^media/original_images/(?P<path>.*)$', image_serve, {'document_root': settings.MEDIA_ROOT / 'original_images'}),
    path('health/', lambda request: HttpResponse('ok', content_type='text/plain')),
    path('', include('web.urls')),
    path('', include(wagtail_urls)),
]
