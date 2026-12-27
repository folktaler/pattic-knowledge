import csv
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from catalog.llm import LLMError
from catalog.models import LLMRequest, PipelineSettings

from . import searchwords
from .evidence import dates
from .models import KnowledgeItem, LawArea, SearchText, SourceRecord

FORUM, LIBRARY = 'https://forum.pattic.org/t/renewal/7', 'https://library.pattic.org/books/labour'
GOOD = {'title': 'How do I renew under section 16?', 'description': 'Apply in Form FC-3C, six months before it ends.'}


class SearchesTests(SimpleTestCase):
    def test_addresses_of_the_same_page_are_one(self):
        for url in [FORUM, f'{FORUM}/3', f'{FORUM}?page=2', 'https://forum.pattic.org/t/7', 'http://www.forum.pattic.org/t/an-older-name/7/']:
            self.assertEqual(searchwords.address(url), 'forum.pattic.org/t/7', url)
        self.assertEqual(searchwords.address('https://library.pattic.org/books/a/page/b#bkmrk-q1'), 'library.pattic.org/books/a/page/b')

    def test_a_search_is_won_at_the_top_and_only_if_it_was_seen_often_enough(self):
        self.assertEqual(searchwords.won({'a': (10, 3.0), 'b': (9, 1.0), 'c': (500, 3.1)}), ['a'])


