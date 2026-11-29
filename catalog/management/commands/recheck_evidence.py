"""Replay held outputs without downloading sources or calling an LLM."""
import hashlib
import re
from types import SimpleNamespace

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from catalog import evidence, pipeline
from catalog.adapters import ADAPTERS, Call
from catalog.adapters.anrf import ANRF
from catalog.adapters.listing import ListingAdapter
from catalog.jobs import RUN_LOCK, queue_lock
from catalog.models import Extraction, Job, PipelineSettings


def replay_call(adapter, extraction):
    """Restore the listing facts saved alongside the checked extraction."""
    output = extraction.output
    facts = {name: output.get(name, '') for name in
             ('name', 'slug', 'official_url', 'source_url', 'application_url')}
    if not facts['slug'] or not facts['official_url']:
        raise ValueError('Stored extraction has no call identity.')
    if issubclass(ADAPTERS[adapter], ANRF):
        facts.update({name: parse_datetime(output[name]) if output.get(name) else None
                      for name in ('starts_at', 'ends_at')})
        if facts['starts_at']:
            facts['series'] = facts['slug'].rsplit('-', 2)[0]
    elif issubclass(ADAPTERS[adapter], ListingAdapter):
        facts['dates_from_documents'] = True
    else:
        raise ValueError('This adapter needs an explicit stored-call reconstruction rule.')
    return Call(**facts, documents=[])


class Command(BaseCommand):
    help = 'Recheck latest evidence-only failed jobs using saved outputs; dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('adapters', nargs='*')
        parser.add_argument('--apply', action='store_true', help='Publish passing outputs and create linked jobs.')
        parser.add_argument('--enable', action='store_true', help='Enable recovered adapters (requires --apply).')

    def handle(self, adapters, **options):
        if options['enable'] and not options['apply']:
            raise CommandError('--enable requires --apply')
        if set(adapters) - ADAPTERS.keys():
            raise CommandError('Unknown adapter.')
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(%s)', [RUN_LOCK])
            if not cursor.fetchone()[0]:
                raise CommandError('A pipeline is running; retry when it finishes.')
        try:
            with queue_lock():
                if Job.objects.filter(status__in=['queued', 'running']).exists():
                    raise CommandError('Queued or running jobs exist; finish them before replaying evidence.')
                self.replay(adapters, **options)
        finally:
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_unlock(%s)', [RUN_LOCK])

    def replay(self, adapters, **options):
        latest = Job.objects.order_by('adapter', '-started_at', '-pk').distinct('adapter')
        if adapters:
            latest = latest.filter(adapter__in=adapters)
        recovered = []
        for original in list(latest):
            if original.status not in ('failed', 'partial'):
                continue
            ids = [int(n) for n in re.findall(r'Evidence needs review \(extraction (\d+)\)', original.log)]
            if not ids or len(ids) != original.failed:
                self.stdout.write(f'{original.adapter}: skipped; failures include non-evidence errors')
                continue
            job = None
            if options['apply']:
                job = Job.objects.create(adapter=original.adapter, retry_of=original,
                                         organization=original.organization, found=len(ids))
                job.write(f'Rechecking {len(ids)} held calls from job #{original.pk} with {evidence.VERSION}; '
                          'saved source snapshots and original model outputs, no network or LLM requests.')
            failed = 0
            for pk in ids:
                try:
                    record = Extraction.objects.get(pk=pk, status='needs_source')
                    call = replay_call(original.adapter, record)
                    docs = list(record.documents.all())
                    # M2M retrieval does not preserve the original fetch order.
                    # Closed-call checks apply to the call page, not attachments.
                    docs.sort(key=lambda doc: doc.url != call.official_url)
                    if not record.raw_output or not docs:
                        raise ValueError('Missing original output or source documents.')
                    if Extraction.objects.filter(status='applied', output__slug=call.slug,
                                                 created_at__gt=record.created_at).exists():
                        raise ValueError('A newer applied extraction exists; use a normal scrape.')
                    fields, checked, notes = pipeline.verify(record.raw_output, docs)
                    if any(checked[n]['status'] == 'rejected' for n in evidence.CRITICAL if n not in call.facts):
                        raise ValueError(f'Evidence needs review (extraction {pk}); publication withheld.')
                    if job:
                        for note in notes:
                            job.write(f'{call.slug}: {note}')
                        # Do not label an old model output as a fresh extraction with today's prompt.
                        version = hashlib.sha256(f'recheck:{record.pk}:{record.prompt_version}:{evidence.VERSION}'.encode()).hexdigest()[:12]
                        result = pipeline.apply(pipeline.ensure_organization(original.adapter), call, docs,
                                                fields, checked, SimpleNamespace(model=record.model), version,
                                                record.raw_output)
                        if result != 'unchanged':
                            setattr(job, result, getattr(job, result) + 1)
                        job.write(f'{call.slug}: {result} from extraction {pk}')
                except Exception as error:
                    failed += 1
                    message = f'extraction {pk}: failed: {error!r}'
                    job.write(message) if job else self.stdout.write(message)
            if job:
                job.failed = failed
                job.status = 'success' if not failed else 'failed' if failed == len(ids) else 'partial'
                job.finished_at = timezone.now()
                job.save()
            self.stdout.write(f'{original.adapter}: {len(ids) - failed}/{len(ids)} held calls pass')
            if not failed:
                recovered.append(original.adapter)
        if options['enable']:
            settings = PipelineSettings.objects.select_for_update().first()
            settings.adapters = [key for key in ADAPTERS if key in set(settings.adapters) | set(recovered)]
            settings.save(update_fields=['adapters'])
            self.stdout.write(f'Enabled {len(settings.adapters)}/{len(ADAPTERS)} adapters.')
