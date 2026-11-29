from datetime import datetime, timedelta
from threading import Event
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from . import choices as c, cron, jobserver
from .jobs import enqueue
from .models import Job, JobServerSettings, PipelineSettings, WorkerRun

S = c.WorkerStatus
IST = ZoneInfo('Asia/Kolkata')


class CronTests(SimpleTestCase):
    def test_matches(self):
        monday = datetime(2026, 11, 30, 2, 0, tzinfo=IST)
        self.assertTrue(cron.matches('0 2 * * 1', monday))
        self.assertFalse(cron.matches('0 2 * * 1', monday + timedelta(minutes=1)))
        self.assertFalse(cron.matches('0 2 * * 1', monday + timedelta(days=1)))
        self.assertTrue(cron.matches('*/15 9-17 * * 1-5', monday.replace(hour=9, minute=45)))
        self.assertFalse(cron.matches('*/15 9-17 * * 1-5', monday.replace(hour=18)))
        self.assertTrue(cron.matches('0 0 * * 7', datetime(2026, 12, 6, tzinfo=IST)))
        # A restricted day-of-month and day-of-week match either, as in cron.
        self.assertTrue(cron.matches('0 0 1 * 0', datetime(2026, 12, 6, tzinfo=IST)))
        self.assertTrue(cron.matches('0 0 1 * 0', datetime(2026, 12, 1, tzinfo=IST)))
        self.assertFalse(cron.matches('0 0 1 * 0', datetime(2026, 12, 2, tzinfo=IST)))

    def test_validate(self):
        cron.validate('5,35 */6 1-15 * 0-6')
        for expr in ['', 'bad', '* * * *', '60 * * * *', '*/0 * * * *', '5-1 * * * *', '* * 0 * *']:
            with self.assertRaises(ValidationError, msg=expr):
                cron.validate(expr)


class FakeDO:
    def __init__(self):
        self.droplets, self.created = {}, []

    def __call__(self, token, method, path, body=None):
        if method == 'GET':
            return {'droplets': list(self.droplets.values())}
        if method == 'POST':
            self.created.append(body)
            droplet = self.add(body['name'])
            return {'droplet': droplet}
        self.droplets.pop(int(path.rsplit('/', 1)[1]), None)
        return {}

    def add(self, name):
        id = 100 + len(self.droplets) + len(self.created)
        self.droplets[id] = {'id': id, 'name': name,
                             'networks': {'v4': [{'type': 'public', 'ip_address': '203.0.113.7'}]}}
        return self.droplets[id]


