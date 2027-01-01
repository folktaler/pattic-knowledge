from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import SimpleTestCase, override_settings

from . import extract
from .management.commands import daily_run
from .models import JobListing, KnowledgeItem, PublishRun, SourceRecord
from .sources import SOURCES
from .test_ingest import NOW, IngestTestCase, draft


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'pattic-daily'}})
class DailyRunTests(IngestTestCase):
    def setUp(self):
        super().setUp()
        self.answers[extract.EXTRACT] = draft(posts=[2], short_answer='Apply under section 16.')
        self.items, self.steps, self.broken, self.left = {source: [] for source in SOURCES}, [], {}, 0
        for source, adapter in SOURCES.items():
            self.enterContext(patch.object(adapter, '__init__', lambda adapter, job: None))
            self.enterContext(patch.object(adapter, 'left_out', {}, create=True))
            self.enterContext(patch.object(adapter, 'calls', lambda adapter, source=source: self.read(source)))
        real = call_command

        def step(command, *args, **options):
            name = command if isinstance(command, str) else args[0] if args[0] in SOURCES else 'translate_records'
            self.steps.append(name)
            if name in self.broken and name not in SOURCES:
                raise self.broken[name]
            if name == 'translate_records':  # Bhashini.
                self.seconds, command.left = options['seconds'], self.left
            else:
                real(command, *args, **options)

        self.enterContext(patch.object(daily_run, 'call_command', side_effect=step))

    def read(self, source):
        if source in self.broken:
            raise self.broken[source]
        yield from self.items[source]

    def topics(self, *numbers):
        return [self.topic(source_id=str(n), title=f'How to renew, {n}?', text=f'Apply under section 16, says Ravi. {n}') for n in numbers]

    def daily(self, *options):
        out, self.steps = StringIO(), []
        try:
            call_command('daily_run', *options, stdout=out)
        except CommandError as error:
            return out.getvalue(), str(error)
        return out.getvalue(), ''

    def row(self, out, source):
        return next(line for line in out.splitlines() if line.startswith(source)).split()[1:]

    def test_it_reads_then_publishes_then_translates_and_can_run_again(self):
        self.assertEqual(set(daily_run.ORDER), set(SOURCES))
        self.items['forum'] = self.topics(1, 2)
        cache.set('home', 'kept')
        out, error = self.daily()
        self.assertEqual((self.steps, error), ([*daily_run.ORDER, 'publish_drafts', 'translate_records'], ''))
        self.assertEqual(self.row(out, 'forum'), ['2', '2', '0', '2', '2', '0', '0'])
        self.assertEqual((KnowledgeItem.objects.filter(live=True).count(), cache.get('home')), (2, None))
        calls = len(self.calls)
        self.items['forum'] = [*self.topics(1), self.topic(source_id='2', title='How to renew, 2?', text='Apply under section 16, says Ravi, again.')]
        self.answers[extract.EXTRACT] = draft(title='Another title?', posts=[2], short_answer='Apply under section 16.')
        out, _ = self.daily()
        self.assertEqual(self.row(out, 'forum'), ['2', '0', '1', '1', '1', '0', '0'])
        before = len(self.calls)
        self.assertGreater(before, calls)
        out, error = self.daily()
        self.assertEqual((self.row(out, 'forum'), len(self.calls), PublishRun.objects.count(), error), (['2', '0', '0', '0', '0', '0', '0'], before, 2, ''))

    def test_new_jobs_go_onto_the_jobs_page_by_themselves(self):
        self.answers[extract.RELEVANCE] = {'area': 'accounts', 'quote': 'Keep the books'}
        self.items.update(jobs=[self.job('1'), self.job('2', text='Keep the books of a school')], forum=self.topics(1))
        self.enterContext(patch.object(SOURCES['jobs'], 'listed', {'1', '2'}, create=True))
        waiting = JobListing.objects.create(source_id='2', title='Waiting since before', area='audit', source_url='https://aikyamjobs.org/jobs/2', live=False)
        waiting.save_revision()
        self.client.get('/jobs/')  # So that a page kept from before the run would show.
        out, error = self.daily()
        self.assertEqual((error, self.row(out, 'jobs'), self.row(out, 'forum')), ('', ['2', '2', '0', '2', '2', '0', '0'], ['1', '1', '0', '1', '1', '0', '0']))
        self.assertIn('Contributors published: 1.', out)
        self.assertContains(self.client.get('/jobs/'), 'Accountant', count=2)
        JobListing.objects.get(source_id='1').unpublish()
        out, _ = self.daily()
        self.assertEqual((self.row(out, 'jobs')[4:6], JobListing.open_now().count()), (['0', '1'], 1))  # It waits for an editor.

    def test_a_second_copy_does_nothing(self):
        other = connection.copy()
        try:
            with other.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_lock(%s)', [daily_run.LOCK])
            self.assertEqual(self.daily(), ('', 'Another daily run is still going. Nothing was done.'))
            self.assertEqual(self.steps, [])
        finally:
            other.close()
        self.assertEqual(self.daily()[1], '')
        with connection.cursor() as cursor:  # The lock is given back.
            cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s", [daily_run.LOCK])
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_a_source_that_fails_holds_up_no_other_and_ends_with_an_error(self):
        self.broken['newsletter'] = URLError('no route')
        self.items['forum'] = self.topics(1)
        out, error = self.daily()
        self.assertIn('newsletter: <urlopen error no route>', error)
        self.assertEqual((self.steps[-2:], KnowledgeItem.objects.get().live), (['publish_drafts', 'translate_records'], True))

    def test_nothing_is_published_when_no_source_could_be_read(self):
        self.broken = {source: URLError('no route') for source in SOURCES}
        out, error = self.daily()
        self.assertEqual(self.steps, [*daily_run.ORDER])
        self.assertIn('Not published and not translated', out)
        self.assertIn('jobs: ', error)

    def test_nothing_is_translated_when_publishing_failed(self):
        self.broken['publish_drafts'] = ValueError('How to renew?')
        cache.set('home', 'kept')
        out, error = self.daily()
        self.assertEqual((self.steps[-1], error, cache.get('home')), ('publish_drafts', 'publish: ValueError', None))

    def test_a_failed_translation_gives_an_error(self):
        self.broken['translate_records'] = CommandError('Bhashini: hi: timed out.')
        self.assertEqual(self.daily()[1], 'translate: Bhashini: hi: timed out.')

    def test_an_item_that_fails_is_named_by_its_number_only(self):
        self.items['forum'] = self.topics(1, 2)
        answers = iter([ValueError('Asha of Helpful Trust')])
        good = draft(posts=[2], short_answer='Apply under section 16.')

        def answer(text):
            for error in answers:
                raise error
            return {'identifying': [], **good}

        self.answers[extract.ANONYMOUS] = answer
        out, error = self.daily()
        self.assertEqual(error, 'forum: 1 failed, such as 1 (ValueError)')
        self.assertNotIn('Asha', out)
        self.assertEqual(self.row(out, 'forum'), ['2', '1', '0', '1', '1', '0', '1'])

    def test_the_limit_is_for_all_sources_together_and_holds_nothing_back(self):
        self.items.update(forum=self.topics(1, 2, 3), library=self.topics(4))  # Two calls each: one to sort, one to read.
        out, error = self.daily('--max-calls', '3')
        self.assertEqual((len(self.calls), SourceRecord.objects.count()), (4, 2))  # The item that reaches it is finished.
        said = 'limit of 3 LLM calls reached, 2 items left for the next run, nothing is held for a person because of it'
        self.assertEqual(error, said)
        self.assertIn(f'L{said[1:]}.', out)
        self.assertEqual((self.steps[-2:], KnowledgeItem.objects.filter(live=True).count()), (['publish_drafts', 'translate_records'], 2))
        out, error = self.daily('--max-calls', '5')  # The next run reads on. What is unchanged does not count.
        self.assertEqual((error, KnowledgeItem.objects.filter(live=True).count()), ('', 4))

    def test_what_failed_is_named_before_the_limit_and_printed_in_full(self):
        self.items.update(newsletter=self.topics(1), forum=self.topics(2, 3), library=self.topics(4))
        long = 'no route to the host ' * 20
        self.broken = {'jobs': URLError(long), 'publish_drafts': ValueError('How to renew?')}
        self.answers[extract.ANONYMOUS] = lambda text: 1 / 0
        out, error = self.daily('--max-calls', '4')
        self.assertLessEqual(len(error), daily_run.MESSAGE)
        places = [error.index(name) for name in ('jobs: ', 'newsletter: 1 failed', 'forum: 1 failed', 'publish: ValueError', 'limit of 4')]
        self.assertEqual(places, sorted(places))
        for line in (f'jobs: <urlopen error {long}>', 'newsletter 1: ZeroDivisionError', 'forum 2: ZeroDivisionError', 'publish: ValueError'):
            self.assertIn(f'Failed: {line}\n', out)
        self.assertNotIn('How to renew', out + error)

    def test_a_source_that_breaks_off_after_a_failed_item_is_named_too(self):
        def read(source):
            if source == 'forum':
                yield from self.topics(5)
                raise URLError('no route')

        self.answers[extract.ANONYMOUS] = lambda text: 1 / 0
        with patch.object(self, 'read', read):
            out, error = self.daily()
        self.assertEqual(error, 'forum: 1 failed, such as 5 (ZeroDivisionError); forum: <urlopen error no route>')
        for line in ('forum 5: ZeroDivisionError', 'forum: <urlopen error no route>'):
            self.assertEqual(out.count(f'Failed: {line}\n'), 2)
        self.assertNotIn('Items that failed', out)

    def test_every_item_that_failed_is_printed_before_the_translation_too(self):
        self.items['forum'] = self.topics(1, 2, 3, 4)
        self.answers[extract.ANONYMOUS] = lambda text: 1 / 0
        out, error = self.daily()
        for n in range(1, 5):
            self.assertEqual(out.count(f'Failed: forum {n}: ZeroDivisionError\n'), 2)
        self.assertIn('forum: 4 failed, such as 1 (ZeroDivisionError), 2 (ZeroDivisionError)', error)

    def test_what_needs_no_call_is_done_past_the_limit(self):
        self.answers[extract.RELEVANCE] = {'area': 'accounts', 'quote': 'Keep the books'}
        self.enterContext(patch.object(SOURCES['jobs'], 'listed', {'1', '2', '3', '4'}, create=True))
        self.items.update(jobs=[self.job('1'), self.job('2')], forum=self.topics(1))
        self.daily()
        KnowledgeItem.objects.get().delete()
        JobListing.objects.get(source_id='2').delete()
        later = NOW + timedelta(days=1)
        calls, closes = len(self.calls), datetime.now(timezone.utc) + timedelta(days=5)
        changed = self.job('1', title='Accountant, better paid', updated_at=later, closes_at=closes)
        # One that changed, one that was deleted, one that is over, and a new one, which alone needs a call.
        self.items.update(jobs=[changed, self.job('2', updated_at=later), self.job('3', closes_at=NOW), self.job('4', text='Keep the books of a school')],
                          forum=[self.topic(source_id='1', title='How to renew, 1?', text='Changed', updated_at=later)])
        out, error = self.daily('--max-calls', '0')
        self.assertIn('1 items left', error)
        self.assertEqual(len(self.calls), calls)
        self.assertEqual([(job.source_id, job.title, job.closes_at) for job in JobListing.open_now()], [('1', 'Accountant, better paid', closes)])
        self.assertFalse(KnowledgeItem.objects.exists())
        self.assertEqual(self.row(out, 'jobs')[0], '3')

    def test_a_last_item_that_reaches_the_limit_is_published_and_said(self):
        self.items['library'] = self.topics(1)
        _, error = self.daily('--max-calls', '1')
        self.assertEqual((len(self.calls), KnowledgeItem.objects.get().live), (2, True))
        self.assertIn('limit of 1 LLM calls reached, 0 items left', error)

    def test_a_limit_that_every_source_meets_is_no_failure_of_the_sources(self):
        self.answers[extract.RELEVANCE] = {'area': 'accounts', 'quote': 'Keep the books'}
        self.items.update({source: self.topics(n) for n, source in enumerate(daily_run.ORDER, 1)})
        _, error = self.daily('--max-calls', '0')
        self.assertIn('4 items left', error)
        self.assertEqual(self.steps[-2:], ['publish_drafts', 'translate_records'])

    def test_a_source_that_breaks_off_after_the_limit_is_named(self):
        def read(source):
            if source == 'forum':
                yield from self.topics(1, 2)
                raise URLError('no route')

        with patch.object(self, 'read', read):
            _, error = self.daily('--max-calls', '1')
        self.assertIn('limit of 1 LLM calls reached, 1 items left', error)
        self.assertIn('forum: <urlopen error no route>', error)

    def test_a_run_that_is_killed_while_it_translates_has_said_how_to_undo_it(self):
        self.items['forum'] = self.topics(1)
        self.broken['translate_records'] = SystemExit()
        out = StringIO()
        with self.assertRaises(SystemExit):
            call_command('daily_run', stdout=out)
        self.assertEqual(self.row(out.getvalue(), 'forum'), ['1', '1', '0', '1', '1', '0', '0'])
        self.assertIn(f'publish_drafts --undo {PublishRun.objects.get().pk}\n', out.getvalue())

    def test_the_translation_has_a_time_of_its_own_and_what_is_left_is_no_failure(self):
        self.left = 7
        out, error = self.daily()
        self.assertEqual((error, self.seconds), ('', daily_run.TRANSLATE_SECONDS))
        self.assertIn('Left for the next run: 7 sentences.', out)
        with patch.object(daily_run.time, 'monotonic', side_effect=[0, daily_run.STOP_SECONDS - 60, 5000, 5000, 5000]):  # Reading took long.
            self.daily()
        self.assertEqual(self.seconds, 60)
        with patch.object(daily_run.time, 'monotonic', side_effect=[0, daily_run.STOP_SECONDS + 60, 5000, 5000, 5000]):
            self.daily()
        self.assertEqual(self.seconds, 0)


class UnitTests(SimpleTestCase):
    def test_the_unit_runs_the_command_with_its_own_keys_and_ends_it_in_time(self):
        unit = (Path(__file__).parent / 'deploy/pattic-daily.service').read_text()
        self.assertIn('docker exec --env-file /opt/pattic-knowledge/daily.env pattic-knowledge timeout 6000 python manage.py daily_run\n', unit)
        self.assertIn('Type=oneshot\n', unit)
        self.assertIn('TimeoutStartSec=6300\n', unit)
        self.assertNotIn('[Install]', unit)
        self.assertLess(daily_run.STOP_SECONDS + 1000, 6000)  # The last request and its repeats can take about 1,000 seconds.
