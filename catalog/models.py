from django import forms
from django.contrib.postgres.indexes import GinIndex
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.text import slugify
from modelcluster.fields import ParentalKey, ParentalManyToManyField
from modelcluster.models import ClusterableModel
from wagtail.admin.forms import WagtailAdminModelForm
from wagtail.admin.panels import FieldPanel, FieldRowPanel, HelpPanel, InlinePanel, MultiFieldPanel, ObjectList, TabbedInterface
from wagtail import blocks
from wagtail.contrib.settings.models import BaseGenericSetting, register_setting
from wagtail.fields import StreamField
from wagtail.models import DraftStateMixin, LockableMixin, Orderable, Page, RevisionMixin, WorkflowMixin
from wagtail.search import index

from . import choices as c, cron
from .countries import COUNTRIES
from .fields import ChoiceArrayField, EncryptedField, LinesArrayField
from .llm import DEFAULT_PROMPT, PROVIDERS
from .maintenance import MaintenancePanel

validate_slug = RegexValidator(r'^[a-z0-9]+(?:-[a-z0-9]+)*\Z',
                               'Use lowercase Latin letters, digits and single hyphens, eg: anrf-arg-2026.')

COUNTRY_WIDGET = forms.SelectMultiple(attrs={'size': 8})


def country_array(**kwargs):
    return ChoiceArrayField(models.CharField(max_length=2, choices=COUNTRIES), widget=COUNTRY_WIDGET,
                            blank=True, default=list, **kwargs)


@register_setting
class ExchangeRates(BaseGenericSetting):
    rates = models.JSONField(default=dict, blank=True, help_text='INR per currency unit.')
    rate_date = models.DateField(null=True, blank=True)
    fetched_at = models.DateTimeField(null=True, blank=True)

    panels = [FieldPanel('fetched_at', read_only=True), FieldPanel('rates', read_only=True)]

    class Meta:
        verbose_name = 'Exchange rates'


class InformationPage(Page):
    body = models.TextField(blank=True, help_text='Markdown.')
    content_panels = Page.content_panels + [FieldPanel('body')]
    template = 'web/information_page.html'
    subpage_types = []


class EditorialRecord(WorkflowMixin, DraftStateMixin, LockableMixin, RevisionMixin, models.Model):
    """Standard Wagtail publishing lifecycle: drafts, revisions, locking and the review workflow."""
    class Meta:
        abstract = True


class Organization(EditorialRecord, index.Indexed):
    name = models.CharField(max_length=255)
    aliases = LinesArrayField(models.CharField(max_length=255), blank=True, default=list,
                              help_text='Other names, one per line (former names, acronyms). Used to match scraped text.')
    slug = models.SlugField(max_length=100, unique=True, validators=[validate_slug])
    type = models.CharField(max_length=32, choices=c.OrganizationType.choices)
    country = models.CharField(max_length=2, choices=COUNTRIES, blank=True,
                               help_text='Leave empty for intergovernmental bodies.')
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children',
                               help_text='Parent body, eg: DST for ANRF.')
    url = models.URLField(max_length=500, blank=True)
    description = models.TextField(blank=True, help_text='Markdown.')
    logo = models.ForeignKey('wagtailimages.Image', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    icon = models.ForeignKey('wagtailimages.Image', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                             help_text='Small square mark shown next to the name.')

    panels = [
        MultiFieldPanel([
            FieldPanel('name'), FieldPanel('aliases'), FieldPanel('slug'),
            FieldRowPanel([FieldPanel('type'), FieldPanel('country')]), FieldPanel('parent'),
        ], heading='Organization'),
        MultiFieldPanel([FieldPanel('url'), FieldPanel('description'),
                         FieldRowPanel([FieldPanel('logo'), FieldPanel('icon')])], heading='Profile'),
    ]
    search_fields = [index.SearchField('name'), index.SearchField('aliases'), index.AutocompleteField('name')]

    class Meta:
        ordering = ['name']
        indexes = [GinIndex(fields=['aliases'], name='organization_aliases_gin')]

    def __str__(self):
        return self.name

    def clean(self):
        if self.parent_id and self.parent_id == self.pk:
            raise ValidationError({'parent': 'An organization cannot be its own parent.'})


class Category(models.Model):
    """Field of science. Two levels, seeded from OECD Fields of Science (FORD)."""
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=100, unique=True, validators=[validate_slug])
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children')

    panels = [FieldPanel('name'), FieldPanel('slug'), FieldPanel('parent')]

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'categories'

    def __str__(self):
        return f'{self.parent.name} › {self.name}' if self.parent_id else self.name

    def clean(self):
        if self.parent_id and (self.parent_id == self.pk or self.parent.parent_id):
            raise ValidationError({'parent': 'Choose a top-level category; categories have two levels.'})


