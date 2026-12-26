from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from wagtail.models import Workflow, WorkflowContentType

from pattic.ingest import known_contributor
from pattic.models import Contributor, JobListing, KnowledgeItem, LawArea

LAW_AREAS = {'income-tax': 'Income Tax', 'fcra': 'FCRA', 'csr': 'CSR', 'gst': 'GST', 'epf-esi': 'EPF/ESI',
             'labour-codes': 'Labour Codes', 'dpdp': 'DPDP'}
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


class Command(BaseCommand):
    help = 'Give the editorial roles and review workflow the knowledge records, and seed law areas and contributors (idempotent). ' \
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
        for slug, name in LAW_AREAS.items():
            area, created = LawArea.objects.get_or_create(slug=slug, defaults={'name': name})
            if created:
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
