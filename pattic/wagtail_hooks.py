import django_filters
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from wagtail import hooks
from wagtail.admin.filters import WagtailFilterSet
from wagtail.admin.panels import FieldPanel, HelpPanel
from wagtail.admin.rich_text.converters.html_to_contentstate import InlineStyleElementHandler
from wagtail.admin.rich_text.editors.draftail.features import InlineStyleFeature
from wagtail.admin.ui.tables import Column, DateColumn, StatusTagColumn, UpdatedAtColumn
from wagtail.admin.widgets import ListingButton
from wagtail.contrib.forms.views import SubmissionsListView
from wagtail.permission_policies import ModelPermissionPolicy
from wagtail.permissions import register_permission_policy
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import CreateView, SnippetViewSet, SnippetViewSetGroup

from . import public
from .choices import NO_KIND, Kind, QuestionStatus, Source, Status
from .models import Contributor, JobListing, KnowledgeItem, LawArea, Question, SearchText


class KnowledgeItemFilterSet(WagtailFilterSet):
    kind = django_filters.ChoiceFilter(
        choices=[(NO_KIND, 'No kind yet (review list)'), *Kind.choices],
        method=lambda queryset, name, value: queryset.filter(kind='' if value == NO_KIND else value))

    class Meta:
        model = KnowledgeItem
        fields = ['kind', 'status', 'law_area', 'source', 'source_review_required', 'live', 'has_unpublished_changes']


def answer_button(question, user):
    """(label, address) of the button that leads to the answer of a question from public.with_status, or None."""
    edit, add = (reverse(f'wagtailsnippets_pattic_knowledgeitem:{name}', args=args) for name, args in [('edit', [question.item_id or 0]), ('add', [])])
    if question.item_id:
        return ('Open the answer', edit) if user.has_perm('pattic.change_knowledgeitem') else None
    if question.status == QuestionStatus.NEW and user.has_perm('pattic.add_knowledgeitem'):
        return 'Write the answer', f'{add}?question={question.pk}'


class AnswerView(CreateView):
    """The screen that adds a record. With ?question= it starts from a reader's question, and saving links the two."""
    @cached_property
    def question(self):
        if not (pk := self.request.GET.get('question', '')):
            return None
        if not self.request.user.has_perm('pattic.change_question'):
            raise PermissionDenied
        return get_object_or_404(public.with_status(Question.objects.all()), pk=pk if pk.isdecimal() else 0)

    def get(self, request, *args, **kwargs):
        if self.question and self.question.status != QuestionStatus.NEW:
            return redirect('wagtailsnippets_pattic_question:edit', self.question.pk)
        return super().get(request, *args, **kwargs)

    def get_add_url(self):
        return f'{super().get_add_url()}?question={self.question.pk}' if self.question else super().get_add_url()

    def get_initial_form_instance(self):
        # No title: the public address is made from it, and the reader's words can name them. Current is public only once it is published.
        return KnowledgeItem(kind=Kind.QA, status=Status.CURRENT, source=Source.TEAM, question=self.question.text,
                             asked_at=self.question.submit_time) if self.question else super().get_initial_form_instance()

    def is_valid(self, form):
        if self.question and self.question.status != QuestionStatus.NEW:
            self.produced_error_code = 'validation_error'
            self.produced_error_message = 'Not saved. Somebody else has started the answer to this question or closed it.'
            return False
        return super().is_valid(form)

    def save_instance(self):
        item = super().save_instance()
        if self.question:
            Question.objects.filter(pk=self.question.pk, item=None).update(item=item)
        return item


class KnowledgeItemViewSet(SnippetViewSet):
    model = KnowledgeItem
    add_view_class = AnswerView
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
    """Records that only a feed, or a reader, can add."""
    def user_has_permission(self, user, action):
        return action != 'add' and super().user_has_permission(user, action)


register_permission_policy(JobListing, FeedPermissionPolicy(JobListing))


class JobListingViewSet(SnippetViewSet):
    model = JobListing
    copy_view_enabled = False
    icon = 'clipboard-list'
    list_display = ['title', 'area', 'closes_at', UpdatedAtColumn()]
    list_filter = ['area', 'live']


register_permission_policy(Question, FeedPermissionPolicy(Question))


class QuestionPanel(HelpPanel):
    class BoundPanel(HelpPanel.BoundPanel):
        def get_context_data(self, parent_context=None):
            question = public.with_status(Question.objects.all()).get(pk=self.instance.pk)
            return {**super().get_context_data(parent_context), 'question': question, 'status': QuestionStatus(question.status).label,
                    'button': answer_button(question, self.request.user)}


class QuestionFilterSet(WagtailFilterSet):
    status = django_filters.ChoiceFilter(choices=QuestionStatus.choices, label='Status')

    class Meta:
        model = Question
        fields = []


class QuestionViewSet(SnippetViewSet):
    """Readers' questions. Their status is that of the record that answers them (public.with_status)."""
    model = Question
    icon = 'help'
    copy_view_enabled = False
    list_display = ['__str__', Column('email', label='Email'), DateColumn('submit_time', label='Sent', sort_key='submit_time'),
                    StatusTagColumn('status', label='Status', accessor=lambda question: QuestionStatus(question.status).label,
                                    primary=lambda question: question.status == QuestionStatus.PUBLISHED)]
    filterset_class = QuestionFilterSet
    panels = [QuestionPanel(template='pattic/admin/question.html'), FieldPanel('closed')]

    def get_queryset(self, request):
        return public.with_status(Question.objects.all())


@hooks.register('register_snippet_listing_buttons')
def answer_listing_button(snippet, user, next_url=None):
    if isinstance(snippet, Question) and (button := answer_button(snippet, user)):
        yield ListingButton(*button)


class SearchTextViewSet(SnippetViewSet):
    model = SearchText
    icon = 'search'
    list_display = ['path', 'seo_title', 'search_description']


class KnowledgeViewSetGroup(SnippetViewSetGroup):
    menu_label = 'Knowledge'
    menu_icon = 'doc-full'
    menu_order = 90
    items = (KnowledgeItemViewSet, QuestionViewSet, ContributorViewSet, JobListingViewSet, LawAreaViewSet, SearchTextViewSet)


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
