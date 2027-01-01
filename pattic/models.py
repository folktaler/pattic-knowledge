"""Knowledge records, using the same Wagtail publishing lifecycle as catalog.models."""
import re

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.text import Truncator, slugify
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from wagtail.admin.panels import FieldPanel, FieldRowPanel, HelpPanel, InlinePanel, MultiFieldPanel, ObjectList, TabbedInterface
from wagtail.contrib.forms.models import AbstractForm, AbstractFormField, AbstractFormSubmission, FormSubmission
from wagtail.contrib.forms.panels import FormSubmissionsPanel
from wagtail.fields import RichTextField
from wagtail.models import Orderable
from wagtail.search import index

from catalog.editorial import comparable
from catalog.fields import ChoiceArrayField, LinesArrayField
from catalog.models import EditorialRecord, validate_slug

from . import choices as c
from . import newsletter
from .ask import QuestionFormBuilder

# As on Wagtail's pages.
SEARCH_TITLE_HELP = 'The name of the page displayed on search engine results as the clickable headline.'
SEARCH_DESCRIPTION_HELP = 'The descriptive text displayed underneath a headline in search engine results.'

# Fields that automated filling may set, and that an editor's change therefore protects.
FIELDS_MANAGED = ('kind', 'title', 'summary', 'question', 'body', 'law_area', 'sections_cited', 'status', 'credits', 'applies_to',
                  'portal', 'due_dates', 'source_url', 'published_at', 'asked_at', 'answered_at', 'ends_on')


def managed_field_choices():
    related = {'due_dates': 'Due dates', 'credits': 'Credits'}
    return [(name, related.get(name) or
             str(KnowledgeItem._meta.get_field(name).verbose_name).capitalize()) for name in FIELDS_MANAGED]


def value(item, name):
    if name == 'due_dates':
        return sorted((due.due_on, due.label) for due in item.due_dates.all())
    if name == 'credits':
        return [credit.contributor_id for credit in item.credits.all()]
    if name == 'law_area':
        return item.law_area_id
    return comparable(getattr(item, name))


class LawArea(EditorialRecord, index.Indexed):
    name = models.CharField(max_length=255)
    aliases = LinesArrayField(models.CharField(max_length=255), blank=True, default=list,
                              help_text='Other names, one per line.')
    slug = models.SlugField(max_length=100, unique=True, validators=[validate_slug])
    description = models.TextField(blank=True, help_text='Markdown.')

    # Slugs are unique, so a second draft without one could not be saved.
    panels = [FieldPanel('name', required_on_save=True), FieldPanel('aliases'),
              FieldPanel('slug', required_on_save=True), FieldPanel('description')]
    search_fields = [index.SearchField('name'), index.SearchField('aliases'), index.AutocompleteField('name'),
                     index.FilterField('name'), index.FilterField('slug')]

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('law', args=[self.slug])


class Contributor(EditorialRecord, index.Indexed):
    """Who a record is credited to, as catalog.models.Organization is for funders."""
    kind = models.CharField(max_length=16, choices=c.ContributorKind.choices)
    name = models.CharField(max_length=255)
    aliases = LinesArrayField(models.CharField(max_length=255), blank=True, default=list,
                              help_text='Other names and forum usernames, one per line. Used to match names found in sources.')
    slug = models.SlugField(max_length=100, unique=True, validators=[validate_slug])
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='members',
                               limit_choices_to={'kind': c.ContributorKind.ORGANISATION},
                               verbose_name='parent organisation', help_text='Organisation this contributor belongs to.')
    url = models.URLField('URL', max_length=500, blank=True)
    description = models.TextField(blank=True, help_text='Markdown.')
    needs_review = models.BooleanField(default=False, help_text='Set when automated filling adds a contributor. '
                                                                'Untick once the name has been checked.')

    panels = [FieldPanel('kind', required_on_save=True), FieldPanel('name', required_on_save=True), FieldPanel('aliases'),
              FieldPanel('slug', required_on_save=True), FieldPanel('parent'), FieldPanel('url'), FieldPanel('description'),
              FieldPanel('needs_review')]
    search_fields = [index.SearchField('name'), index.SearchField('aliases'), index.AutocompleteField('name'),
                     *[index.FilterField(name) for name in ('name', 'kind', 'needs_review', 'live')]]

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('contributor', args=[self.slug])

    def clean(self):
        super().clean()
        if self.parent_id and self.parent_id == self.pk:
            raise ValidationError({'parent': 'A contributor cannot be its own parent.'})


