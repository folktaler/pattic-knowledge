import time
from contextlib import contextmanager
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import Max, Q
from django.utils import timezone

from pattic.models import Contributor, JobListing, KnowledgeItem, PublishRun, SourceRecord, Translation

from . import ingest_source

LOCK = 743820  # Of the database, beside those in catalog.jobs. It goes with the connection, so a run that is killed leaves none behind.
# The small ones first: a source that returns everything as changed then uses up the limit last.
ORDER = ('jobs', 'newsletter', 'forum', 'library')
# An ordinary day needs about 10, and a call costs less than one US cent on average. The item that reaches the limit is finished: an FAQ page
# can add about 150 more.
MAX_CALLS = 150
COLUMNS = ('read', 'new', 'changed', 'drafted', 'published', 'waiting', 'failed')
MESSAGE = 250  # Windmill passes on the last 400 characters of a failed run, and systemd adds lines of its own.


@contextmanager
def only_one():
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)', [LOCK])
        if not cursor.fetchone()[0]:
            raise CommandError('Another daily run is still going. Nothing was done.')
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s)', [LOCK])


def attempt(command, *args, **options):
    """The error that the command ended with, or None. What it prints is dropped: it has the titles of anonymous questions."""
    try:
        call_command(command, *args, stdout=StringIO(), stderr=StringIO(), **options)
    except Exception as error:
        return error


def why(error):
    """Only an error about a service is quoted. One about an item can quote the item."""
    return f'{type(error).__name__}: {error}'[:120] if ingest_source.service_failed(error) else type(error).__name__


def last(model):
    return model.objects.aggregate(last=Max('pk'))['last'] or 0


def known(source):
    """The items read so far. A question or a deadline comes with its page."""
    return SourceRecord.objects.filter(source=source).exclude(source_id__contains='#').count()


class Command(BaseCommand):
    help = ('The daily run: read the four sources, publish the drafts that pass the checks, translate what is new. One run at a time, and safe to '
            'run again. Ends with an error when a step failed.')

    def add_arguments(self, parser):
        parser.add_argument('--max-calls', type=int, default=MAX_CALLS, help='LLM calls for all sources together. Once they are used up, nothing is '
                                                                             'published and the next run reads on. Default: %(default)s.')

    def handle(self, max_calls, **options):
        with only_one():
            problems = self.run(max_calls)
        if problems:
            raise CommandError('; '.join(problems)[:MESSAGE])

    def run(self, max_calls):
        start, rows, problems, calls, broken, limited = time.monotonic(), {}, [], 0, 0, False
        published, translated = last(PublishRun), last(Translation)
        for source in ORDER:
            before, reader = known(source), ingest_source.Command()
            error = attempt(reader, source, max_calls=max(0, max_calls - calls))
            counts = reader.ingest.counts if reader.ingest else {}
            calls += counts.get('LLM calls', 0)
            limited, broken = limited or reader.limited, broken + bool(error)
            new = known(source) - before
            rows[source] = {'read': reader.read, 'new': new, 'changed': max(0, reader.done - new), 'failed': len(reader.failed),
                            'drafted': counts.get('records created', 0) + counts.get('records updated', 0)}
            if reader.failed:
                problems.append(f'{source}: {len(reader.failed)} failed, such as ' + ', '.join(
                    f'{source_id} ({why(each)})' for source_id, each in list(reader.failed.items())[:2]))
            elif reader.limited:
                problems.append(f'{source}: stopped at the limit of {max_calls} LLM calls')
            elif error:
                problems.append(f'{source}: {error}')
        # One source that cannot be read does not hold up the others.
        skipped = ('the limit was reached, so somebody has to look first' if limited else
                   'no source was read without an error' if broken == len(ORDER) else '')
        if not skipped and (error := attempt('publish_drafts', '--apply')):
            skipped = 'it failed'
            problems.append(f'publish: {why(error)}')
        if not skipped and (error := attempt('translate_records', 'all')):
            problems.append(f'translate: {error}')
        cache.clear()  # Pages kept for anonymous readers, also when only a job has changed.
        self.report(rows, published, translated, skipped, calls, max_calls, time.monotonic() - start)
        return problems

    def report(self, rows, published, translated, skipped, calls, max_calls, seconds):
        runs = list(PublishRun.objects.filter(pk__gt=published))
        done = {model: {row['id'] for run in runs for row in run.records if row['model'] == model.__name__}
                for model in (KnowledgeItem, JobListing, Contributor)}
        self.stdout.write(''.join(['source'.ljust(12), *(name.rjust(10) for name in COLUMNS)]))
        for source, row in rows.items():
            if source == 'jobs':  # One that is over waits for nobody.
                records = JobListing.objects.filter(Q(closes_at=None) | Q(closes_at__gt=timezone.now()), left_feed_at=None)
            else:
                records = KnowledgeItem.objects.filter(source=source)
            row['published'] = records.filter(pk__in=done[records.model]).count()
            row['waiting'] = records.filter(has_unpublished_changes=True).count()
            self.stdout.write(''.join([source.ljust(12), *(str(row[name]).rjust(10) for name in COLUMNS)]))
        if skipped:
            self.stdout.write(f'Not published and not translated: {skipped}.')
        for run in runs:
            self.stdout.write(f'Contributors published: {len(done[Contributor])}. To undo: python manage.py publish_drafts --undo {run.pk}')
        self.stdout.write(f'Sentences translated: {Translation.objects.filter(pk__gt=translated).count():,}. LLM calls: {calls} of {max_calls}. '
                          f'Seconds: {seconds:.0f}')