def editorial_field_choices():
    from .editorial import FIELDS_MANAGED
    return [(name, str(Scheme._meta.get_field(name).verbose_name).capitalize()) for name in FIELDS_MANAGED]


class ReviewTab(ObjectList):
    """Tab whose heading counts the protected fields where the source disagrees."""
    class BoundPanel(ObjectList.BoundPanel):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            if count := len(getattr(self.form, 'differences', [])) + bool(getattr(self.form, 'held', None)):
                self.heading = f'{self.heading} ({count})'


class SchemeAdminForm(WagtailAdminModelForm):
    source_extraction_id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    held_extraction_id = forms.IntegerField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.source, self.differences = self.instance.source_differences()
        self.initial['source_extraction_id'] = self.source.pk if self.source else None
        self.held = self.instance.pending_evidence.first() if self.instance.pk else None
        self.initial['held_extraction_id'] = self.held.pk if self.held else None
        if self.source or self.held:
            self.fields['slug'].disabled = True
            self.fields['slug'].help_text = 'Source identity; cannot be changed for an imported scheme.'

    def clean(self):
        data = super().clean()
        from .editorial import FUNDING, protect
        from .pipeline import to_model
        protected = set(data.get('protected_fields', []))
        if self.data.get('action-publish') and data.get('held_extraction_id') != (self.held.pk if self.held else None):
            raise ValidationError('New held evidence is available. Reload this page before publishing.')
        if protected & FUNDING and not FUNDING <= protected:
            self.add_error('protected_fields', 'Manage amount, currency, period and application fee together; select or clear all five.')
        # "Accept changes" is a publish button carrying the per-field current/source choices.
        if self.data.get('action-publish') == 'accept':
            if not self.source or data.get('source_extraction_id') != self.source.pk:
                raise ValidationError('New source changes are available. Reload this page before reviewing them.')
            accepted = {name for name, *_ in self.differences if self.data.get(f'source-{name}') == 'source'}
            if accepted & FUNDING:
                accepted |= FUNDING & self.source.output.keys()
            for name in accepted:
                data[name] = to_model(name, self.source.output[name])
                protected.add(name)
            self.instance.source_review_required = False
        data['protected_fields'] = protect(protected)
        return data


