from datetime import datetime, timedelta

import django_filters
from django import forms
from django.contrib.auth.models import Permission
from django.db.models import Count, Q
from django.http import QueryDict
from django.middleware.csrf import get_token
from django.templatetags.static import static
from django.urls import path, reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import format_html
from wagtail import hooks

from wagtail.admin import messages
from wagtail.admin.filters import WagtailFilterSet
from wagtail.admin.menu import Menu, MenuItem, SubmenuMenuItem
from wagtail.admin.search import admin_search_areas
from wagtail.admin.ui.tables import Column
from wagtail.admin.widgets import AdminDateInput
from wagtail.snippets.bulk_actions.snippet_bulk_action import SnippetBulkAction
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import EditView, IndexView, SnippetViewSet, SnippetViewSetGroup

from . import choices as c
from .models import Category, Extraction, FetchedDocument, Job, Organization, Scheme, SourceResource, Suggestion
from .review import bulk_review


class FilterColumn(Column):
    cell_template_name = 'catalog/filter_cell.html'

    def __init__(self, name, *, target=None, parameter=None, value_accessor=None, badge=False, **kwargs):
        super().__init__(name, **kwargs)
        self.target = target
        self.parameter = parameter or name
        self.value_accessor = value_accessor or name
        self.badge = badge

    def get_cell_context_data(self, instance, parent_context):
        context = super().get_cell_context_data(instance, parent_context)
        value = getattr(instance, self.value_accessor)
        display = getattr(instance, f'get_{self.name}_display', None)
        if display:
            context['value'] = display()
        elif isinstance(value, bool):
            context['value'] = 'Yes' if value else 'No'
        context['status'] = value
        context['is_date'] = isinstance(value, datetime)
        if value is not None and value != '':
            if isinstance(value, datetime):
                value = timezone.localtime(value).date().isoformat()
            elif isinstance(value, bool):
                value = str(value).lower()
            elif hasattr(value, 'pk'):
                value = value.pk
            request = context['request']
            params = request.GET.copy() if not self.target else QueryDict(mutable=True)
            params.pop('p', None)
            params[self.parameter] = value
            model = self.target or instance._meta.model_name
            path = reverse(f'wagtailsnippets_catalog_{model}:list')
            context['filter_url'] = f'{path}?{params.urlencode()}'
        return context


def count_column(relation, target, parameter):
    return FilterColumn(f'{relation}_count', label=relation.capitalize(), sort_key=f'{relation}_count',
                        target=target, parameter=parameter, value_accessor='pk')


class EditorialFilterSet(WagtailFilterSet):
    updated = django_filters.DateFilter(field_name='_updated_at', lookup_expr='date',
                                        label='Updated', widget=AdminDateInput)


class SchemeFilterSet(EditorialFilterSet):
    pending_review = django_filters.BooleanFilter(method='filter_pending_review', label='Pending review')

    def filter_pending_review(self, queryset, name, value):
        from .review import pending_schemes
        pending = pending_schemes(queryset)
        return pending if value else queryset.exclude(pk__in=pending.values('pk'))

    availability = django_filters.ChoiceFilter(
        choices=[('upcoming', 'Upcoming'), ('open', 'Open'), ('closed', 'Closed'), ('current', 'Upcoming or open')],
        method='filter_availability', widget=forms.RadioSelect, empty_label='All')
    verification_overdue = django_filters.BooleanFilter(method='filter_verification_overdue',
                                                        label='Unverified for 30 days')

    class Meta:
        model = Scheme
        fields = {'grant_type': ['exact'], 'organization': ['exact'], 'categories': ['exact'],
                  'live': ['exact'], 'has_unpublished_changes': ['exact'], 'source_review_required': ['exact'],
                  'ends_at': ['date', 'date__lte', 'isnull']}

    def filter_availability(self, queryset, name, value):
        return queryset.filter(Scheme.availability_q(value))

    def filter_verification_overdue(self, queryset, name, value):
        overdue = Q(last_verified_at__lt=timezone.now() - timedelta(days=30)) | Q(last_verified_at__isnull=True)
        return queryset.filter(overdue) if value else queryset.exclude(overdue)


class OrganizationFilterSet(EditorialFilterSet):
    class Meta:
        model = Organization
        fields = ['type', 'country', 'parent', 'live']


class SchemeIndexView(IndexView):
    @cached_property
    def columns(self):
        return [self._get_title_column('name') if column.name == 'name' else column
                for column in super().columns]


