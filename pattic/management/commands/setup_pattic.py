from pathlib import Path

from django.conf import settings as django_settings
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from wagtail.contrib.forms.models import FormSubmission
from wagtail.models import Site, Workflow, WorkflowContentType

from catalog.models import InformationPage, PipelineSettings
from pattic.choices import KIND_PATHS
from pattic.ingest import known_contributor
from pattic.models import AskField, AskPage, Contributor, JobListing, KnowledgeItem, LawArea, Question, SearchText

# Slug: name, description. The description is printed on the law's page and tells the LLM step what belongs there.
LAW_AREAS = {
    'income-tax': ('Income Tax', ''), 'fcra': ('FCRA', ''), 'csr': ('CSR', ''), 'gst': ('GST', ''), 'epf-esi': ('EPF/ESI', ''),
    'labour-codes': ('Labour Codes', 'Includes professional tax.'), 'dpdp': ('DPDP', ''),
    'company-law-and-governance': ('Company law and governance', 'Section 8 companies, trusts and societies, board and governance, '
                                                                 'MCA filings, Social Stock Exchange.'),
    'posh-and-safeguarding': ('PoSH and safeguarding', ''),
    'accounting-and-reporting': ('Accounting and reporting', 'Fund accounting, financial reporting, budgets and grant management, audit.'),
    'donor-due-diligence-and-risk': ('Donor due diligence and risk', 'Donor due diligence, risks and controls.'),
}
# Slug: kind, name, other names, slug of the parent organisation.
CONTRIBUTORS = {
    'pattic': ('organisation', 'PATTIC', [], None),
    'pacta': ('organisation', 'Pacta', [], None),
    'saathi': ('organisation', 'Saathi', ['Saathi Development Services'], None),
    'ilss': ('organisation', 'ILSS', ['India Leaders for Social Sector'], None),
    'centre-for-advancement-of-philanthropy': ('organisation', 'Centre for Advancement of Philanthropy', ['CAP'], None),
    'dasra': ('organisation', 'Dasra', [], None),
    'sharad': ('person', 'Sharad', ['Sharad', 'Sharad Bhargava'], None),  # The first is the forum username.
    'ca-chhabil-gadia': ('person', 'CA Chhabil Gadia', ['Chhabil Gadia', 'CA_Chhabil_Gadia'], None),
    'noshir': ('person', 'Noshir', [], 'centre-for-advancement-of-philanthropy'),
}
SITE = {
    'site_name': 'PATTIC',
    'hero_title': 'Simplifying compliance for India’s non-profits',
    'hero_description': 'Answers from experts, filing deadlines, announcements, courses and plain-language explanations of the law, '
                        'in one place. Built from the PATTIC forum, library and newsletters.',
}
NAVIGATION = ['Q&A', 'Announcements', 'Deadlines', 'Courses', 'Concepts']  # In the order of KIND_PATHS.
LAUNCH_HOST = 'pattic.org'
# The owner's words. Migration 0015 gives them to a page that still has the earlier ones.
ASK = {
    'title': 'Ask a question', 'slug': 'ask',
    'intro': '<p>Questions submitted here may be published <u>anonymously</u> on this site, with an answer, so the wider community can learn from them.</p>',
    'thank_you': '<p>Thank you. Our team will review your question. Answers are published on this site. <a href="/answers/">Browse answered questions</a></p>',
}
ASK_FIELDS = [('Your question (Please provide relevant details)', 'multiline', 'Type here..'),
              ('Email (Only to reply to you, Will not be shared publicly)', 'email', 'name@example.com')]
API_PAGE = Path(__file__).resolve().parents[2] / 'api_mcp.md'


