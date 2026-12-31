from django.core.management.base import BaseCommand, CommandError
from django.conf import settings

from pattic import public, translation
from pattic.models import Translation


class Command(BaseCommand):
    help = ('Translate the public records with Bhashini, for their PDFs. A sentence that has a translation is not sent again. Lists the records '
            'that are not offered in the language because a number, name, code or fixed term was lost.')

    def add_arguments(self, parser):
        parser.add_argument('language', choices=[*translation.LANGUAGES, 'all'], help='"all" takes one language after another.')
        parser.add_argument('--slugs', nargs='+', metavar='SLUG', help='Only these records.')
        parser.add_argument('--dry-run', action='store_true', help='Count the work. Nothing is sent or saved.')

    def handle(self, language, slugs, dry_run, **options):
        if not (settings.PATTIC_BHASHINI_KEY or dry_run):
            raise CommandError('PATTIC_BHASHINI_KEY is not set.')
        rows = public.with_details(public.items()).order_by('pk')
        if slugs:
            rows = rows.filter(slug__in=slugs)
            if unknown := set(slugs) - {item.slug for item in rows}:
                raise CommandError(f'No public record: {", ".join(sorted(unknown))}')
        for each in translation.LANGUAGES if language == 'all' else [language]:
            if language == 'all':
                self.stdout.write(f'== {each}')
            self.translate(each, rows, dry_run)

    def translate(self, language, rows, dry_run):
        words, wanted = translation.Words(language), {}
        for item in rows:
            words.missing = set()
            words.read(item)
            wanted[item] = words.missing
        sources = {source: translation.key(language, source) for source in sorted(set().union(*wanted.values()))}
        kept = dict(Translation.objects.filter(language=language, key__in=sources.values()).values_list('source', 'text'))
        new = [source for source in sources if source not in kept]
        self.stdout.write(f'{len(rows):,} records, {len(sources):,} sentences, {len(new):,} to send ({sum(map(len, new)):,} characters)')
        if dry_run:
            return
        for batch in translation.batches(new):
            try:
                found = translation.translate(language, batch)
            except translation.TranslationError as error:
                raise CommandError(f'Bhashini: {error}. What it answered before is kept. Run the command again for the rest.') from error
            Translation.objects.bulk_create([Translation(language=language, key=sources[source], source=source, text=text)
                                             for source, text in found.items()], ignore_conflicts=True)
            kept.update(found)
        lost = {source: reason for source in sources if (reason := translation.problem(language, source, kept[source]))}
        held = {item: sorted(sentences & lost.keys()) for item, sentences in wanted.items() if sentences & lost.keys()}
        self.stdout.write(f'{len(wanted) - len(held):,} records are offered, {len(held):,} are not. {len(lost):,} sentences failed the check.')
        for item, sentences in held.items():
            self.stdout.write(item.slug)
            for source in sentences:
                self.stdout.write(f'  {lost[source]}\n    {source}\n    {kept[source]}')