class SchemeEditView(EditView):
    """Say up front why a scheme is awaiting editors."""
    def get(self, request, *args, **kwargs):
        scheme = self.object
        if scheme.pending_evidence.exists():
            messages.warning(request, 'Source evidence needs review. Check the rejected fields under Manual review, '
                             'correct the scheme, then publish. Saving a draft keeps it pending.')
        if scheme.source_review_required:
            _, differences = scheme.source_differences()
            messages.warning(request, (f'The source now disagrees with protected fields: {", ".join(d[1] for d in differences)}. '
                                       if differences else 'The source changed, but agrees with all protected fields. ')
                             + 'Review them under Manual review and click "Accept changes".')
        if scheme.availability != 'closed' and (not scheme.last_verified_at or scheme.last_verified_at < timezone.now() - timedelta(days=30)):
            since = f'since {timezone.localtime(scheme.last_verified_at):%d %b %Y}' if scheme.last_verified_at else 'ever'
            messages.warning(request, f'Not verified {since}. Check the official page, then update "Last verified at" '
                                      'under Application → Links.')
        return super().get(request, *args, **kwargs)

    def get_success_url(self):
        # "Accept changes" returns to the review queue.
        if self.request.POST.get('action-publish') == 'accept':
            return f'{super().get_success_url()}?pending_review=True'
        return super().get_success_url()


class SchemeViewSet(SnippetViewSet):
    model = Scheme
    index_view_class = SchemeIndexView
    edit_view_class = SchemeEditView
    icon = 'doc-full'
    list_display = [FilterColumn('availability', badge=True), 'name', FilterColumn('organization'), FilterColumn('grant_type', label='Type'),
                    FilterColumn('ends_at', label='Deadline', parameter='ends_at__date', sort_key='ends_at'),
                    FilterColumn('source_review_required', badge=True),
                    count_column('extractions', 'extraction', 'scheme'),
                    count_column('suggestions', 'suggestion', 'scheme'),
                    FilterColumn('_updated_at', label='Updated', parameter='updated', sort_key='_updated_at')]
    filterset_class = SchemeFilterSet
    list_select_related = ['organization']

    def get_queryset(self, request):
        return Scheme.objects.annotate(extractions_count=Count('extractions', distinct=True),
                                       suggestions_count=Count('suggestions', distinct=True))


register_snippet(SchemeViewSet)


class SchemeReviewBulkAction(SnippetBulkAction):
    """Clear the review queue in bulk. Ineligible schemes are listed with a reason and skipped."""
    models = [Scheme]
    template_name = 'catalog/bulk_review.html'

    def check_perm(self, obj):
        return self.permission_policy.user_has_permission_for_instance(self.request.user, 'publish', obj)

    def object_context(self, obj):
        context = super().object_context(obj)
        try:
            context['plan'] = bulk_review(obj, self.action_type, self.request.user)
        except ValueError as e:
            context['skip'] = str(e)
        return context

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return {**context, 'action_label': self.display_name, 'intro': self.intro,
                'actionable': any('plan' in item for item in context['items'])}

    @classmethod
    def execute_action(cls, objects, self=None, **kwargs):
        done, skipped = 0, []
        for obj in objects:
            try:
                bulk_review(obj, cls.action_type, self.request.user, commit=True)
                done += 1
            except ValueError as e:
                skipped.append(f'{obj} ({e})')
        if skipped:
            messages.warning(self.request, f'Skipped {len(skipped)}: ' + '; '.join(skipped))
        return done, 0

    def get_success_message(self, num_parent_objects, num_child_objects):
        if num_parent_objects:
            return f'{num_parent_objects} scheme{"s" if num_parent_objects != 1 else ""} {self.past_tense}.'


@hooks.register('register_bulk_action')
class ApproveSchemesBulkAction(SchemeReviewBulkAction):
    display_name = 'Approve'
    action_type = 'approve'
    aria_label = 'Approve and publish selected schemes'
    action_priority = 10
    past_tense = 'approved and published'
    intro = 'Publish the latest draft of each scheme, taking the new source values for protected fields that changed.'


@hooks.register('register_bulk_action')
class DismissSchemesBulkAction(SchemeReviewBulkAction):
    display_name = 'Dismiss'
    action_type = 'dismiss'
    aria_label = 'Dismiss source changes on selected schemes'
    action_priority = 20
    past_tense = 'dismissed'
    intro = 'Keep the current values of protected fields and clear the source-change flag.'


class SchemeMenuItem(MenuItem):
    def is_shown(self, request):
        return request.user.has_perm('catalog.view_scheme')


@hooks.register('register_admin_menu_item')
def scheme_menu():
    url = reverse('wagtailsnippets_catalog_scheme:list')
    return SubmenuMenuItem('Schemes', Menu(items=[
        SchemeMenuItem('Open', f'{url}?availability=current', icon_name='doc-full', order=1),
        SchemeMenuItem('Closed', f'{url}?availability=closed', icon_name='doc-empty', order=2),
        SchemeMenuItem('Pending review', f'{url}?pending_review=True', icon_name='edit', order=3),
    ]), icon_name='doc-full', order=100)