class ReaderQuestionPanel(HelpPanel):
    """The words of the reader whose question this record answers. They are shown only: a name in them must not reach the record."""
    class BoundPanel(HelpPanel.BoundPanel):
        @cached_property
        def question(self):
            if not (self.request and self.request.user.has_perm('pattic.change_question')):
                return None
            if self.instance.pk:
                return Question.objects.filter(item=self.instance.pk).first()
            asked = self.request.GET.get('question', '')  # As wagtail_hooks.AnswerView has it.
            return Question.objects.filter(pk=asked).first() if asked.isdecimal() else None

        def is_shown(self):
            return bool(self.question)


class KnowledgeItem(EditorialRecord, index.Indexed, ClusterableModel):
    """One question, announcement, deadline, course or concept. Fields a kind does not use stay empty."""
    kind = models.CharField(max_length=16, choices=c.Kind.choices)
    title = models.CharField(max_length=500)
    slug = models.SlugField(max_length=200, unique=True, blank=True, validators=[validate_slug],
                            help_text='Generated from the title if empty.')
    summary = models.TextField(blank=True)
    question = models.TextField(blank=True, help_text='For a Q&A: what is asked, in one to three sentences.')
    body = models.TextField(blank=True, help_text='Markdown. For a Q&A: the short answer, in about 100 words.')
    # Safe HTML, made by sources.fulltext and printed as it is, so nobody may edit it.
    full_text = models.TextField(blank=True, editable=False, default='', db_default='')
    law_area = models.ForeignKey(LawArea, null=True, blank=True, on_delete=models.PROTECT, related_name='items')
    sections_cited = LinesArrayField(models.CharField(max_length=255), blank=True, default=list,
                                     verbose_name='sections of law cited', help_text='One per line.')
    status = models.CharField(max_length=16, choices=c.Status.choices, default=c.Status.NEEDS_REVIEW)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    # Named as on Wagtail's pages. Editors and write_search_fields fill them. The ingest empties what the latter wrote when it changes a record.
    seo_title = models.CharField('search title', max_length=255, blank=True, default='', db_default='', help_text=f'{SEARCH_TITLE_HELP} If empty: the title.')
    search_description = models.TextField(blank=True, default='', db_default='', help_text=f'{SEARCH_DESCRIPTION_HELP} If empty: the summary.')

    asked_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    applies_to = models.TextField(blank=True, help_text='Who has to file.')
    portal = models.CharField(max_length=500, blank=True, help_text='Website where the filing is made.')

    ends_on = models.DateField('last day', null=True, blank=True, help_text='Of a course or webinar. After this day the site marks it as ended. '
                                                                          'Without a date it is never marked.')

    source = models.CharField(max_length=16, choices=c.Source.choices, blank=True)
    # Not unique: one source page can hold several questions or deadlines. The slug is the record's identity.
    source_id = models.CharField('source ID', max_length=255, blank=True, help_text='ID of the topic, page or post in the source.')
    source_url = models.URLField('source URL', max_length=1000, blank=True)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True, help_text='When the source published it.')

    protected_fields = ChoiceArrayField(
        models.CharField(max_length=64, choices=managed_field_choices), blank=True, default=list,
        help_text='Automated filling does not change these fields. Editing a field adds it here.')
    source_review_required = models.BooleanField(default=False, editable=False)
    source_values = models.JSONField(default=dict, editable=False)  # What the source last gave for each managed field.
    review_note = models.TextField(blank=True, help_text='Written by automated filling: why the record could not be placed, '
                                                         'and extracted facts that were not found in the source.')

    edit_handler = TabbedInterface([
        ObjectList([
            FieldRowPanel([FieldPanel('kind'), FieldPanel('status')]),
            FieldPanel('review_note', read_only=True),
            ReaderQuestionPanel(template='pattic/admin/reader_question.html', heading='What the reader sent'),
            # The slug comes from the title, so drafts need one too.
            FieldPanel('title', required_on_save=True), FieldPanel('slug'), FieldPanel('summary'), FieldPanel('question'), FieldPanel('body'),
            FieldPanel('law_area'), FieldPanel('sections_cited'),
            InlinePanel('credits', heading='Credits', label='Contributor'), FieldPanel('last_verified_at'),
        ], heading='Details'),
        ObjectList([
            FieldRowPanel([FieldPanel('asked_at'), FieldPanel('answered_at')]),
        ], heading='Question and answer'),
        ObjectList([
            InlinePanel('due_dates', heading='Due dates', label='Due date'),
            FieldPanel('applies_to'), FieldPanel('portal'),
        ], heading='Deadline'),
        ObjectList([FieldPanel('ends_on')], heading='Course'),
        ObjectList([FieldPanel('seo_title'), FieldPanel('search_description')], heading='For search engines'),
        ObjectList([
            MultiFieldPanel([
                FieldRowPanel([FieldPanel('source'), FieldPanel('source_id')]), FieldPanel('source_url'),
                FieldRowPanel([FieldPanel('published_at'), FieldPanel('source_updated_at')]),
            ], heading='Source'),
            FieldPanel('protected_fields'),
        ], heading='Source'),
    ])
    search_fields = [
        index.SearchField('title'), index.AutocompleteField('title'), index.SearchField('summary'),
        index.SearchField('question'), index.SearchField('body'), index.SearchField('sections_cited'),
        # Every filter and sortable column of the admin list, or searching with one fails.
        *[index.FilterField(name) for name in ('title', 'kind', 'status', 'law_area', 'source', 'source_review_required',
                                               'live', 'has_unpublished_changes', 'published_at')],
    ]

    class Meta:
        ordering = ['-published_at']
        indexes = [models.Index(fields=['kind', 'status'], name='knowledge_kind_status'),
                   models.Index(fields=['source', 'source_id'], name='knowledge_source')]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if not self.slug and self.title:
            # slugify keeps underscores, which validate_slug refuses.
            self.slug = '-'.join(re.findall(r'[a-z0-9]+', slugify(self.title)))[:200].strip('-')
            if not self.slug:
                raise ValidationError({'slug': 'Enter a slug. One could not be made from the title.'})

    # The date a list shows: the first of these that is set. A library page is kept up to date, so it shows when that was.
    DATES = ('answered_at', 'asked_at', 'published_at', 'source_updated_at')

    def get_absolute_url(self):
        return reverse(f'{c.KIND_PATHS[self.kind]}-record', args=[self.slug]) if self.kind else ''

    @property
    def source_name(self):
        return self.get_source_display() if self.source == c.Source.TEAM else f'PATTIC {self.get_source_display()}'.strip()

    @property
    def shown_date(self):
        labels = dict(zip(self.DATES, ('Answered', 'Asked', 'Published', 'Updated')))
        names = reversed(self.DATES) if self.source == c.Source.LIBRARY else self.DATES
        for name, label in ((name, labels[name]) for name in names):
            if getattr(self, name):
                return {'label': label, 'at': getattr(self, name)}

    @property
    def over(self):
        """Whether a course or webinar has taken place. None when that is not known, or for another kind."""
        return self.ends_on < timezone.localdate() if self.kind == c.Kind.COURSE and self.ends_on else None

    # The owner's decision: "Webinar resources on non-profit compliance, data protection and the Income Tax Act 2025",
    # "Courses in the PATTIC Library" and "7-part series on the Income Tax Act, 2025 by Pacta".
    NOT_HANDBOOKS = {'book-21', 'book-25', 'book-176'}

    @property
    def handbook(self):
        """Whether the site marks it as a handbook: a book of the library that is listed under Courses, but for NOT_HANDBOOKS."""
        return self.kind == c.Kind.COURSE and self.source == c.Source.LIBRARY and self.source_id not in self.NOT_HANDBOOKS

    @property
    def public_law_area(self):
        return self.law_area if self.law_area and self.law_area.live else None

    def with_content_json(self, content):
        # Only live records protect a law area; a revision can name one that has since been deleted.
        if content.get('law_area') and not LawArea.objects.filter(pk=content['law_area']).exists():
            content = {**content, 'law_area': None}
        if content.get('credits'):
            known = set(Contributor.objects.filter(pk__in=[row['contributor'] for row in content['credits']])
                        .values_list('pk', flat=True))
            content = {**content, 'credits': [row for row in content['credits'] if row['contributor'] in known]}
        item = super().with_content_json(content)
        # What the source says is not a matter of revisions.
        item.source_review_required, item.source_values = self.source_review_required, self.source_values
        return item

    def save_revision(self, *args, automated=False, **kwargs):
        """Editors' changes become protected fields, as in catalog.models.Scheme.save_revision."""
        if not automated:
            # Compared with what automated filling last wrote or, if later, what was published. An editor's own
            # unpublished draft is not a baseline: autosave would then drop the protection it had just added.
            baseline = self.revisions.filter(models.Q(user=None) | models.Q(pk=self.live_revision_id)).order_by(
                '-created_at', '-pk').first() if self.pk else None
            previous = baseline.as_object() if baseline else None
            old_protected = set(previous.protected_fields) if previous else set()
            # Restoring old content must not silently drop existing protection.
            if kwargs.get('previous_revision'):
                self.protected_fields = sorted(old_protected | set(self.protected_fields))
            resumed = old_protected - set(self.protected_fields)
            edited = {name for name in FIELDS_MANAGED
                      if previous is None or value(self, name) != value(previous, name)}
            self.protected_fields = sorted(set(self.protected_fields) | (edited - resumed))
        if not self.protected_fields:
            self.source_review_required = False
        revision = super().save_revision(*args, **kwargs)
        if not self.first_published_at:
            # Lists read the table, which publishing would update. Until then they follow the latest draft, so a
            # record leaves the review list once an editor has given it a kind.
            self.save(update_fields=['kind', 'title', 'status', 'law_area'])
        return revision

    def publish(self, *args, **kwargs):
        """Whoever publishes has seen the record beside its source, so a change in the source is dealt with."""
        rows = type(self).objects.filter(pk=self.pk)
        answered_at = rows.values_list('answered_at', flat=True).first()
        super().publish(*args, **kwargs)
        rows.update(source_review_required=False)
        # An answer written here gets the date it was first published, and PATTIC's credit, when the editor gave none.
        if answer := rows.filter(live=True, kind=c.Kind.QA, source=c.Source.TEAM).exclude(status=c.Status.AWAITING_ANSWER).first():
            from .ingest import PUBLISHER, known_contributor  # It imports the models.
            if not answer.answered_at:
                rows.update(answered_at=answered_at or timezone.now())
            if not answer.credits.exists() and (publisher := known_contributor(PUBLISHER)):
                Credit.objects.create(item=answer, contributor=publisher)