class Scheme(EditorialRecord, index.Indexed, ClusterableModel):
    """One announcement of a funding opportunity. A scheme that recurs gets a new row per round, linked by `previous`."""
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name='schemes')
    previous = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='next_rounds',
                                 help_text='The previous round of this scheme, if any.')
    name = models.CharField(max_length=500)
    slug = models.SlugField(max_length=200, unique=True, blank=True, validators=[validate_slug],
                            help_text='Include the year or cycle, eg: anrf-arg-2026. Generated from the name if empty.')
    categories = ParentalManyToManyField(Category, blank=True, related_name='schemes')

    excerpt = models.TextField(blank=True, help_text='2–3 line plain-language summary.')
    description = models.TextField(blank=True, help_text='Markdown.')
    eligibility_description = models.TextField(
        blank=True, help_text='Markdown. Authoritative eligibility wording; structured fields are for filtering only.')
    application_instructions = models.TextField(blank=True, help_text='Markdown checklist with specific steps, requirements and direct links.')
    official_url = models.URLField(max_length=1000, blank=True, help_text="The institution's page for this scheme or call.")
    source_url = models.URLField(max_length=1000, blank=True, help_text='Where we discovered it.')
    application_url = models.URLField(max_length=1000, blank=True)

    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True, help_text='Empty when no deadline is stated.')

    grant_type = models.CharField(max_length=32, choices=c.GrantType.choices)
    applicant_type = models.CharField(max_length=16, choices=c.ApplicantType.choices, blank=True)
    career_stages = ChoiceArrayField(models.CharField(max_length=32, choices=c.CareerStage.choices),
                                     blank=True, default=list)
    min_qualification = models.PositiveSmallIntegerField(choices=c.Qualification.choices, null=True, blank=True)
    age_min = models.PositiveSmallIntegerField(null=True, blank=True)
    age_max = models.PositiveSmallIntegerField(null=True, blank=True,
                                               help_text='Relaxations go in the eligibility description.')
    max_years_since_phd = models.PositiveSmallIntegerField(null=True, blank=True)
    employment_requirement = models.CharField(max_length=32, choices=c.EmploymentRequirement.choices, blank=True)
    restricted_to = ChoiceArrayField(models.CharField(max_length=32, choices=c.RestrictedTo.choices),
                                     blank=True, default=list,
                                     help_text='Only if the scheme is exclusively for these groups.')
    host_institution_types = ChoiceArrayField(models.CharField(max_length=32, choices=c.HostInstitutionType.choices),
                                              blank=True, default=list)

    applicant_rule = models.CharField(max_length=8, choices=c.CountryRule.choices, default=c.CountryRule.ANY,
                                      help_text="Applicant's nationality and/or where they are based.")
    applicant_countries = country_array()
    work_rule = models.CharField(max_length=8, choices=c.CountryRule.choices, default=c.CountryRule.ANY,
                                 help_text='Where the funded work happens.')
    work_countries = country_array()

    amount_min = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True,
                                     help_text='Lowest value of a single award, as stated by the institution.')
    amount_max = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True,
                                     help_text='Highest value of a single award ("up to"). Not the total call budget.')
    currency = models.CharField(max_length=3, choices=c.Currency.choices, blank=True)
    amount_period = models.CharField(max_length=16, choices=c.AmountPeriod.choices, blank=True,
                                     help_text='What the amounts cover, as stated. Eg: a fellowship stipend per month.')
    covered_costs = ChoiceArrayField(models.CharField(max_length=16, choices=c.CoveredCost.choices),
                                     blank=True, default=list, help_text='What the award pays for.')
    application_fee = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                          help_text='What an applicant pays to apply, in the currency above.')
    duration_months = models.PositiveSmallIntegerField(null=True, blank=True)

    application_mode = models.CharField(max_length=16, choices=c.ApplicationMode.choices, blank=True)
    requires_endorsement = models.BooleanField(null=True, blank=True,
                                               help_text='Eg: forwarded by the head of institution.')
    last_verified_at = models.DateTimeField(null=True, blank=True)
    protected_fields = ChoiceArrayField(models.CharField(max_length=64, choices=editorial_field_choices),
        blank=True, default=list, verbose_name='Protected fields',
        help_text='These fields will be protected from automated filling and will only be changed via manual edits. '
                  'Amount, currency, period and application fee are protected together.')
    source_review_required = models.BooleanField(default=False, editable=False,
        help_text='Source text changed since the previous extraction. Protected fields may need review.')

    base_form_class = SchemeAdminForm

    edit_handler = TabbedInterface([
        ObjectList([
            MultiFieldPanel([
                FieldPanel('name'), FieldPanel('slug'),
                FieldRowPanel([FieldPanel('organization'), FieldPanel('previous')]),
            ], heading='Scheme'),
            MultiFieldPanel([
                FieldRowPanel([FieldPanel('grant_type'), FieldPanel('applicant_type')]),
                FieldRowPanel([FieldPanel('starts_at'), FieldPanel('ends_at')]),
            ], heading='Type and dates'),
            MultiFieldPanel([FieldPanel('excerpt'), FieldPanel('description')], heading='Summary'),
            MultiFieldPanel([
                FieldPanel('categories', widget=forms.CheckboxSelectMultiple),
            ], heading='Fields'),
        ], heading='Details'),
        ObjectList([
            FieldPanel('eligibility_description'),
            MultiFieldPanel([
                FieldPanel('career_stages'),
                FieldRowPanel([FieldPanel('min_qualification'), FieldPanel('employment_requirement')]),
                FieldRowPanel([FieldPanel('age_min'), FieldPanel('age_max'), FieldPanel('max_years_since_phd')]),
                FieldPanel('restricted_to'),
            ], heading='Applicant profile'),
            FieldPanel('host_institution_types'),
            MultiFieldPanel([FieldPanel('applicant_rule'), FieldPanel('applicant_countries')], heading='Applicant countries'),
            MultiFieldPanel([FieldPanel('work_rule'), FieldPanel('work_countries')], heading='Work location'),
        ], heading='Eligibility'),
        ObjectList([
            MultiFieldPanel([
                FieldRowPanel([FieldPanel('amount_min'), FieldPanel('amount_max')]),
                FieldRowPanel([FieldPanel('currency'), FieldPanel('amount_period')]),
                FieldRowPanel([FieldPanel('application_fee'), FieldPanel('duration_months')]),
            ], heading='Award amount'),
            FieldPanel('covered_costs'),
        ], heading='Funding'),
        ObjectList([
            MultiFieldPanel([
                FieldRowPanel([FieldPanel('application_mode'), FieldPanel('requires_endorsement')]),
                FieldPanel('application_instructions'),
            ], heading='How to apply'),
            MultiFieldPanel([
                FieldPanel('application_url'), FieldPanel('official_url'), FieldPanel('source_url'),
                FieldPanel('last_verified_at'),
            ], heading='Links'),
            InlinePanel('documents', heading='Official documents', label='Document'),
        ], heading='Application'),
        ReviewTab([
            HelpPanel(template='catalog/held_evidence.html'),
            MultiFieldPanel([
                HelpPanel(template='catalog/source_proposals.html'),
            ], heading='Source changes'),
            FieldPanel('protected_fields'),
        ], heading='Manual review'),
    ])
    search_fields = [
        index.SearchField('name'), index.AutocompleteField('name'), index.SearchField('excerpt'),
        index.SearchField('description'), index.SearchField('eligibility_description'),
        index.RelatedFields('organization', [index.SearchField('name'), index.SearchField('aliases')]),
        index.FilterField('organization'), index.FilterField('grant_type'), index.FilterField('ends_at'),
    ]

    class Meta:
        ordering = ['-ends_at']
        indexes = [
            models.Index(fields=['ends_at'], name='scheme_ends_at'),
            models.Index(fields=['grant_type', 'ends_at'], name='scheme_type_ends_at'),
            *[GinIndex(fields=[f], name=name) for f, name in [
                ('career_stages', 'scheme_career_stages_gin'), ('restricted_to', 'scheme_restricted_to_gin'),
                ('host_institution_types', 'scheme_host_types_gin'),
                ('applicant_countries', 'scheme_applicant_ctry_gin'), ('work_countries', 'scheme_work_ctry_gin')]],
        ]

    def __str__(self):
        return self.name

    @property
    def latest_extraction(self):
        return self.extractions.filter(status=c.ExtractionStatus.APPLIED).first() if self.pk else None

    @property
    def pending_evidence(self):
        from .review import pending_extractions
        return pending_extractions().filter(scheme=self)

    @property
    def held_evidence(self):
        record = self.pending_evidence.first() if self.pk else None
        if not record:
            return None
        return {'extraction': record, 'rejections': [
            {'field': name, 'reason': value.get('reason', ''), 'quote': value.get('quote', ''),
             'value': record.raw_output.get(name)}
            for name, value in record.evidence.items()
            if isinstance(value, dict) and value.get('status') == 'rejected']}

    def source_differences(self):
        """Latest extraction and the protected fields where it disagrees with this scheme."""
        from .editorial import proposed_value, value
        source = self.latest_extraction
        if not source:
            return None, []
        return source, [(name, label, current, proposed) for name, label in editorial_field_choices()
                        if name in self.protected_fields and name in source.output
                        for current, proposed in [(value(self, name), proposed_value(self, name, source.output[name]))]
                        if current != proposed]

    @property
    def source_proposals(self):
        source, differences = self.source_differences()
        if not source:
            return 'No source extraction yet.'
        from django.urls import reverse
        show = lambda v: ', '.join(map(str, v)) if isinstance(v, list) else '—' if v in (None, '') else v
        radio = '<td><label><input type="radio" name="source-{}" value="%s"%s> <pre>{}</pre></label></td>'
        rows = format_html_join('', '<tr><th>{}</th>' + radio % ('current', ' checked') + radio % ('source', '') + '</tr>',
                                ((label, name, show(current), name, show(proposed))
                                 for name, label, current, proposed in differences))
        table = format_html('<table class="listing"><thead><tr><th>Field</th><th>Current</th><th>New</th></tr></thead>'
                            '<tbody>{}</tbody></table>', rows) if differences else \
            'The source agrees with all protected fields.'
        button = mark_safe('<p><button type="submit" name="action-publish" value="accept" class="button">Accept changes</button></p>') \
            if differences or self.source_review_required else ''
        return format_html('<p><a href="{}">Inspect source extraction #{}</a></p>{}{}',
                           reverse('wagtailsnippets_catalog_extraction:inspect', args=[source.pk]), source.pk, table, button)

    def save_revision(self, *args, automated=False, **kwargs):
        from .editorial import FIELDS_MANAGED, protect, value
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
            self.protected_fields = protect(set(self.protected_fields) | (edited - resumed))
        if not self.protected_fields:
            self.source_review_required = False
        return super().save_revision(*args, **kwargs)

    def with_content_json(self, content):
        obj = super().with_content_json(content)
        # Revisions saved before field ownership existed (including pending drafts).
        if 'protected_fields' not in content:
            obj.source_review_required = self.source_review_required
            from .editorial import FIELDS_MANAGED, protect, value
            obj.protected_fields = protect(set(self.protected_fields) | {
                name for name in FIELDS_MANAGED if value(obj, name) != value(self, name)})
        return obj

    @property
    def availability(self):
        """upcoming / open / closed, computed from the dates (never stored)."""
        now = timezone.now()
        if self.starts_at and now < self.starts_at:
            return 'upcoming'
        if self.ends_at and now > self.ends_at:
            return 'closed'
        return 'open'

    @staticmethod
    def availability_q(value, now=None):
        """Queryset equivalent of `availability`."""
        now = now or timezone.now()
        if value == 'upcoming':
            return models.Q(starts_at__gt=now)
        started = models.Q(starts_at__isnull=True) | models.Q(starts_at__lte=now)
        if value == 'closed':
            return started & models.Q(ends_at__lt=now)
        if value == 'current':
            return models.Q(starts_at__gt=now) | models.Q(ends_at__isnull=True) | models.Q(ends_at__gte=now)
        return started & (models.Q(ends_at__isnull=True) | models.Q(ends_at__gte=now))

    def clean(self):
        super().clean()
        errors = {}
        if self.starts_at and self.ends_at and self.starts_at > self.ends_at:
            errors['ends_at'] = 'The deadline is before the opening date.'
        if self.age_min is not None and self.age_max is not None and self.age_min > self.age_max:
            errors['age_max'] = 'Maximum age is below the minimum.'
        if self.amount_min is not None and self.amount_max is not None and self.amount_min > self.amount_max:
            errors['amount_max'] = 'Maximum amount is below the minimum.'
        has_amount = self.amount_min is not None or self.amount_max is not None
        if not self.currency and (has_amount or self.application_fee is not None):
            errors['currency'] = 'Required when an amount or fee is given.'
        if has_amount and not self.amount_period:
            errors['amount_period'] = 'Required when an amount is given.'
        for rule, countries in [('applicant_rule', 'applicant_countries'), ('work_rule', 'work_countries')]:
            if getattr(self, rule) == c.CountryRule.ANY and getattr(self, countries):
                errors[countries] = 'Leave empty when the rule is "Any country".'
            elif getattr(self, rule) != c.CountryRule.ANY and not getattr(self, countries):
                errors[countries] = 'Choose the countries this rule applies to.'
        if self.pk and self.latest_extraction and self.slug != type(self).objects.get(pk=self.pk).slug:
            errors['slug'] = 'The source identity of an imported scheme cannot be changed.'
        if self.pk and self.previous_id == self.pk:
            errors['previous'] = 'A scheme cannot be its own previous round.'
        if errors:
            raise ValidationError(errors)
        if not self.slug and self.organization_id and self.name:
            year = (self.starts_at or self.ends_at or timezone.now()).year
            self.slug = slugify(f'{self.organization.slug} {self.name} {year}')[:200].strip('-')


