import csv
from collections import Counter

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from pattic import public, searchwords
from pattic.choices import Kind
from pattic.models import KnowledgeItem, SearchText

from .ingest_source import GIVE_UP, service_failed
from .publish_drafts import EDITOR, held, with_editor

COLUMNS = ('page', 'group', 'title', 'title before', 'title after', 'description before', 'description after', 'result', 'searches')


class Command(BaseCommand):
    help = ('Write the search title and description of records and pages that have neither, one LLM call each. Never publishes: a record gets '
            'them in its draft. The other pages have no drafts, so theirs show at once. A question without an answer is left without, and so is '
            'a record whose original already ranks at the top for a search.')

    def add_arguments(self, parser):
        parser.add_argument('--searches', required=True, metavar='FILE', help='What "gsc.py page-query sc-domain:pattic.org 90" prints.')
        parser.add_argument('--keywords', metavar='FILE', help='Phrases for the deadlines and the pages that are not records: a table with the '
                                                              'columns page, phrase and volume, separated by tabs, eg: /law/fcra/.')
        parser.add_argument('--include', nargs='+', action='extend', default=[], metavar='SOURCE_ID',
                            help='Also these drafts, which publish_drafts holds back unless they are named, eg: book-5.')
        parser.add_argument('--only', choices=['records', 'pages'], help='pages: those that are not records, eg: a law area. They '
                                                                              'are written from published records, so publish those first.')
        parser.add_argument('--limit', type=int, help='Stop after this many.')
        parser.add_argument('--report', metavar='FILE', help='Write the text before and after of each one to this file, separated by tabs.')
        parser.add_argument('--preview', action='store_true', help='Write the texts to the report only. The LLM is asked, and its answers are kept '
                                                                   'for the real run.')
        parser.add_argument('--dry-run', action='store_true', help='Count the work. No LLM calls or database writes.')

    def handle(self, searches, keywords, include, only, limit, report, preview, dry_run, **options):
        self.searches = searchwords.Searches(searches)
        self.phrases = searchwords.keywords(keywords) if keywords else {}
        self.counts, self.usage, self.preview = Counter(), Counter(), preview
        work = [each for each in self.work(set(include)) if only is None or (each['group'] == 'pages') == (only == 'pages')]
        calls = [each for each in work if not each['result']][:limit]
        self.stdout.write(f'{len(calls):,} to write, with one LLM call each')
        for group, count in Counter(each['group'] for each in calls).items():
            self.stdout.write(f'  {group}: {count:,}')
        try:
            if not dry_run:
                self.write_all(calls)
        finally:
            for each in work:
                self.counts[each['result'].partition(':')[0] or 'not written yet'] += 1
            for result, count in self.counts.most_common():
                self.stdout.write(f'{result}: {count:,}')
            for name, count in sorted(self.usage.items()):
                self.stdout.write(f'  {name}: {count:,}')
            if report:
                with open(report, 'w', newline='') as file:
                    table = csv.writer(file, delimiter='\t', lineterminator='\n')
                    table.writerow(COLUMNS)
                    table.writerows([each[name] for name in COLUMNS] for each in work)
        if self.counts['failed']:
            raise CommandError(f'{self.counts["failed"]:,} failed. Run the command again for them.')

    def work(self, include):
        shown, waiting, sources, visible = [], {}, Counter(), set(public.items().values_list('pk', flat=True))
        for item in KnowledgeItem.objects.exclude(latest_revision=None).select_related('latest_revision').order_by('pk'):
            if item.source_values.get('missing') and item.pk not in visible:  # The source dropped it, and no visitor sees it.
                continue
            draft = item.get_latest_revision_as_object()
            sources[searchwords.address(draft.source_url)] += 1  # Also of a record that is held back: its page has searches for it.
            if draft.kind and (item.live or not held(item, draft, item.source_id in include)):
                shown.append(draft)
                waiting[item.pk] = EDITOR if with_editor(item) or item.latest_revision.user_id else ''
        shared = {page for page, count in sources.items() if count > 1}
        for draft in shown:
            url, group = draft.get_absolute_url(), 'deadlines' if draft.kind == Kind.DEADLINE else 'records'
            found = self.searches.of(draft, shared) if group == 'records' and draft.source_url else {}
            top = sorted(found, key=lambda query: -found[query][0])[:10]
            taken = searchwords.won(found)
            yield self.entry(url, group, draft.title, draft.seo_title, draft.search_description,
                             waiting[draft.pk] or ('left empty, no answer yet' if searchwords.unanswered(draft) else
                                                   f'left empty, the original ranks at the top: {"; ".join(taken)}' if taken else ''),
                             top if group == 'records' else self.phrases.get(url, [])[:30], draft=draft, revision=draft.latest_revision_id)
        known = {row.path: row for row in SearchText.objects.all()}
        for path, text in searchwords.pages():
            row = known.get(path) or SearchText(path=path)
            yield self.entry(path, 'pages', text.partition('\n')[0], row.seo_title, row.search_description, '', self.phrases.get(path, [])[:30],
                             text=text)

    @staticmethod
    def entry(page, group, title, before, described, result, searches, **values):
        return {'page': page, 'group': group, 'title': title, 'title before': before, 'title after': before, 'description before': described,
                'description after': described, 'result': 'has them already' if before or described else result, 'searches': '; '.join(searches),
                'phrases': searches, **values}

    def write_all(self, calls):
        in_a_row = 0
        for each in calls:
            draft = each.get('draft')
            try:
                title, description, reason, usage = searchwords.write(
                    searchwords.PROMPTS.get(draft.kind, searchwords.RECORD) if draft else searchwords.PAGE,
                    searchwords.record_text(draft) if draft else each['text'], each['phrases'],
                    *([searchwords.named(draft)] if draft else []))
            except Exception as error:
                each['result'] = f'failed: {error!r}'
                self.stderr.write(f'{each["page"]}: {error!r}')
                in_a_row = in_a_row + 1 if service_failed(error) else 0
                if in_a_row == GIVE_UP:
                    raise CommandError(f'Stopped after {GIVE_UP} failures in a row.') from error
                continue
            in_a_row = 0
            self.usage.update(usage)
            each['result'] = f'refused: {reason}' if reason else self.save(each, title, description)
            if each['result'] in ('written', 'not saved'):
                each.update({'title after': title, 'description after': description})
        cache.clear()  # Pages kept for anonymous readers.

    def save(self, each, title, description):
        if self.preview:
            return 'not saved'
        # Read again: an editor may have saved it since the run began.
        if not (draft := each.get('draft')):
            texts = {'seo_title': title, 'search_description': description}
            row, created = SearchText.objects.get_or_create(path=each['page'], defaults=texts)
            empty = SearchText.objects.filter(pk=row.pk, seo_title='', search_description='')
            return 'written' if created or empty.update(**texts) else 'changed during the run'
        with transaction.atomic():
            item = KnowledgeItem.objects.select_for_update().get(pk=draft.pk)
            if item.latest_revision_id != each['revision']:
                return 'changed during the run'
            draft.seo_title, draft.search_description = title, description
            draft.save_revision(automated=True, clean=False)
            KnowledgeItem.objects.filter(pk=item.pk).update(source_values={**item.source_values, 'search': [title, description]})
        return 'written'
