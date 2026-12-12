from django.core.management.base import BaseCommand

from web.exports import export_path, generate_export


class Command(BaseCommand):
    help = 'Export public institutions and active grants to media/exports/data.zip.'

    def add_arguments(self, parser):
        parser.add_argument('--max-age', type=int, default=0,
                            help='Skip generation if the existing ZIP is younger than this many seconds.')

    def handle(self, **options):
        generated = generate_export(max_age=options['max_age'])
        self.stdout.write(f'{"Generated" if generated else "Still fresh:"} {export_path()}')
