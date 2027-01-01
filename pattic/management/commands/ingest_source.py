import re
from collections import Counter
from http.client import HTTPException

from django.core.management.base import BaseCommand, CommandError
from django.db import InterfaceError, OperationalError

from catalog import llm
from pattic.choices import Kind
from pattic.ingest import Ingest, closed, source_text
from pattic.models import JobListing, SourceRecord
from pattic.questions import QUESTION, cut
from pattic.sources import SOURCES
from pattic.sources.jobs import JOB

GIVE_UP = 3  # Failures in a row that are not about the item.
# LLM errors about one item: too long, refused, or answered in a way that cannot be read.
ITEM_ERROR = re.compile(r'LLM request exceeds|HTTP 413|HTTP 400:.*too long|stop_reason|Malformed|No output text', re.S)


def service_failed(error):
    """Whether the next item would fail too: no key, no access, no credit, a rate limit, an outage."""
    if isinstance(error, llm.LLMError):
        return not ITEM_ERROR.match(str(error))
    return isinstance(error, (OSError, HTTPException, OperationalError, InterfaceError))


class ItemsFailed(CommandError):
    """Every item was tried, or too many failed in a row. Which ones is in `failed`."""


class LimitReached(CommandError):
    """Every item went well, and --max-calls left some for the next run."""


class Command(BaseCommand):
    help = 'Draft records from one source with the LLM step. Never publishes. Unchanged items make no LLM call.'
    # How far it came, for daily_run, also when it stopped with an error.
    ingest, read, done, failed, left = None, 0, 0, {}, 0

    def add_arguments(self, parser):
        parser.add_argument('source', choices=SOURCES)
        parser.add_argument('--limit', type=int, help='Stop after this many new or changed items, not counting any that '
                                                              'failed. An FAQ page is one item.')
        parser.add_argument('--max-calls', type=int, help='Once this many LLM calls were made, leave the items that need another, and end with '
                                                          'an error that counts them. One FAQ page can make more than a hundred.')
        parser.add_argument('--ids', nargs='+', default=[], metavar='ID', help='Read only these source IDs, eg: 118 or page-82.')
        parser.add_argument('--force', action='store_true', help='Read unchanged items again. Identical LLM requests are '
                                                                 'still answered from the stored responses, but after a change to the '
                                                                 'prompts or law areas the drafts are worded anew.')
        parser.add_argument('--not-asker', nargs='+', default=[], metavar='DETAIL', help='With --ids: names or numbers that were wrongly taken to '
                                                                 'identify the anonymous asker of these topics. Reads the topics again, and '
                                                                 'later runs remember it.')
        parser.add_argument('--asker', nargs='+', default=[], metavar='DETAIL', help='With --ids: names or numbers that do identify the '
                                                                 'anonymous asker of these topics, eg: one given to --not-asker by mistake. '
                                                                 'Reads the topics again, and later runs remember it.')
        parser.add_argument('--bring-back', nargs='+', default=[], metavar='ID', help='Read these source IDs again although somebody deleted their '
                                                                  'records, eg: 118, page-82 or page-82#heading. Reads nothing else.')
        parser.add_argument('--dry-run', action='store_true', help='Count the work. No LLM calls or database writes.')

    def handle(self, source, limit, max_calls, ids, force, not_asker, asker, bring_back, dry_run, **options):
        if (not_asker or asker) and not ids:
            raise CommandError('--not-asker and --asker need --ids: a name can be the asker\'s in another topic.')
        adapter = SOURCES[source](None)
        if bring_back:
            if ids or dry_run:
                raise CommandError('--bring-back does not go with --ids or --dry-run.')
            records = SourceRecord.objects.filter(source=source)
            deleted = records.filter(source_id__in=bring_back, deleted=True)
            if unknown := set(bring_back) - set(deleted.values_list('source_id', flat=True)):
                raise CommandError(f'No deleted record of: {", ".join(sorted(unknown))}')
            deleted.update(deleted=False, fingerprint='')
            ids = {source_id.split('#')[0] for source_id in bring_back}  # A question or deadline comes with its page.
            records.filter(source_id__in=ids).update(fingerprint='')
        adapter.only = set(ids)
        ingest = self.ingest = Ingest(adapter, force=force or bool(not_asker or asker), not_asker=not_asker, asker=asker)
        self.failed, in_a_row, expected = {}, 0, Counter()
        items = adapter.calls()
        while limit is None or self.done < limit:
            if (item := next(items, None)) is None:
                break
            if dry_run:
                self.done += self.count(ingest, item, expected)
                continue
            if max_calls is not None and ingest.counts['LLM calls'] >= max_calls and ingest.needs_call(item):
                self.left += 1
                continue
            self.read += 1
            try:
                self.done += ingest.process(item)
                in_a_row = 0
            except Exception as error:
                in_a_row += service_failed(error)
                self.failed[item.source_id] = error
                self.stderr.write(f'{item.source_id} {item.title}: {error!r}')
                if in_a_row == GIVE_UP:
                    self.stderr.write(f'Stopped after {GIVE_UP} failures in a row.')
                    break
        if hasattr(adapter, 'listed') and not dry_run:
            ingest.follow_feed(adapter.listed)
        self.report(ingest, adapter, self.done, expected, dry_run)
        if self.failed:
            raise ItemsFailed(f'Items that failed: {", ".join(self.failed)}')
        if self.left:
            raise LimitReached(f'Limit of {max_calls} LLM calls reached. Left for the next run: {self.left} items.')

    def count(self, ingest, item, expected):
        if ingest.unchanged(item):
            ingest.counts['unchanged'] += 1
            return False
        if item.kind == JOB:
            if (listed := JobListing.objects.filter(source_id=item.source_id).exists()) or closed(item):
                expected['jobs that need no call'] += 1
                return listed
            expected['classify'] += 1
        elif item.kind == Kind.QA and item.html:
            _, headings = cut(item.html, item.source_url, ingest.adapter.markdown)
            expected['classify'] += 1
            expected['extract'] += sum(bool(QUESTION.match(heading.title)) for heading in headings.values()) or 1
        else:
            expected['classify'] += bool(item.options)
            expected['extract'] += 1 + (Kind.COURSE in (item.kind, *item.options))  # A course may need one for its dates.
        if len(source_text(item).encode()) > llm.MAX_REQUEST_BYTES:
            self.stdout.write(f'too long for one LLM request: {item.source_id} {item.title}')
        return True

    def report(self, ingest, adapter, done, expected, dry_run):
        self.stdout.write(f'{adapter.source}: {done} new or changed items')
        for reason, count in [*adapter.left_out.items(), *ingest.counts.items()]:
            self.stdout.write(f'  {reason}: {count}')
        if dry_run:
            self.stdout.write(f'  LLM calls a real run would make, at most: {expected["classify"]} to classify, '
                              f'about {expected["extract"]} to extract')
            return
        self.stdout.write(f'  LLM calls made: {ingest.counts["LLM calls"]}')
        for name, count in sorted(ingest.usage.items()):
            self.stdout.write(f'  {name}: {count:,}')
        for title, rows in [('Review list', ingest.review), ('Evidence notes', ingest.notes)]:
            if rows:
                self.stdout.write(f'{title}:')
            for source_id, name, note in rows:
                self.stdout.write(f'  {source_id}  {name}: {note}')
