from django.core.management.base import BaseCommand, CommandError

from catalog.models import PipelineSettings
from catalog.pipeline import run


class Command(BaseCommand):
    help = 'Run the adapters enabled in Settings → Pipeline (for cron). Each run is recorded as a Job.'

    def add_arguments(self, parser):
        parser.add_argument('adapters', nargs='*', help='Run only these enabled adapters.')

    def handle(self, adapters, **options):
        enabled = PipelineSettings.load().adapters
        if unknown := set(adapters) - set(enabled):
            raise CommandError(f'Not enabled in Settings → Pipeline: {", ".join(sorted(unknown))}')
        failed = [key for key in adapters or enabled if run(key).status != 'success']
        if failed:
            raise CommandError(f'Adapters with failures: {", ".join(failed)}')