class Command(BaseCommand):
    help = 'Give the editorial roles and review workflow the knowledge records, and seed law areas, contributors, the ' \
           'website settings, the API & MCP page and the Ask a question form. Copies the questions that an image from before migration 0015 ' \
           'received (idempotent). ' \
           'Run after setup_catalog.'

    @transaction.atomic
    def handle(self, **options):
        workflow = Workflow.objects.get(name='Editorial review')
        for model in (KnowledgeItem, LawArea, Contributor, JobListing):
            content_type = ContentType.objects.get_for_model(model)
            for group, actions in [('Editors', ['add', 'change', 'view']),
                                   ('Moderators', ['add', 'change', 'view', 'publish', 'lock', 'unlock', 'delete'])]:
                Group.objects.get(name=group).permissions.add(*Permission.objects.filter(
                    content_type=content_type, codename__in=[f'{a}_{model._meta.model_name}' for a in actions
                                                             if (a, model) != ('add', JobListing)]))  # The feed adds jobs.
            WorkflowContentType.objects.update_or_create(content_type=content_type, defaults={'workflow': workflow})
        # Readers add the questions. Only those who may publish delete one.
        for group, actions in [('Editors', ['change', 'view']), ('Moderators', ['change', 'view', 'delete'])]:
            Group.objects.get(name=group).permissions.add(*Permission.objects.filter(
                content_type=ContentType.objects.get_for_model(Question), codename__in=[f'{action}_question' for action in actions]))
        # It has no drafts and shows at once, so only those who may publish change it.
        Group.objects.get(name='Moderators').permissions.add(*Permission.objects.filter(content_type=ContentType.objects.get_for_model(SearchText)))
        for slug, (name, description) in LAW_AREAS.items():
            area, created = LawArea.objects.get_or_create(slug=slug, defaults={'name': name})
            describe = description and area.live and not area.description and not area.revisions.exclude(user=None).exists()
            if describe:
                area.description = description
            if created or describe:
                area.save_revision().publish()
        for slug, (kind, name, aliases, parent) in CONTRIBUTORS.items():
            contributor = Contributor.objects.filter(slug=slug).first() or next(
                filter(None, map(known_contributor, [name, *aliases])), None) or Contributor(slug=slug)
            # One that ingestion added before this command ran, and nobody has edited, gets the seeded details.
            if contributor.pk and (contributor.live or not contributor.needs_review or
                                   contributor.revisions.exclude(user=None).exists()):
                continue
            contributor.slug, contributor.kind, contributor.name, contributor.needs_review = slug, kind, name, False
            contributor.aliases = list(dict.fromkeys([*aliases, *contributor.aliases]))
            contributor.parent = Contributor.objects.filter(slug=parent).first()
            contributor.save()
            contributor.save_revision().publish()
        self.setup_site()
        self.copy_questions()

    def copy_questions(self):
        """The originals stay, for the earlier image. One is deleted with its question (models.delete_original)."""
        copied = Question.objects.exclude(original_id=None).values('original_id')
        for sent in FormSubmission.objects.filter(page__in=AskPage.objects.values('pk')).exclude(pk__in=copied).order_by('pk'):
            question = Question.objects.create(page_id=sent.page_id, form_data=sent.form_data, original_id=sent.pk)
            Question.objects.filter(pk=question.pk).update(submit_time=sent.submit_time)  # create sets it to now.

    def setup_site(self):
        """Only what is still empty: editors change these in the admin."""
        settings = PipelineSettings.load()
        for name, text in SITE.items():
            setattr(settings, name, getattr(settings, name) or text)
        if not settings.navigation:
            settings.navigation = [('link', {'label': label, 'url': f'/{path}/'})
                                   for label, path in zip(NAVIGATION, KIND_PATHS.values())]
        settings.save()
        site = Site.objects.get(is_default_site=True)
        if host := django_settings.PATTIC_PUBLIC_HOST:
            site.hostname, site.port = host, 443
            site.save()
        elif site.hostname == LAUNCH_HOST:  # Taken back from there: as Wagtail made it.
            site.hostname, site.port = 'localhost', 80
            site.save()
        root = site.root_page
        if not root.get_children().filter(slug='api-mcp').exists():
            root.add_child(instance=InformationPage(title='API & MCP', slug='api-mcp', body=API_PAGE.read_text()))
        if not AskPage.objects.exists():
            page = AskPage(**ASK)
            page.form_fields = [AskField(sort_order=order, label=label, field_type=kind, placeholder=placeholder)
                                for order, (label, kind, placeholder) in enumerate(ASK_FIELDS)]
            root.add_child(instance=page)
