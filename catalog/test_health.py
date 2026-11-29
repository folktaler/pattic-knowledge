from datetime import timedelta
import urllib.error

from django.test import TestCase
from django.utils import timezone

from .health import SourceError, adapter_rows, event, finish, observe
from .jobs import execute_next, schedule_recovery, clear_history
from .models import Job, PipelineSettings


class AdapterHealthTests(TestCase):
    def setUp(self):
        PipelineSettings.objects.create(adapters=['anrf'])
        self.now = timezone.now()

    def job(self, hours=0, status='failed', reason='selector_missing', **kwargs):
        at = self.now - timedelta(hours=hours)
        job = Job.objects.create(adapter='anrf', status=status, started_at=at, finished_at=at,
                                 health={'discovery_ok': status == 'success'}, **kwargs)
        if status != 'success':
            observe(job, SourceError(reason, 'Source changed', 'https://example.org/calls'), 'discovery')
            job.save()
        return job

    def row(self):
        return adapter_rows(self.now)[0]

    def test_spaced_repeats_recovery_and_llm_freshness(self):
        self.assertEqual(self.row()['state'], 'Unverified')
        self.job(hours=30)
        self.job(hours=29)
        self.assertEqual(self.row()['state'], 'Watching')
        self.job(hours=1)
        self.assertEqual(self.row()['state'], 'Needs attention')
        self.assertEqual(self.row()['reasons'][0]['checks'], 2)
        self.job(status='success', llm_only=True)
        self.assertEqual(self.row()['state'], 'Needs attention')
        self.job(status='success')
        self.assertEqual(self.row()['state'], 'Healthy')

    def test_overdue_and_queued_job_does_not_hide_failure(self):
        self.job(hours=300, status='success')
        self.job(status='success', llm_only=True)
        self.assertEqual(self.row()['state'], 'Overdue')
        self.job()
        Job.objects.create(adapter='anrf', status='queued')
        self.assertEqual(self.row()['state'], 'Watching')
        self.assertIsNotNone(self.row()['active'])

    def test_legacy_persistence_and_latest_llm_failure(self):
        for hours in (48, 1):
            job = self.job(hours=hours)
            job.health = {}
            job.save()
        self.assertEqual(self.row()['state'], 'Needs attention')
        self.job(status='success')
        self.job(llm_only=True)
        self.assertEqual(self.row()['state'], 'Healthy')

    def test_evidence_holds_are_healthy_but_mixed_source_failure_is_not(self):
        job = self.job(status='success')
        job.status, job.found, job.failed = 'partial', 10, 1
        observe(job, SourceError('evidence_rejected', 'Held', stage='evidence'), 'evidence', call='anrf-one')
        job.save()
        self.assertEqual(self.row()['state'], 'Healthy')
        self.assertEqual(self.row()['review_count'], 1)
        self.assertEqual(self.row()['failures'], 0)
        observe(job, SourceError('document_missing', '404', stage='fetch'), 'fetch', call='anrf-two')
        job.save()
        self.assertEqual(self.row()['state'], 'Watching')
        self.assertEqual(self.row()['source_failed'], 1)
        self.assertEqual(len(self.row()['reasons']), 1)

    def test_stage_and_transient_classification(self):
        err = urllib.error.HTTPError('https://example.org/file', 503, 'Unavailable', {}, None)
        self.assertTrue(event(err, 'fetch')['retryable'])
        self.assertFalse(event(err, 'extraction')['retryable'])
        self.assertEqual(event(SourceError('empty_text', 'Empty', stage='parse'), 'prepare')['stage'], 'parse')
        err.code = 404
        self.assertEqual(event(err, 'fetch')['reason'], 'document_missing')

    def test_recovery_is_delayed_bounded_and_not_for_deterministic_errors(self):
        broken = self.job()
        schedule_recovery(broken)
        self.assertFalse(Job.objects.filter(status='queued').exists())
        broken.health = {'errors': [event(TimeoutError('timeout'), 'discovery')]}
        broken.save()
        schedule_recovery(broken)
        retry = Job.objects.get(status='queued')
        self.assertEqual(retry.auto_attempt, 1)
        self.assertGreater(retry.available_at, self.now + timedelta(hours=12))
        self.assertIsNone(execute_next())
        schedule_recovery(broken)
        self.assertEqual(Job.objects.filter(status='queued').count(), 1)
        retry.status, retry.health = 'failed', broken.health
        retry.save()
        schedule_recovery(retry)
        last = Job.objects.get(status='queued')
        self.assertEqual(last.auto_attempt, 2)
        last.status, last.health = 'failed', broken.health
        last.save()
        schedule_recovery(last)
        self.assertFalse(Job.objects.filter(status='queued').exists())

    def test_baseline_drop_requires_samples_and_does_not_flag_no_changes(self):
        for hours in (72, 48, 24):
            j = self.job(hours=hours, status='success')
            j.found = 20
            j.save()
        current = self.job(status='success')
        current.found = 2
        finish(current, [])
        self.assertEqual(current.health['warnings'][0]['reason'], 'discovery_drop')
        current.health.pop('warnings')
        current.found = 20
        finish(current, [])
        self.assertNotIn('warnings', current.health)

    def test_cleanup_retains_health_baseline(self):
        jobs = [self.job(hours=24 * (200 + n), status='success') for n in range(7)]
        clear_history(self.now - timedelta(days=120))
        self.assertEqual(Job.objects.count(), 5)
        self.assertTrue(Job.objects.filter(pk=jobs[0].pk).exists())