class DueDate(Orderable):
    item = ParentalKey(KnowledgeItem, on_delete=models.CASCADE, related_name='due_dates')
    due_on = models.DateField(db_index=True)
    label = models.CharField(max_length=255, blank=True, help_text='Period covered, eg: April to June 2026.')

    panels = [FieldPanel('due_on'), FieldPanel('label')]

    def __str__(self):
        return f'{self.due_on} {self.label}'.strip()


class Credit(Orderable):
    item = ParentalKey(KnowledgeItem, on_delete=models.CASCADE, related_name='credits')
    contributor = models.ForeignKey(Contributor, on_delete=models.PROTECT, related_name='credits')

    panels = [FieldPanel('contributor')]

    class Meta(Orderable.Meta):
        constraints = [models.UniqueConstraint(fields=['item', 'contributor'], name='one_credit_per_contributor')]

    def __str__(self):
        return str(self.contributor)


class JobListing(EditorialRecord, index.Indexed):
    """A finance job on Aikyam Jobs, shown as a row that links there. The feed owns every field except the area."""
    source_id = models.CharField('source ID', max_length=100, unique=True)
    title = models.CharField(max_length=500)
    area = models.CharField(max_length=32, choices=c.JobArea.choices)
    excerpt = models.TextField(blank=True)
    location = models.CharField(max_length=500, blank=True)
    job_type = models.CharField(max_length=100, blank=True)
    salary = models.CharField(max_length=255, blank=True)
    skills = LinesArrayField(models.CharField(max_length=255), blank=True, default=list)
    source_url = models.URLField('source URL', max_length=1000)
    closes_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    left_feed_at = models.DateTimeField(null=True, blank=True, editable=False)

    FEED_FIELDS = ('title', 'excerpt', 'location', 'job_type', 'salary', 'skills', 'source_url', 'closes_at',
                   'published_at', 'source_updated_at')
    panels = [FieldPanel('area'), MultiFieldPanel([FieldPanel(name, read_only=True) for name in FEED_FIELDS],
                                                  heading='From Aikyam Jobs')]
    search_fields = [index.SearchField('title'), index.AutocompleteField('title'), index.SearchField('excerpt'),
                     *[index.FilterField(name) for name in ('title', 'area', 'closes_at', 'live')]]

    class Meta:
        ordering = ['-published_at']

    def __str__(self):
        return self.title

    def with_content_json(self, content):
        # Whether the job is still listed and when it closes are facts about the feed, not about a revision.
        item = super().with_content_json(content)
        item.left_feed_at, item.closes_at = self.left_feed_at, self.closes_at
        return item

    @classmethod
    def open_now(cls):
        """Published jobs that are still in the feed and have not closed."""
        return cls.objects.filter(models.Q(closes_at=None) | models.Q(closes_at__gt=timezone.now()),
                                  live=True, left_feed_at=None)


