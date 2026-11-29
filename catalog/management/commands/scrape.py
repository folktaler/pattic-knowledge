import json
import signal
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from threading import Event, Thread

from django.db import connections
from django.core.management.base import BaseCommand, CommandError

from catalog.models import PipelineSettings
from catalog.adapters import ADAPTERS
from catalog.pipeline import run
from catalog.jobs import execute_next
from catalog import jobserver


class Command(BaseCommand):
    help = 'Run the adapters enabled in Settings → System (for cron). Each run is recorded as a Job.'

    def add_arguments(self, parser):
        parser.add_argument('adapters', nargs='*', help='Adapter keys (must be enabled unless discovering).')
        parser.add_argument('--queued', action='store_true', help='Process queued jobs only.')
        parser.add_argument('--watch', action='store_true', help='Keep polling the queue (requires --queued).')
        parser.add_argument('--concurrency', type=int, default=1, help='Concurrent queued sources (1–16).')
        parser.add_argument('--run', type=int, help='Job server run to heartbeat to (requires --queued).')
        parser.add_argument('--discover', action='store_true', help='Print discovered calls; no database writes or LLM requests.')

    def handle(self, adapters, **options):
        if (options['watch'] or options['run']) and not options['queued']:
            raise CommandError('--watch and --run require --queued')
        concurrency = options['concurrency']
        if not 1 <= concurrency <= 16 or (concurrency != 1 and not options['queued']):
            raise CommandError('--concurrency must be 1–16 and requires --queued')
        if options['queued']:
            if adapters or options['discover']:
                raise CommandError('--queued cannot be combined with adapter names or --discover')
            stop, done = Event(), Event()
            if options['run']:
                Thread(target=jobserver.heartbeat, args=(options['run'], stop, done), daemon=True).start()
            def consume():
                failed = False
                try:
                    while not stop.is_set():
                        try:
                            job = execute_next()
                        finally:
                            if concurrency > 1:
                                connections.close_all()
                        if job:
                            failed |= job.status != 'success'
                        elif options['watch']:
                            stop.wait(5)
                        else:
                            break
                    return failed
                finally:
                    if concurrency > 1:
                        connections.close_all()
            previous = signal.signal(signal.SIGTERM, lambda *_: stop.set()) if options['watch'] else None
            try:
                if concurrency == 1:
                    failed = consume()
                else:
                    self.stdout.write(f'Processing up to {concurrency} sources concurrently.')
                    with ThreadPoolExecutor(max_workers=concurrency) as pool:
                        try:
                            futures = [pool.submit(consume) for _ in range(concurrency)]
                            failed = any([future.result() for future in futures])
                        finally:
                            stop.set()
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
                if options['run']:
                    done.set()
                    jobserver.finish(options['run'])
            if failed and not options['watch']:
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
