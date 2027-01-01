import time

from django.core.management.base import BaseCommand, CommandError
from django.conf import settings
from django.db import transaction

from pattic import public, translation
from pattic.models import Translation


class Command(BaseCommand):
    help = ('Translate the public records with Bhashini, for their PDFs. A sentence that has a translation is not sent again, except '
            'once more after a change to the checks that it fails. Lists the records that are not offered in the language because a number, name, code, '
            'fixed term or "not" was lost.')
    left = 0  # Sentences that --seconds left for the next run, for daily_run.

    def add_arguments(self, parser):
        parser.add_argument('language', choices=[*translation.LANGUAGES, 'all'], help='"all" takes one language after another, without those that are held.')
        parser.add_argument('--slugs', nargs='+', metavar='SLUG', help='Only these records.')
        parser.add_argument('--seconds', type=int, help='Send nothing more after this time. The sentences that are left are no error: the next run '
                                                        'sends them.')
        parser.add_argument('--dry-run', action='store_true', help='Count the work. Nothing is sent or saved.')

    def handle(self, language, slugs, seconds, dry_run, **options):
        self.deadline = float('inf') if seconds is None else time.monotonic() + seconds
        if not (settings.PATTIC_BHASHINI_KEY or dry_run):
            raise CommandError('PATTIC_BHASHINI_KEY is not set.')
        rows = public.with_details(public.items()).order_by('pk')
        if slugs:
            rows = rows.filter(slug__in=slugs)
            if unknown := set(slugs) - {item.slug for item in rows}:
                raise CommandError(f'No public record: {", ".join(sorted(unknown))}')
        failed = {}
        for each in translation.OFFERED if language == 'all' else [language]:
            if language == 'all':
                self.stdout.write(f'== {each}')
            try:
                self.translate(each, rows, dry_run)
            except translation.TranslationError as error:
                self.stdout.write(f'Stopped: {error}')
                failed[each] = error
        if failed:
            raise CommandError(f'Bhashini: {"; ".join(f"{each}: {error}" for each, error in failed.items())}. What it answered before is kept. '
                               'Run the command again for the rest.')

    def translate(self, language, rows, dry_run):
        words, wanted = translation.Words(language), {}
        for item in rows:
            words.missing = set()
            words.read(item)
            wanted[item] = words.missing
        sources = {source: translation.key(language, source) for source in sorted(set().union(*wanted.values()))}
        failed = {source: translation.failed_key(language, source) for source in sources}
        kept = {}
        for source, key, text in Translation.objects.filter(language=language, key__in=[*sources.values(), *failed.values()]).values_list('source', 'key', 'text'):
            # One that failed before the checks changed is sent again.
            if key == failed[source] or not translation.problem(language, source, text):
                kept[source] = text
        new = [source for source in sources if source not in kept]
        self.stdout.write(f'{len(rows):,} records, {len(sources):,} sentences, {len(new):,} to send ({sum(map(len, new)):,} characters)')
        if dry_run:
            return
        for batch in translation.batches(new):
            if time.monotonic() >= self.deadline:
                break
            found = translation.translate(language, batch)
            with transaction.atomic():
                Translation.objects.filter(language=language, source__in=batch).delete()
                Translation.objects.bulk_create([
                    Translation(language=language, source=source, text=text,
                                key=(failed if translation.problem(language, source, text) else sources)[source])
                    for source, text in found.items()], ignore_conflicts=True)
            kept.update(found)
        if left := sum(source not in kept for source in new):
            self.left += left
            self.stdout.write(f'Out of time. Left for the next run: {left:,} sentences.')
            return
        lost = {source: reason for source in sources if (reason := translation.problem(language, source, kept[source]))}
        held = {item: sorted(sentences & lost.keys()) for item, sentences in wanted.items() if sentences & lost.keys()}
        self.stdout.write(f'{len(wanted) - len(held):,} records are offered, {len(held):,} are not. {len(lost):,} sentences failed the check.')
        for item, sentences in held.items():
            self.stdout.write(item.slug)
            for source in sentences:
                self.stdout.write(f'  {lost[source]}\n    {source}\n    {kept[source]}')
