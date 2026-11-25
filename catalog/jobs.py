"""Small durable queue; PostgreSQL locks serialize cron and worker execution."""
from contextlib import contextmanager

from django.db import connection, transaction
from django.utils import timezone

from . import choices as c
from .adapters import ADAPTERS
from .models import Job, PipelineSettings

QUEUE_LOCK = 743810
RUN_LOCK = 743811


@contextmanager
def queue_lock():
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [QUEUE_LOCK])
        yield


def enqueue(adapter, retry_of=None):
    with queue_lock():
        if adapter not in ADAPTERS or adapter not in PipelineSettings.load().adapters:
            raise ValueError('Enable this adapter in Settings → System before running it.')
        if retry_of and retry_of.status not in (c.JobStatus.FAILED, c.JobStatus.PARTIAL):
            raise ValueError('Only failed or partially failed jobs can be retried.')
        active = Job.objects.filter(adapter=adapter, status__in=[c.JobStatus.QUEUED, c.JobStatus.RUNNING]).first()
        if active:
            return active, False
        job = Job.objects.create(adapter=adapter, status=c.JobStatus.QUEUED, retry_of=retry_of)
        job.write(f'Queued retry of job #{retry_of.pk}.' if retry_of else 'Queued scrape.')
        return job, True


def cancel(job_id):
    with queue_lock():
        job = Job.objects.get(pk=job_id)
        if job.status != c.JobStatus.QUEUED:
            raise ValueError('Only queued jobs can be cancelled.')
        job.status, job.finished_at = c.JobStatus.CANCELLED, timezone.now()
        job.write('Cancelled before execution.')
        job.save()
        return job


def execute_next(job_id=None):
    """Return None when busy/empty. Session lock releases automatically on process death."""
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)', [RUN_LOCK])
        acquired = cursor.fetchone()[0]
    if not acquired:
        return None
    try:
        with queue_lock():
            # Owning the global execution lock proves these jobs have no live executor.
            for stale in Job.objects.filter(status=c.JobStatus.RUNNING):
                stale.status, stale.finished_at = c.JobStatus.FAILED, timezone.now()
                stale.write('Interrupted: previous scraper exited before completing this job. Retry is available.')
                stale.save()
            queued = Job.objects.filter(status=c.JobStatus.QUEUED).order_by('started_at', 'pk')
            if job_id is not None:
                queued = queued.filter(pk=job_id)
            job = queued.first()
            if job is None:
                return None
            job.status, job.started_at = c.JobStatus.RUNNING, timezone.now()
            job.save()
        try:
            if job.adapter not in ADAPTERS or job.adapter not in PipelineSettings.load().adapters:
                raise ValueError('Adapter was disabled or removed before execution.')
            return ADAPTERS[job.adapter](job).run()
        except Exception as error:
            job.status, job.finished_at = c.JobStatus.FAILED, timezone.now()
            job.write(f'Job failed: {error!r}')
            job.save()
            return job
    finally:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s)', [RUN_LOCK])