@override_settings(ANTHROPIC_API_KEY='unused')
class WriteSearchFieldsTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.asked, self.answers = [], {}
        self.enterContext(patch('catalog.llm._anthropic', side_effect=self.respond))
        self.area = LawArea.objects.create(name='FCRA', slug='fcra')
        self.renewal = self.record('How to renew?', body='Apply under section 16 in Form FC-3C, six months before the registration ends.')

    def respond(self, secret, model, prompt, schema, text):
        self.asked.append((prompt, text))
        answer = next((answer for part, answer in self.answers.items() if part in text), GOOD)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            answer = answer()
        return answer, {'input_tokens': 5}

    def record(self, title, kind='qa', source='forum', source_url=FORUM, status='needs_review', **values):
        item = KnowledgeItem(kind=kind, title=title, source=source, source_id=title, source_url=source_url, status=status,
                             **{'summary': 'A summary.', 'body': 'An answer.', 'law_area': self.area, 'live': False, **values})
        item.full_clean()
        item.save()
        item.save_revision(automated=True)
        return item

    def run_command(self, *options, searches=(), keywords=()):
        for name, columns, rows in [('searches', 'url query impressions clicks ctr position', searches), ('keywords', 'page phrase volume', keywords)]:
            (self.folder / name).write_text('\n'.join('\t'.join(map(str, row)) for row in [columns.split(), *rows]) + '\n')
        out = StringIO()
        call_command('write_search_fields', '--searches', str(self.folder / 'searches'), '--keywords', str(self.folder / 'keywords'),
                     '--report', str(self.folder / 'report'), *options, stdout=out, stderr=out)
        with open(self.folder / 'report', newline='') as file:
            return out.getvalue(), {row['page']: row for row in csv.DictReader(file, delimiter='\t')}

    def fields(self, item):
        draft = KnowledgeItem.objects.get(pk=item.pk).get_latest_revision_as_object()
        return draft.seo_title, draft.search_description

    def test_a_record_gets_them_in_its_draft_from_its_own_text_and_the_searches_for_its_original(self):
        search = 'fcra renewal "form fc-3c"'
        out, report = self.run_command('--only', 'records', searches=[(f'{FORUM}/2', search, 40, 1, 0.1, 12.0), (LIBRARY, 'wages', 9, 0, 0, 5.0)])
        self.assertEqual(self.fields(self.renewal), tuple(GOOD.values()))
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.live, item.seo_title, item.latest_revision.user_id, self.latest().protected_fields), (False, '', None, []))
        [(prompt, text)] = self.asked
        self.assertTrue(prompt.startswith('Every name, number, date, section and claim you write must already be in the text of the page.\n\n'))
        self.assertIn('Apply under section 16', text)
        self.assertIn(search, text)
        self.assertNotIn('wages', text)
        self.assertIn('written: 1\n', out)
        self.assertEqual([report['/answers/how-to-renew/'][name] for name in ('title before', 'title after', 'result', 'searches')],
                         ['', GOOD['title'], 'written', search])
        self.assertIn('0 to write', self.run_command('--only', 'records')[0])

    def test_a_preview_saves_nothing_and_the_real_run_does_not_ask_again(self):
        _, report = self.run_command('--only', 'records', '--preview')
        row = report['/answers/how-to-renew/']
        self.assertEqual((row['title after'], row['description after'], row['result']), (*GOOD.values(), 'not saved'))
        self.assertEqual((self.fields(self.renewal), len(self.asked)), (('', ''), 1))
        self.run_command('--only', 'records')
        self.assertEqual((self.fields(self.renewal), len(self.asked)), (tuple(GOOD.values()), 1))

    def latest(self):
        return KnowledgeItem.objects.get(pk=self.renewal.pk).get_latest_revision_as_object()

    def test_nothing_is_written_for_what_breaks_a_rule(self):
        # A text of its own for each, or the stored answer to the one before would be used again.
        for answer, reason in [({**GOOD, 'title': 'How do I renew under section 17?'}, '17'),
                               ({**GOOD, 'description': 'Apply in Form FC-3C, says Mina Shah.'}, 'Mina'),
                               ({**GOOD, 'title': f'How do I renew {"again " * 9}?'}, 'title has 70 characters'),
                               ({**GOOD, 'description': ''}, 'description empty')]:
            with self.subTest(reason=reason):
                KnowledgeItem.objects.all().delete()
                self.renewal = self.record('How to renew?', body=f'Apply under section 16 in Form FC-3C, six months before the registration ends. {len(reason)}')
                self.answers = {'How to renew?': answer}
                out, report = self.run_command('--only', 'records')
                self.assertEqual(self.fields(self.renewal), ('', ''))
                self.assertIn('refused: 1', out)
                self.assertIn(reason, report['/answers/how-to-renew/']['result'])

    def test_the_member_who_asked_is_not_named(self):
        KnowledgeItem.objects.all().delete()  # Leaves a source record that says so.
        self.renewal = self.record('How to renew?', body='Sunrise can apply in Form FC-3C under section 16.')
        SourceRecord.objects.filter(source_id='How to renew?').update(evidence={'details': [{'detail': 'Sunrise', 'type': 'organisation'}]})
        self.assertTrue(SourceRecord.objects.exists())
        for title in ('How can Sunrise renew?', 'How can Sunrise renew under section 16 in Form FC-3C again?'):  # The second is too long as well.
            with self.subTest(title=title):
                LLMRequest.objects.all().delete()
                self.answers['Sunrise'] = {'title': title, 'description': 'Apply in Form FC-3C.'}
                out, report = self.run_command('--only', 'records')
                self.assertEqual(self.fields(self.renewal), ('', ''))
                self.assertIn('could identify the member', report['/answers/how-to-renew/']['result'])
                self.assertNotIn('Sunrise', report['/answers/how-to-renew/']['result'])

    def test_a_record_is_left_without_where_its_original_wins(self):
        faq = f'{LIBRARY}/page/faq'
        overtime, bonus = [self.record(title, source='library', source_url=f'{faq}#{n}') for n, title in enumerate(['Is overtime paid double?', 'Who gets a bonus?'])]
        book = self.record('Labour law', kind='course', source='library', source_url=LIBRARY)
        out, report = self.run_command('--dry-run', searches=[
            (FORUM, 'fcra renewal', 10, 1, 0.1, 2.0), (faq, 'overtime paid double', 30, 1, 0.1, 1.5), (faq, 'labour faq', 90, 1, 0.1, 1.0),
            (f'{LIBRARY}/page/wages', 'wage rules', 9, 1, 0.1, 1.0), (f'{LIBRARY}/page/wages', 'pattic', 900, 1, 0.1, 1.0)])
        left = {page for page, row in report.items() if row['result'].startswith('left empty')}
        self.assertEqual(left, {self.renewal.get_absolute_url(), overtime.get_absolute_url()})
        self.assertIn('fcra renewal', report[self.renewal.get_absolute_url()]['result'])
        self.assertIn('  records: 2\n', out)
        _, report = self.run_command('--dry-run', searches=[(f'{LIBRARY}/page/wages', 'wage rules', 10, 1, 0.1, 1.0)])
        self.assertTrue(report[book.get_absolute_url()]['result'].startswith('left empty'))
        self.assertFalse(self.asked or any(filter(any, map(self.fields, [bonus, book]))))

    def test_a_question_without_an_answer_is_left_without(self):
        rows = [dict(status='awaiting_answer', body='', live=True), dict(status='needs_review', body='', live=True)]
        waiting = [self.record(f'Who knows {n}?', **values) for n, values in enumerate(rows)]
        out, report = self.run_command('--only', 'records')
        for item in waiting:
            self.assertEqual((self.fields(item), report[item.get_absolute_url()]['result']), (('', ''), 'left empty, no answer yet'))
        self.assertEqual(len(self.asked), 1)
        self.assertIn('left empty, no answer yet: 2', out)

    def test_a_course_that_has_ended_is_not_told_as_one_to_come(self):
        KnowledgeItem.objects.all().delete()
        said = 'A webinar by Pacta on wages. It will be on 26 November 2026, 4:00 pm.'
        for n, day in enumerate(['2026-11-26', None]):
            self.record(f'Wages {n}', kind='course', body='', summary=f'{said} {n}', ends_on=day)
        good = {'title': 'Wages webinar', 'description': 'A webinar by Pacta on wages.'}
        for change in ({'description': 'It will be on wages.'}, {'description': 'A webinar on wages on 26 November 2026.'},
                       {'title': 'Wages, 4:00 pm'}, {'description': 'A webinar by Pacta on wages, 26 Nov 2026.'}, {}):
            with self.subTest(change=change):
                LLMRequest.objects.all().delete()  # Or the stored answer to the last one would be used again.
                self.asked, self.answers = [], {'Wages': {**good, **change}}
                _, report = self.run_command('--only', 'records', '--preview')
                self.assertEqual({row['result'].partition(':')[0] for row in report.values()}, {'refused' if change else 'not saved'})
        self.assertEqual([('This has ended.' in text, prompt == searchwords.COURSE) for prompt, text in self.asked], [(True, True), (False, True)])

    def test_what_says_when_a_course_is(self):
        says = lambda text: bool(searchwords.WHEN.search(text) or dates(text))
        for text in ['26 Nov', 'Nov 2026', 'on Thu', 'Thurs, 4 pm', '26/11/2026', '26-11-26', '26.11.2026', '2026-11-26', '26 november', '8 May 2026',
                     'in May', 'Thu 26', '26 Nov 2026', 'on 3rd Dec', 'Sat, 26th', 'on Sat for trusts', 'on Sat. Pacta explains', 'in Nov Pacta',
                     'Wages webinar, Nov', 'every Sat', 'Mon-Fri', 'on Saturdays', 'at 16:00', 'tomorrow', 'Register today', 'next week', 'Sign up']:
            self.assertTrue(says(text), text)
        for text in ['What a trust may file', 'Section 8 may apply', 'The 80:20 rule', 'Form 10B for 2025-26', 'Sundry debtors', 'Marketing', 'Decide on wages',
                     'Jan Vishwas Act for non-profits', 'A webinar on Jan Vishwas Act 2023', 'Jan Aushadhi stores', 'On Jan Dhan accounts',
                     'Jan Lokpal', 'Sun Pharma']:
            self.assertFalse(says(text), text)

    def test_each_kind_has_its_own_wording(self):
        self.record('New rules', kind='announcement', body='', summary='New rules on FCRA.')
        self.answers = {'New rules': {'title': 'New rules on FCRA', 'description': 'New rules on FCRA.'}}
        self.run_command('--only', 'records', '--preview')
        self.assertEqual([prompt for prompt, _ in self.asked], [searchwords.RECORD, searchwords.NEWS])

    def test_what_an_editor_wrote_or_is_working_on_stays(self):
        draft = self.latest()
        draft.search_description = 'By an editor.'
        draft.save_revision(automated=True)
        other = self.record('Who may apply?')
        other.save_revision(user=get_user_model().objects.create_user('editor'))
        held = self.record('A note?', body=self.renewal.body, review_note='Check this.')
        _, report = self.run_command('--only', 'records')
        self.assertEqual((self.fields(self.renewal), self.fields(other), self.asked), (('', 'By an editor.'), ('', ''), []))
        self.assertNotIn(held.get_absolute_url(), report)
        self.run_command('--only', 'records', '--include', 'A note?')
        self.assertEqual(self.fields(held), tuple(GOOD.values()))

    def test_failures_are_told_and_three_in_a_row_stop_the_run(self):
        for n in range(4):
            self.record(f'Question {n}?')
        self.answers['Question'] = LLMError('HTTP 500')
        with self.assertRaisesMessage(CommandError, 'Stopped after 3 failures in a row'):
            self.run_command('--only', 'records')
        self.assertEqual((len(self.asked), self.fields(self.renewal)), (4, tuple(GOOD.values())))

    def test_one_failure_does_not_stop_the_run_but_is_an_error_at_its_end(self):
        self.record('Question?')
        last = self.record('How to renew it?', body='Apply under section 16 in Form FC-3C, six months before the registration ends.')
        self.answers['Question?'] = LLMError('HTTP 500')
        with self.assertRaisesMessage(CommandError, '1 failed'):
            self.run_command('--only', 'records')
        self.assertEqual(self.fields(last), tuple(GOOD.values()))
        self.assertIn('failed: ', (self.folder / 'report').read_text())

    def test_law_areas_lists_and_deadlines_are_written_from_keywords(self):
        PipelineSettings.objects.update_or_create(pk=PipelineSettings.load().pk, defaults={'site_name': 'PATTIC', 'hero_title': 'Compliance'})
        deadline = self.record('FC-4 annual return', kind='deadline', source='library', source_url=f'{LIBRARY}/page/calendar', body='', status='current', live=True)
        self.answers = {'FC-4 annual return\n\nA summary': {'title': 'FC-4 annual return', 'description': 'A summary of the return.'},
                        'FCRA\n\nQ&A': {'title': 'FCRA for non-profits', 'description': 'Deadlines on FCRA for non-profits.'},
                        '': {'title': 'Compliance', 'description': ''}}
        keywords = [('/law/fcra/', 'fcra rules', 90), ('/law/fcra/', 'fcra registration', 5400), (deadline.get_absolute_url(), 'fc 4 due date', 880)]
        self.record('Which form?', kind='qa', live=True, status='current')
        self.run_command('--only', 'records', keywords=keywords)
        self.assertIn('fc 4 due date', next(text for _, text in self.asked if 'FC-4 annual return\n\nA summary' in text))
        _, report = self.run_command('--only', 'pages', keywords=keywords)
        self.assertEqual(self.fields(deadline), ('FC-4 annual return', 'A summary of the return.'))
        self.assertEqual(report['/law/fcra/']['searches'], 'fcra registration; fcra rules')
        self.assertEqual(set(report), {'/', '/answers/', '/deadlines/', '/compliance-calendar/', '/law/', '/law/fcra/', '/contributors/'})
        self.assertEqual(SearchText.objects.get().path, '/law/fcra/')

        def head(url):
            page = BeautifulSoup(self.client.get(url).content, 'html.parser')
            return page.title.text, page.find('meta', attrs={'name': 'description'})['content'], page.find('meta', property='og:title')['content'], page.h1.text
        self.assertEqual(head('/law/fcra/'), ('FCRA for non-profits · PATTIC', 'Deadlines on FCRA for non-profits.', 'FCRA for non-profits', 'FCRA'))
        self.assertEqual(head('/law/fcra/?q=renewal')[2], 'FCRA')
        self.assertEqual(head('/law/')[0], 'Laws · PATTIC')

    def test_a_page_is_written_from_what_visitors_can_read(self):
        # Its text shows at once, so nothing of a draft may be in it.
        self.record('Published question?', live=True, status='current')
        self.record('Secret course', kind='course')
        self.record('Public title', kind='announcement', status='current').latest_revision.publish()
        waiting = KnowledgeItem.objects.get(title='Public title').get_latest_revision_as_object()
        waiting.title = 'Secret new title'
        waiting.save_revision(automated=True)
        self.run_command('--only', 'pages')
        law = next(text for _, text in self.asked if text.startswith('Text of the page:\nFCRA\n'))
        self.assertIn('Q&A, Announcements\n', law)
        self.assertIn('Published question?', law)
        for _, text in self.asked:
            self.assertNotIn('Secret', text)
            self.assertNotIn('How to renew?', text)

    def test_what_an_editor_gives_a_page_during_the_run_stays(self):
        self.record('Published question?', live=True, status='current')
        SearchText.objects.create(path='/law/fcra/')

        def fill():
            SearchText.objects.filter(path='/law/fcra/').update(seo_title='By an editor')
            SearchText.objects.update_or_create(path='/law/', defaults={'seo_title': 'By an editor'})
            return {'title': 'FCRA', 'description': 'FCRA'}
        self.answers = {'': fill}
        _, report = self.run_command('--only', 'pages')
        for path in ('/law/', '/law/fcra/'):
            self.assertEqual((SearchText.objects.get(path=path).seo_title, report[path]['result']), ('By an editor', 'changed during the run'))

    def test_a_question_does_not_get_the_searches_for_one_that_is_held_back(self):
        faq = f'{LIBRARY}/page/faq'
        shown = self.record('Is overtime paid double?', source='library', source_url=f'{faq}#1')
        self.record('Who gets a bonus?', source='library', source_url=f'{faq}#2', review_note='Check this.')
        _, report = self.run_command('--only', 'records', '--dry-run', searches=[(faq, 'bonus eligibility', 90, 1, 0.1, 1.0), (faq, 'overtime', 90, 1, 0.1, 5.0)])
        row = report[shown.get_absolute_url()]
        self.assertEqual((row['result'], row['searches']), ('', 'overtime'))

    def test_a_leftover_that_the_source_dropped_does_not_share_the_page(self):
        page = f'{LIBRARY}/page/gratuity'
        shown = self.record('Who gets gratuity?', source='library', source_url=page)
        left = self.record('An old part', source='library', source_url=page, review_note='Check this.')
        KnowledgeItem.objects.filter(pk=left.pk).update(source_values={'missing': True})
        _, report = self.run_command('--only', 'records', '--dry-run', searches=[(page, 'gratuity rules', 90, 1, 0.1, 1.0)])
        self.assertEqual(report[shown.get_absolute_url()]['searches'], 'gratuity rules')
        self.assertIn('rank', report[shown.get_absolute_url()]['result'])

    def test_a_dropped_record_counts_and_is_written_only_while_visitors_see_it(self):
        won = ['left empty, the original ranks at the top: bonus eligibility', 'bonus eligibility']
        for status, published, found in [('current', True, ['', '']), ('needs_review', True, won), ('current', False, won)]:
            with self.subTest(status=status, published=published):
                KnowledgeItem.objects.all().delete()
                page = f'{LIBRARY}/page/faq'
                shown = self.record('Is overtime paid double?', source='library', source_url=page)
                left = self.record('Who gets a bonus?', source='library', source_url=page, status=status)
                if published:
                    left.latest_revision.publish()
                KnowledgeItem.objects.filter(pk=left.pk).update(source_values={'missing': True})
                _, report = self.run_command('--only', 'records', '--dry-run', searches=[(page, 'bonus eligibility', 90, 1, 0.1, 1.0)])
                self.assertEqual([report[shown.get_absolute_url()][name] for name in ('result', 'searches')], found)
                self.assertEqual(left.get_absolute_url() in report, found != won)

    def test_the_admin_has_the_pages(self):
        self.client.force_login(get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused'))
        add = reverse('wagtailsnippets_pattic_searchtext:add')
        self.client.post(add, {'path': 'law/fcra', 'seo_title': 'x'})
        self.assertFalse(SearchText.objects.exists())
        self.client.post(add, {'path': '/law/fcra/', 'seo_title': 'FCRA & you'})
        self.assertContains(self.client.get(reverse('wagtailsnippets_pattic_searchtext:list')), '/law/fcra/')
