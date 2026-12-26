"""Knowledge records, using the same Wagtail publishing lifecycle as catalog.models."""
import re

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.text import slugify
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from wagtail.admin.panels import FieldPanel, FieldRowPanel, InlinePanel, MultiFieldPanel, ObjectList, TabbedInterface
from wagtail.models import Orderable
from wagtail.search import index

from catalog.editorial import comparable
from catalog.fields import ChoiceArrayField, LinesArrayField
from catalog.models import EditorialRecord, validate_slug

from . import choices as c

# Fields that automated filling may set, and that an editor's change therefore protects.
FIELDS_MANAGED = ('title', 'summary', 'body', 'law_area', 'sections_cited', 'status', 'answered_by', 'applies_to',
                  'portal', 'due_dates', 'source_url', 'published_at', 'asked_at', 'answered_at')


def managed_field_choices():
    return [(name, 'Due dates' if name == 'due_dates' else
             str(KnowledgeItem._meta.get_field(name).verbose_name).capitalize()) for name in FIELDS_MANAGED]


def value(item, name):
    if name == 'due_dates':
        return sorted((due.due_on, due.label) for due in item.due_dates.all())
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


class KnowledgeItem(EditorialRecord, index.Indexed, ClusterableModel):
    """One question, announcement, deadline, course or concept. Fields a kind does not use stay empty."""
    kind = models.CharField(max_length=16, choices=c.Kind.choices)
    title = models.CharField(max_length=500)
    slug = models.SlugField(max_length=200, unique=True, blank=True, validators=[validate_slug],
                            help_text='Generated from the title if empty.')
    summary = models.TextField(blank=True)
    body = models.TextField(blank=True, help_text='Markdown.')
    law_area = models.ForeignKey(LawArea, null=True, blank=True, on_delete=models.PROTECT, related_name='items')
    sections_cited = LinesArrayField(models.CharField(max_length=255), blank=True, default=list,
                                     verbose_name='sections of law cited', help_text='One per line.')
    status = models.CharField(max_length=16, choices=c.Status.choices, default=c.Status.NEEDS_REVIEW)
    last_verified_at = models.DateTimeField(null=True, blank=True)

    answered_by = models.CharField(max_length=255, blank=True, help_text='Name of the person who answered.')
    asked_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    applies_to = models.TextField(blank=True, help_text='Who has to file.')
    portal = models.CharField(max_length=500, blank=True, help_text='Website where the filing is made.')

    source = models.CharField(max_length=16, choices=c.Source.choices, blank=True)
    # Not unique: one source page can hold several questions or deadlines. The slug is the record's identity.
    source_id = models.CharField('source ID', max_length=100, blank=True, help_text='ID of the topic, page or post in the source.')
    source_url = models.URLField('source URL', max_length=1000, blank=True)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True, help_text='When the source published it.')

    protected_fields = ChoiceArrayField(
        models.CharField(max_length=64, choices=managed_field_choices), blank=True, default=list,
        help_text='Automated filling does not change these fields. Editing a field adds it here.')
    source_review_required = models.BooleanField(default=False, editable=False)

    edit_handler = TabbedInterface([
        ObjectList([
            FieldRowPanel([FieldPanel('kind'), FieldPanel('status')]),
            # The slug comes from the title, so drafts need one too.
            FieldPanel('title', required_on_save=True), FieldPanel('slug'), FieldPanel('summary'), FieldPanel('body'),
            FieldPanel('law_area'), FieldPanel('sections_cited'), FieldPanel('last_verified_at'),
        ], heading='Details'),
        ObjectList([
            FieldPanel('answered_by'), FieldRowPanel([FieldPanel('asked_at'), FieldPanel('answered_at')]),
        ], heading='Question and answer'),
        ObjectList([
            InlinePanel('due_dates', heading='Due dates', label='Due date'),
            FieldPanel('applies_to'), FieldPanel('portal'),
        ], heading='Deadline'),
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
        index.SearchField('body'), index.SearchField('sections_cited'),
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

    def with_content_json(self, content):
        # Only live records protect a law area; a revision can name one that has since been deleted.
        if content.get('law_area') and not LawArea.objects.filter(pk=content['law_area']).exists():
            content = {**content, 'law_area': None}
        return super().with_content_json(content)

    def save_revision(self, *args, automated=False, **kwargs):
        """Editors' changes become protected fields, as in catalog.models.Scheme.save_revision."""
        if not automated:
            current = type(self).objects.filter(pk=self.pk).select_related('live_revision').first() if self.pk else None
            previous = current.live_revision.as_object() if current and current.live_revision_id else None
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
        return super().save_revision(*args, **kwargs)


class DueDate(Orderable):
    item = ParentalKey(KnowledgeItem, on_delete=models.CASCADE, related_name='due_dates')
    due_on = models.DateField(db_index=True)
    label = models.CharField(max_length=255, blank=True, help_text='Period covered, eg: April to June 2026.')

    panels = [FieldPanel('due_on'), FieldPanel('label')]

    def __str__(self):
        return f'{self.due_on} {self.label}'.strip()