class OrganizationViewSet(SnippetViewSet):
    model = Organization
    icon = 'group'
    list_display = ['name', FilterColumn('type'), FilterColumn('country'), FilterColumn('parent'),
                    count_column('schemes', 'scheme', 'organization'),
                    FilterColumn('_updated_at', label='Updated', parameter='updated', sort_key='_updated_at')]
    filterset_class = OrganizationFilterSet
    list_select_related = ['parent']

    def get_queryset(self, request):
        return Organization.objects.annotate(schemes_count=Count('schemes'))


class CategoryViewSet(SnippetViewSet):
    model = Category
    icon = 'tag'
    list_display = ['name', FilterColumn('slug'), FilterColumn('parent'),
                    count_column('schemes', 'scheme', 'categories')]
    list_filter = ['slug', 'parent']
    list_select_related = ['parent']
    search_fields = ['name']

    def get_queryset(self, request):
        return Category.objects.annotate(schemes_count=Count('schemes'))


class DirectoryViewSetGroup(SnippetViewSetGroup):
    menu_label = 'Directory'
    menu_icon = 'folder-open-inverse'
    menu_order = 110
    items = (OrganizationViewSet, CategoryViewSet)


register_snippet(DirectoryViewSetGroup)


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
    return [path('pipeline/maintenance/queue-pending/', job_views.queue_pending, name='catalog_queue_pending'),
            path('pipeline/maintenance/retry-failed/', job_views.retry_failed, name='catalog_retry_failed'),
            path('pipeline/maintenance/clear-history/', job_views.clear_history, name='catalog_clear_history'),
            path('pipeline/maintenance/', job_views.maintenance, name='catalog_maintenance'),
            path('pipeline/jobs/<int:pk>/retry/', job_views.retry, name='catalog_job_retry'),
            path('pipeline/jobs/<int:pk>/cancel/', job_views.cancel, name='catalog_job_cancel')]


class JobFilterSet(WagtailFilterSet):
    batch_since = django_filters.IsoDateTimeFilter(method='filter_batch_since', label='Queued, running or finished since')

    class Meta:
        model = Job
        fields = {**dict.fromkeys(['adapter', 'organization', 'llm_only', 'retry_of',
                                   'found', 'created', 'updated', 'failed'], ['exact']),
                  'status': ['exact', 'in'], 'started_at': ['date'], 'finished_at': ['date', 'gte', 'isnull']}

    def filter_batch_since(self, queryset, name, value):
        return queryset.filter(Q(status__in=[c.JobStatus.QUEUED, c.JobStatus.RUNNING]) | Q(finished_at__gte=value))


class JobViewSet(SnippetViewSet):
    """Written by `manage.py scrape`; read-only in practice (no group gets add/change permissions)."""
    model = Job
    icon = 'history'
    inspect_view_enabled = True
    list_display = ['id', '__str__', FilterColumn('adapter'), FilterColumn('organization'),
                    FilterColumn('llm_only'), FilterColumn('status', badge=True),
                    *[FilterColumn(name, sort_key=name) for name in ('found', 'created', 'updated', 'failed')],
                    count_column('documents', 'fetcheddocument', 'job'),
                    FilterColumn('finished_at', parameter='finished_at__date', sort_key='finished_at'),
                    FilterColumn('retry_of'), JobActionsColumn('actions', label='Actions', accessor=lambda job: '')]
    filterset_class = JobFilterSet
    list_select_related = ['organization', 'retry_of']

    def get_queryset(self, request):
        return Job.objects.annotate(documents_count=Count('documents'))


class SourceResourceViewSet(SnippetViewSet):
    model = SourceResource
    icon = 'download'
    inspect_view_enabled = True
    inspect_view_fields = ['url', 'final_url', 'sha256', 'headers', 'rendered', 'checked_at']

    list_display = ['url', FilterColumn('rendered'),
                    FilterColumn('checked_at', parameter='checked_at__date', sort_key='checked_at')]
    list_filter = {'rendered': ['exact'], 'checked_at': ['date', 'lt']}
    search_fields = ['url']

    def get_queryset(self, request):
        return SourceResource.objects.defer('body')


class FetchedDocumentViewSet(SnippetViewSet):
    """Written by the pipeline; read-only in practice (no group gets add/change permissions)."""
    model = FetchedDocument
    icon = 'doc-empty'
    inspect_view_enabled = True
    list_display = ['url', FilterColumn('job'), FilterColumn('content_type'), FilterColumn('ocr_used'),
                    count_column('extractions', 'extraction', 'documents'),
                    FilterColumn('fetched_at', parameter='fetched_at__date', sort_key='fetched_at')]
    list_filter = {'job': ['exact'], 'extractions': ['exact'], 'content_type': ['exact'],
                   'ocr_used': ['exact'], 'fetched_at': ['date', 'lt']}
    list_select_related = ['job']
    search_fields = ['url']

    def get_queryset(self, request):
        return FetchedDocument.objects.annotate(extractions_count=Count('extractions', distinct=True))