class SchemeDocument(Orderable):
    scheme = ParentalKey(Scheme, on_delete=models.CASCADE, related_name='documents')
    document = models.ForeignKey('wagtaildocs.Document', on_delete=models.CASCADE, related_name='+')
    label = models.CharField(max_length=255, help_text='Eg: Call notice, Guidelines, Proposal format.')

    panels = [FieldPanel('document'), FieldPanel('label')]


# Pipeline (admin only).

def adapter_choices():
    from .adapters import ADAPTERS
    return [(key, adapter.organization['name']) for key, adapter in ADAPTERS.items()]


class SecretsForm(WagtailAdminModelForm):
    """Saved SECRETS are never sent to the browser; an empty input keeps them."""
    SECRETS = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for secret in self.SECRETS:
            if secret in self.fields and getattr(self.instance, secret):
                self.fields[secret].widget.attrs['placeholder'] = '•••••••• (saved)'

    def clean(self):
        data = super().clean()
        for secret in self.SECRETS:
            if secret in self.fields:
                data[secret] = data.get(secret) or getattr(self.instance, secret)
        return data


class PipelineSettingsForm(SecretsForm):
    for key, name in adapter_choices():
        locals()[f'{key}_enabled'] = forms.BooleanField(required=False, label='Enabled')
        locals()[f'{key}_prompt'] = forms.CharField(
            required=False, label='LLM prompt', widget=forms.Textarea(attrs={'rows': 5}),
            help_text='Optional. Appended to the default prompt unless overridden below.')
        locals()[f'{key}_override'] = forms.BooleanField(required=False, label='Override default prompt?')
    del key, name

    SECRETS = ('llm_secret', 'turnstile_secret_key')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'llm_concurrency' in self.fields:
            self.fields['llm_concurrency'].help_text = (
                'Maximum extraction/categorization tasks across all concurrent sources in one worker (1–32). '
                'Lower this if the provider reports rate limits. Changes apply as new jobs start.')
        for key, _ in adapter_choices():
            config = self.instance.adapter_prompts.get(key, {})
            self.initial[f'{key}_enabled'] = key in self.instance.adapters
            self.initial[f'{key}_prompt'] = config.get('prompt', '')
            self.initial[f'{key}_override'] = config.get('override', False)

    def save(self, commit=True):
        self.instance.adapters = [key for key, _ in adapter_choices() if self.cleaned_data[f'{key}_enabled']]
        self.instance.adapter_prompts = {
            **self.instance.adapter_prompts,
            **{key: {'prompt': self.cleaned_data[f'{key}_prompt'],
                     'override': self.cleaned_data[f'{key}_override']} for key, _ in adapter_choices()},
        }
        return super().save(commit=commit)