class SearchText(models.Model):
    """The search title and description of a page that is not a record, eg: a law area or a list."""
    path = models.CharField('page', max_length=255, unique=True, validators=[RegexValidator(r'^/(?:[a-z0-9-]+/)*$', 'Write it like this: /law/fcra/')],
                            help_text='The address of the page on this site, eg: /law/fcra/. The home page is /.')
    seo_title = models.CharField('search title', max_length=255, blank=True, help_text=SEARCH_TITLE_HELP)
    search_description = models.TextField(blank=True, help_text=SEARCH_DESCRIPTION_HELP)

    panels = [FieldPanel('path'), FieldPanel('seo_title'), FieldPanel('search_description')]

    class Meta:
        ordering = ['path']
        verbose_name = 'search text of a page'
        verbose_name_plural = 'search texts of pages'

    def __str__(self):
        return self.path


class SourceRecord(models.Model):
    """What automated filling last read from one source record, and what it made of it."""
    source = models.CharField(max_length=16)
    source_id = models.CharField(max_length=255)
    title = models.CharField(max_length=1000)
    source_url = models.URLField(max_length=1000)
    source_updated_at = models.DateTimeField()
    fingerprint = models.CharField(max_length=64)
    outcome = models.CharField(max_length=16, choices=c.Outcome.choices)
    reason = models.TextField(blank=True)
    evidence = models.JSONField(default=dict)
    notes = models.JSONField(default=list)
    usage = models.JSONField(default=dict)
    processed_at = models.DateTimeField(auto_now=True)
    # Its record was deleted, so no run creates it again until ingest_source --bring-back. Set by remember_deleted, and only there.
    deleted = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['source', 'source_id'], name='one_record_per_source_id')]

    def __str__(self):
        return f'{self.source} {self.source_id}'


