import django_filters
from wagtail import hooks
from wagtail.admin.filters import WagtailFilterSet
from wagtail.admin.rich_text.converters.html_to_contentstate import InlineStyleElementHandler
from wagtail.admin.rich_text.editors.draftail.features import InlineStyleFeature
from wagtail.admin.ui.tables import Column, UpdatedAtColumn
from wagtail.contrib.forms.views import SubmissionsListView
from wagtail.permission_policies import ModelPermissionPolicy
from wagtail.permissions import register_permission_policy
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from .choices import NO_KIND, Kind
from .models import Contributor, JobListing, KnowledgeItem, LawArea, SearchText


class KnowledgeItemFilterSet(WagtailFilterSet):
    kind = django_filters.ChoiceFilter(
        choices=[(NO_KIND, 'No kind yet (review list)'), *Kind.choices],
        method=lambda queryset, name, value: queryset.filter(kind='' if value == NO_KIND else value))

    class Meta:
        model = KnowledgeItem
        fields = ['kind', 'status', 'law_area', 'source', 'source_review_required', 'live', 'has_unpublished_changes']


class KnowledgeItemViewSet(SnippetViewSet):
    model = KnowledgeItem
    icon = 'doc-full'
    # Law area is not sortable: search results cannot be ordered by a related record.
    list_display = ['title', 'kind', 'status', Column('law_area', label='Law area'), 'source', 'source_review_required',
                    UpdatedAtColumn()]
    filterset_class = KnowledgeItemFilterSet
    list_select_related = ['law_area']


class LawAreaViewSet(SnippetViewSet):
    model = LawArea
    icon = 'folder-open-inverse'
    list_display = ['name', 'slug']


class ContributorViewSet(SnippetViewSet):
    model = Contributor
    icon = 'group'
    list_display = ['name', 'kind', Column('parent', label='Parent organisation'), 'needs_review', UpdatedAtColumn()]
    list_filter = ['kind', 'needs_review', 'live']
    list_select_related = ['parent']


class FeedPermissionPolicy(ModelPermissionPolicy):
    """Records that only a feed can add."""
    def user_has_permission(self, user, action):
        return action != 'add' and super().user_has_permission(user, action)


register_permission_policy(JobListing, FeedPermissionPolicy(JobListing))


class JobListingViewSet(SnippetViewSet):
    model = JobListing
    copy_view_enabled = False
    icon = 'clipboard-list'
    list_display = ['title', 'area', 'closes_at', UpdatedAtColumn()]
    list_filter = ['area', 'live']


class SearchTextViewSet(SnippetViewSet):
    model = SearchText
    icon = 'search'
    list_display = ['path', 'seo_title', 'search_description']


class KnowledgeViewSetGroup(SnippetViewSetGroup):
    menu_label = 'Knowledge'
    menu_icon = 'doc-full'
    menu_order = 90
    items = (KnowledgeItemViewSet, ContributorViewSet, JobListingViewSet, LawAreaViewSet, SearchTextViewSet)


register_snippet(KnowledgeViewSetGroup)


class QuestionsView(SubmissionsListView):
    """What readers sent with the form at /ask/. Anybody can send text that a spreadsheet program would run as a formula. Wagtail
    prevents that in its XLSX export only."""
    def preprocess_field_value(self, field, value, export_format):
        value = super().preprocess_field_value(field, value, export_format)
        risky = export_format == self.FORMAT_CSV and isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r'))
        return f"'{value}" if risky else value


@hooks.register('register_rich_text_features')
def underline(features):
    """Wagtail's editor has none of its own. AskPage uses it."""
    features.register_editor_plugin('draftail', 'underline', InlineStyleFeature(
        {'type': 'UNDERLINE', 'label': 'U', 'description': 'Underline', 'style': {'textDecoration': 'underline'}}))
    features.register_converter_rule('contentstate', 'underline', {
        'from_database_format': {'u': InlineStyleElementHandler('UNDERLINE')}, 'to_database_format': {'style_map': {'UNDERLINE': 'u'}}})
