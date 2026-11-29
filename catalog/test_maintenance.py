from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from .adapters import ADAPTERS
from .adapters.listing import ListingAdapter
from .jobs import enqueue
from .models import Job, PipelineSettings
from .test_resources import URL, response


class MaintenanceTests(TestCase):
    def setUp(self):
        PipelineSettings.objects.create(adapters=['anrf'], llm_secret='unused')
        self.user = get_user_model().objects.create_user('maintainer')
        self.user.user_permissions.add(*Permission.objects.filter(
            codename__in=['access_admin', 'change_pipelinesettings', 'view_job', 'retry_job']))
        self.client.force_login(self.user)
        self.url = reverse('catalog_maintenance')
        self.settings_url = reverse('wagtailsettings:edit', args=['catalog', 'pipelinesettings'])

    def test_queue_modes_and_retry(self):
        page = self.client.get(self.settings_url, follow=True)
        self.assertNotContains(page, 'value="dst"')
        self.assertEqual(self.client.get(self.url).status_code, 405)
        for mode in ['llm', 'full']:
            result = self.client.post(self.url, {'adapters': ['anrf'], 'mode': mode})
            self.assertRedirects(result, self.settings_url, fetch_redirect_response=False)
            job = Job.objects.get(status='queued')
            self.assertEqual(job.llm_only, mode == 'llm')
            job.status = 'failed'
            job.save()
        retry, _ = enqueue('anrf', retry_of=Job.objects.get(llm_only=True))
        self.assertTrue(retry.llm_only)

    def test_invalid_selection_permissions_and_csrf(self):
        for data in [{'mode': 'full'}, {'mode': 'bad', 'adapters': ['anrf']},
                     {'mode': 'llm', 'adapters': ['anrf', 'dst']}]:
            self.client.post(self.url, data)
        self.assertFalse(Job.objects.exists())
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        self.assertEqual(strict.post(self.url, {'mode': 'full', 'adapters': ['anrf']}).status_code, 403)
        from bs4 import BeautifulSoup
        page = strict.get(self.settings_url, follow=True)
        token = BeautifulSoup(page.content, 'html.parser').find('form', id='maintenance-jobs').find(
            'input', attrs={'name': 'csrfmiddlewaretoken'})['value']
        accepted = strict.post(self.url, {'mode': 'full', 'adapters': ['anrf'], 'csrfmiddlewaretoken': token})
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(Job.objects.count(), 1)
        Job.objects.all().delete()
        for permission in ['retry_job', 'change_pipelinesettings']:
            perm = Permission.objects.get(codename=permission)
            self.user.user_permissions.remove(perm)
            self.client.post(self.url, {'mode': 'llm', 'adapters': ['anrf']})
            self.assertFalse(Job.objects.exists())
            if permission == 'retry_job':
                self.assertNotContains(self.client.get(self.settings_url, follow=True), 'Re-run pipeline')
            self.user.user_permissions.add(perm)

    def test_cached_discovery_and_documents_never_fetch_or_parse(self):
        first = ListingAdapter(Job.objects.create(adapter='anrf'))
        with patch('catalog.adapters.base.pace'), patch('urllib.request.urlopen', return_value=response()):
            document = first.fetch(URL)
        adapter = ListingAdapter(Job.objects.create(adapter='anrf', llm_only=True))
        with patch.object(adapter, '_request', side_effect=AssertionError('remote fetch')), \
                patch.object(adapter, 'to_text', side_effect=AssertionError('reparse')):
            soup, _ = adapter.page(URL)
            self.assertEqual(soup.select_one('a')['href'], '/guide.pdf')
            self.assertEqual(adapter.fetch(URL).pk, document.pk)
            with self.assertRaisesMessage(ValueError, 'No cached response'):
                adapter.download(URL + '/missing')
            with self.assertRaisesMessage(ValueError, 'No cached document'):
                adapter.fetch(URL + '/missing')



class HistoryAndRetryTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        self.now = timezone.now()
        self.cutoff = self.now - timedelta(days=120)
        self.old = self.cutoff - timedelta(days=1)
        PipelineSettings.objects.create(adapters=['anrf', 'dst'])

    def test_bulk_retry_only_latest_failure_and_keeps_mode(self):
        from .jobs import retry_failed
        old = Job.objects.create(adapter='anrf', status='failed', started_at=self.old)
        Job.objects.create(adapter='anrf', status='success')
        failed = Job.objects.create(adapter='dst', status='partial', llm_only=True)
        Job.objects.create(adapter='disabled', status='failed')
        self.assertEqual(retry_failed(), 1)
        retry = Job.objects.get(status='queued')
        self.assertEqual(retry.retry_of, failed)
        self.assertTrue(retry.llm_only)
        self.assertEqual(retry_failed(), 0)
        self.assertFalse(old.retries.exists())

    def test_cleanup_preserves_current_evidence_recent_state_and_editorial_data(self):
        from .jobs import clear_history
        from .models import Extraction, FetchedDocument, Organization, Scheme, SourceResource
        org = Organization.objects.get(slug=ADAPTERS['anrf'].organization['slug'])
        scheme = Scheme.objects.create(name='Grant', slug='grant', organization=org)
        old_job = Job.objects.create(adapter='anrf', status='success', started_at=self.old, finished_at=self.old, log='old log')
        active = Job.objects.create(adapter='anrf', status='queued', started_at=self.old)
        recent = Job.objects.create(adapter='dst', status='success', started_at=self.old, finished_at=self.now)
        baseline = Extraction.objects.create(scheme=scheme, status='applied')
        older = Extraction.objects.create(scheme=scheme, status='applied')
        unlinked = Extraction.objects.create(status='rejected')
        # A scheme without an applied extraction must not protect old rejected records.
        rejected_scheme = Scheme.objects.create(name='Rejected', slug='rejected', organization=org)
        rejected = Extraction.objects.create(scheme=rejected_scheme, status='rejected')
        fresh = Extraction.objects.create(scheme=scheme, status='needs_source')
        Extraction.objects.filter(pk=baseline.pk).update(created_at=self.cutoff)
        Extraction.objects.filter(pk__in=[older.pk, unlinked.pk, rejected.pk]).update(created_at=self.old)
        document = FetchedDocument.objects.create(job=old_job, url='https://example.org/old', sha256='old', fetched_at=self.old)
        baseline.documents.add(document)
        unused = FetchedDocument.objects.create(job=old_job, url='https://example.org/unused', sha256='unused', fetched_at=self.old)
        SourceResource.objects.create(key='old', url='https://example.org/old', body=b'old', checked_at=self.old)
        SourceResource.objects.create(key='new', url='https://example.org/new', body=b'new', checked_at=self.now)
        counts = clear_history(self.cutoff)
        self.assertEqual(counts, {'jobs': 1, 'extractions': 3, 'documents': 1, 'cached responses': 1})
        self.assertSetEqual(set(Job.objects.values_list('pk', flat=True)), {active.pk, recent.pk})
        self.assertSetEqual(set(Extraction.objects.values_list('pk', flat=True)), {baseline.pk, fresh.pk})
        document.refresh_from_db()
        self.assertIsNone(document.job_id)
        self.assertFalse(FetchedDocument.objects.filter(pk=unused.pk).exists())
        self.assertTrue(Scheme.objects.filter(pk=scheme.pk).exists())
        # Move the baseline into the past too: it remains current state, not disposable history.
        Extraction.objects.filter(pk=baseline.pk).update(created_at=self.old)
        clear_history(self.cutoff)
        self.assertTrue(Extraction.objects.filter(pk=baseline.pk).exists())
        self.assertTrue(FetchedDocument.objects.filter(pk=document.pk).exists())

    def test_cleanup_refuses_while_worker_holds_execution_lock(self):
        from django.db import connection
        from .jobs import RUN_LOCK, clear_history
        other = connection.copy()
        try:
            with other.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_lock(%s)', [RUN_LOCK])
            with self.assertRaisesMessage(ValueError, 'pipeline is running'):
                clear_history(self.cutoff)
        finally:
            other.close()

    def test_default_is_four_calendar_months_ago(self):
        from datetime import date
        from .maintenance import history_cutoff, HistoryCleanupForm
        for today, expected in [(date(2026, 11, 26), date(2026, 7, 26)),
                                (date(2026, 6, 30), date(2026, 2, 28)),
                                (date(2026, 1, 31), date(2025, 9, 30))]:
            with patch('catalog.maintenance.timezone.localdate', return_value=today):
                self.assertEqual(history_cutoff(), expected)
        self.assertFalse(HistoryCleanupForm({'before': '9999-01-01'}).is_valid())

    def test_cleanup_and_bulk_retry_require_post_permissions_and_csrf(self):
        from bs4 import BeautifulSoup
        user = get_user_model().objects.create_user('cleanup-operator')
        user.user_permissions.add(*Permission.objects.filter(codename__in=['access_admin', 'change_pipelinesettings', 'retry_job']))
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        cleanup_url = reverse('catalog_clear_history')
        retry_url = reverse('catalog_retry_failed')
        pending_url = reverse('catalog_queue_pending')
        settings_url = reverse('wagtailsettings:edit', args=['catalog', 'pipelinesettings'])
        self.assertNotContains(client.get(settings_url, follow=True), 'History cleanup')
        for url in (cleanup_url, retry_url, pending_url):
            self.assertEqual(client.get(url).status_code, 405)
            self.assertEqual(client.post(url).status_code, 403)
        client.get(settings_url, follow=True)
        token = client.cookies['csrftoken'].value
        with patch('catalog.jobs.clear_history') as clear:
            client.post(cleanup_url, {'before': '2026-01-01', 'csrfmiddlewaretoken': token})
            clear.assert_not_called()
        user.user_permissions.add(Permission.objects.get(codename='delete_job'))
        page = client.get(settings_url, follow=True)
        self.assertContains(page, 'History cleanup')
        form = BeautifulSoup(page.content, 'html.parser').find('form', id='maintenance-cleanup')
        token = form.find('input', attrs={'name': 'csrfmiddlewaretoken'})['value']
        with patch('catalog.jobs.clear_history', return_value={'jobs': 2}) as clear:
            client.post(cleanup_url, {'before': 'invalid', 'csrfmiddlewaretoken': token})
            clear.assert_not_called()
            result = client.post(cleanup_url, {'before': '2026-01-01', 'csrfmiddlewaretoken': token})
            self.assertEqual(result.status_code, 302)
            clear.assert_called_once()
        with patch('catalog.jobs.retry_failed', return_value=2) as retry:
            self.assertEqual(client.post(retry_url, {'csrfmiddlewaretoken': token}).status_code, 302)
            retry.assert_called_once()
        with patch('catalog.jobs.queue_pending', return_value=3) as pending:
            self.assertEqual(client.post(pending_url, {'csrfmiddlewaretoken': token}).status_code, 302)
            pending.assert_called_once()
        user.user_permissions.remove(Permission.objects.get(codename='retry_job'))
        with patch('catalog.jobs.queue_pending') as pending:
            client.post(pending_url, {'csrfmiddlewaretoken': token})
            pending.assert_not_called()
