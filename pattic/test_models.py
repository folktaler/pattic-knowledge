from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import NoReverseMatch, reverse

from .ingest import contributor, known_contributor
from .models import Contributor, Credit, DueDate, JobListing, KnowledgeItem, LawArea

EMPTY = {'TOTAL_FORMS': 0, 'INITIAL_FORMS': 0, 'MIN_NUM_FORMS': 0, 'MAX_NUM_FORMS': 1000}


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


    def test_generated_slugs_are_valid(self):
        for title, slug in [('Form_10B due', 'form-10b-due'), ('_a_-_b_', 'a-b'), ('x' * 199 + ' yz', 'x' * 199)]:
            with self.subTest(title=title):
                item = KnowledgeItem(kind='qa', title=title)
                item.full_clean()
                self.assertEqual(item.slug, slug)
                item.full_clean()  # The slug's own validator now sees it.

    def test_an_editors_draft_keeps_its_protection_when_it_is_saved_again(self):
        user = get_user_model().objects.create_user('editor')
        for _ in range(2):  # Autosave posts the form's own, older list of protected fields.
            self.item.summary, self.item.protected_fields = 'Edited summary', []
            self.item.save_revision(user=user)
            self.assertEqual(self.item.get_latest_revision_as_object().protected_fields, ['summary'])

    def test_revision_crediting_a_deleted_contributor_still_opens(self):
        kept, gone = [Contributor.objects.create(kind='person', name=name, slug=name) for name in ('kept', 'gone')]
        self.item.credits = [Credit(contributor=gone), Credit(contributor=kept)]
        self.item.save_revision()
        gone.delete()
        self.assertEqual([credit.contributor for credit in self.item.get_latest_revision_as_object().credits.all()], [kept])

    def test_revision_naming_a_deleted_law_area_still_opens(self):
        area = LawArea.objects.create(name='Old', slug='old')
        self.item.law_area = area
        self.item.save_revision()
        area.delete()
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        self.assertEqual(self.client.get(reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[self.item.pk])).status_code, 200)
        draft = self.item.get_latest_revision_as_object()
        self.assertEqual((draft.law_area, draft.title), (None, 'FC-4 annual return'))


