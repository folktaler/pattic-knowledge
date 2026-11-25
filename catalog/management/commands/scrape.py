import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError

from catalog.models import PipelineSettings
from catalog.adapters import ADAPTERS
from catalog.pipeline import run


class Command(BaseCommand):
    help = 'Run the adapters enabled in Settings → System (for cron). Each run is recorded as a Job.'

    def add_arguments(self, parser):
        parser.add_argument('adapters', nargs='*', help='Adapter keys (must be enabled unless discovering).')
        parser.add_argument('--discover', action='store_true', help='Print discovered calls; no database writes or LLM requests.')

    def handle(self, adapters, **options):
        enabled = list(ADAPTERS) if options['discover'] else PipelineSettings.load().adapters
        if unknown := set(adapters) - set(enabled):
            raise CommandError(f'Not enabled in Settings → System: {", ".join(sorted(unknown))}')
        if options['discover']:
            for key in adapters or enabled:
                calls = list(ADAPTERS[key](None).calls())
                self.stdout.write(json.dumps({'adapter': key, 'calls': [asdict(call) for call in calls]}, default=str))
            return
        failed = [key for key in adapters or enabled if run(key).status != 'success']
        if failed:
            raise CommandError(f'Adapters with failures: {", ".join(failed)}')
