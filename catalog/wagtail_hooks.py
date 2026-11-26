from django.contrib.auth.models import Permission
from django.middleware.csrf import get_token
from django.urls import path
from wagtail import hooks

from wagtail.admin.ui.tables import Column, UpdatedAtColumn
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from .models import Category, Extraction, FetchedDocument, Job, Organization, Scheme, SourceResource, Suggestion


class SchemeViewSet(SnippetViewSet):
    model = Scheme
    icon = 'doc-full'
    menu_label = 'Schemes'
    add_to_admin_menu = True
    menu_order = 100
    list_display = ['name', 'organization', Column('grant_type', label='Type', accessor='get_grant_type_display'),
                    Column('ends_at', label='Deadline', sort_key='ends_at'),
                    Column('availability', label='Availability'), 'source_review_required', UpdatedAtColumn()]
    list_filter = ['grant_type', 'organization', 'live', 'source_review_required']
    list_select_related = ['organization']


register_snippet(SchemeViewSet)


class OrganizationViewSet(SnippetViewSet):
    model = Organization
    icon = 'group'
    list_display = ['name', Column('type', label='Type', accessor='get_type_display'), 'country', UpdatedAtColumn()]
    list_filter = ['type', 'country', 'live']


class CategoryViewSet(SnippetViewSet):
    model = Category
    icon = 'tag'
    list_display = ['__str__', 'slug']
    search_fields = ['name']


class DirectoryViewSetGroup(SnippetViewSetGroup):
    menu_label = 'Directory'
    menu_icon = 'folder-open-inverse'
    menu_order = 110
    items = (OrganizationViewSet, CategoryViewSet)


register_snippet(DirectoryViewSetGroup)


class StatusColumn(Column):
    cell_template_name = 'catalog/status_cell.html'


class JobActionsColumn(Column):
    cell_template_name = 'catalog/job_actions_cell.html'

    def get_cell_context_data(self, instance, parent_context):
        context = super().get_cell_context_data(instance, parent_context)
        request = context['request']
        context['can_retry'] = request.user.has_perm('catalog.retry_job')
        context['csrf_token'] = get_token(request)
        return context


@hooks.register('register_permissions')
def job_permissions():
    return Permission.objects.filter(content_type__app_label='catalog', codename__in=['retry_job', 'delete_job'])


@hooks.register('register_admin_urls')
def job_urls():
    from . import job_views
    return [path('pipeline/maintenance/retry-failed/', job_views.retry_failed, name='catalog_retry_failed'),
            path('pipeline/maintenance/clear-history/', job_views.clear_history, name='catalog_clear_history'),
            path('pipeline/maintenance/', job_views.maintenance, name='catalog_maintenance'),
            path('pipeline/jobs/<int:pk>/retry/', job_views.retry, name='catalog_job_retry'),
            path('pipeline/jobs/<int:pk>/cancel/', job_views.cancel, name='catalog_job_cancel')]


class JobViewSet(SnippetViewSet):
    """Written by `manage.py scrape`; read-only in practice (no group gets add/change permissions)."""
    model = Job
    icon = 'history'
    inspect_view_enabled = True
    list_display = ['id', '__str__', 'organization', 'llm_only', StatusColumn('status'), 'found', 'created', 'updated', 'failed',
                    'finished_at', 'retry_of', JobActionsColumn('actions', label='Actions', accessor=lambda job: '')]
    list_filter = ['adapter', 'status', 'llm_only']
    list_select_related = ['organization', 'retry_of']


class SourceResourceViewSet(SnippetViewSet):
    model = SourceResource
    icon = 'download'
    inspect_view_enabled = True
    inspect_view_fields = ['url', 'final_url', 'sha256', 'headers', 'rendered', 'checked_at']

    list_display = ['url', 'rendered', 'checked_at']
    list_filter = ['rendered']
    search_fields = ['url']

    def get_queryset(self, request):
        return SourceResource.objects.defer('body')


class FetchedDocumentViewSet(SnippetViewSet):
    """Written by the pipeline; read-only in practice (no group gets add/change permissions)."""
    model = FetchedDocument
    icon = 'doc-empty'
    inspect_view_enabled = True
    list_display = ['url', 'job', 'content_type', 'ocr_used', 'fetched_at']
    list_filter = ['ocr_used']
    search_fields = ['url']


class ExtractionViewSet(SnippetViewSet):
    """Written by the pipeline; read-only in practice (no group gets add/change permissions)."""
    model = Extraction
    icon = 'cogs'
    inspect_view_enabled = True
    list_display = ['__str__', 'scheme', 'doc_kind', 'status', 'confidence', 'created_at']
    list_filter = ['status', 'doc_kind']


class PipelineViewSetGroup(SnippetViewSetGroup):
    menu_label = 'Pipeline'
    menu_icon = 'cogs'
    menu_order = 120
    items = (JobViewSet, SourceResourceViewSet, FetchedDocumentViewSet, ExtractionViewSet)


register_snippet(PipelineViewSetGroup)


class SuggestionViewSet(SnippetViewSet):
    model = Suggestion
    icon = 'mail'
    menu_label = 'Suggestions'
    add_to_admin_menu = True
    menu_order = 130
    inspect_view_enabled = True
    list_per_page = 50
    list_display = ['__str__', 'scheme', 'url', 'status', 'created_at']
    list_filter = ['kind', 'status']
    search_fields = ['message', 'url']


register_snippet(SuggestionViewSet)


@hooks.register('construct_homepage_panels')
def catalog_dashboard(request, panels):
    from .dashboard import CatalogDashboardPanel
    if any(request.user.has_perm(f'catalog.view_{model}') for model in ('scheme', 'job', 'extraction', 'suggestion', 'sourceresource', 'fetcheddocument')):
        panels.append(CatalogDashboardPanel())