class AdminTests(TestCase):
    def test_the_admin_is_named_pattic(self):
        self.assertNotContains(self.client.get(reverse('wagtailadmin_login')), 'India')
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        home = self.client.get(reverse('wagtailadmin_home'))
        self.assertRegex(home.content.decode(), r'<h1[^>]*>\s*PATTIC\s*</h1>')
        self.assertNotContains(home, 'India Science Grants')

    def test_lists_can_be_searched_with_every_filter_and_order(self):
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        area = LawArea.objects.create(name='FCRA', slug='fcra')
        Contributor.objects.create(kind='person', name='FCRA person', slug='person')
        JobListing.objects.create(source_id='1', title='FCRA accountant', area='accounts', source_url='https://jobs.example.org/1')
        KnowledgeItem.objects.create(kind='qa', title='FCRA renewal', slug='fcra-renewal', source='forum', law_area=area)
        orders = lambda *names: [{'ordering': prefix + name} for name in names for prefix in ('', '-')]
        columns = self.client.get(reverse('wagtailsnippets_pattic_knowledgeitem:list')).context['table'].columns.values()
        self.assertEqual({column.sort_key for column in columns if column.sort_key},
                         {'title', 'kind', 'status', 'source', 'source_review_required', '_updated_at'})
        for model, queries in [
                ('knowledgeitem', [{}, {'kind': 'qa'}, {'status': 'needs_review'}, {'law_area': area.pk}, {'source': 'forum'},
                                   {'source_review_required': 'false'}, {'live': 'true'}, {'has_unpublished_changes': 'false'},
                                   *orders('title', 'kind', 'status', 'source', 'source_review_required', '_updated_at')]),
                ('contributor', [{}, {'kind': 'person'}, {'needs_review': 'false'}, {'live': 'true'},
                                 *orders('name', 'kind', 'needs_review', '_updated_at')]),
                ('joblisting', [{}, {'area': 'accounts'}, {'live': 'true'}, *orders('title', 'area', 'closes_at', '_updated_at')]),
                ('lawarea', [{}, *orders('name', 'slug')])]:
            for query in queries:
                with self.subTest(model=model, query=query):
                    response = self.client.get(reverse(f'wagtailsnippets_pattic_{model}:list'), {'q': 'FCRA', **query})
                    self.assertEqual(len(response.context['object_list']), 1)

    def test_add_and_edit_pages_open(self):
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        person = Contributor.objects.create(kind='person', name='Asha', slug='asha')
        job = JobListing.objects.create(source_id='1', title='Accountant', area='accounts', skills=['Tally'], source_url='https://jobs.example.org/1')
        item = KnowledgeItem(kind='qa', title='Renewal', slug='renewal', review_note='A note for the editor')
        item.credits = [Credit(contributor=person)]
        item.save()
        for record, shown in [(person, 'Asha'), (job, 'Tally'), (item, 'A note for the editor')]:
            url = f'wagtailsnippets_pattic_{record._meta.model_name}'
            page = self.client.get(reverse(f'{url}:edit', args=[record.pk]))
            self.assertContains(page, shown)
            self.assertEqual('For search engines' in page.content.decode(), record is item)
            if record is not job:
                self.assertEqual(self.client.get(reverse(f'{url}:add')).status_code, 200)

    def test_jobs_cannot_be_added_or_copied_by_hand(self):
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        add = reverse('wagtailsnippets_pattic_joblisting:add')
        self.client.post(add, {'area': 'audit'})
        self.assertFalse(JobListing.objects.exists())
        self.assertRedirects(self.client.get(add), reverse('wagtailadmin_home'))
        self.assertNotContains(self.client.get(reverse('wagtailsnippets_pattic_joblisting:list')), add)
        with self.assertRaises(NoReverseMatch):
            reverse('wagtailsnippets_pattic_joblisting:copy', args=[1])

    def test_the_review_list_is_a_filter_and_placing_a_record_takes_it_off(self):
        user = get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused')
        self.client.force_login(user)
        item = KnowledgeItem(title='Welcome', slug='welcome', live=False)
        item.save()
        item.save_revision(automated=True, clean=False)
        url = reverse('wagtailsnippets_pattic_knowledgeitem:list')
        listed = lambda **query: [row.pk for row in self.client.get(url, query).context['object_list']]
        self.assertEqual((listed(kind='none'), listed(kind='none', q='Welcome'), listed(kind='qa')), ([item.pk], [item.pk], []))
        rows = {f'{rows}-{name}': value for rows in ('due_dates', 'credits') for name, value in EMPTY.items()}
        edit = reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[item.pk])
        data = {'title': 'Welcome', 'slug': 'welcome', 'status': 'needs_review', **rows}
        self.client.post(edit, {**data, 'kind': '', 'action-publish': '1'})
        self.assertFalse(KnowledgeItem.objects.get().live)
        self.client.post(edit, {**data, 'kind': 'qa'})
        self.assertEqual((listed(kind='none'), listed(kind='qa')), ([], [item.pk]))
        draft = KnowledgeItem.objects.get()
        self.assertFalse(draft.live)
        self.assertEqual(draft.get_latest_revision_as_object().protected_fields, ['kind'])

    def test_drafts_need_a_title(self):
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        dates = {f'{rows}-{name}': value for rows in ('due_dates', 'credits') for name, value in EMPTY.items()}
        for model, missing in [('knowledgeitem', 'title'), ('lawarea', 'slug')]:
            response = self.client.post(reverse(f'wagtailsnippets_pattic_{model}:add'),
                                        {'kind': 'qa', 'status': 'needs_review', 'name': 'Area', **dates})
            self.assertIn(missing, response.context['form'].errors)
        self.assertFalse(KnowledgeItem.objects.exists() or LawArea.objects.exists())

    def test_editor_can_publish_a_deadline_and_find_it(self):
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        area = LawArea.objects.create(name='FCRA', slug='fcra')
        dates = {**EMPTY, 'TOTAL_FORMS': 1, '0-due_on': '2026-12-31', '0-label': 'FY 2025-26', '0-ORDER': 1}
        people = [Contributor.objects.create(kind='person', name=name, slug=name) for name in ('b', 'a')]
        credits = {**EMPTY, 'TOTAL_FORMS': 2, **{f'{n}-{key}': value for n, each in enumerate(people)
                                                for key, value in [('contributor', each.pk), ('ORDER', n + 1)]}}
        self.client.post(reverse('wagtailsnippets_pattic_knowledgeitem:add'), {
            'kind': 'deadline', 'status': 'current', 'title': 'FC-4', 'law_area': area.pk,
            'sections_cited': 'Section 18\nRule 17', 'action-publish': '1',
            **{f'due_dates-{name}': value for name, value in dates.items()},
            **{f'credits-{name}': value for name, value in credits.items()}})
        item = KnowledgeItem.objects.get()
        self.assertTrue(item.live)
        self.assertEqual((item.slug, item.sections_cited), ('fc-4', ['Section 18', 'Rule 17']))
        self.assertEqual([str(due) for due in item.due_dates.all()], ['2026-12-31 FY 2025-26'])
        self.assertEqual([str(credit) for credit in item.credits.all()], ['b', 'a'])
        self.assertContains(self.client.get(reverse('wagtailsnippets_pattic_knowledgeitem:list'), {'kind': 'deadline'}), 'FC-4')


