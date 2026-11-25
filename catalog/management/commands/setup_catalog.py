from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.text import slugify
from wagtail.models import Collection, GroupApprovalTask, GroupCollectionPermission, Workflow, WorkflowContentType, WorkflowTask

from catalog.models import Category, Extraction, FetchedDocument, Job, Organization, Scheme, SourceResource, Suggestion

# OECD Fields of Research and Development (FORD), Frascati Manual 2015.
FORD = {
    'Natural sciences': [
        'Mathematics', 'Computer and information sciences', 'Physical sciences', 'Chemical sciences',
        'Earth and related environmental sciences', 'Biological sciences', 'Other natural sciences'],
    'Engineering and technology': [
        'Civil engineering', 'Electrical, electronic and information engineering', 'Mechanical engineering',
        'Chemical engineering', 'Materials engineering', 'Medical engineering', 'Environmental engineering',
        'Environmental biotechnology', 'Industrial biotechnology', 'Nanotechnology', 'Other engineering and technologies'],
    'Medical and health sciences': [
        'Basic medicine', 'Clinical medicine', 'Health sciences', 'Medical biotechnology', 'Other medical sciences'],
    'Agricultural and veterinary sciences': [
        'Agriculture, forestry and fisheries', 'Animal and dairy science', 'Veterinary science',
        'Agricultural biotechnology', 'Other agricultural sciences'],
    'Social sciences': [
        'Psychology and cognitive sciences', 'Economics and business', 'Education', 'Sociology', 'Law',
        'Political science', 'Social and economic geography', 'Media and communications', 'Other social sciences'],
    'Humanities and the arts': [
        'History and archaeology', 'Languages and literature', 'Philosophy, ethics and religion', 'Arts',
        'Other humanities'],
}


def slug(text):
    return slugify(text.replace('&', 'and'))


class Command(BaseCommand):
    help = 'Create editorial roles, the review workflow and seed categories (idempotent).'

    @transaction.atomic
    def handle(self, **options):
        self.setup_roles()
        self.setup_workflow()
        self.seed_categories()

    def setup_roles(self):
        # Wagtail's initial migrations create the Editors and Moderators groups.
        editors, _ = Group.objects.get_or_create(name='Editors')
        moderators, _ = Group.objects.get_or_create(name='Moderators')
        access = Permission.objects.get(content_type__app_label='wagtailadmin', codename='access_admin')

        def perms(model, *actions):
            return Permission.objects.filter(content_type=ContentType.objects.get_for_model(model),
                                             codename__in=[f'{a}_{model._meta.model_name}' for a in actions])

        editorial = (Scheme, Organization, Category)
        for group, moderator in [(editors, False), (moderators, True)]:
            actions = ['add', 'change', 'view'] + (['publish', 'lock', 'unlock', 'delete'] if moderator else [])
            group.permissions.add(access, *[p for m in editorial for p in perms(m, *actions)])
            if moderator:
                group.permissions.add(*perms(Job, 'retry'))
            group.permissions.add(*perms(SourceResource, 'view'), *perms(FetchedDocument, 'view'), *perms(Extraction, 'view'), *perms(Job, 'view'))
            group.permissions.add(*perms(Suggestion, *(['change', 'view', 'delete'] if moderator else ['view'])))
            root = Collection.get_first_root_node()
            for app, model in [('wagtaildocs', 'document'), ('wagtailimages', 'image')]:
                for action in ['add', 'choose'] + (['change', 'delete'] if moderator else []):
                    permission = Permission.objects.get(content_type__app_label=app, codename=f'{action}_{model}')
                    GroupCollectionPermission.objects.get_or_create(group=group, collection=root, permission=permission)

    def setup_workflow(self):
        moderators = Group.objects.get(name='Moderators')
        workflow, _ = Workflow.objects.get_or_create(name='Editorial review')
        task, created = GroupApprovalTask.objects.get_or_create(name='Moderator approval')
        if created:
            task.groups.set([moderators])
        WorkflowTask.objects.get_or_create(workflow=workflow, task=task, defaults={'sort_order': 0})
        for model in (Scheme, Organization):
            WorkflowContentType.objects.update_or_create(
                content_type=ContentType.objects.get_for_model(model), defaults={'workflow': workflow})

    def seed_categories(self):
        for field, subfields in FORD.items():
            parent, _ = Category.objects.get_or_create(slug=slug(field), defaults={'name': field})
            for name in subfields:
                Category.objects.get_or_create(slug=slug(name), defaults={'name': name, 'parent': parent})