class Translation(models.Model):
    """One sentence as translation.py sent it, and the machine translation that came back."""
    language = models.CharField(max_length=16)
    key = models.CharField(max_length=64)  # Of the source, which can be too long for an index.
    source = models.TextField()
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['language', 'key'], name='one_translation_per_sentence')]

    def __str__(self):
        return f'{self.language}: {self.source}'


class PublishRun(models.Model):
    """What one run of publish_drafts published, so that the run can be undone."""
    created_at = models.DateTimeField(auto_now_add=True)
    undone_at = models.DateTimeField(null=True, blank=True)
    # For each record: its model and ID, its live and latest revision and its dates before, and the revision published.
    records = models.JSONField()

    def __str__(self):
        return f'{self.pk} on {self.created_at:%d %B %Y}'


@receiver(post_delete, sender=KnowledgeItem)
@receiver(post_delete, sender=JobListing)
def remember_deleted(sender, instance, **kwargs):
    """Automated filling never deletes a record, so whoever does means it to stay away. A deadline has no source record of its
    own, only its calendar has, so it gets one here."""
    source = instance.source if sender is KnowledgeItem else 'jobs'
    same = {'source': source, 'source_id': instance.source_id}
    if not all(same.values()) or sender.objects.filter(**same if sender is KnowledgeItem else {'source_id': instance.source_id}).exists():
        return
    SourceRecord.objects.update_or_create(**same, defaults={'deleted': True}, create_defaults={
        'deleted': True, 'title': instance.title, 'source_url': instance.source_url, 'outcome': c.Outcome.DRAFTED,
        'source_updated_at': instance.source_updated_at or timezone.now()})


