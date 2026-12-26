from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from .models import DueDate, KnowledgeItem, LawArea


class KnowledgeItemTests(TestCase):
    def setUp(self):
        self.item = KnowledgeItem(kind='deadline', title='FC-4 annual return', summary='Source summary')
        self.item.due_dates = [DueDate(due_on=date(2026, 12, 31), label='FY 2025-26')]
        self.item.full_clean()
        self.item.save()
        self.item.save_revision(automated=True).publish()
        self.item.refresh_from_db()

    def test_automated_filling_protects_nothing_and_editing_protects_what_changed(self):
        self.assertEqual(self.item.protected_fields, [])
        self.item.summary = 'Edited summary'
        self.item.due_dates = [DueDate(due_on=date(2027, 1, 31), label='FY 2025-26')]
        self.item.save_revision().publish()
        self.item.refresh_from_db()
        self.assertEqual(self.item.protected_fields, ['due_dates', 'summary'])
        self.assertEqual([due.due_on for due in self.item.due_dates.all()], [date(2027, 1, 31)])

    def test_protection_can_be_removed_and_survives_an_old_revision(self):
        original = self.item.latest_revision
        self.item.summary = 'Edited summary'
        self.item.save_revision().publish()
        restored = original.as_object()
        restored.save_revision(previous_revision=original).publish()
        self.item.refresh_from_db()
        self.assertEqual((self.item.summary, self.item.protected_fields), ('Source summary', ['summary']))
        self.item.protected_fields = []
        self.item.source_review_required = True
        self.item.save_revision().publish()
        self.item.refresh_from_db()
        self.assertEqual((self.item.protected_fields, self.item.source_review_required), ([], False))

    def test_drafts_do_not_change_the_published_record(self):
        self.item.title = 'Draft title'
        self.item.save_revision()
        self.assertEqual(KnowledgeItem.objects.get().title, 'FC-4 annual return')
        self.assertTrue(KnowledgeItem.objects.get().has_unpublished_changes)

    def test_slug_comes_from_the_title(self):
        self.assertEqual(self.item.slug, 'fc-4-annual-return')
        with self.assertRaises(ValidationError) as raised:
            KnowledgeItem(kind='qa', title='विदेशी अंशदान').full_clean()
        self.assertIn('slug', raised.exception.message_dict)


class AdminTests(TestCase):
    def test_editor_can_publish_a_deadline_and_find_it(self):
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        area = LawArea.objects.create(name='FCRA', slug='fcra')
        dates = {'TOTAL_FORMS': 1, 'INITIAL_FORMS': 0, 'MIN_NUM_FORMS': 0, 'MAX_NUM_FORMS': 1000,
                 '0-due_on': '2026-12-31', '0-label': 'FY 2025-26', '0-ORDER': 1}
        self.client.post(reverse('wagtailsnippets_pattic_knowledgeitem:add'), {
            'kind': 'deadline', 'status': 'current', 'title': 'FC-4', 'law_area': area.pk,
            'sections_cited': 'Section 18\nRule 17', 'action-publish': '1',
            **{f'due_dates-{name}': value for name, value in dates.items()}})
        item = KnowledgeItem.objects.get()
        self.assertTrue(item.live)
        self.assertEqual((item.slug, item.sections_cited), ('fc-4', ['Section 18', 'Rule 17']))
        self.assertEqual([str(due) for due in item.due_dates.all()], ['2026-12-31 FY 2025-26'])
        self.assertContains(self.client.get(reverse('wagtailsnippets_pattic_knowledgeitem:list'), {'kind': 'deadline'}), 'FC-4')


class SetupTests(TestCase):
    def test_editorial_roles_and_workflow_cover_the_new_records(self):
        call_command('setup_catalog')
        for _ in range(2):
            call_command('setup_pattic')
        self.assertEqual(LawArea.objects.filter(live=True).count(), 7)
        self.assertEqual(KnowledgeItem.get_default_workflow().name, 'Editorial review')
        permissions = lambda group: set(Group.objects.get(name=group).permissions.filter(
            content_type__app_label='pattic', content_type__model='knowledgeitem').values_list('codename', flat=True))
        self.assertNotIn('publish_knowledgeitem', permissions('Editors'))
        self.assertIn('publish_knowledgeitem', permissions('Moderators'))