@register_setting(icon='cogs')
class PipelineSettings(BaseGenericSetting):
    adapters = ChoiceArrayField(models.CharField(max_length=50, choices=adapter_choices), blank=True, default=list,
                                help_text='Sources that `manage.py scrape` runs. Enabling one adds its organization '
                                          'if it is missing.')
    llm_provider = models.CharField('LLM provider', max_length=20, choices=PROVIDERS, default='openai')
    llm_secret = EncryptedField('LLM API key', blank=True, help_text="The provider's API key. Leave empty to keep the saved key.")
    model = models.CharField(max_length=100, default='gpt-6-luna',
                             help_text="The provider's model ID, eg: gpt-6-luna (OpenAI), claude-haiku-5-5 (Anthropic), gemini-3.8-flash (Gemini).")
    llm_concurrency = models.PositiveSmallIntegerField(
        'Concurrent LLM calls', default=6, validators=[MinValueValidator(1), MaxValueValidator(32)],
        help_text='Maximum concurrent extraction/categorization calls per running adapter (1–32). '
                  'Start with 6 for Gemini; lower this if your account hits rate limits. '
                  'Organizations run sequentially. Changes apply to the next job.')
    extraction_prompt = models.TextField(default=DEFAULT_PROMPT,
                                         help_text="Sent with each call's document text. Editing it re-extracts "
                                                   "every call on the next run.")

    adapter_prompts = models.JSONField(default=dict, blank=True)

    turnstile_site_key = models.CharField(max_length=100, blank=True,
                                          help_text='Cloudflare Turnstile site key. The "Suggest correction" form '
                                                    'stays hidden until both keys are set.')
    turnstile_secret_key = EncryptedField(blank=True, help_text='Cloudflare Turnstile secret key. Leave empty to keep the saved key.')
    notification_emails = LinesArrayField(models.EmailField(), blank=True, default=list,
                                          verbose_name='Admin notification addresses',
                                          help_text='One per line. Notified of every new reader suggestion.')

    site_name = models.CharField(max_length=100, blank=True)
    hero_title = models.CharField(max_length=200, blank=True)
    hero_description = models.TextField(blank=True)
    navigation = StreamField([('link', blocks.StructBlock([
        ('label', blocks.CharBlock()),
        ('url', blocks.CharBlock(label='URL', help_text='eg: /grants/')),
    ], icon='link'))], blank=True)

    base_form_class = PipelineSettingsForm
    edit_handler = TabbedInterface([
        ObjectList([MultiFieldPanel([FieldPanel('turnstile_site_key'), FieldPanel('turnstile_secret_key')],
                                    heading='Spam protection'),
                    FieldPanel('notification_emails')], heading='General'),
        ObjectList([FieldPanel('site_name'), FieldPanel('hero_title'), FieldPanel('hero_description'),
                    FieldPanel('navigation')], heading='Website'),
        ObjectList([FieldPanel('llm_provider'), FieldPanel('llm_secret'), FieldPanel('model'), FieldPanel('llm_concurrency'),
                    FieldPanel('extraction_prompt', heading='Default prompt')], heading='LLM'),
        ObjectList([
            MultiFieldPanel([FieldPanel(f'{key}_enabled'), FieldPanel(f'{key}_prompt'),
                             FieldPanel(f'{key}_override')], heading=name)
            for key, name in adapter_choices()
        ], heading='Adapters'),
        ObjectList([MaintenancePanel(template='catalog/maintenance.html')],
                   heading='Maintenance'),
    ])

    class Meta:
        verbose_name = 'system'

    @property
    def turnstile_enabled(self):
        return bool(self.turnstile_site_key and self.turnstile_secret_key)

    def prompt_for(self, adapter):
        config = self.adapter_prompts.get(adapter, {})
        prompt = config.get('prompt', '')
        if config.get('override', False):
            return prompt
        return self.extraction_prompt + ('\n\n' + prompt if prompt else '')

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from .pipeline import ensure_organization
        for key in self.adapters:
            ensure_organization(key)


