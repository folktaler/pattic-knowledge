"""Read-only adapter health, using Wagtail's menu and tab components."""
from django.contrib.auth.decorators import permission_required
from django.shortcuts import render
from django.urls import path
from wagtail.admin.menu import MenuItem
from wagtail.admin.viewsets.base import ViewSet

from .health import adapter_rows


@permission_required('catalog.view_job', raise_exception=True)
def index(request):
    rows = adapter_rows()
    unhealthy = [row for row in rows if row['unhealthy']]
    healthy = [row for row in rows if not row['unhealthy']]
    return render(request, 'catalog/adapters.html', {'tabs': [
        {'id': 'unhealthy', 'title': f'Unhealthy ({len(unhealthy)})', 'rows': unhealthy},
        {'id': 'healthy', 'title': f'Healthy ({len(healthy)})', 'rows': healthy},
    ]})


class AdapterMenuItem(MenuItem):
    def is_shown(self, request):
        return request.user.has_perm('catalog.view_job')


class AdapterViewSet(ViewSet):
    name = 'catalog_adapters'
    url_prefix = 'pipeline/adapters'
    menu_label = 'Adapters'
    icon = 'cogs'
    menu_hook = 'register_pipeline_menu_item'
    menu_item_class = AdapterMenuItem
    menu_order = 0

    def get_urlpatterns(self):
        return [path('', index, name='index')]