class AskPage(AbstractForm):
    """The form at /ask/ (views.ask). What readers send is kept as a Question, which the admin lists under Knowledge and under Forms."""
    intro = RichTextField(blank=True, features=['bold', 'italic', 'underline', 'link'], help_text='Above the form.')
    thank_you = RichTextField(blank=True, features=['h2', 'bold', 'italic', 'underline', 'link'], help_text='Takes the place of the form once it is sent.')

    content_panels = [FormSubmissionsPanel(), *AbstractForm.content_panels, FieldPanel('intro'), InlinePanel('form_fields', label='Field', heading='Fields'),
                      FieldPanel('thank_you')]
    promote_panels = []  # The address is fixed, and its search text is edited with that of the other pages.
    form_builder = QuestionFormBuilder
    template = landing_page_template = 'pattic/ask.html'
    subpage_types = []
    max_count = 1

    def get_submission_class(self):
        return Question

    def get_submissions_list_view_class(self):
        from .wagtail_hooks import QuestionsView  # As Wagtail does: its views need the models first.
        return QuestionsView

    def get_context(self, request, *args, **kwargs):
        return {**super().get_context(request, *args, **kwargs), 'turnstile_site_key': newsletter.site_key()}

    def serve(self, request, *args, **kwargs):
        if request.method == 'GET' and 'sent' in request.GET:
            return self.render_landing_page(request)
        return super().serve(request, *args, **kwargs)

    def render_landing_page(self, request, form_submission=None, *args, **kwargs):
        # An address of its own, so that loading it again does not send the question again.
        return redirect(f'{reverse("ask")}?sent') if form_submission else super().render_landing_page(request, *args, **kwargs)


class AskField(AbstractFormField):
    page = ParentalKey(AskPage, on_delete=models.CASCADE, related_name='form_fields')
    placeholder = models.CharField(max_length=255, blank=True, help_text='Shown in the field while it is empty.')

    panels = [*AbstractFormField.panels, FieldPanel('placeholder')]


class Question(AbstractFormSubmission):
    """What a reader sent with the form at /ask/, and the record that answers it. The reader's address stays here: nothing public reads this."""
    # Read from form_data once, when it is saved: editors can change the fields of the form afterwards.
    text = models.TextField(blank=True, editable=False)
    email = models.TextField(blank=True, editable=False)
    # Where it was copied from (setup_pattic), for one that an image from before migration 0015 received.
    # No foreign key: the database would then refuse that image to delete the submission.
    original_id = models.IntegerField('original', null=True, blank=True, unique=True, editable=False)
    item = models.OneToOneField(KnowledgeItem, null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name='reader_question', verbose_name='answer')
    closed = models.BooleanField(default=False, help_text='For a question that will not be published. Untick it to reopen the question.')

    class Meta(AbstractFormSubmission.Meta):
        abstract = False
        ordering = ['-submit_time']
        verbose_name = 'question'
        verbose_name_plural = 'questions'

    def __str__(self):
        return f'Question {self.pk}'  # Wagtail's history keeps this after the question is deleted, so none of the reader's words.

    def excerpt(self):
        return Truncator(' '.join(self.text.split())).chars(140) or str(self)
    excerpt.short_description = 'question'

    def save(self, *args, **kwargs):
        if self._state.adding:
            names = dict(AskField.objects.filter(page=self.page_id).order_by('-sort_order').values_list('field_type', 'clean_name'))  # The first of each type.
            # One sent before the form was changed can lack today's names. Then its address is what looks like one, and the rest is the question.
            values = [str(value) for value in self.form_data.values() if value]
            self.email = self.form_data.get(names.get('email')) or next((value for value in values if re.fullmatch(r'\S+@\S+', value)), '')
            self.text = self.form_data.get(names.get('multiline')) or '\n'.join(value for value in values if value != self.email)
        super().save(*args, **kwargs)


@receiver(post_delete, sender=Question)
def delete_original(sender, instance, **kwargs):
    """Otherwise the question and the address would stay where no screen shows them, and setup_pattic would copy them again."""
    FormSubmission.objects.filter(pk=instance.original_id).delete()
