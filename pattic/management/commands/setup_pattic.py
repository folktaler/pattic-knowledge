from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from wagtail.models import Workflow, WorkflowContentType

from pattic.models import KnowledgeItem, LawArea

LAW_AREAS = {'income-tax': 'Income Tax', 'fcra': 'FCRA', 'csr': 'CSR', 'gst': 'GST', 'epf-esi': 'EPF/ESI',
             'labour-codes': 'Labour Codes', 'dpdp': 'DPDP'}


class Command(BaseCommand):
    help = 'Give the editorial roles and review workflow the knowledge records, and seed law areas (idempotent). ' \
           'Run after setup_catalog.'

    @transaction.atomic
    def handle(self, **options):
        workflow = Workflow.objects.get(name='Editorial review')
        for model in (KnowledgeItem, LawArea):
            content_type = ContentType.objects.get_for_model(model)
            for group, actions in [('Editors', ['add', 'change', 'view']),
                                   ('Moderators', ['add', 'change', 'view', 'publish', 'lock', 'unlock', 'delete'])]:
                Group.objects.get(name=group).permissions.add(*Permission.objects.filter(
                    content_type=content_type, codename__in=[f'{a}_{model._meta.model_name}' for a in actions]))
            WorkflowContentType.objects.update_or_create(content_type=content_type, defaults={'workflow': workflow})
        for slug, name in LAW_AREAS.items():
            area, created = LawArea.objects.get_or_create(slug=slug, defaults={'name': name})
            if created:
                area.save_revision().publish()