class JobServerPanel(HelpPanel):
    class BoundPanel(HelpPanel.BoundPanel):
        def get_context_data(self, parent_context=None):
            from django.middleware.csrf import get_token
            context = super().get_context_data(parent_context)
            context['csrf_token'] = get_token(self.request)
            context['runs'] = WorkerRun.objects.all()[:10]
            return context


class JobServerSettingsForm(SecretsForm):
    SECRETS = ('do_token',)


@register_setting(icon='desktop')
class JobServerSettings(BaseGenericSetting):
    """A temporary DigitalOcean droplet that runs queued jobs; `manage.py jobserver` manages its lifecycle."""
    enabled = models.BooleanField(default=False, help_text='Run queued jobs on a temporary droplet. Turning this '
                                                           'off drains and destroys a running one.')
    do_token = EncryptedField('DigitalOcean API token', blank=True,
                              help_text='Scoped to droplets and tags. Leave empty to keep the saved token.')
    region = models.CharField(max_length=20, default='blr1', help_text='Same region as this server.')
    size = models.CharField(max_length=50, default='c-8', help_text='Droplet size slug, eg: c-8, c-16.')
    vpc_uuid = models.CharField('VPC UUID', max_length=36, blank=True, help_text="This server's VPC.")
    ssh_key = models.CharField('SSH key', max_length=100, blank=True,
                               help_text='Optional fingerprint or ID of a DigitalOcean SSH key, for debugging.')
    db_host = models.CharField('Database host', max_length=100,
                               help_text="This server's private IP, where Postgres is published (POSTGRES_PUBLISH).")
    repository = models.URLField(max_length=500, default='https://gitea.samagata.org/mosaic/india-grants.git',
                                 help_text="Cloned with .env's GITEA_HTTPS_TOKEN at this server's commit.")
    concurrency = models.PositiveSmallIntegerField(default=8, validators=[MinValueValidator(1), MaxValueValidator(16)],
                                                   help_text='Concurrent sources on the droplet (1–16).')
    max_hours = models.PositiveSmallIntegerField('Maximum hours', default=6, validators=[MinValueValidator(1)],
                                                 help_text='The droplet is destroyed after this, finished or not.')
    schedule = models.CharField(max_length=100, blank=True, validators=[cron.validate],
                                help_text='Cron expression in site time for queuing every enabled adapter, '
                                          'eg: 0 2 * * 1 (Mondays 02:00). Empty for manual runs only.')
    schedule_checked_at = models.DateTimeField(null=True, editable=False)

    base_form_class = JobServerSettingsForm
    edit_handler = TabbedInterface([
        ObjectList([JobServerPanel(template='catalog/jobserver.html')], heading='Status'),
        ObjectList([FieldPanel('enabled'), FieldPanel('do_token'), FieldPanel('region'), FieldPanel('size'),
                    FieldPanel('vpc_uuid'), FieldPanel('ssh_key'), FieldPanel('db_host'), FieldPanel('repository'),
                    FieldPanel('concurrency'), FieldPanel('max_hours'), FieldPanel('schedule')], heading='Settings'),
    ])

    class Meta:
        verbose_name = 'job server'

    def clean(self):
        if self.enabled and not self.do_token:
            raise ValidationError({'do_token': 'Required to enable the job server.'})


