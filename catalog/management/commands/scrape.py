import json
import time
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError

from catalog.models import PipelineSettings
from catalog.adapters import ADAPTERS
from catalog.pipeline import run
from catalog.jobs import execute_next


class Command(BaseCommand):
    help = 'Run the adapters enabled in Settings → System (for cron). Each run is recorded as a Job.'

    def add_arguments(self, parser):
        parser.add_argument('adapters', nargs='*', help='Adapter keys (must be enabled unless discovering).')
        parser.add_argument('--queued', action='store_true', help='Process queued jobs only.')
        parser.add_argument('--watch', action='store_true', help='Keep polling the queue (requires --queued).')
        parser.add_argument('--discover', action='store_true', help='Print discovered calls; no database writes or LLM requests.')

    def handle(self, adapters, **options):
        if options['watch'] and not options['queued']:
            raise CommandError('--watch requires --queued')
        if options['queued']:
            if adapters or options['discover']:
                raise CommandError('--queued cannot be combined with adapter names or --discover')
            failed = False
            while True:
                job = execute_next()
                if job:
                    failed |= job.status != 'success'
                elif options['watch']:
                    time.sleep(5)
                else:
                    break
            if failed:
                raise CommandError('Some queued jobs failed; see Pipeline → Jobs.')
            return
        enabled = list(ADAPTERS) if options['discover'] else PipelineSettings.load().adapters
        if unknown := set(adapters) - set(enabled):
            raise CommandError(f'Not enabled in Settings → System: {", ".join(sorted(unknown))}')
        if options['discover']:
            for key in adapters or enabled:
                calls = list(ADAPTERS[key](None).calls())
                self.stdout.write(json.dumps({'adapter': key, 'calls': [asdict(call) for call in calls]}, default=str))
            return
        failed = []
        for key in adapters or enabled:
            job = run(key)
            if job.status in ('queued', 'running'):
                self.stdout.write(f'{key}: job #{job.pk} is {job.status}; the queue worker will finish it.')
            elif job.status != 'success':
                failed.append(key)
        if failed:
            raise CommandError(f'Adapters with failures: {", ".join(failed)}')