@patch.dict('os.environ', {'GITEA_HTTPS_TOKEN': 'gitea-token'})
@patch.object(jobserver.connection, 'close')
class ReconcileTests(TestCase):
    def setUp(self):
        PipelineSettings.objects.create(adapters=['anrf'])
        self.config = JobServerSettings.objects.create(enabled=True, do_token='do-token', db_host='10.0.0.2')
        self.do = FakeDO()
        for target, value in [('do', self.do), ('revision', lambda: 'abc123')]:
            patcher = patch.object(jobserver, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_for(self, **fields):
        run = WorkerRun.objects.create(**{'revision': 'abc123', **fields})
        self.do.add(run.name)
        return run

    def status(self, run):
        run.refresh_from_db()
        return run.status, run.failed

    def test_lifecycle(self, close):
        jobserver.reconcile()
        self.assertFalse(WorkerRun.objects.exists())

        job, _ = enqueue('anrf')
        jobserver.reconcile()
        run = WorkerRun.objects.get()
        body = self.do.created[0]
        self.assertEqual((body['name'], body['tags'], run.status, run.ip),
                         (run.name, [jobserver.TAG], S.STARTING, None))
        self.assertIn('checkout -q --detach abc123', body['user_data'])
        self.assertIn(f'scrape --queued --concurrency 8 --run {run.pk}', body['user_data'])
        self.assertIn('POSTGRES_HOST=10.0.0.2', body['user_data'])
        jobserver.reconcile()  # Adopts the droplet it created instead of creating another.
        self.assertEqual(len(self.do.created), 1)
        run.refresh_from_db()
        self.assertEqual(run.ip, '203.0.113.7')

        stop, done = Event(), Event()
        done.set()
        jobserver.heartbeat(run.pk, stop, done)
        run.refresh_from_db()
        self.assertEqual(run.status, S.RUNNING)
        self.assertIsNotNone(run.heartbeat_at)
        self.assertFalse(stop.is_set())

        # The worker exits mid-job: its job is reaped once the droplet is confirmed gone.
        Job.objects.filter(pk=job.pk).update(status=c.JobStatus.RUNNING)
        jobserver.finish(run.pk)
        jobserver.reconcile()
        self.assertEqual((self.status(run), self.do.droplets), ((S.DESTROYING, False), {}))
        jobserver.reconcile()
        self.assertEqual(self.status(run), (S.DONE, False))
        self.assertEqual(Job.objects.get(pk=job.pk).status, c.JobStatus.FAILED)

    def test_strays_and_duplicates_destroyed(self, close):
        self.do.add('grants-worker-999')
        jobserver.reconcile()
        self.assertEqual(self.do.droplets, {})

        run = self.run_for()
        self.do.add(run.name)
        jobserver.reconcile()
        self.assertEqual([d['name'] for d in self.do.droplets.values()], [run.name])

    def test_timeouts_fail_and_back_off(self, close):
        now = timezone.now()
        run = self.run_for(created_at=now - timedelta(minutes=21))
        jobserver.reconcile()
        jobserver.reconcile()
        self.assertEqual(self.status(run), (S.DONE, True))

        enqueue('anrf')
        jobserver.reconcile()
        self.assertEqual(WorkerRun.objects.count(), 1)
        WorkerRun.objects.filter(pk=run.pk).update(finished_at=now - timedelta(hours=2))
        jobserver.reconcile()
        self.assertEqual(WorkerRun.objects.exclude(pk=run.pk).get().status, S.STARTING)
        WorkerRun.objects.all().delete()

        lost = self.run_for(status=S.RUNNING, heartbeat_at=now - timedelta(minutes=6))
        jobserver.reconcile()
        self.assertEqual(self.status(lost), (S.DESTROYING, True))
        WorkerRun.objects.all().delete()

        overdue = self.run_for(status=S.STOPPING, heartbeat_at=now, created_at=now - timedelta(hours=7))
        jobserver.reconcile()
        self.assertEqual(self.status(overdue), (S.DESTROYING, True))

    def test_drain_on_deploy_stop_and_disable(self, close):
        run = self.run_for(status=S.RUNNING, heartbeat_at=timezone.now(), revision='old')
        jobserver.reconcile()
        self.assertEqual(self.status(run), (S.STOPPING, False))
        stop, done = Event(), Event()
        done.set()
        jobserver.heartbeat(run.pk, stop, done)
        self.assertTrue(stop.is_set())
        WorkerRun.objects.all().delete()

        job, _ = enqueue('anrf')
        running = self.run_for(status=S.RUNNING, heartbeat_at=timezone.now())
        self.assertEqual(jobserver.stop(), 1)
        self.assertEqual(Job.objects.get(pk=job.pk).status, c.JobStatus.CANCELLED)
        self.assertEqual(self.status(running), (S.STOPPING, False))
        WorkerRun.objects.all().delete()

        JobServerSettings.objects.update(enabled=False)
        starting = self.run_for()
        jobserver.reconcile()
        self.assertEqual(self.status(starting), (S.DESTROYING, False))

    def test_schedule_fires_once_for_missed_minutes(self, close):
        with patch.object(jobserver, 'queue_all', return_value=0) as queue_all:
            now = timezone.now()
            missed = timezone.localtime(now - timedelta(minutes=30))
            JobServerSettings.objects.update(schedule=f'{missed.minute} {missed.hour} * * *')
            jobserver.reconcile()  # The first check only records the time.
            JobServerSettings.objects.update(schedule_checked_at=now - timedelta(hours=1))
            jobserver.reconcile()
            jobserver.reconcile()
            self.assertEqual(queue_all.call_count, 1)

    def test_enabling_requires_token(self, close):
        with self.assertRaises(ValidationError):
            JobServerSettings(enabled=True, db_host='10.0.0.2').clean()

    def test_status_panel_renders(self, close):
        self.run_for()
        self.client.force_login(get_user_model().objects.create_superuser('admin', 'admin@example.com', 'x'))
        page = self.client.get(reverse('wagtailsettings:edit', args=['catalog', 'jobserversettings']), follow=True)
        self.assertContains(page, 'Run now')
        self.assertContains(page, 'Starting')