class WorkerRun(models.Model):
    """One job server droplet, from creation to confirmed destruction."""
    status = models.CharField(max_length=16, choices=c.WorkerStatus.choices, default=c.WorkerStatus.STARTING)
    failed = models.BooleanField(default=False)
    revision = models.CharField(max_length=40, help_text='Commit the droplet runs.')
    ip = models.GenericIPAddressField('IP', null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    log = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def name(self):
        """Droplet name, which ties a droplet to its run even if its creation was never recorded."""
        return f'grants-worker-{self.pk}'

    def write(self, message):
        self.log += f'{timezone.localtime():%Y-%m-%d %H:%M:%S} {message}\n'
        type(self).objects.filter(pk=self.pk).update(log=self.log)
        print(f'{self.name}: {message}', flush=True)

    def advance(self, status, message, failed=False):
        """Move on only from the status last read, so the controller and the worker never overwrite each other."""
        fields = {'status': status, 'failed': self.failed or failed}
        if status == c.WorkerStatus.DONE:
            fields['finished_at'] = timezone.now()
        if not type(self).objects.filter(pk=self.pk, status=self.status).update(**fields):
            return False
        for key, value in fields.items():
            setattr(self, key, value)
        self.write(message)
        return True


class Job(models.Model):
    """One run of an adapter by `manage.py scrape`."""
    adapter = models.CharField(max_length=50, choices=adapter_choices)
    llm_only = models.BooleanField('LLM only', default=False,
                                   help_text='Re-extract from cached sources without remote fetching.')
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='jobs')
    status = models.CharField(max_length=16, choices=c.JobStatus.choices, default=c.JobStatus.RUNNING)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    found = models.PositiveIntegerField(default=0, help_text='Calls listed by the source.')
    created = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    log = models.TextField(blank=True)
    health = models.JSONField(default=dict, blank=True, help_text='Structured stage outcomes and source measurements.')
    available_at = models.DateTimeField(default=timezone.now, help_text='Earliest time a queued job may run.')
    auto_attempt = models.PositiveSmallIntegerField(default=0, help_text='Bounded automatic recovery attempt.')
    retry_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='retries')

    class Meta:
        ordering = ['-started_at']
        permissions = [('retry_job', 'Can retry and cancel scraping jobs')]

    def __str__(self):
        return f'{self.get_adapter_display()} {timezone.localtime(self.started_at):%Y-%m-%d %H:%M}'

    def write(self, message):
        """Appends to the log and echoes to stdout (cron)."""
        line = f'{timezone.localtime():%H:%M:%S} {message}'
        self.log += line + '\n'
        if self.pk:
            type(self).objects.filter(pk=self.pk).update(log=self.log)
        print(line, flush=True)