class SetupTests(TestCase):
    def test_editorial_roles_and_workflow_cover_the_new_records(self):
        call_command('setup_catalog')
        for _ in range(2):
            call_command('setup_pattic')
        self.assertEqual(LawArea.objects.filter(live=True).count(), 11)
        self.assertIn('Social Stock Exchange', LawArea.objects.get(slug='company-law-and-governance').description)
        self.assertEqual(Contributor.objects.filter(live=True, needs_review=False).count(), 9)
        self.assertEqual(Contributor.objects.get(slug='noshir').parent.name, 'Centre for Advancement of Philanthropy')
        self.assertEqual(KnowledgeItem.get_default_workflow().name, 'Editorial review')
        permissions = lambda group: set(Group.objects.get(name=group).permissions.filter(
            content_type__app_label='pattic', content_type__model='knowledgeitem').values_list('codename', flat=True))
        self.assertFalse(Permission.objects.filter(codename='add_joblisting', group__isnull=False).exists())
        self.assertNotIn('publish_knowledgeitem', permissions('Editors'))
        self.assertIn('publish_knowledgeitem', permissions('Moderators'))

    def test_a_law_area_is_described_unless_an_editor_has_changed_it(self):
        call_command('setup_catalog')
        seeded, edited = [LawArea.objects.create(name=slug, slug=slug) for slug in ('labour-codes', 'accounting-and-reporting')]
        edited.save_revision(user=get_user_model().objects.create_user('editor'))
        call_command('setup_pattic')
        for area, description in [(seeded, 'Includes professional tax.'), (edited, '')]:
            area.refresh_from_db()
            self.assertEqual((area.description, area.get_latest_revision_as_object().description), (description, description))

    def test_a_law_area_that_was_taken_down_stays_down(self):
        call_command('setup_catalog')
        area = LawArea.objects.create(name='Labour Codes', slug='labour-codes')
        area.save_revision().publish()
        area.unpublish()
        call_command('setup_pattic')
        area.refresh_from_db()
        self.assertFalse(area.live)

    def test_contributors_that_ingestion_added_first_get_the_seeded_details(self):
        call_command('setup_catalog')
        first = contributor('India Leaders for Social Sector', 'person')
        ilss, noshir = contributor('ILSS', 'organisation'), contributor('Noshir', 'person', 'noshir_d')
        checked = contributor('Dasra', 'organisation')
        checked.description = 'Checked by an editor'
        checked.save_revision(user=get_user_model().objects.create_user('editor'))
        call_command('setup_pattic')
        for known in (ilss, noshir, checked):
            known.refresh_from_db()
        self.assertEqual((ilss.live, ilss.needs_review, ilss.aliases), (True, False, ['India Leaders for Social Sector']))
        self.assertEqual((noshir.live, noshir.aliases, noshir.parent.slug), (True, ['noshir_d'], 'centre-for-advancement-of-philanthropy'))
        self.assertEqual((checked.live, checked.needs_review), (False, True))
        self.assertEqual(known_contributor('India Leaders for Social Sector'), first)

    def test_a_seeded_contributor_is_found_by_its_other_names(self):
        call_command('setup_catalog')
        added = contributor('India Leaders for Social Sector', 'person')
        call_command('setup_pattic')
        added.refresh_from_db()
        self.assertEqual((added.name, added.slug, added.kind, added.live), ('ILSS', 'ilss', 'organisation', True))
        self.assertEqual(Contributor.objects.count(), 9)
