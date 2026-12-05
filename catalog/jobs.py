"""Durable queue with per-job execution locks and an exclusive maintenance barrier."""
from contextlib import contextmanager
from datetime import timedelta
import random

from django.db import connection, transaction
from django.db.models import F, Q, Window
from django.db.models.functions import RowNumber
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
            raise ValueError('Enable this adapter in Settings → Adapters before running it.')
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


def reap_stale():
    """Fail running jobs whose executor is gone: a running job is stale only when its own executor lock is free."""
    with queue_lock():
        for stale in Job.objects.filter(status=c.JobStatus.RUNNING):
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_try_advisory_lock(%s, %s)', [JOB_LOCK, stale.pk])
                if not cursor.fetchone()[0]:
                    continue
                try:
                    stale.status, stale.finished_at = c.JobStatus.FAILED, timezone.now()
                    from .health import observe, SourceError
                    observe(stale, SourceError('worker_interrupted', 'Previous scraper exited before completion.', stage='execution'), 'execution')
                    stale.write('Interrupted: previous scraper exited before completing this job. Retry is available.')
                    stale.save()
                finally:
                    cursor.execute('SELECT pg_advisory_unlock(%s, %s)', [JOB_LOCK, stale.pk])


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
            reap_stale()
            active = Job.objects.filter(status=c.JobStatus.RUNNING).values('adapter')
            queued = Job.objects.filter(status=c.JobStatus.QUEUED, available_at__lte=timezone.now()).exclude(adapter__in=active).order_by('started_at', 'pk')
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
            result = ADAPTERS[job.adapter](job).run()
            schedule_recovery(result)
            return result
        except Exception as error:
            job.status, job.finished_at = c.JobStatus.FAILED, timezone.now()
            from .health import observe
            observe(job, error, 'execution')
            job.write(f'Job failed: {error!r}')
            job.save()
            return job
    finally:
        with connection.cursor() as cursor:
            if claimed is not None:
                cursor.execute('SELECT pg_advisory_unlock(%s, %s)', [JOB_LOCK, claimed])
            cursor.execute('SELECT pg_advisory_unlock_shared(%s)', [RUN_LOCK])


def prepare(mode):
    """Prepare a batch without executing adapters; return whether work is ready."""
    if mode not in ('full', 'partial'):
        raise ValueError('Expected full or partial mode.')
    with queue_lock():
        reap_stale()
        if mode == 'full':
            for adapter in PipelineSettings.load().adapters:
                if adapter in ADAPTERS:
                    enqueue(adapter)
        active = Job.objects.filter(status=c.JobStatus.RUNNING).values('adapter')
        return Job.objects.filter(status=c.JobStatus.QUEUED, available_at__lte=timezone.now()).exclude(adapter__in=active).exists()


def schedule_recovery(job):
    """At most two delayed retries for transient source failures; never retry evidence/LLM failures."""
    errors = job.health.get('errors', [])
    if (job.llm_only or job.status not in ('failed', 'partial') or job.auto_attempt >= 2
            or not errors or not all(e.get('retryable') for e in errors)):
        return
    with queue_lock():
        if job.adapter not in PipelineSettings.load().adapters:
            return
        retry, created = enqueue(job.adapter, retry_of=job)
        if created:
            retry.auto_attempt = job.auto_attempt + 1
            retry.available_at = timezone.now() + timedelta(hours=12 if retry.auto_attempt == 1 else 24,
                                                            minutes=random.randint(0, 30))
            retry.save(update_fields=['auto_attempt', 'available_at'])
            retry.write(f'Automatic recovery {retry.auto_attempt}/2, available after {retry.available_at:%Y-%m-%d %H:%M %Z}.')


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
            from .review import pending_extractions
            old = (Extraction.objects.filter(created_at__lt=cutoff).exclude(pk__in=current)
                   .exclude(pk__in=pending_extractions().values('pk'))
                   .exclude(status=c.ExtractionStatus.NEEDS_SOURCE, scheme__isnull=True))
            counts = {'extractions': old.delete()[1].get('catalog.Extraction', 0)}
            counts['documents'] = FetchedDocument.objects.filter(
                fetched_at__lt=cutoff, extractions__isnull=True).delete()[1].get('catalog.FetchedDocument', 0)
            counts['cached responses'] = SourceResource.objects.filter(
                checked_at__lt=cutoff).delete()[1].get('catalog.SourceResource', 0)
            retained = list(Job.objects.exclude(health={}).filter(llm_only=False, status__in=['success', 'partial', 'failed'])
                            .annotate(rank=Window(RowNumber(), partition_by=[F('adapter'), F('status')],
                                                  order_by=[F('started_at').desc(), F('pk').desc()]))
                            .filter(rank__lte=5).values_list('pk', flat=True))
            counts['jobs'] = Job.objects.exclude(pk__in=retained).filter(status__in=[c.JobStatus.SUCCESS, c.JobStatus.FAILED,
                                                            c.JobStatus.PARTIAL, c.JobStatus.CANCELLED]).filter(
                Q(finished_at__lt=cutoff) | Q(finished_at__isnull=True, started_at__lt=cutoff)
            ).delete()[1].get('catalog.Job', 0)
            return counts