class ExtractionViewSet(SnippetViewSet):
    """Written by the pipeline; read-only in practice (no group gets add/change permissions)."""
    model = Extraction
    icon = 'cogs'
    inspect_view_enabled = True
    list_display = ['__str__', FilterColumn('scheme'), FilterColumn('doc_kind'), FilterColumn('status', badge=True),
                    FilterColumn('confidence', sort_key='confidence'),
                    count_column('documents', 'fetcheddocument', 'extractions'),
                    FilterColumn('created_at', parameter='created_at__date', sort_key='created_at')]
    list_filter = {'scheme': ['exact'], 'documents': ['exact'], 'status': ['exact'], 'doc_kind': ['exact'],
                   'confidence': ['exact', 'gte', 'lte'], 'created_at': ['date', 'lt']}
    list_select_related = ['scheme']

    def get_queryset(self, request):
        return Extraction.objects.annotate(documents_count=Count('documents', distinct=True))


@hooks.register('register_admin_viewset')
def adapter_viewset():
    from .adapter_views import AdapterViewSet
    return AdapterViewSet()


class PipelineViewSetGroup(SnippetViewSetGroup):
    submenu_hook = 'register_pipeline_menu_item'
    menu_label = 'Pipeline'
    menu_icon = 'cogs'
    menu_order = 130
    items = (JobViewSet, SourceResourceViewSet, FetchedDocumentViewSet, ExtractionViewSet)


register_snippet(PipelineViewSetGroup)


class SuggestionActionsColumn(Column):
    cell_template_name = 'catalog/suggestion_actions_cell.html'

    def get_cell_context_data(self, instance, parent_context):
        context = super().get_cell_context_data(instance, parent_context)
        request = context['request']
        context['can_clear'] = request.user.has_perm('catalog.delete_suggestion')
        context['csrf_token'] = get_token(request)
        return context


@hooks.register('register_admin_urls')
def suggestion_urls():
    from .suggestion_views import clear
    return [path('suggestions/<int:pk>/clear/', clear, name='catalog_suggestion_clear')]


class SuggestionViewSet(SnippetViewSet):
    model = Suggestion
    icon = 'mail'
    menu_label = 'Suggestions'
    add_to_admin_menu = True
    menu_order = 120
    inspect_view_enabled = True
    list_per_page = 50
    list_display = [Column('message', label='Suggestion'), FilterColumn('kind'), FilterColumn('scheme'), FilterColumn('organization'),
                    FilterColumn('url'),
                    FilterColumn('created_at', parameter='created_at__date', sort_key='created_at'),
                    SuggestionActionsColumn('actions', label='Actions', accessor=lambda suggestion: '')]
    list_filter = {'kind': ['exact'], 'scheme': ['exact'], 'organization': ['exact'], 'url': ['exact'],
                   'status': ['exact'], 'created_at': ['date']}
    list_select_related = ['scheme', 'organization']
    search_fields = ['message', 'url']


register_snippet(SuggestionViewSet)


# Hide the sidebar search: it is only shown when search areas are registered.
admin_search_areas.registered_search_areas = []


@hooks.register('construct_main_menu')
def tidy_main_menu(request, menu_items):
    menu_items[:] = [item for item in menu_items if item.name not in ('documents', 'images', 'snippets', 'help')]
    for item in menu_items:
        if item.name == 'explorer':
            item.order = 115


@hooks.register('construct_settings_menu')
def tidy_settings_menu(request, menu_items):
    menu_items[:] = [item for item in menu_items if item.name != 'exchange-rates']


@hooks.register('construct_homepage_panels')
def catalog_dashboard(request, panels):
    from .dashboard import CatalogDashboardPanel
    if any(request.user.has_perm(f'catalog.view_{model}') for model in ('scheme', 'job', 'extraction', 'suggestion', 'sourceresource', 'fetcheddocument')):
        panels.append(CatalogDashboardPanel())


@hooks.register('insert_global_admin_css')
def editor_css():
    return format_html('<link rel="stylesheet" href="{}">', static('catalog/editor.css'))


class AdapterSettingsMenuItem(MenuItem):
    def is_shown(self, request):
        return request.user.has_perm('catalog.change_pipelinesettings')


@hooks.register('register_settings_menu_item')
def adapter_settings_menu():
    return AdapterSettingsMenuItem('Adapters', reverse('catalog_adapter_settings'), icon_name='cogs')


@hooks.register('register_admin_urls')
def adapter_settings_urls():
    from .settings_views import AdapterSettingsView
    return [path('settings/adapters/', AdapterSettingsView.as_view(), name='catalog_adapter_settings')]
