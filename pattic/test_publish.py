from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import override_settings

from . import extract, public
from .management.commands.publish_drafts import EDITOR
from .models import Contributor, JobListing, KnowledgeItem, PublishRun
from .test_ingest import NOW, IngestTestCase, draft


@override_settings(PATTIC_TYPST_KEY='', CACHES={
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'pattic-publish'}})
class PublishDraftsTests(IngestTestCase):
    """Drafts as ingest_source leaves them, published and put back."""
    COMPLETE = {'posts': [2], 'short_answer': 'Apply under section 16.'}

    def drafted(self, source_id='7', text='Apply under section 16, says Ravi.', **answer):
        self.answers[extract.EXTRACT] = draft(**{**self.COMPLETE, **answer})
        # Its own title, or the stored answer to an earlier topic would be used again.
        self.run_items(self.topic(source_id=source_id, title=f'How to renew, {source_id}?', text=text))
        return KnowledgeItem.objects.get(source_id=source_id)

    def publish(self, *args):
        out = StringIO()
        call_command('publish_drafts', *args, stdout=out)
        return out.getvalue()

    def state(self):
        fields = ('pk', 'live', 'live_revision', 'latest_revision', 'has_unpublished_changes', 'first_published_at', 'last_published_at',
                  'title', 'status', 'summary', 'body', 'source_review_required')
        return [list(KnowledgeItem.objects.order_by('pk').values_list(*fields, 'credits__contributor')),
                list(Contributor.objects.order_by('pk').values_list(*fields[:7], 'needs_review'))]

    def public_page(self, source_id='7', **answer):
        """A public page with a later draft on top."""
        self.drafted(source_id, title='First title?')
        self.publish('--apply')
        self.drafted(source_id, title='Second title?', text='Apply under section 16, says Ravi, again.', **answer)

    def test_without_apply_it_counts_and_changes_nothing(self):
        self.drafted()
        before = self.state()
        out = self.publish()
        self.assertIn('New pages: 1\n  Q&A: 1\n', out)
        self.assertIn('Contributors: 1\n  Person: 1\n', out)
        self.assertIn('Nothing was changed', out)
        self.assertEqual((self.state(), PublishRun.objects.count()), (before, 0))

    def test_a_complete_draft_goes_public_as_current_and_comes_off_again(self):
        self.drafted()
        before = self.state()
        cache.set('page', 'kept')
        self.assertIn('--undo', self.publish('--apply'))
        item, person = KnowledgeItem.objects.get(), Contributor.objects.get()
        self.assertEqual((item.live, item.status, item.has_unpublished_changes, item.protected_fields), (True, 'current', False, []))
        self.assertEqual((person.live, person.needs_review, cache.get('page')), (True, False, None))
        self.assertContains(self.client.get(item.get_absolute_url()), 'Ravi')
        self.publish('--undo', str(PublishRun.objects.get().pk))
        self.assertEqual(self.state(), before)
        self.assertEqual(self.client.get(item.get_absolute_url()).status_code, 404)
        self.assertIn('New pages: 1\n', self.publish())  # And could be published again.
        with self.assertRaisesMessage(CommandError, 'was undone on'):
            self.publish('--undo', str(PublishRun.objects.get().pk))

    def test_a_public_page_takes_its_draft_and_goes_back(self):
        self.public_page(sections=[{'section': 'Section 99', 'quote': 'none'}])  # With a note, which holds back only a new page.
        before = self.state()
        self.assertIn('take their waiting draft: 1\n', self.publish('--apply'))
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.title, item.status, item.live), ('Second title?', 'current', True))
        self.assertTrue(item.review_note)
        self.publish('--undo', str(PublishRun.objects.last().pk))
        self.assertEqual(self.state(), before)
        self.assertEqual(KnowledgeItem.objects.get().title, 'First title?')

    def test_what_is_held_back(self):
        self.drafted('note', sections=[{'section': 'Section 99', 'quote': 'none'}])
        self.drafted('summary', summary='')
        self.drafted('answer', short_answer='')
        self.drafted('waiting', posts=[])
        self.answers[extract.CLASSIFY] = {'kind': 'none', 'reason': 'Unclear.'}
        self.drafted('kind', text='Apply under section 16, says Ravi, or not.')
        self.answers[extract.CLASSIFY] = {'kind': 'qa', 'reason': 'It asks.'}
        KnowledgeItem.objects.filter(pk=self.drafted('changed').pk).update(source_review_required=True)
        self.drafted('edited').get_latest_revision_as_object().save_revision(user=get_user_model().objects.create_user('editor'))
        KnowledgeItem.objects.filter(pk=self.drafted('locked').pk).update(locked=True)
        gone = self.drafted('gone')
        gone.get_latest_revision().publish()
        KnowledgeItem.objects.get(pk=gone.pk).unpublish()
        out = self.publish('--apply')
        self.assertIn('New pages: 0\n', out)
        self.assertIn('Held back: 9\n', out)
        for reason in ['an editor is working on it: 2', 'has a note: 1', 'no summary: 1', 'Q&A without a short answer: 1', 'awaiting an answer: 1',
                       'no kind: 1', 'a change in the source to check: 1', 'was taken off the site: 1']:
            self.assertIn(f'  {reason}\n', out)
        self.assertFalse(public.items().exists())

    def test_a_named_record_goes_with_its_note_or_without_a_summary(self):
        self.drafted('note', sections=[{'section': 'Section 99', 'quote': 'none'}])
        self.drafted('other', sections=[{'section': 'Section 99', 'quote': 'none'}])
        self.drafted('summary', summary='')
        self.drafted('answer', short_answer='')
        before = self.state()
        out = self.publish('--include', 'note', 'summary')
        self.assertIn('New pages: 2\n', out)
        self.assertEqual(self.publish('--include', 'note', '--include', 'summary'), out)
        self.assertIn('Included: note, ', out)
        self.assertIn('Held back: 2\n', out)
        for name, reason in [('answer', 'answer: Q&A without a short answer'), ('unknown', 'unknown: no draft with this source ID')]:
            with self.assertRaisesMessage(CommandError, reason):
                self.publish('--apply', '--include', 'note', name)
        with self.assertRaisesMessage(CommandError, 'no use with --undo'):
            self.publish('--undo', '1', '--include', 'note')
        self.assertEqual(self.state(), before)
        self.publish('--apply', '--include', 'note', 'summary')
        self.assertEqual(set(public.items().values_list('source_id', flat=True)), {'note', 'summary'})
        self.publish('--undo', str(PublishRun.objects.get().pk))
        self.assertEqual(self.state(), before)

    def test_what_an_editor_has_not_published_waits_when_the_source_changes(self):
        self.drafted(title='First title?')
        self.publish('--apply')
        editor = get_user_model().objects.create_user('editor')
        item = KnowledgeItem.objects.get().get_latest_revision_as_object()
        item.summary = 'Half a sent'
        item.save_revision(user=editor)
        self.drafted(title='Second title?', text='Apply under section 16, says Ravi, again.')
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.latest_revision.user_id, item.get_latest_revision_as_object().summary), (None, 'Half a sent'))
        self.assertIn(EDITOR, self.publish('--apply'))
        self.assertEqual(KnowledgeItem.objects.get().title, 'First title?')
        item.get_latest_revision_as_object().save_revision(user=editor).publish()  # The editor is done.
        self.drafted(title='Third title?', text='Apply under section 16, says Ravi, once more.')
        self.publish('--apply')
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.title, item.summary), ('Third title?', 'Half a sent'))

    def drafted_jobs(self, *numbers, **values):
        self.answers[extract.RELEVANCE] = {'area': 'accounts', 'quote': 'Keep the books'}
        self.run_items(*[self.job(pk, title=f'Accountant {pk}', **values) for pk in numbers])

    def shown_jobs(self):
        page = self.client.get('/jobs/').content.decode()
        return [job.source_id for job in JobListing.objects.order_by('source_id') if job.title in page]

    def test_an_open_job_goes_public_and_follows_the_feed_and_comes_off_again(self):
        self.drafted_jobs('1', '2')
        self.assertIn('Jobs: 2\n  Accounts: 2\n', self.publish())
        self.assertEqual(self.shown_jobs(), [])
        self.publish('--apply')
        self.assertEqual(self.shown_jobs(), ['1', '2'])
        self.assertIn('Jobs: 0\n', self.publish('--apply'))
        self.run_items(self.job('1', title='Senior accountant', updated_at=NOW + timedelta(days=1)))
        self.assertIn('Jobs: 1\n', self.publish('--apply'))
        self.assertContains(self.client.get('/jobs/'), 'Senior accountant')
        first, second = PublishRun.objects.order_by('pk')
        self.publish('--undo', str(second.pk))
        self.assertContains(self.client.get('/jobs/'), 'Accountant 1')
        self.publish('--undo', str(first.pk))
        self.assertEqual(self.shown_jobs(), [])
        self.assertEqual(JobListing.objects.filter(live=False, has_unpublished_changes=True, first_published_at=None).count(), 2)

    def test_a_job_that_was_taken_off_or_deleted_or_is_over_stays_away(self):
        self.drafted_jobs('1', '2', '3', '4', '5')
        self.publish('--apply')
        jobs = {job.source_id: job for job in JobListing.objects.all()}
        jobs['1'].unpublish()
        jobs['2'].delete()
        now = datetime.now(timezone.utc)
        self.run_items(*[self.job(pk, title='Changed', updated_at=NOW + timedelta(days=1), closes_at=now - timedelta(days=1) if pk == '3' else None)
                         for pk in '123'])
        self.drafted_jobs('6', '7')
        JobListing.objects.filter(source_id='6').update(closes_at=now - timedelta(days=1))
        JobListing.objects.filter(source_id='7').update(left_feed_at=now)
        out = self.publish('--apply')
        self.assertIn('Jobs: 0\n', out)
        self.assertIn('was taken off the site: 1\n', out)
        self.assertEqual(self.shown_jobs(), ['4', '5'])
        self.assertFalse(JobListing.objects.filter(source_id='2').exists())

    def test_a_job_that_an_editor_is_working_on_waits(self):
        self.drafted_jobs('1', '2', '3')
        editor = get_user_model().objects.create_user('editor')
        JobListing.objects.filter(source_id='1').update(locked=True)
        for pk in '23':
            job = JobListing.objects.get(source_id=pk)
            job.area = 'finance'
            job.save_revision(user=editor)
        self.run_items(self.job('3', title='Accountant 3, changed', updated_at=NOW + timedelta(days=1)))  # A draft on top of the editor's.
        self.assertIn(f'{EDITOR}: 3\n', self.publish('--apply'))
        self.assertEqual(self.shown_jobs(), [])

    def test_a_job_without_its_draft_comes_off_again(self):
        self.drafted_jobs('1')
        before = JobListing.objects.get().latest_revision
        self.publish('--apply')
        before.delete()
        self.publish('--undo', str(PublishRun.objects.get().pk))
        self.assertEqual(self.shown_jobs(), [])

    def test_a_public_page_does_not_lose_its_answer(self):
        for source_id, lost in [('summary', {'summary': ''}), ('answer', {'short_answer': ''}), ('waiting', {'posts': []})]:
            with self.subTest(lost=lost):
                self.public_page(source_id, **lost)
                self.assertIn('take their waiting draft: 0\n', self.publish('--apply'))
                self.assertEqual(KnowledgeItem.objects.get(source_id=source_id).title, 'First title?')

    def test_an_undo_leaves_what_happened_since(self):
        item, other = self.drafted('1'), self.drafted('2')
        self.publish('--apply')
        editor = get_user_model().objects.create_user('editor')
        # One is published again by an editor; the other gets a new draft from its source.
        changed = KnowledgeItem.objects.get(pk=item.pk).get_latest_revision_as_object()
        changed.title = 'By an editor?'
        changed.save_revision(user=editor).publish()
        self.drafted('2', title='Newer?', text='Apply under section 16, says Ravi, again.')
        out = self.publish('--undo', str(PublishRun.objects.get().pk))
        self.assertIn('Left alone, because it was published again, taken off or deleted since: 1\n', out)
        self.assertEqual(list(public.items().values_list('title', flat=True)), ['By an editor?'])
        self.assertEqual(self.latest(pk=other.pk).title, 'Newer?')

    def test_an_undo_keeps_a_change_in_the_source_to_check(self):
        self.public_page()
        self.publish('--apply')
        KnowledgeItem.objects.update(source_review_required=True)
        self.publish('--undo', str(PublishRun.objects.last().pk))
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.title, item.source_review_required), ('First title?', True))

    def test_a_contributor_that_an_editor_is_working_on_waits(self):
        self.drafted()
        person = Contributor.objects.get()
        draft = person.get_latest_revision_as_object()
        draft.description = 'Half a sent'
        draft.save_revision(user=get_user_model().objects.create_user('editor'))
        out = self.publish('--apply')
        self.assertIn('Contributors: 0\n', out)
        self.assertIn('  an editor is working on it: 1\n', out)
        self.assertFalse(Contributor.objects.get().live)

    def test_a_record_off_the_site_again_is_listed_by_its_later_draft(self):
        self.drafted(title='First title?')
        self.publish('--apply')
        self.drafted(title='Second title?', text='Apply under section 16, says Ravi, again.')
        self.publish('--undo', str(PublishRun.objects.get().pk))
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.live, item.title, item.status, item.first_published_at), (False, 'Second title?', 'needs_review', None))

    def test_runs_on_the_same_records_are_undone_from_the_last(self):
        self.public_page()
        self.publish('--apply')
        first, second = PublishRun.objects.order_by('pk')
        with self.assertRaisesMessage(CommandError, f'Undo run {second.pk} first'):
            self.publish('--undo', str(first.pk))
        self.publish('--undo', str(second.pk))
        self.assertEqual(KnowledgeItem.objects.get().title, 'First title?')
        self.publish('--undo', str(first.pk))
        self.assertFalse(KnowledgeItem.objects.get().live)

    def test_an_undo_waits_for_an_open_review(self):
        call_command('setup_catalog', stdout=StringIO())
        call_command('setup_pattic', stdout=StringIO())
        self.public_page()
        self.publish('--apply')
        editor, number = get_user_model().objects.create_user('editor'), str(PublishRun.objects.last().pk)
        changed = self.latest()
        changed.title = 'By an editor?'
        changed.save_revision(user=editor)
        item = KnowledgeItem.objects.get()
        state = item.get_workflow().start(item, editor)
        out = self.publish('--undo', number)
        self.assertIn('because an editor is working on it: 1\n', out)
        self.assertIn(f'Run {number} can be undone again', out)
        state.refresh_from_db()
        self.assertEqual((state.status, KnowledgeItem.objects.get().title), ('in_progress', 'Second title?'))
        state.cancel(user=editor)
        self.assertIn('Back to the earlier page: 1\n', self.publish('--undo', number))
        self.assertEqual((KnowledgeItem.objects.get().title, self.latest().title), ('First title?', 'By an editor?'))

    def test_a_missing_draft_does_not_stop_the_undo_of_the_rest(self):
        gone, other = self.drafted('1'), self.drafted('2')
        self.publish('--apply')
        gone.revisions.exclude(pk=KnowledgeItem.objects.get(pk=gone.pk).live_revision_id).delete()
        out = self.publish('--undo', str(PublishRun.objects.get().pk))
        self.assertIn('Off the site again: 3\n', out)  # The contributor too.
        self.assertFalse(public.items().exists())
        self.assertTrue(KnowledgeItem.objects.get(pk=other.pk).latest_revision)

    def test_a_record_whose_draft_is_gone_is_to_review_after_the_undo(self):
        self.drafted()
        self.publish('--apply')
        for record in [KnowledgeItem.objects.get(), Contributor.objects.get()]:
            record.revisions.exclude(pk=record.live_revision_id).delete()
        self.publish('--undo', str(PublishRun.objects.get().pk))
        for item in [KnowledgeItem.objects.get(), self.latest()]:
            self.assertEqual((item.live, item.status), (False, 'needs_review'))
        for person in [Contributor.objects.get(), Contributor.objects.get().get_latest_revision_as_object()]:
            self.assertEqual((person.live, person.needs_review), (False, True))
        out = self.publish('--apply')  # So the next run takes both again.
        self.assertIn('New pages: 1\n', out)
        self.assertIn('Contributors: 1\n', out)
        self.assertTrue(KnowledgeItem.objects.get().live and Contributor.objects.get().live)

    def test_a_later_reading_waits_as_a_draft_on_a_published_record(self):
        self.drafted(title='First title?')
        self.publish('--apply')
        self.assertEqual(self.run_items(self.topic(title='How to renew, 7?', text='Apply under section 16, says Ravi.')).counts['unchanged'], 1)
        self.drafted(title='Second title?', text='Apply under section 16, says Ravi, again.')
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.live, item.title, item.status, item.has_unpublished_changes), (True, 'First title?', 'current', True))
        self.assertEqual((self.latest().title, self.latest().status), ('Second title?', 'needs_review'))
        self.publish('--apply')
        with patch('pattic.ingest.VERSION', 'next'):  # The rules change: the same text is checked again.
            self.run_items(self.topic(title='How to renew, 7?', text='Apply under section 16, says Ravi, again.'))
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.live, item.title, item.status, item.has_unpublished_changes), (True, 'Second title?', 'current', True))
