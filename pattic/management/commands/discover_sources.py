from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError

from pattic.choices import Kind
from pattic.sources import SOURCES


class Command(BaseCommand):
    help = 'List what each source holds. No LLM requests or database writes.'

    def add_arguments(self, parser):
        parser.add_argument('sources', nargs='*', help=f'Any of: {", ".join(SOURCES)}. All by default.')
        parser.add_argument('--samples', type=int, default=3, help='Titles to print for each kind.')

    def handle(self, sources, **options):
        if unknown := set(sources) - set(SOURCES):
            raise CommandError(f'Unknown source: {", ".join(sorted(unknown))}')
        failed = []
        for key in sources or SOURCES:
            try:
                adapter = SOURCES[key](None)
                items = list(adapter.calls())
                if len({item.slug for item in items}) != len(items):
                    raise ValueError('The source listed duplicate items.')
            except Exception as error:
                self.stderr.write(f'{key}: failed: {error!r}')
                failed.append(key)
                continue
            self.stdout.write(f'{key}: {len(items)} items, {sum(len(item.text) for item in items):,} characters of text, '
                              f'{sum(not item.text for item in items)} without text')
            for reason, count in adapter.left_out.items():
                self.stdout.write(f'  left out, {reason}: {count}')
            kinds = defaultdict(list)
            for item in items:
                kinds[item.kind].append(item)
            for kind, group in sorted(kinds.items()):
                self.stdout.write(f'  {Kind(kind).label if kind else "No kind"}: {len(group)}')
                for item in group[:max(options['samples'], 0)]:
                    self.stdout.write(f'    {item.slug}  {item.updated_at:%Y-%m-%d}  {item.title}')
        if failed:
            raise CommandError(f'Sources with failures: {", ".join(failed)}')