class SourceResource(models.Model):
    """Latest successful response per request; shared by discovery and document parsing."""
    key = models.CharField(max_length=64, primary_key=True)
    url = models.URLField(max_length=2000)
    final_url = models.URLField(max_length=2000)
    body = models.BinaryField(editable=False)
    sha256 = models.CharField(max_length=64)
    headers = models.JSONField(default=dict)
    rendered = models.BooleanField(default=False)
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-checked_at']

    def __str__(self):
        return self.url


class FetchedDocument(models.Model):
    job = models.ForeignKey('Job', null=True, blank=True, on_delete=models.SET_NULL, related_name='documents',
                            help_text='The run that last fetched this content.')
    url = models.URLField(max_length=2000)
    final_url = models.URLField(max_length=2000, blank=True)
    content_type = models.CharField(max_length=255, blank=True)
    parser_version = models.CharField(max_length=24, blank=True, default='')
    body_sha256 = models.CharField(max_length=64, blank=True, default='')
    sha256 = models.CharField(max_length=64)
    etag = models.CharField(max_length=255, blank=True)
    last_modified = models.CharField(max_length=255, blank=True)
    fetched_at = models.DateTimeField(default=timezone.now)
    storage_key = models.CharField(max_length=1000, blank=True, help_text='Raw file in object storage.')
    text = models.TextField(blank=True)
    ocr_used = models.BooleanField(default=False)
    language = models.CharField(max_length=16, blank=True)

    class Meta:
        ordering = ['-fetched_at']
        constraints = [models.UniqueConstraint(fields=['url', 'sha256'], name='fetcheddocument_url_sha256')]

    def __str__(self):
        return self.url


class LLMRequest(models.Model):
    """Durable results and usage, independent of downstream verification/publication."""
    fingerprint = models.CharField(max_length=64, db_index=True)
    output = models.JSONField(null=True)
    usage = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']


class Extraction(models.Model):
    """One LLM run over a call page and its linked documents. Immutable once written."""
    documents = models.ManyToManyField(FetchedDocument, related_name='extractions')
    scheme = models.ForeignKey(Scheme, null=True, blank=True, on_delete=models.SET_NULL, related_name='extractions')
    doc_kind = models.CharField(max_length=16, choices=c.DocKind.choices)
    model = models.CharField(max_length=100)
    prompt_version = models.CharField(max_length=32)
    output = models.JSONField(default=dict, help_text='Fields in the Scheme schema.')
    evidence = models.JSONField(default=dict, help_text='Per-field evidence, source, check status and reason.')
    raw_output = models.JSONField(default=dict, blank=True, help_text='Original extraction before evidence checks.')
    confidence = models.FloatField(null=True, blank=True)
    # LLM token usage; null when the extraction was reused or rechecked without an LLM request.
    input_tokens = models.PositiveIntegerField(null=True, blank=True, help_text='Uncached input tokens.')
    cache_read_tokens = models.PositiveIntegerField(null=True, blank=True)
    cache_write_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=c.ExtractionStatus.choices, default=c.ExtractionStatus.PENDING)
    applied_revision = models.ForeignKey('wagtailcore.Revision', null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'created_at'], name='extraction_status_created')]

    def __str__(self):
        return f'{self.get_doc_kind_display()}: {self.output.get("name") or self.pk}'


class Suggestion(models.Model):
    """Public 'suggest a scheme' and 'report an error' submissions. Never auto-published."""
    kind = models.CharField(max_length=16, choices=c.SuggestionKind.choices)
    scheme = models.ForeignKey(Scheme, null=True, blank=True, on_delete=models.SET_NULL, related_name='suggestions')
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='suggestions')
    url = models.URLField(max_length=1000, blank=True)
    message = models.TextField()
    submitter_email = models.EmailField(blank=True, help_text='Optional; stored only with the submitter\'s consent.')
    status = models.CharField(max_length=16, choices=c.SuggestionStatus.choices, default=c.SuggestionStatus.NEW)
    created_at = models.DateTimeField(auto_now_add=True)

    panels = [FieldPanel('status')]

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_kind_display()} #{self.pk}'
