from wagtail.admin.ui.tables import Column, UpdatedAtColumn
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from .models import Category, Extraction, FetchedDocument, Job, Organization, Scheme, Suggestion


class SchemeViewSet(SnippetViewSet):
    model = Scheme
    icon = 'doc-full'
    menu_label = 'Schemes'
    add_to_admin_menu = True
    menu_order = 100
    list_display = ['name', 'organization', Column('grant_type', label='Type', accessor='get_grant_type_display'),
                    Column('ends_at', label='Deadline', sort_key='ends_at'),
                    Column('availability', label='Availability'), UpdatedAtColumn()]
    list_filter = ['grant_type', 'organization', 'live']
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


class JobViewSet(SnippetViewSet):
    """Written by `manage.py scrape`; read-only in practice (no group gets add/change permissions)."""
    model = Job
    icon = 'history'
    inspect_view_enabled = True
    list_display = ['__str__', 'organization', StatusColumn('status'), 'found', 'created', 'updated', 'failed',
                    'finished_at']
    list_filter = ['adapter', 'status']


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
    items = (JobViewSet, FetchedDocumentViewSet, ExtractionViewSet)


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
