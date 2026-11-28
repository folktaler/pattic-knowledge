"""Reclassify categories from stored extractions and documents, without fetching sources or re-extracting."""
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from catalog import categories, choices as c
from catalog.adapters import ADAPTERS
from catalog.jobs import RUN_LOCK
from catalog.models import Category, PipelineSettings, Scheme
from catalog.text import document_context


class Command(BaseCommand):
    help = 'Reclassify scheme categories from stored extractions; dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('adapters', nargs='*')
        parser.add_argument('--apply', action='store_true', help='Publish changed categories.')
        parser.add_argument('--stale', action='store_true', help='Only schemes whose stored classification is outdated.')
        parser.add_argument('--workers', type=int, default=1, help='Concurrent LLM requests (mind the provider\'s concurrency limit).')

    def handle(self, adapters, **options):
        if set(adapters) - ADAPTERS.keys():
            raise CommandError('Unknown adapter.')
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(%s)', [RUN_LOCK])
            if not cursor.fetchone()[0]:
                raise CommandError('A pipeline is running; retry when it finishes.')
        try:
            self.run(adapters or list(ADAPTERS), **options)
        finally:
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_unlock(%s)', [RUN_LOCK])

    def run(self, keys, apply, stale, workers, **options):
        settings = PipelineSettings.load()
        work = []
        for key in keys:
            adapter = ADAPTERS[key](None)
            for scheme in Scheme.objects.filter(organization__slug=adapter.organization['slug'], live=True):
                last = scheme.extractions.filter(status=c.ExtractionStatus.APPLIED).first()
                if last and not (stale and (last.evidence.get('categories') or {}).get('version') ==
                                 categories.signature(adapter, scheme.name, settings.model)):
                    work.append((adapter, scheme, last))

        def classify(item):
            adapter, scheme, last = item
            if fixed := categories.fixed(adapter, scheme.name):
                return fixed, None
            docs = list(last.documents.all())
            context = f'Funder: {adapter.organization["name"]}\nCall: {scheme.name}\n\n{document_context(docs)}'
            summary = {name: getattr(scheme, name) for name in ('excerpt', 'description', 'eligibility_description')}
            return categories.classify(settings, adapter, scheme.name, summary, context)[:2]

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(classify, item): item for item in work}
            for future in as_completed(futures):
                adapter, scheme, last = futures[future]
                try:
                    self.update(scheme, last, *future.result(), apply=apply)
                except Exception as error:
                    self.stderr.write(f'{scheme.pk} {scheme.slug}: failed: {error!r}')

    def update(self, scheme, last, slugs, record, apply):
        current = sorted(scheme.categories.values_list('slug', flat=True))
        if current == slugs:
            note = 'unchanged'
        elif 'categories' in scheme.protected_fields:
            note = f'protected; would be {slugs}'
        elif scheme.locked or scheme.has_unpublished_changes:
            note = f'locked or draft; would be {slugs}'
        else:
            note = f'{current} → {slugs}'
            if apply:
                with transaction.atomic():
                    scheme.categories = list(Category.objects.filter(slug__in=slugs))
                    scheme.save_revision(automated=True).publish()
        if apply:
            # Keep the stored extraction in step, so later runs compare and reuse the new classification.
            last.output['categories'] = slugs
            if record:
                last.evidence['categories'] = record
            last.save(update_fields=['output', 'evidence'])
        self.stdout.write(f'{scheme.pk} {scheme.slug}: {note}')
