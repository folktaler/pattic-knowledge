"""Durable queue with per-job execution locks and an exclusive maintenance barrier."""
from contextlib import contextmanager

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from . import choices as c
from .adapters import ADAPTERS
from .models import Extraction, FetchedDocument, Job, PipelineSettings, SourceResource

QUEUE_LOCK = 743810
RUN_LOCK = 743811
JOB_LOCK = 743812


@contextmanager
def queue_lock():
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [QUEUE_LOCK])
        yield


def enqueue(adapter, retry_of=None, *, llm_only=False):
    with queue_lock():
        if adapter not in ADAPTERS or adapter not in PipelineSettings.load().adapters:
            raise ValueError('Enable this adapter in Settings → System before running it.')
        if retry_of and retry_of.status not in (c.JobStatus.FAILED, c.JobStatus.PARTIAL):
            raise ValueError('Only failed or partially failed jobs can be retried.')
        active = Job.objects.filter(adapter=adapter, status__in=[c.JobStatus.QUEUED, c.JobStatus.RUNNING]).first()
        if active:
            return active, False
        job = Job.objects.create(adapter=adapter, status=c.JobStatus.QUEUED, retry_of=retry_of,
                                 llm_only=retry_of.llm_only if retry_of else llm_only)
        job.write(f'Queued retry of job #{retry_of.pk}.' if retry_of else
                  'Queued LLM-only run from cached sources.' if job.llm_only else 'Queued scrape.')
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
        cursor.execute('SELECT pg_try_advisory_lock_shared(%s)', [RUN_LOCK])
        acquired = cursor.fetchone()[0]
    if not acquired:
        return None
    claimed = None
    try:
        with queue_lock():
            # A running job is stale only when its own executor lock is free.
            for stale in Job.objects.filter(status=c.JobStatus.RUNNING):
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_try_advisory_lock(%s, %s)', [JOB_LOCK, stale.pk])
                    if not cursor.fetchone()[0]:
                        continue
                    try:
                        stale.status, stale.finished_at = c.JobStatus.FAILED, timezone.now()
                        stale.write('Interrupted: previous scraper exited before completing this job. Retry is available.')
                        stale.save()
                    finally:
                        cursor.execute('SELECT pg_advisory_unlock(%s, %s)', [JOB_LOCK, stale.pk])
            active = Job.objects.filter(status=c.JobStatus.RUNNING).values('adapter')
            queued = Job.objects.filter(status=c.JobStatus.QUEUED).exclude(adapter__in=active).order_by('started_at', 'pk')
            if job_id is not None:
                queued = queued.filter(pk=job_id)
            job = queued.first()
            if job is None:
                return None
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_lock(%s, %s)', [JOB_LOCK, job.pk])
            claimed = job.pk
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
            if claimed is not None:
                cursor.execute('SELECT pg_advisory_unlock(%s, %s)', [JOB_LOCK, claimed])
            cursor.execute('SELECT pg_advisory_unlock_shared(%s)', [RUN_LOCK])


def retry_failed():
    """Retry each enabled adapter's latest failed run, preserving its pipeline mode."""
    with queue_lock():
        enabled = set(PipelineSettings.load().adapters) & ADAPTERS.keys()
        latest = Job.objects.filter(adapter__in=enabled).order_by('adapter', '-started_at', '-pk').distinct('adapter')
        return sum(enqueue(job.adapter, retry_of=job)[1] for job in latest
                   if job.status in (c.JobStatus.FAILED, c.JobStatus.PARTIAL))


def queue_pending():
    """Queue enabled sources never run, or whose latest run did not complete successfully."""
    with queue_lock():
        enabled = set(PipelineSettings.load().adapters) & ADAPTERS.keys()
        latest = {job.adapter: job for job in Job.objects.filter(adapter__in=enabled)
                  .order_by('adapter', '-started_at', '-pk').distinct('adapter')}
        count = 0
        for key in sorted(enabled):
            last = latest.get(key)
            if last and last.status in (c.JobStatus.SUCCESS, c.JobStatus.QUEUED, c.JobStatus.RUNNING):
                continue
            retry = last if last and last.status in (c.JobStatus.FAILED, c.JobStatus.PARTIAL) else None
            count += enqueue(key, retry_of=retry)[1]
        return count


def clear_history(cutoff):
    """Keep current publication evidence; serialize deletion against the worker and queue."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_xact_lock(%s)', [RUN_LOCK])
            if not cursor.fetchone()[0]:
                raise ValueError('A pipeline is running. Try cleanup again once it has finished.')
        with queue_lock():
            current = (Extraction.objects.filter(status=c.ExtractionStatus.APPLIED, scheme__isnull=False)
                       .order_by('scheme_id', '-created_at', '-pk').distinct('scheme_id').values('pk'))
            old = Extraction.objects.filter(created_at__lt=cutoff).exclude(pk__in=current)
            counts = {'extractions': old.delete()[1].get('catalog.Extraction', 0)}
            counts['documents'] = FetchedDocument.objects.filter(
                fetched_at__lt=cutoff, extractions__isnull=True).delete()[1].get('catalog.FetchedDocument', 0)
            counts['cached responses'] = SourceResource.objects.filter(
                checked_at__lt=cutoff).delete()[1].get('catalog.SourceResource', 0)
            counts['jobs'] = Job.objects.filter(status__in=[c.JobStatus.SUCCESS, c.JobStatus.FAILED,
                                                            c.JobStatus.PARTIAL, c.JobStatus.CANCELLED]).filter(
                Q(finished_at__lt=cutoff) | Q(finished_at__isnull=True, started_at__lt=cutoff)
            ).delete()[1].get('catalog.Job', 0)
            return counts
