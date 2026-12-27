import io
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings

from catalog.llm import LLMError
from catalog.models import LLMRequest
from web.templatetags.web import markdown

from . import extract, privacy, questions
from .evidence import Checker, cites
from .ingest import Ingest, is_government, name_key
from .models import Contributor, Credit, DueDate, JobListing, KnowledgeItem, LawArea, SourceRecord
from .sources import SOURCES
from .sources.base import Item, Post
from .sources.jobs import JOB

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
USAGE = {'input_tokens': 10, 'output_tokens': 5}


class EvidenceTests(SimpleTestCase):
    def test_facts_that_are_not_in_the_source_are_named(self):
        checker = Checker('The Ministry extended Form 10B from 30 September to 21 October 2026. Two NGOs paid Rs. 5 lakh. '
                          'The state Govts will notify GSTR 3B rates of 12%. The new Labor Codes apply. Report the utilization.')
        for text, missing in [
                ('Form 10B is due on 21 October 2026. Both NGOs paid Rs. 500,000.', []),
                ("The Ministry's notice covers one of the NGOs.", []), ('State Governments set GSTR-3B at 12%.', []), ('It covers the Labour Codes.', []), ('A State Governmental Organisation.', ['Governmental', 'Organisation']),
                ('The Notification covers Utilisation.', ['Notification']), ('Use the GSTR-linked form of the NSDL-run site.', ['NSDL']),
                ('It is due on 22 October 2026.', ['(2026, 10, 22)']), ('It is due on 21 October 2027.', ['(2027, 10, 21)', '(2027, 10, None)']),
                ('File Form 10BB.', ['10BB']), ('They paid Rs. 6 lakh.', ['600000']), ('Rates are 18%.', ['18']),
                ('It was announced by Parliament.', ['Parliament'])]:
            with self.subTest(text=text):
                self.assertEqual(checker.unsupported(text), missing)

    def test_markdown_and_ways_to_write_rupees(self):
        checker = Checker('Apply online. Pay ₹20,000. Keep accounts.')
        for text, missing in [('1. **Apply:** Yes.\n2. Pay Rs. 20,000 or INR 20,000.\n- Keep accounts.', False), ('Pay Rs. 30,000.', True)]:
            self.assertEqual(checker.prose('short answer', text, markdown=True), '' if missing else text)

    def test_rupees_need_rupees_in_the_source(self):
        for source, text, missing in [
                ('Pay a fee of $20,000.', 'Pay a fee of Rs 20,000.', True), ('Pay a fee of $20,000.', 'Pay a fee of ₹20,000.', True),
                ('Pay a fee of 20,000.', 'Pay a fee of INR 20,000.', True), ('Pay a fee of 20,000.', 'Pay 20,000 rupees.', True),
                ('Pay a fee of ₹20,000.', 'Pay a fee of Rs 20,000.', False), ('Pay a fee of ₹20,000.', 'Pay INR20,000 or Rs.20,000.', False),
                ('Pay a fee of Rs. 20,000.', 'Pay a fee of ₹20,000.', False), ('Pay 2 lakh.', 'Pay Rs. 2 lakh.', False),
                ('Pay a fee of Rs500.', 'Pay a fee of ₹500.', False), ('Pay a fee of 5,000/- a year.', 'Pay a fee of Rs. 5,000 a year.', False),
                ('Rule 5/-2 of 5,000.', 'Pay Rs 5,000.', True), ('Pay a fee of 500.', 'Pay a fee of Rs500.', True),
                ('Pay a fee of $5,000.', 'Pay a fee of 5,000/-.', True), ('Pay a fee of Rs 5,000.', 'Pay a fee of 5,000/-.', False)]:
            with self.subTest(source=source, text=text):
                self.assertEqual('rupees' in Checker(source).unsupported(text), missing)
                self.assertEqual(Checker(source).prose('summary', text), '' if missing else text)

    def test_numbers_in_words_are_checked_like_figures(self):
        checker = Checker('File within 60 days and pay two lakh. A penalty of one hundred and twenty rupees a day applies. Keep 2 copies.')
        for text, missing in [
                ('File within thirty days.', ['30']), ('File within sixty days.', []), ('Pay three lakh.', ['300000']), ('Pay two lakh.', []),
                ('File within one month.', ['1']), ('The penalty is 120 rupees.', []), ('Pay two hundred rupees.', ['200']),
                ('It needs one director.', ['1']), ('It needs one.', []), ('A branch is one where copies are kept.', []),
                ('Pay up to ₹2 Lakh.', []), ('Pay Two Lakh.', []), ('Pay up to 3 Lakh.', ['300000']), ('File a different one.', []), ('It has one director.', ['1']), ('How can I file, and what if I’m late?', []), ('Keep one of the copies, or the one that is signed.', []), ('No one is exempt.', [])]:
            with self.subTest(text=text):
                self.assertEqual(checker.unsupported(text), missing)

    def test_ordinary_words_are_not_dates(self):
        checker = Checker('Section 8 companies are eligible, and may apply. File 3 returns by 9 Februrary 2026.')
        for text, missing in [
                ('Companies under section 8 may apply.', []), ('Section 8 May Apply', []), ('File 3 separate returns.', []), ('File 3 marked returns.', []),
                ('Apply by 8 May.', ['(None, 5, 8)']), ('Apply by 8 may.', ['(None, 5, 8)']), ('Apply by 8 may for companies.', ['(None, 5, 8)']),
                ('Apply by 3 September.', ['(None, 9, 3)']), ('File by 9 February 2026.', []), ('File 5 separate returns.', ['5'])]:
            with self.subTest(text=text):
                self.assertEqual(checker.unsupported(text), missing)
        # Nor in the source, where they would support a date that nobody stated.
        self.assertCountEqual(Checker('Section 8 may apply to 3 separate returns.').unsupported('File by 8 May and 3 September.'),
                              ['(None, 5, 8)', '(None, 9, 3)'])

    def test_a_filing_with_a_common_name_needs_its_whole_name_on_the_line(self):
        checker = Checker('June 2026\n\n30 June: Annual return\n\n30 June: Annual statement of accounts')
        check = lambda filing, quote: len(checker.due_dates(filing, [{'date': '2026-06-30', 'quote': quote, 'label': ''}]))
        self.assertEqual(check('Annual return', '30 June: Annual return'), 1)
        for filing, quote in [('Annual return', '30 June: Annual statement of accounts'), ('Quarterly return', '30 June: Annual return'),
                              ('', '30 June: Annual return')]:
            with self.subTest(filing=filing):
                self.assertEqual(check(filing, quote), 0)

    def test_a_contributor_has_to_be_named_in_the_quote(self):
        checker = Checker('Prepared by our team with Pacta. File with the Income Tax Department.')
        entry = lambda name, quote: {'name': name, 'kind': 'organisation', 'quote': quote}
        self.assertEqual([kept['name'] for kept in checker.contributors([
            entry('Income Tax Department', 'Prepared by our team'), entry('Pacta', 'Prepared by our team with Pacta')])], ['Pacta'])
        self.assertEqual(checker.notes, ["evidence rejected contributor='Income Tax Department': the quote does not name them: 'Prepared by our team'"])

    def test_a_bare_section_number_has_to_be_cited_as_a_section(self):
        for number, text, cited in [
                ('12', 'under section 12', True), ('13', 'sections 11, 12 and 13', True), ('12', 'within 12 months', False),
                ('12', 'section 4(12)', False), ('1', 'Section 4(1)', False), ('80g(5)', 'Section 80G (5) applies', True),
                ('80g', 'an 80G certificate', True), ('80g', 'Section 80G(5)', True), ('12a', 'Section 12AB', False),
                ('271k', 'under Section 271K', True), ('355', '- 355 – Interpretation', True), ('30', '- 30 days to reply', False),
                ('347', 'Read:\n\n| Compliances | Section |\n| --- | --- |\n| Books | 347-350 |\n', True), ('350', '| Topic | Section |\n| Books | 347-350 |', True),
                ('346', '| Income-tax Act, 1961 | Income-tax Act, 2025 |\n| 2(15) | 346 |', True), ('5', '| Section | Rate |\n| 346 | 5 |', False),
                ('15', '| Act |\n| 2(15) |', False), ('346', 'Sections 344, 345, and 346', True)]:
            with self.subTest(number=number, text=text):
                self.assertEqual(cites(number, text), cited)

    def test_sections(self):
        checker = Checker('See Section 80G(5)(viii) of the Income Tax Act, 1961, the First Schedule of the Code 2020 and Sections 53 to 56 of the Code. Not within 7 days.')
        quote = 'Section 80G(5)(viii) of the Income Tax Act'
        self.assertEqual(checker.sections([{'section': section, 'quote': quote} for section in (
            'Section 80G(5)(viii) of the Income Tax Act, 1961', 'Section 80G(5)(viii) of the Income Tax Act, 1961',
            'Sections 53 to 56 of the Code', 'Schedule VII', 'Section 7', 'Section 80G(5)(viii) of the Companies Act')]),
            ['Section 80G(5)(viii) of the Income Tax Act, 1961', 'Sections 53 to 56 of the Code'])
        evidence = checker.evidence['sections']
        self.assertEqual(checker.sections([{'section': 'First Schedule of the Code 2020', 'quote': 'the First Schedule'}]), ['First Schedule of the Code 2020'])
        self.assertEqual([entry['status'] for entry in evidence],
                         ['supported', 'supported', 'inferred', 'rejected', 'rejected', 'rejected'])
        self.assertEqual(checker.notes, ["evidence rejected section='Schedule VII': number not found in the source",
                                         "evidence rejected section='Section 7': number not found in the source",
                                         "evidence rejected section='Section 80G(5)(viii) of the Companies Act': "
                                         'the Act is not named in the source'])

    def test_due_dates_need_the_day_and_the_filing_on_the_line_and_the_year_nearby(self):
        checker = Checker('April, 2026\n\n11th April: GSTR 1 under monthly scheme\n\n22nd April: GSTR 3B for category X\n\n'
                          '24th April: GSTR 3B for category Y')
        line = '11th April: GSTR 1 under monthly scheme'
        due = lambda date, quote=line, label='': {'date': date, 'quote': quote, 'label': label}
        check = lambda filing, *found: [str(day) for day, _ in checker.due_dates(filing, found)]
        self.assertEqual(check('GSTR-1 under monthly scheme', due('2026-04-11')), ['2026-04-11'])
        self.assertEqual(check('GSTR-3B for X category states', due('2026-04-22', '22nd April: GSTR 3B for category X')), ['2026-04-22'])
        self.assertEqual(checker.notes, [])
        for filing, found in [
                ('GSTR-1', due('2027-04-11')), ('GSTR-1', due('2026-04-12')), ('GSTR-1', due('soon')),
                ('GSTR-1', due('2026-04-11', '11th April: GSTR 1 and more')), ('Form 10B', due('2026-04-11')),
                ('GSTR-3B', due('2026-04-11')), ('GSTR-3B category X', due('2026-04-24', '24th April: GSTR 3B for category Y'))]:
            with self.subTest(filing=filing, found=found):
                self.assertEqual(check(filing, found), [])
        self.assertEqual(len(checker.notes), 7)
        self.assertEqual(checker.due_dates('GSTR-1', [due('2026-04-11', label='March 2025')])[0][1], '')

    def test_the_last_day_of_a_course_needs_its_day_in_the_quote(self):
        posted = date(2025, 12, 20)
        text = ('Webinar on 22 January, 3 PM. Workshop: 7th and 8th January 2026. Eight weekly sessions start on 5 January 2026. '
                'We met on 11 June. Join us soon.')
        def check(**found):
            checker = Checker(text)
            return str(checker.last_day({name: '' for name in ('last_day', 'last_day_quote', 'first_day', 'first_day_quote', 'length_unit', 'length_quote')}
                                        | {'length': 0} | found, posted)), len(checker.notes)
        last = lambda day, quote: check(last_day=day, last_day_quote=quote)
        self.assertEqual(last('2026-01-08', '7th and 8th January 2026'), ('2026-01-08', 0))
        # Without a year it is the nearest one, before or after the day of posting.
        self.assertEqual(last('2026-01-22', 'Webinar on 22 January'), ('2026-01-22', 0))
        self.assertEqual(last('2025-06-20', 'We met on 11 June'), ('None', 1))
        self.assertEqual(last('2025-01-22', 'Webinar on 22 January'), ('None', 1))
        self.assertEqual(last('2025-01-08', '7th and 8th January 2026'), ('None', 1))
        self.assertEqual(last('2026-01-22', 'Join us soon'), ('None', 1))
        self.assertEqual(last('2026-01-22', 'Webinar on 22 January 2026'), ('None', 1))
        self.assertEqual(last('soon', 'Join us soon'), ('None', 1))
        weekly = {'first_day': '2026-01-05', 'first_day_quote': 'start on 5 January 2026', 'length': 8, 'length_unit': 'week',
                  'length_quote': 'Eight weekly sessions'}
        self.assertEqual(check(**weekly), ('2026-03-01', 0))
        self.assertEqual(check(**weekly | {'length': 6}), ('None', 1))
        self.assertEqual(check(**weekly | {'length': 0}), ('None', 0))  # Only the start is known: no date is made up.
        self.assertEqual(check(), ('None', 0))

    def test_the_dates_of_real_course_posts(self):
        for quote, day, posted in [
                ('Dates: 7th and 8th January 2026', date(2026, 1, 8), date(2025, 12, 24)),
                ('Date: 9th and 10th March 2026', date(2026, 3, 10), date(2026, 2, 20)),
                ('the Hindi medium course will be held on 4th and 5th February 2026', date(2026, 2, 5), date(2026, 1, 20)),
                ('22 November 2025 | 10:30 AM - 12:00 PM', date(2025, 11, 22), date(2025, 11, 10)),
                ('Date & Time: 23 January at 3:30PM', date(2026, 1, 23), date(2026, 1, 10)),
                ('Date & Time: 20th November, 3.30 PM', date(2025, 11, 20), date(2025, 11, 12)),
                ('April 11, 2026 | Online', date(2026, 4, 11), date(2026, 4, 1)),
                ('we’re organising a webinar on Wednesday, June 11, from 3:00 PM to 4:30 PM.', date(2025, 6, 11), date(2025, 6, 8)),
                ('Saturday, August 23, 2025 3:30 AM→Saturday, August 23, 2025 8:30 AM', date(2025, 8, 23), date(2025, 8, 10)),
                ('Date & Time: 17 April 2026 | 3:00 – 5:00 PM', date(2026, 4, 17), date(2026, 4, 5)),
                ('Join Pacta’s Learning Spaces on 22 November 2025 (Saturday) from 10:30 AM to 12:00 PM', date(2025, 11, 22), date(2025, 11, 10)),
                ('Thank you to the 75+ people who joined us on 11th June!', date(2025, 6, 11), date(2025, 6, 20))]:
            with self.subTest(quote=quote):
                self.assertEqual(Checker(quote).day('last day', day.isoformat(), quote, posted), day)
        # What the check cannot confirm is refused with a note, and an editor can set the day.
        checker = Checker('January 10 and 20,000 participants')
        self.assertIsNone(checker.day('last day', '2026-01-20', 'January 10 and 20,000 participants', date(2025, 12, 20)))
        self.assertEqual(len(checker.notes), 1)

    def test_the_model_is_asked_for_the_year_that_the_check_accepts(self):
        self.assertIn('take the year that puts it nearest to the day the text was posted', extract.COURSE_DATES)

    def test_contributors_and_portals_have_to_be_named(self):
        checker = Checker('Prepared by Pacta. File on the GST portal or https://incometax.gov.in/.')
        entry = lambda name, quote='Prepared by Pacta': {'name': name, 'kind': 'organisation', 'quote': quote}
        self.assertEqual([kept['name'] for kept in checker.contributors([entry('Pacta'), entry('Dasra'), entry('Pacta', 'Written by Pacta')])], ['Pacta'])
        self.assertEqual([checker.portal(value) for value in ('GST portal', 'https://incometax.gov.in/', 'MCA portal')],
                         ['GST portal', 'https://incometax.gov.in/', ''])

    def test_names_match_without_titles_and_company_forms(self):
        self.assertEqual(name_key('CA_Chhabil_Gadia'), name_key('Chhabil Gadia'))
        self.assertEqual(name_key('Saathi Development Services LLP'), name_key('Saathi development services'))
        self.assertNotEqual(name_key('CA'), '')


class QuestionTests(SimpleTestCase):
    HTML = ('<h3 id="bkmrk-a">1. Basics</h3><h4 id="bkmrk-q1">Q1. What is it?</h4><p>One</p><h5 id="bkmrk-more">More</h5><p>Two</p>'
            '<h4 id="bkmrk-q2%3A">Q2. Who files?</h4><p>Three</p><h3 id="bkmrk-b">2. Other</h3><p>Four</p><h4>No anchor</h4>')

    def test_a_question_runs_to_the_next_one_with_its_subheadings(self):
        text, headings = questions.cut(self.HTML, 'https://x.example/p', SOURCES['jobs'](None).markdown)
        self.assertEqual([heading.title for heading in headings.values()],
                         ['1. Basics', 'Q1. What is it?', 'More', 'Q2. Who files?', '2. Other'])
        self.assertIn('[[heading 2]]', text)
        first, second = [questions.section(headings, number, {2, 4}) for number in (2, 4)]
        self.assertTrue('One' in first and 'Two' in first and 'Three' not in first)
        self.assertTrue('Three' in second and 'Four' not in second)
        self.assertNotIn('[[', first + second)

    def test_questions_in_a_quotation_or_a_list_keep_their_answers(self):
        html = ('<h3 id="a">Q1. A?</h3><p>One</p><blockquote><h3 id="b">Q2. B?</h3><p>Two</p></blockquote>'
                '<ul><li><h3 id="c">Q3. C?</h3><p>Three</p></li></ul><ol><li><h3 id="d">Q4. D?</h3><p>Four</p></li></ol>'
                '<table><tr><td><h3 id="e">Q5. E?</h3><p>Five</p></td></tr></table>')
        _, headings = questions.cut(html, 'https://x.example/p', SOURCES['jobs'](None).markdown)
        sections = [questions.section(headings, number, {1, 2, 3, 4, 5}) for number in headings]
        for text, answer in zip(sections, ['One', 'Two', 'Three', 'Four', 'Five'], strict=True):
            self.assertEqual([word for word in ('One', 'Two', 'Three', 'Four', 'Five', '[[') if word in text], [answer])

    def test_links_and_titles(self):
        # The page's id holds a literal %3A; a browser decodes the fragment once before looking for it.
        self.assertEqual(questions.link('https://x.example/p', 'bkmrk-q2%3A'), 'https://x.example/p#bkmrk-q2%253A')
        for title, expected in [('Q1. What?', 'What?'), ('Q1.2 What?', 'What?'), ('Q3 What?', 'What?'), ('4) What?', 'What?'),
                                ('10 dates to know', '10 dates to know'), ('80G renewal', '80G renewal')]:
            self.assertEqual(questions.without_number(title), expected)


def draft(**values):
    return {'title': 'Renewal of registration?', 'summary': 'Apply under section 16.', 'question': '', 'short_answer': '', 'law_area': 'fcra', 'sections': [],
            'contributors': [], 'posts': [], **values}


@override_settings(ANTHROPIC_API_KEY='llm-secret')
class IngestTestCase(TestCase):
    def setUp(self):
        self.area = LawArea.objects.create(name='FCRA', slug='fcra')
        self.answers = {extract.CLASSIFY: {'kind': 'qa', 'reason': 'It asks.'}, extract.EXTRACT: draft(),
                        # The sample topic comes from the relay account; its answer is the ordinary one unless set.
                        extract.ANONYMOUS: lambda text: {'identifying': [], **(
                            ordinary(text) if callable(ordinary := self.answers[extract.EXTRACT]) else ordinary)}}
        self.calls = []

        def respond(secret, model, prompt, schema, text):
            self.calls.append((model, prompt, text))
            answer = self.answers[prompt]
            if isinstance(answer, Exception):
                raise answer
            return answer(text) if callable(answer) else answer, dict(USAGE)

        self.enterContext(patch('catalog.llm._anthropic', side_effect=respond))
        self.adapter = SOURCES['jobs'](None)

    def topic(self, **values):
        posts = {1: Post('Asha', 'curious.rabbit', NOW), 2: Post('Ravi', 'ravi', NOW + timedelta(days=1)),
                 3: Post('Mina', 'mina', NOW + timedelta(days=2))}
        return Item(**{'source': 'forum', 'source_id': '7', 'kind': '', 'options': ('qa', 'announcement', 'course', 'none'),
                       'title': 'How to renew?', 'source_url': 'https://forum.example.org/t/x/7', 'updated_at': NOW, 'published_at': NOW,
                       'asked_at': NOW, 'category': 'FCRA', 'posts': posts, 'text': 'Post 1 asks. Apply under section 16, says Ravi.',
                       **values})

    def run_items(self, *items, **options):
        ingest = Ingest(self.adapter, **options)
        for item in items:
            ingest.process(item)
        return ingest

    def latest(self, **query):
        return KnowledgeItem.objects.get(**query).get_latest_revision_as_object()


class IngestTests(IngestTestCase):
    def test_a_question_becomes_an_unpublished_draft_credited_to_those_who_answered(self):
        self.answers[extract.EXTRACT] = draft(posts=[1, 2, 3, 9], sections=[{'section': 'Section 16', 'quote': 'Apply under section 16'}],
                                              contributors=[{'name': 'Ravi', 'kind': 'organisation', 'quote': 'says Ravi'}])
        ingest = self.run_items(self.topic())
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.live, item.first_published_at, item.kind, item.slug), (False, None, 'qa', 'renewal-of-registration'))
        saved = item.get_latest_revision_as_object()
        self.assertEqual((saved.status, saved.law_area, saved.sections_cited, saved.body, saved.protected_fields),
                         ('needs_review', self.area, ['Section 16'], '', []))
        self.assertEqual((saved.asked_at, saved.answered_at), (NOW, NOW + timedelta(days=2)))
        # The account that relays questions gets no credit, even when its post is named.
        self.assertEqual([str(credit) for credit in saved.credits.all()], ['Ravi', 'Mina'])
        self.assertEqual(list(Contributor.objects.values_list('live', 'needs_review', 'kind')), [(False, True, 'person')] * 2)
        self.assertEqual(saved.review_note, 'evidence rejected post=9: no post with this number')
        self.assertEqual([model for model, *_ in self.calls], ['claude-haiku-5-5', 'claude-sonnet-5-6'])
        self.assertEqual((ingest.counts['LLM calls'], ingest.usage['input_tokens']), (2, 20))

    def test_nobody_is_credited_for_an_unanswered_question(self):
        self.run_items(self.topic())
        saved = self.latest()
        self.assertEqual((saved.status, saved.answered_at, list(saved.credits.all())), ('awaiting_answer', None, []))
        self.assertFalse(Contributor.objects.exists())

    def test_a_question_and_its_short_answer_are_written_out_and_checked(self):
        written = {'question': 'How do we renew under section 16?', 'short_answer': '- **Apply** under section 16.\n- Ravi says so.\n\n1. Apply.'}
        self.answers[extract.EXTRACT] = draft(posts=[2], **written)
        self.run_items(self.topic())
        self.assertEqual((self.latest().question, self.latest().body), tuple(written.values()))
        self.answers[extract.EXTRACT] = draft(posts=[2], question='How do we renew under section 17?', short_answer='- Apply within 30 days.')
        self.run_items(self.topic(text='Apply under section 16, says Ravi, again.'))
        self.assertEqual((self.latest().question, self.latest().body), ('', ''))
        self.assertEqual(self.latest().review_note.splitlines(), [
            "evidence rejected question='How do we renew under section 17?': not in the source: 17",
            "evidence rejected short answer='- Apply within 30 days.': not in the source: 30"])

    def test_a_list_under_a_line_is_a_list_on_the_page(self):
        answer = 'You need to:\n- Register\n- File the form\n\nThen:\n1. Wait\n2. Apply'
        self.answers[extract.EXTRACT] = draft(posts=[2], short_answer=answer)
        self.run_items(self.topic(text='You need to register, file the form, wait and apply. File 2 of them.'))
        self.assertEqual(self.latest().body, 'You need to:\n\n- Register\n- File the form\n\nThen:\n\n1. Wait\n2. Apply')
        page = markdown(self.latest().body)
        self.assertEqual((page.count('<ul>'), page.count('<ol>'), page.count('<li>')), (1, 1, 4))
        self.assertIn('summary or the short answer', extract.EXTRACT)

    def test_a_body_that_an_editor_wrote_is_no_change_in_the_source(self):
        news = lambda text: self.topic(kind='announcement', options=(), posts={}, text=text)
        self.run_items(news('Apply under section 16.'))
        item = self.latest()
        item.body = 'Written by an editor.'
        item.save_revision(user=get_user_model().objects.create_user('editor'))
        record = KnowledgeItem.objects.get()  # As it was read before bodies were filled.
        KnowledgeItem.objects.update(source_values={name: each for name, each in record.source_values.items() if name not in ('question', 'body')})
        self.run_items(news('Apply under section 16 again.'))
        self.assertEqual((self.latest().body, KnowledgeItem.objects.get().source_review_required), ('Written by an editor.', False))

    def test_only_an_answered_question_has_a_short_answer(self):
        written = {'question': 'How do we apply?', 'short_answer': 'Apply under section 16.'}
        self.answers[extract.EXTRACT] = draft(**written)
        self.run_items(self.topic())
        self.assertEqual((self.latest().status, self.latest().question, self.latest().body), ('awaiting_answer', 'How do we apply?', ''))
        # Another kind is not asked for them, and loses those of an earlier reading.
        self.answers[extract.CLASSIFY] = {'kind': 'announcement', 'reason': 'It is news.'}
        self.run_items(self.topic(text='Apply under section 16, says Ravi, again.'))
        self.assertEqual((self.latest().kind, self.latest().question, self.latest().body), ('announcement', '', ''))
        areas = [self.area]
        self.assertIn('short_answer', extract.anonymous_schema(areas, 'qa')['required'])
        self.assertNotIn('short_answer', extract.extract_schema(areas, 'course')['required'])

    def test_a_course_gets_its_last_day_and_other_kinds_are_not_asked(self):
        dates = {'last_day': '2026-06-20', 'last_day_quote': 'on 20 June 2026', 'first_day': '', 'first_day_quote': '', 'length': 0,
                 'length_unit': '', 'length_quote': ''}
        self.answers[extract.COURSE_DATES] = dates
        self.answers[extract.CLASSIFY] = {'kind': 'course', 'reason': 'It is a webinar.'}
        self.run_items(self.topic(text='Apply under section 16, on 20 June 2026.'))
        self.assertEqual((self.latest().ends_on, KnowledgeItem.objects.get().source_values['ends_on']), (date(2026, 6, 20), '2026-06-20'))
        self.assertTrue(self.calls[-1][2].startswith('Posted on 2026-01-01\n\n'))
        # An editor's date is theirs to keep.
        item = self.latest()
        item.ends_on = date(2026, 6, 21)
        item.save_revision(user=get_user_model().objects.create_user('editor'))
        self.run_items(self.topic(text='Apply under section 16, on 20 June 2026!'))
        self.assertEqual((self.latest().ends_on, self.latest().protected_fields), (date(2026, 6, 21), ['ends_on']))
        calls = len(self.calls)
        self.answers[extract.CLASSIFY] = {'kind': 'announcement', 'reason': 'It is news.'}
        self.run_items(self.topic(source_id='8', text='News: apply under section 16, on 20 June 2026.'))
        self.assertEqual((self.latest(source_id='8').ends_on, len(self.calls) - calls), (None, 2))

    def test_a_course_takes_the_full_text_as_the_source_gives_it(self):
        self.answers[extract.COURSE_DATES] = {'last_day': '', 'last_day_quote': '', 'first_day': '', 'first_day_quote': '', 'length': 0,
                                              'length_unit': '', 'length_quote': ''}
        for text in ['<h3>One</h3>', '<h3>Two</h3>']:  # The wording that the model reads stays the same.
            self.run_items(self.topic(kind='course', options=(), data={'full_text': text}))
            self.assertEqual((self.latest().full_text, self.latest().body, self.latest().protected_fields), (text, '', []))
        self.assertEqual(KnowledgeItem.objects.get().full_text, '<h3>One</h3>')  # Until the draft is published.

    def test_an_editors_search_title_and_description_stay(self):
        self.answers[extract.EXTRACT] = draft(title='First title?', posts=[2])
        self.run_items(self.topic())
        item = self.latest()
        item.seo_title, item.search_description = 'For searches', 'What it says.'
        item.save_revision(user=get_user_model().objects.create_user('editor')).publish()
        self.answers[extract.EXTRACT] = draft(title='Second title?', posts=[2])
        self.run_items(self.topic(text='Apply under section 16, says Ravi, again.'))
        for record in [self.latest(), KnowledgeItem.objects.get()]:
            self.assertEqual((record.seo_title, record.search_description, record.protected_fields), ('For searches', 'What it says.', []))
        self.assertEqual(self.latest().title, 'Second title?')
        self.latest().save_revision(automated=True).publish()
        self.assertEqual(KnowledgeItem.objects.get().seo_title, 'For searches')

    def test_the_title_of_a_question_is_a_question(self):
        noted = 'title to check: it should be one question of up to 90 characters'
        for title, note in [('How do we renew?', ''), ('Renewal under section 16', noted), (f'How do we {"re" * 45}new?', noted)]:
            with self.subTest(title=title):
                self.answers[extract.EXTRACT] = draft(title=title, posts=[2])
                self.run_items(self.topic(text=f'Apply under section 16, says Ravi. {title}'))
                self.assertEqual((self.latest().title, self.latest().review_note), (title, note))
        titles = {kind: extract.extract_schema([self.area], kind)['properties']['title']['description'] for kind in ('qa', 'announcement', 'course', '')}
        self.assertIn('question mark', titles.pop('qa'))
        self.assertEqual(set(titles.values()), {extract.TITLE['description']})

    def test_wording_stays_while_the_source_text_does(self):
        posts = {1: Post('Asha', 'asha', NOW), **{n: post for n, post in self.topic().posts.items() if n > 1}}
        self.answers[extract.EXTRACT] = draft(title='How do we renew?', question='How do we renew?', short_answer='Apply.', posts=[2],
                                              sections=[{'section': 'Under section 16', 'quote': 'under section 16'}])
        self.run_items(self.topic(posts=posts))
        wording = lambda: tuple(getattr(self.latest(), name) for name in ('title', 'summary', 'question', 'body', 'sections_cited'))
        first = wording()
        self.assertEqual(self.latest().answered_at, NOW + timedelta(days=1))
        # The source's time stamp moves, and a changed law area makes a new request, which is answered in other words.
        LawArea.objects.update(description='Foreign contributions.')
        self.answers[extract.EXTRACT] = draft(title='Which form renews it?', summary='Apply again.', question='Which form?', short_answer='Apply again.', posts=[2, 3],
                                              sections=[{'section': 'section 16', 'quote': 'under section 16'}])
        later = self.topic(posts=posts, updated_at=NOW + timedelta(days=1))
        self.assertEqual(self.run_items(later).counts['LLM calls'], 1)
        self.assertEqual(wording(), first)
        # Mina's reply is not behind the wording that stays.
        behind = lambda: ([str(credit) for credit in self.latest().credits.all()], self.latest().answered_at)
        self.assertEqual(behind(), (['Ravi'], NOW + timedelta(days=1)))
        self.run_items(later, force=True)
        self.assertEqual(behind(), (['Ravi', 'Mina'], NOW + timedelta(days=2)))
        self.assertEqual(wording(), ('Which form renews it?', 'Apply again.', 'Which form?', 'Apply again.', ['section 16']))
        self.answers[extract.EXTRACT] = draft(title='How do we apply again?', posts=[2])
        self.run_items(self.topic(posts=posts, text='Apply under section 16 again, says Ravi.'))
        self.assertEqual(self.latest().title, 'How do we apply again?')

    def reread(self, **values):
        """The same source text, read again with a new answer: a changed law area makes a new request."""
        LawArea.objects.update(description=f'{LawArea.objects.get().description}.')
        self.answers[extract.ANONYMOUS] = self.answers[extract.EXTRACT] = draft(**values)
        self.run_items(self.topic(**{**self.same, 'updated_at': NOW + timedelta(days=len(self.calls))}))
        return self.latest()

    GOOD = {'title': 'How do we renew?', 'summary': 'Apply.', 'question': 'How?', 'short_answer': 'Apply.', 'posts': [2]}

    def ordinary(self, **values):
        """A topic that is not from the relay account."""
        self.same = {'posts': {1: Post('Asha', 'asha', NOW), **{n: post for n, post in self.topic().posts.items() if n > 1}}, **values}

    def reading(self, saved):
        return (saved.title, saved.summary, saved.question, saved.body, saved.sections_cited, [str(credit) for credit in saved.credits.all()],
                saved.answered_at, saved.review_note)

    def test_a_refusal_in_a_later_reading_leaves_a_clean_one_as_it_is(self):
        self.ordinary()
        first = self.reading(self.reread(**self.GOOD))
        for bad in ({'title': 'Renewal in 2031?'}, {'title': ''}, {'summary': 'Pay Rs. 900.'}, {'summary': ''}, {'question': 'By 2031?'},
                    {'short_answer': 'Pay Rs. 900.'}, {'sections': [{'section': 'Section 99', 'quote': 'x'}]}, {'posts': [3, 9]}):
            with self.subTest(bad=bad):
                self.assertEqual(self.reading(self.reread(**{**self.GOOD, **bad})), first)

    def test_a_reading_with_a_refusal_is_replaced_as_a_whole(self):
        self.ordinary()
        better = {**self.GOOD, 'title': 'How to apply?', 'summary': 'Apply again.', 'posts': [3]}
        for bad in ({'title': 'Renewal in 2031?'}, {'title': ''}, {'summary': 'Pay Rs. 900.'}, {'summary': ''}, {'short_answer': 'Pay Rs. 900.'},
                    {'short_answer': ''}, {'sections': [{'section': 'Section 99', 'quote': 'x'}]}):
            with self.subTest(bad=bad):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                self.reread(**{**self.GOOD, **bad})
                saved = self.reread(**better)
                self.assertEqual(self.reading(saved), ('How to apply?', 'Apply again.', 'How?', 'Apply.', [], ['Mina'], NOW + timedelta(days=2), ''))

    def test_a_stricter_check_replaces_a_reading_that_an_older_one_let_through(self):
        self.ordinary()
        self.reread(**self.GOOD)
        with patch('pattic.ingest.VERSION', 'next'):
            self.assertEqual(self.reread(**{**self.GOOD, 'summary': 'Pay Rs. 900.'}).summary, '')

    def test_a_change_of_the_rules_reaches_unchanged_items_without_a_call(self):
        topic = self.topic()
        self.run_items(topic)
        self.assertEqual(self.run_items(topic).counts['unchanged'], 1)
        with patch('pattic.ingest.VERSION', 'next'):
            counts = self.run_items(topic).counts
            self.assertEqual((counts['unchanged'], counts['LLM calls'], counts['LLM answers reused']), (0, 0, 2))
            self.assertEqual(self.run_items(topic).counts['unchanged'], 1)

    def test_what_the_model_returns_does_not_make_the_source_look_changed(self):
        self.ordinary()
        first = self.reading(self.reread(**self.GOOD))
        for later in ({'posts': []}, {'posts': [3]}):
            with self.subTest(later=later):
                self.assertEqual(self.reading(self.reread(**{**self.GOOD, 'title': 'Another?', **later})), first)
        self.answers[extract.CLASSIFY] = {'kind': 'announcement', 'reason': ''}
        LLMRequest.objects.all().delete()  # The kind would come from the stored answer.
        self.assertEqual((self.reading(self.reread(**{**self.GOOD, 'title': 'Another?'})), self.latest().kind), (first, 'qa'))

    def test_the_date_asked_follows_the_kind_that_a_record_keeps(self):
        self.ordinary()
        for kept, asked in [('qa', NOW), ('announcement', None)]:
            with self.subTest(kept=kept):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                for kind in (kept, 'announcement' if kept == 'qa' else 'qa'):
                    LLMRequest.objects.all().delete()
                    self.answers[extract.CLASSIFY] = {'kind': kind, 'reason': ''}
                    saved = self.reread(**self.GOOD)
                    self.assertEqual((saved.kind, saved.asked_at), (kept, asked))

    def test_a_misquoted_author_leaves_a_page_as_it_is_and_a_later_quote_mends_it(self):
        text = 'June 2026\n\n15th June: EPF\n\nBy Asha Rao'
        def read(source, title, quote):
            LawArea.objects.update(description=f'{LawArea.objects.get().description}.')
            LLMRequest.objects.all().delete()
            found = [{'name': 'Asha Rao', 'kind': 'person', 'quote': quote}]
            self.answers[extract.SPLIT] = {'questions': [2], 'contributors': found}
            self.answers[extract.EXTRACT] = draft(title=title, summary='A filing.', question='What?', short_answer='One.')
            self.answers[extract.DEADLINES] = {'contributors': found, 'filings': [{
                'name': 'EPF', 'title': title, 'summary': 'A filing.', 'law_area': '', 'sections': [], 'applies_to': '', 'applies_to_quote': '',
                'portal': '', 'due_dates': [{'date': '2026-06-15', 'label': '', 'quote': '15th June: EPF'}]}]}
            values = {'text': text, 'updated_at': NOW + timedelta(days=len(self.calls))}
            self.run_items(self.faq(**values) if source == 'faq' else self.faq(kind='deadline', title='Compliance Calendar', **values))
            return self.latest().title, [str(credit) for credit in self.latest().credits.all()]
        good, bad = 'By Asha Rao', 'Written by Asha Rao'
        for source in ('faq', 'calendar'):
            with self.subTest(source=source):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                self.assertEqual(read(source, 'What is it?', bad), ('What is it?', []))
                self.assertEqual(read(source, 'What is this?', good), ('What is this?', ['Asha Rao']))
                self.assertEqual(read(source, 'What is that?', bad), ('What is this?', ['Asha Rao']))

    def test_a_field_that_an_editor_gives_back_follows_the_last_reading(self):
        self.ordinary()
        first = self.reading(self.reread(**self.GOOD, law_area='fcra', sections=[{'section': 'Section 16', 'quote': 'x'}]))
        editor = get_user_model().objects.create_user('editor')
        other = Contributor.objects.create(name='Other', slug='other', kind='person')
        item = self.latest()
        item.title, item.body, item.law_area, item.sections_cited, item.answered_at = 'Mine?', 'Mine.', None, [], NOW
        item.credits = [Credit(contributor=other)]
        item.save_revision(user=editor).publish()  # Protection can be lifted from what is published.
        self.assertEqual(self.reread(**self.GOOD).title, 'Mine?')
        item = self.latest()
        self.assertEqual(set(item.protected_fields), {'title', 'body', 'law_area', 'sections_cited', 'answered_at', 'credits'})
        item.protected_fields = ['body']
        item.save_revision(user=editor)
        saved = self.reread(**{**self.GOOD, 'title': 'Another?'})
        self.assertEqual((saved.body, saved.law_area), ('Mine.', self.area))
        saved.body = 'Apply.'
        self.assertEqual(self.reading(saved), first)

    def test_a_deadline_gets_its_dates_back(self):
        def read():
            LawArea.objects.update(description=f'{LawArea.objects.get().description}.')
            self.answers[extract.DEADLINES] = {'contributors': [], 'filings': [{
                'name': 'EPF', 'title': 'EPF', 'summary': 'A filing.', 'law_area': '', 'sections': [], 'applies_to': '', 'applies_to_quote': '',
                'portal': '', 'due_dates': [{'date': '2026-06-15', 'label': '', 'quote': '15th June: EPF'}]}]}
            self.run_items(self.faq(kind='deadline', title='Compliance Calendar', text='June 2026\n\n15th June: EPF',
                                    updated_at=NOW + timedelta(days=len(self.calls))))
            return [str(due) for due in self.latest().due_dates.all()]
        read()
        editor, item = get_user_model().objects.create_user('editor'), self.latest()
        item.due_dates = [DueDate(due_on=NOW.date())]
        item.save_revision(user=editor).publish()
        self.assertEqual(read(), ['2026-01-01'])
        item = self.latest()
        item.protected_fields = []
        item.save_revision(user=editor)
        self.assertEqual(read(), ['2026-06-15'])

    def test_a_reading_that_is_not_taken_adds_no_contributor(self):
        self.ordinary()
        self.reread(**self.GOOD)
        self.reread(**{**self.GOOD, 'posts': [2, 3]})
        self.assertEqual(list(Contributor.objects.values_list('name', flat=True)), ['Ravi'])

    def test_a_note_about_a_credit_goes_once_an_editor_has_settled_it(self):
        self.ordinary()
        ravi = Contributor.objects.create(name='Ravi', slug='ravi', kind='person')
        self.assertIn('credit to check', self.reread(**self.GOOD).review_note)
        Contributor.objects.filter(pk=ravi.pk).update(aliases=['ravi'])
        self.assertEqual(self.reread(**self.GOOD).review_note, '')

    def test_a_credit_that_was_refused_is_added_by_a_later_reading(self):
        self.ordinary(source='newsletter', kind='announcement', options=(), posts={}, text='By Ravi. Apply under section 16.')
        entry = lambda quote: [{'name': 'Ravi', 'kind': 'person', 'quote': quote}]
        saved = self.reread(contributors=entry('Written by Ravi'))
        self.assertEqual((saved.credits.count(), 'evidence rejected contributor' in saved.review_note), (0, True))
        saved = self.reread(contributors=entry('By Ravi'))
        self.assertEqual(([str(credit) for credit in saved.credits.all()], saved.review_note), (['Ravi'], ''))

    def test_questions_follow_a_change_of_the_author_elsewhere_on_the_page(self):
        self.answers[extract.EXTRACT] = draft(question='What?', short_answer='One.')
        for day, (text, found, credited) in enumerate([
                ('FAQ', [], ['PATTIC']), ('Written by Asha Rao', [('Asha Rao', 'Written by Asha Rao')], ['Asha Rao']),
                ('By Asha Rao', [('Asha Rao', 'Written by Asha Rao')], []), ('FAQ', [], ['PATTIC'])]):
            with self.subTest(day=day):
                self.answers[extract.SPLIT] = {'questions': [2], 'contributors': [{'name': name, 'kind': 'person', 'quote': quote} for name, quote in found]}
                self.run_items(self.faq(text=text, html=f'<p>{day}</p>{QuestionTests.HTML}', updated_at=NOW))
                self.assertEqual([str(credit) for credit in self.latest().credits.all()], credited)

    def test_government_departments_are_not_credited(self):
        for name in ('Income Tax Department', 'The Income-tax Department', 'Ministry of Labour & Employment', 'Ministry of Labour & Employment (MoLE)',
                     'Ministry of Employment & Labour', 'Union Ministry of Labour and Employment, Government of India', 'Ministry of Home Affairs',
                     'Ministry of Corporate Affairs', 'Central Board of Direct Taxes (CBDT)', 'CBDT', 'Government of Kerala', 'EPFO',
                     "Employees' Provident Fund Organisation", 'Labour Department'):
            with self.subTest(name=name):
                self.assertTrue(is_government(name))
        for name in ('Pacta', 'Prison Ministry India', 'Centre for Good Governance', 'Institute of Chartered Accountants of India (ICAI)', 'PATTIC',
                     'Department of Social Work, Asha College', 'Bombay Stock Exchange', 'Mole Rao'):
            with self.subTest(name=name):
                self.assertFalse(is_government(name))

    def test_icai_is_not_credited_for_now(self):
        text = 'Issued by {} with Pacta'
        entry = lambda name, quote, kind='organisation': {'name': name, 'kind': kind, 'quote': quote}
        for name, kind, credited in [
                *((name, 'organisation', False) for name in (
                    'ICAI', 'Institute of Chartered Accountants of India', 'The Institute of Chartered Accountants of India',
                    'Institute of Chartered Accountants of India (ICAI)', 'ICAI (Institute of Chartered Accountants of India)',
                    'The Institute of Chartered Accountants of India, New Delhi', 'Accounting Standards Board (ASB) of ICAI',
                    'Accounting Standards Board of ICAI (ASB)', 'Accounting Standards Board of the Institute of Chartered Accountants of India',
                    'Committee for Co-operatives and NPO Sectors of ICAI', 'Auditing and Assurance Standards Board (AASB) of ICAI',
                    'Accounting Standards Board, ICAI', 'Council of ICAI', 'WIRC of ICAI', 'Ernakulam Branch of SIRC of ICAI', 'ICAI Kochi Branch',
                    'ICAI Registered Valuers Organisation')),
                ('ICAIR', 'organisation', True), ('S. Sahoo & Co. Chartered Accountants', 'organisation', True),
                ('ICAI member Mina Shah', 'person', True), ('Mina Shah, Council Member, ICAI', 'person', True),
                ('Mina Shah, Chairman, Ernakulam Branch of ICAI', 'person', True)]:
            for others in ([], ['Pacta']):
                with self.subTest(name=name, others=others):
                    KnowledgeItem.objects.all().delete()
                    SourceRecord.objects.all().delete()
                    self.answers[extract.SPLIT] = {'questions': [2], 'contributors': [entry(name, f'Issued by {name}', kind), *(entry(each, f'with {each}') for each in others)]}
                    self.answers[extract.EXTRACT] = draft(title='What is it?', summary=f'{name} says so.')
                    self.run_items(self.faq(text=text.format(name), html=f'<p>{name} {others}</p>{QuestionTests.HTML.replace("One", f"One, says {name}")}'))
                    saved = self.latest()
                    self.assertEqual([str(credit) for credit in saved.credits.all()], [*([name] if credited else [] if others else ['PATTIC']), *others])
                    self.assertEqual(saved.summary, f'{name} says so.')
        self.assertFalse(Contributor.objects.filter(name__contains='India').exists())

    def test_what_a_department_wrote_is_credited_to_whoever_else_made_it_or_to_pattic(self):
        entry = lambda name, quote: {'name': name, 'kind': 'organisation', 'quote': quote}
        department, pacta = entry('Income Tax Department', 'Issued by the Income Tax Department'), entry('Pacta', 'with Pacta')
        text = 'Issued by the Income Tax Department with Pacta'
        for found, credited in [([department], ['PATTIC']), ([{**department, 'quote': 'Not there'}], ['PATTIC']), ([department, pacta], ['Pacta'])]:
            with self.subTest(found=found):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                self.answers[extract.SPLIT] = {'questions': [2], 'contributors': found}
                self.answers[extract.EXTRACT] = draft(contributors=found)
                self.run_items(self.faq(text=text, html=f'<p>{found}</p>{QuestionTests.HTML}'), self.topic(
                    source='newsletter', source_id='post-1', kind='announcement', options=(), posts={}, text=f'{text}. {found}'))
                for source in ('library', 'newsletter'):
                    self.assertEqual([str(credit) for credit in self.latest(source=source).credits.all()], credited)
        self.assertFalse(Contributor.objects.filter(name__contains='Department').exists())

    def test_a_reading_that_finds_the_asker_clears_the_draft_of_an_earlier_one(self):
        self.same = {'text': self.ASKED, 'title': 'Asha Trust: how to renew?'}
        named = {'title': 'Can Asha Trust renew?', 'summary': 'Asha Trust can apply.', 'question': 'Can Asha Trust renew?',
                 'short_answer': 'Asha Trust can apply.', 'posts': [2]}
        for later in (named, {**named, 'title': 'Can a trust renew?', 'summary': 'Apply.', 'question': 'Can we?', 'short_answer': 'Apply.'}):
            with self.subTest(later=later):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                self.assertIn('Asha Trust', self.reread(**named, identifying=[]).summary)
                saved = self.reread(**later, identifying=self.IDENTIFYING)
                self.assertNotIn('Asha', f'{saved.title} {saved.summary} {saved.question} {saved.body}')
                self.assertEqual('refused' in saved.review_note, later is named)

    def test_a_credit_goes_when_a_later_reading_finds_that_it_names_the_asker(self):
        self.same = {'text': 'Apply under section 16, says Ravi. Thanks, Mina'}
        self.assertEqual([str(credit) for credit in self.reread(posts=[2, 3], identifying=[]).credits.all()], ['Ravi', 'Mina'])
        saved = self.reread(posts=[2, 3], identifying=[{'detail': 'Mina', 'type': 'person'}])
        self.assertEqual([str(credit) for credit in saved.credits.all()], ['Ravi'])

    def test_an_asker_is_found_under_another_form_of_the_name(self):
        for known, author, username, detail in [('Mina Shah', 'CA Mina Shah', 'mina', 'CA Mina Shah'), ('CA Mina Shah', 'Mina Shah', 'mina', 'Mina Shah'),
                                                ('M. Shah', 'M Shah', 'mina_shah', 'Mina Shah'), ('Mina', 'Mina', 'minashah', 'Ms Mina Shah')]:
            with self.subTest(known=known, detail=detail):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                Contributor.objects.all().delete()
                Contributor.objects.create(name=known, slug='mina', kind='person', aliases=['mina_shah'] if known == 'M. Shah' else [])
                self.same = {'text': f'Apply under section 16, says Ravi. Thanks, {detail}',
                             'posts': {**self.topic().posts, 3: Post(author, username, NOW + timedelta(days=2))}}
                credits = lambda saved: [str(credit) for credit in saved.credits.all()]
                self.assertEqual(credits(self.reread(posts=[2, 3], identifying=[])), ['Ravi', known])
                saved = self.reread(posts=[2, 3], identifying=[{'detail': detail, 'type': 'person'}], summary=f'{name_key(detail).title()} asks.')
                self.assertEqual((credits(saved), saved.summary), (['Ravi'], ''))
                self.assertNotIn('Shah', saved.review_note)
                self.assertIn('a reply is not credited', saved.review_note)

    def test_a_reading_that_misses_the_asker_still_knows_an_earlier_one(self):
        self.same = {'text': self.ASKED, 'title': 'Asha Trust: how to renew?'}
        self.reread(title='Can a trust renew?', identifying=self.IDENTIFYING)
        saved = self.reread(title='Can Asha Trust renew?', summary='Asha Trust can apply.', identifying=[])
        self.assertEqual((saved.title, saved.summary, saved.slug), ('Anonymous question', '', 'can-a-trust-renew'))

    def test_the_asker_is_remembered_once_the_topic_no_longer_names_them(self):
        noted = 'identity to check: the record could identify the member who asked'
        for live in (False, True):
            with self.subTest(live=live):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                self.same = {'text': self.ASKED, 'title': 'Asha Trust: how to renew?'}
                self.reread(title='Can a trust renew?', identifying=self.IDENTIFYING)
                KnowledgeItem.objects.update(slug='can-asha-trust-renew')
                record = KnowledgeItem.objects.get().get_latest_revision_as_object()
                record.slug = 'can-asha-trust-renew'
                record.save_revision(automated=True)
                if live:
                    record.get_latest_revision().publish()
                self.same = {'text': 'We ask how to renew. Apply under section 16, says Ravi.', 'title': 'How to renew?'}
                for _ in range(2):  # Also for the run after the next one.
                    self.reread(title='Can a trust renew?', identifying=[])
                    item = KnowledgeItem.objects.get()
                    self.assertEqual((item.slug, item.source_review_required, item.get_latest_revision_as_object().review_note),
                                     ('can-asha-trust-renew', True, noted) if live else ('can-a-trust-renew', False, ''))
                    self.assertIn('Asha Trust', [each['detail'] for each in SourceRecord.objects.get().evidence['details']])

    def test_a_forced_run_still_knows_the_asker(self):
        self.same = {'text': self.ASKED}
        self.reread(title='Can we renew?', identifying=self.IDENTIFYING)
        self.answers[extract.ANONYMOUS] = draft(title='Can Asha Trust renew?', identifying=[])
        LLMRequest.objects.all().delete()
        self.run_items(self.topic(**self.same), force=True)
        self.assertNotIn('Asha Trust', self.latest().title)
        self.assertIn('Asha Trust', [each['detail'] for each in SourceRecord.objects.get().evidence['details']])

    def test_a_wrong_detail_is_cleared_for_good_and_without_a_call(self):
        self.same = {'text': self.ASKED}
        topic = self.topic(**self.same)
        self.answers[extract.ANONYMOUS] = draft(title='Can we renew?', summary='Ravi says apply.', posts=[2],
                                                identifying=[*self.IDENTIFYING, {'detail': 'Ravi', 'type': 'person'}])
        read = lambda: (self.latest().summary, [str(credit) for credit in self.latest().credits.all()])
        self.run_items(topic)
        self.assertEqual(read(), ('', []))
        self.assertIn('--ids', self.command(topic, options=['--not-asker', 'ravi'])[1])
        calls = len(self.calls)
        self.command(topic, options=['--ids', '7', '--not-asker', 'ravi'])
        self.assertEqual((read(), len(self.calls)), (('Ravi says apply.', ['Ravi']), calls))
        with patch('pattic.ingest.VERSION', 'next'):
            self.run_items(topic)
        self.assertEqual(read(), ('Ravi says apply.', ['Ravi']))
        details = [each['detail'] for each in SourceRecord.objects.get().evidence['details']]
        self.assertEqual(('Asha Trust' in details, 'Ravi' in details), (True, False))

    def test_a_detail_cleared_by_mistake_is_put_back(self):
        self.same = {'text': self.ASKED}
        topic = self.topic(**self.same)
        clear = lambda option: self.command(topic, options=['--ids', '7', option, 'asha trust'])
        for reported in (self.IDENTIFYING, []):  # Whether or not the reading in use still reports the detail.
            with self.subTest(reported=reported):
                self.reread(title='Can Asha Trust renew?', identifying=reported)
                clear('--not-asker')
                self.assertIn('Asha Trust', self.latest().title)
                calls = len(self.calls)
                self.assertEqual(clear('--asker')[1], '')
                self.assertEqual(len(self.calls), calls)
                self.assertNotIn('Asha Trust', self.latest().title)
                self.assertEqual(SourceRecord.objects.get().evidence['not_asker'], [])
        self.run_items(topic, force=True)
        self.assertNotIn('Asha Trust', self.latest().title)
        self.assertIn('--ids', self.command(topic, options=['--asker', 'asha trust'])[1])

    def test_the_address_of_a_draft_loses_the_asker(self):
        self.same = {'text': self.ASKED, 'title': 'Asha Trust: how to renew?'}
        self.assertEqual(self.reread(title='Can Asha Trust renew?', identifying=[]).slug, 'can-asha-trust-renew')
        saved = self.reread(title='Can a trust renew?', identifying=self.IDENTIFYING)
        item = KnowledgeItem.objects.get()
        self.assertEqual((saved.slug, item.slug, item.source_review_required), ('can-a-trust-renew', 'can-a-trust-renew', False))

    def test_an_editor_is_told_when_a_published_record_or_their_own_words_name_the_asker(self):
        noted = 'identity to check: the record could identify the member who asked'
        self.same = {'text': self.ASKED, 'title': 'Asha Trust: how to renew?'}
        self.reread(title='Can Asha Trust renew?', identifying=[]).get_latest_revision().publish()
        saved = self.reread(title='Can a trust renew?', identifying=self.IDENTIFYING)
        item = KnowledgeItem.objects.get()
        self.assertEqual((item.title, item.slug, item.source_review_required), ('Can Asha Trust renew?', 'can-asha-trust-renew', True))
        self.assertEqual((saved.title, saved.slug, saved.review_note), ('Can a trust renew?', 'can-asha-trust-renew', noted))
        KnowledgeItem.objects.all().delete()
        SourceRecord.objects.all().delete()
        saved = self.reread(title='Can a trust renew?', identifying=[])
        saved.title = 'Can Asha Trust renew?'
        saved.save_revision(user=get_user_model().objects.create_user('editor'))
        saved = self.reread(title='Can we renew?', identifying=self.IDENTIFYING)
        self.assertEqual((saved.title, saved.review_note, KnowledgeItem.objects.get().source_review_required), ('Can Asha Trust renew?', noted, True))

    def test_questions_are_not_credited_to_pattic_when_the_page_names_an_author(self):
        for quote, credited in [('Written by Asha Rao', []), ('By Asha Rao', ['Asha Rao'])]:
            self.answers[extract.SPLIT] = {'questions': [2], 'contributors': [{'name': 'Asha Rao', 'kind': 'person', 'quote': quote}]}
            self.run_items(self.faq(title=f'FAQ, {len(credited)}'))
            self.assertEqual([str(credit) for credit in self.latest().credits.all()], credited)

    def test_a_law_area_is_described_to_the_model(self):
        self.area.description = 'Foreign contributions.'
        self.assertIn('fcra (FCRA: Foreign contributions.)', extract.law_area([self.area])['description'])

    def test_a_library_page_or_newsletter_without_an_author_is_credited_to_pattic(self):
        pattic = Contributor.objects.create(kind='organisation', name='PATTIC', slug='pattic')
        named = [{'name': 'Ravi', 'kind': 'person', 'quote': 'says Ravi'}]
        for source, found, credited in [('newsletter', [], ['PATTIC']), ('library', [], ['PATTIC']), ('newsletter', named, ['Ravi']), ('forum', [], []),
                                        ('newsletter', [{'name': 'Team PATTIC', 'kind': 'organisation', 'quote': 'By Team PATTIC'}], ['PATTIC']),
                                        ('newsletter', [{'name': 'The pattic team', 'kind': 'organisation', 'quote': 'From the pattic team'}], ['PATTIC']),
                                        ('library', [{'name': 'Library', 'kind': 'organisation', 'quote': 'Source: Library, Risks'}], ['PATTIC']),
                                        # A name the evidence does not support waits for an editor.
                                        ('library', [*named, {**named[0], 'quote': 'by Ravi'}][1:], [])]:
            with self.subTest(source=source, found=found):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                self.answers[extract.EXTRACT] = draft(contributors=found)
                # Its own text for each case: a stored answer is reused for the same one.
                self.run_items(self.topic(source=source, kind='announcement', options=(), posts={}, text=f'{source} {credited} {[each["name"] for each in found]}, Source: Library, Risks, By Team PATTIC, From the pattic team, says Ravi. Apply under section 16.'))
                self.assertEqual([str(credit) for credit in self.latest().credits.all()], credited)
        self.assertEqual(Contributor.objects.get(name='PATTIC'), pattic)

    def assert_deleted_for_good(self, model, item, change, source_id=None):
        """Deleted, a record stays away from every kind of run, and only --bring-back returns it."""
        source_id = source_id or item.source_id
        found = model.objects.filter(source_id=source_id)
        self.run_items(item)
        others = set(model.objects.exclude(source_id=source_id).values_list('pk', flat=True))
        found.get().delete()
        for force in (False, True):
            self.run_items(item, force=force)
            self.assertFalse(found.exists())
        with patch('pattic.ingest.VERSION', 'next'):
            self.run_items(item)
        self.assertFalse(found.exists())
        self.run_items(change)
        self.assertFalse(found.exists())
        self.assertIn('No deleted record of: 99', self.command(change, options=['--bring-back', source_id, '99'], source=item.source)[1])
        self.command(change, options=['--bring-back', source_id], source=item.source)
        self.assertTrue(found.exists())
        self.assertLessEqual(others, set(model.objects.values_list('pk', flat=True)))

    def test_a_deleted_draft_never_returns_by_itself(self):
        self.assert_deleted_for_good(KnowledgeItem, self.topic(), self.topic(text='Apply under section 16 anew.', updated_at=NOW + timedelta(days=1)))

    def test_a_deleted_job_never_returns_by_itself(self):
        self.answers[extract.RELEVANCE] = {'area': 'accounts', 'quote': 'Keep the books'}
        self.assert_deleted_for_good(JobListing, self.job(), self.job(text='Keep the books of accounts well', updated_at=NOW + timedelta(days=1)))

    def test_a_deleted_question_never_returns_with_its_page(self):
        self.answers[extract.SPLIT] = {'questions': [2, 4], 'contributors': []}
        self.answers[extract.EXTRACT] = draft(question='What?', short_answer='One.')
        page = self.faq()
        self.run_items(page)
        self.assert_deleted_for_good(KnowledgeItem, page, self.faq(html=QuestionTests.HTML.replace('One', 'One more'), updated_at=NOW + timedelta(days=1)),
                                     KnowledgeItem.objects.earliest('pk').source_id)

    def test_a_deleted_deadline_never_returns_with_its_calendar(self):
        filing = lambda name, quote: {'name': name, 'title': name, 'summary': '', 'law_area': '', 'sections': [], 'applies_to': '', 'applies_to_quote': '',
                                      'portal': '', 'due_dates': [{'date': '2026-06-15', 'label': '', 'quote': quote}]}
        self.answers[extract.DEADLINES] = {'contributors': [], 'filings': [filing('EPF', '15th June: EPF'), filing('ESI', '15th June: ESI')]}
        calendar = lambda more='', **values: self.faq(kind='deadline', title='Compliance Calendar', text=f'June 2026\n\n15th June: EPF\n\n15th June: ESI{more}', **values)
        page = calendar()
        self.assert_deleted_for_good(KnowledgeItem, page, calendar('\n\nPay online.', updated_at=NOW + timedelta(days=1)), f'{page.source_id}#epf')

    def test_only_a_record_that_somebody_deleted_stays_away(self):
        self.answers[extract.RELEVANCE] = {'area': '', 'quote': ''}
        self.run_items(self.job())  # Never listed, so a later version of the advert can be.
        self.answers[extract.RELEVANCE] = {'area': 'accounts', 'quote': 'Keep the books'}
        self.run_items(self.job(text='Keep the books of accounts', title='Accounts officer', updated_at=NOW + timedelta(days=1)))
        self.assertTrue(JobListing.objects.exists())
        self.run_items(self.topic())
        copy = KnowledgeItem.objects.create(kind='qa', title='Copy', slug='copy', source='forum', source_id='7')
        copy.delete()
        self.assertFalse(SourceRecord.objects.filter(deleted=True).exists())

    def test_a_calendar_that_becomes_one_announcement_leaves_its_deadlines_to_an_editor(self):
        KnowledgeItem.objects.create(source='newsletter', source_id='post-1#epf', kind='deadline', title='EPF', slug='epf', source_values={'kind': 'deadline'})
        self.answers[extract.EXTRACT] = draft(title='December calendar')
        self.run_items(self.topic(source='newsletter', source_id='post-1', kind='announcement', options=(), posts={}))
        self.assertEqual(list(KnowledgeItem.objects.order_by('pk').values_list('source_id', 'kind', 'source_review_required')),
                         [('post-1#epf', 'deadline', True), ('post-1', 'announcement', False)])

    def test_deadlines_are_not_flagged_when_the_announcement_is_not_saved(self):
        KnowledgeItem.objects.create(source='newsletter', source_id='post-1#epf', kind='deadline', title='EPF', slug='epf', source_values={'kind': 'deadline'})
        self.answers[extract.EXTRACT] = LLMError('HTTP 500')
        with self.assertRaises(LLMError):
            self.run_items(self.topic(source='newsletter', source_id='post-1', kind='announcement', options=(), posts={}))
        self.assertFalse(KnowledgeItem.objects.get().source_review_required)

    def test_an_accepted_answer_is_always_credited(self):
        self.run_items(self.topic(posts={1: Post('Asha', 'asha', NOW), 2: Post('Ravi', 'ravi', NOW, accepted=True)}))
        self.assertEqual([str(credit) for credit in self.latest().credits.all()], ['Ravi'])

    ASKED = ('--- Post 1 by curious.rabbit, 2026-01-01 ---\nI am Meera Nair of Asha Trust, registered in 2019, asking on 01-04-2026 for 2024-2025. PAN AAATA1234F, '
             'call 98450 12345 or meera@asha.example.\n\n--- Post 2 by Ravi, 2026-01-02 ---\nAsha Trust can apply under section 16. '
             'The helpline is 1800112345.')
    IDENTIFYING = [{'detail': 'Meera Nair', 'type': 'person'}, {'detail': 'Asha Trust', 'type': 'organisation'},
                   {'detail': 'Not In The Source', 'type': 'organisation'}]

    def anonymous(self, **values):
        self.answers[extract.ANONYMOUS] = draft(identifying=self.IDENTIFYING, posts=[2], **values)
        ingest = self.run_items(self.topic(text=self.ASKED, title='Asha Trust: how to renew?'))
        return ingest, self.latest()

    def test_an_anonymous_question_keeps_its_facts_and_loses_the_asker(self):
        ingest, saved = self.anonymous(title='Renewal for a trust?', summary='A trust registered in 2019 can apply under section 16 for 2024-2025.')
        self.assertEqual((saved.title, saved.summary, saved.review_note),
                         ('Renewal for a trust?', 'A trust registered in 2019 can apply under section 16 for 2024-2025.', ''))
        self.assertEqual([str(credit) for credit in saved.credits.all()], ['Ravi'])
        self.assertEqual(SourceRecord.objects.get().evidence['identifying'], ['number_or_contact', 'organisation', 'person'])
        prompt = self.calls[-1][1]
        self.assertIn('is anonymous', prompt)
        self.assertIn('a trust registered in 2019', prompt)

    def test_a_draft_that_identifies_the_asker_is_refused_without_repeating_the_detail(self):
        for summary in ('Asha Trust can apply.', "Asha Trust's renewal is due.", 'Ask Meera Nair.', 'The PAN is AAATA1234F.',
                        'Call 9845012345.', 'Write to meera@asha.example.'):
            with self.subTest(summary=summary):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                ingest, saved = self.anonymous(title='Asha Trust renewal', summary=summary, question=summary, short_answer=summary)
                # The source's own title names the trust too, so it cannot stand in.
                self.assertEqual((saved.title, saved.summary, saved.slug), ('Anonymous question', '', 'anonymous-question'))
                self.assertEqual((saved.question, saved.body), ('', ''))
                self.assertEqual(saved.review_note, 'title refused: it could identify the member who asked\n'
                                                    'summary refused: it could identify the member who asked\n'
                                                    'question refused: it could identify the member who asked\n'
                                                    'short answer refused: it could identify the member who asked')

    def test_an_asker_who_replies_under_their_own_name_is_not_credited(self):
        self.answers[extract.ANONYMOUS] = draft(identifying=[{'detail': name, 'type': 'person'} for name in ('Mina', 'curious.rabbit')], posts=[2, 3])
        self.run_items(self.topic(text='Apply under section 16, says Ravi. curious.rabbit asked. Thanks, Mina'))
        saved = self.latest()
        self.assertEqual([str(credit) for credit in saved.credits.all()], ['Ravi'])
        self.assertEqual(saved.review_note, 'a reply is not credited: its author could be the member who asked')
        self.assertEqual(SourceRecord.objects.get().evidence['identifying'], ['person'])

    def test_a_number_in_a_reply_does_not_identify_the_asker(self):
        self.assertEqual(self.anonymous(title='Renewal', summary='The helpline is 1800112345.')[1].summary, 'The helpline is 1800112345.')

    def test_notes_and_reasons_do_not_repeat_the_details(self):
        self.answers[extract.CLASSIFY] = {'kind': 'none', 'reason': 'Meera Nair of asha trust greets.'}
        _, saved = self.anonymous(title='Renewal', summary='', sections=[{'section': 'Section 99', 'quote': 'x'}, {'section': 'Asha Trust', 'quote': 'x'}])
        self.assertEqual(saved.review_note, "[removed] of [removed] greets.\nevidence rejected section='Section 99': number not found in the source")

    def test_only_topics_from_the_relay_account_are_anonymous(self):
        self.assertTrue(privacy.is_anonymous(self.topic()))
        self.assertFalse(privacy.is_anonymous(self.topic(posts={1: Post('Asha', 'asha', NOW), 2: Post('', 'curious.rabbit', NOW)})))
        self.assertFalse(privacy.is_anonymous(self.faq()))

    def test_known_contributors_are_reused(self):
        known = Contributor.objects.create(kind='person', name='CA Chhabil Gadia', slug='gadia', aliases=['Chhabil G'])
        self.answers[extract.EXTRACT] = draft(posts=[2, 3])
        self.run_items(self.topic(posts={2: Post('Chhabil Gadia', 'x', NOW), 3: Post('chhabil_g', 'y', NOW)}))
        self.assertEqual([credit.contributor for credit in self.latest().credits.all()], [known])

    def test_forum_accounts_are_matched_before_names(self):
        gadia = Contributor.objects.create(kind='person', name='CA Chhabil Gadia', slug='gadia', aliases=['CA_Chhabil_Gadia'])
        sharad = Contributor.objects.create(kind='person', name='Sharad', slug='sharad')
        self.answers[extract.EXTRACT] = draft(posts=[2, 3])
        topic = self.topic(posts={2: Post('Chhabil', 'CA_Chhabil_Gadia', NOW), 3: Post('Sharad', 'sharad_99', NOW)})
        self.run_items(topic)
        saved = self.latest()
        self.assertEqual([credit.contributor for credit in saved.credits.all()], [gadia, sharad])
        self.assertEqual(saved.review_note, 'credit to check: forum account sharad_99 matched Sharad by display name only')
        # Once an editor has added the account to the contributor, there is nothing left to check.
        Contributor.objects.filter(pk=sharad.pk).update(aliases=['sharad_99'])
        self.run_items(topic, force=True)
        self.assertEqual(self.latest().review_note, '')

    def test_a_new_contributor_keeps_the_account_and_gets_a_valid_slug(self):
        self.answers[extract.EXTRACT] = draft(posts=[2])
        self.run_items(self.topic(posts={2: Post('Ravi_ Kumar', 'ravik', NOW)}))
        self.assertEqual(list(Contributor.objects.values_list('name', 'slug', 'aliases')), [('Ravi_ Kumar', 'ravi-kumar', ['ravik'])])

    def test_items_without_a_kind_go_to_the_review_list(self):
        self.answers[extract.CLASSIFY] = {'kind': 'none', 'reason': 'It is a greeting.'}
        self.answers[extract.EXTRACT] = draft(posts=[2])
        ingest = self.run_items(self.topic(), self.topic(source_id='8', options=(), review='Site Feedback.'))
        self.assertEqual([(saved.kind, saved.review_note, saved.credits.count()) for saved in (self.latest(source_id='7'), self.latest(source_id='8'))],
                         [('', 'It is a greeting.', 0), ('', 'Site Feedback.', 0)])
        self.assertEqual([reason for *_, reason in ingest.review], ['It is a greeting.', 'Site Feedback.'])
        # A rule decided the second one, and its identical draft request was answered from the stored response.
        self.assertEqual([prompt for _, prompt, _ in self.calls], [extract.CLASSIFY, extract.ANONYMOUS])

    def test_unchanged_items_make_no_call_and_no_write(self):
        self.run_items(self.topic())
        revisions = KnowledgeItem.objects.get().revisions.count()
        ingest = self.run_items(self.topic())
        self.assertEqual((ingest.counts['unchanged'], len(self.calls)), (1, 2))
        # Forced, the stored responses answer the same requests.
        ingest = self.run_items(self.topic(), force=True)
        self.assertEqual((ingest.counts['LLM calls'], ingest.counts['LLM answers reused'], len(self.calls)), (0, 2, 2))
        self.assertEqual(KnowledgeItem.objects.get().revisions.count(), revisions)
        self.run_items(self.topic(updated_at=NOW + timedelta(days=1), text='Now apply under section 16 in Form FC-3C.'))
        self.assertEqual((len(self.calls), KnowledgeItem.objects.count()), (4, 1))

    def test_a_published_record_stays_as_it_is_and_protected_fields_are_kept(self):
        self.run_items(self.topic())
        item = self.latest()
        item.summary = 'Edited'
        item.save_revision(user=get_user_model().objects.create_user('editor')).publish()
        self.answers[extract.EXTRACT] = draft(title='Renewing registration', summary='Apply again.')
        self.run_items(self.topic(text='Apply again.'))
        published = KnowledgeItem.objects.get()
        self.assertEqual((published.title, published.summary, published.live, published.has_unpublished_changes, published.source_review_required),
                         ('Renewal of registration?', 'Edited', True, True, True))
        saved = published.get_latest_revision_as_object()
        self.assertEqual((saved.title, saved.summary, saved.protected_fields), ('Renewing registration', 'Edited', ['summary']))

    def test_publishing_deals_with_a_change_in_the_source(self):
        user = get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused')
        flagged = lambda: KnowledgeItem.objects.get().source_review_required
        self.run_items(self.topic())
        item = self.latest()
        item.summary = 'Edited'
        item.save_revision(user=user).publish()
        # The same summary from the source again is not news, although the editor's differs.
        self.run_items(self.topic(text='Apply under section 16, says Ravi again.'))
        self.assertFalse(flagged())
        self.answers[extract.EXTRACT] = draft(summary='Apply again.')
        changed = self.topic(text='Apply again.')
        self.run_items(changed)
        self.assertTrue(flagged())
        self.latest().save_revision(user=user)
        self.assertTrue(flagged())  # Saving a draft settles nothing.
        KnowledgeItem.objects.get().latest_revision.publish(user=user)
        self.assertEqual((flagged(), self.latest().source_review_required, self.latest().protected_fields), (False, False, ['summary']))
        self.run_items(changed, force=True)
        self.assertFalse(flagged())

    def test_locked_records_are_left_for_the_next_run(self):
        self.run_items(self.topic())
        KnowledgeItem.objects.update(locked=True)
        for _ in range(2):
            ingest = self.run_items(self.topic(text='Apply under section 16 again.'))
            self.assertEqual((ingest.counts['locked by an editor'], ingest.counts['unchanged']), (1, 0))
        self.assertEqual(self.latest().revisions.count(), 1)

    def test_a_refused_summary_is_left_empty_and_a_refused_title_falls_back(self):
        self.answers[extract.EXTRACT] = draft(title='Renewal in 2031', summary='Pay Rs. 900.')
        ingest = self.run_items(self.topic())
        saved = self.latest()
        self.assertEqual((saved.title, saved.summary), ('How to renew?', ''))
        self.assertIn("evidence rejected summary='Pay Rs. 900.': not in the source: rupees, 900, Rs", saved.review_note)
        self.assertEqual(len(ingest.notes), 2)
        self.assertEqual(SourceRecord.objects.get().notes, [note for *_, note in ingest.notes])

    def test_titles_can_repeat_or_have_no_latin_letters(self):
        titles = iter(['Same', 'Same', 'नवीनीकरण'])
        self.answers[extract.EXTRACT] = lambda text: draft(title=next(titles))
        self.run_items(*[self.topic(source_id=str(n), text=f'Same नवीनीकरण apply under section 16 {n}') for n in range(3)])
        self.assertEqual(list(KnowledgeItem.objects.order_by('pk').values_list('slug', flat=True)), ['same', 'same-2', 'forum-2'])

    def faq(self, html=QuestionTests.HTML, **values):
        return Item(**{'source': 'library', 'source_id': 'page-5', 'kind': 'qa', 'title': 'FAQ', 'category': 'Labour Codes (Pacta)', 'html': html,
                       'text': 'By Asha Rao', 'source_url': 'https://library.example.org/p', 'updated_at': NOW, 'published_at': NOW, **values})

    def test_each_question_of_an_faq_page_is_a_record_that_links_to_it(self):
        self.answers[extract.SPLIT] = {'questions': [2, 4, 99], 'contributors': [
            {'name': 'Pacta', 'kind': 'organisation', 'quote': 'Labour Codes (Pacta)'}, {'name': 'Dasra', 'kind': 'organisation', 'quote': 'Dasra'}]}
        self.answers[extract.EXTRACT] = lambda text: draft(title='What is it?' if 'One' in text else 'Who files?', summary='')
        ingest = self.run_items(self.faq())
        self.assertEqual(list(KnowledgeItem.objects.order_by('pk').values_list('title', 'source_id', 'source_url', 'status')), [
            ('What is it?', 'page-5#bkmrk-q1', 'https://library.example.org/p#bkmrk-q1', 'needs_review'),
            ('Who files?', 'page-5#bkmrk-q2%3A', 'https://library.example.org/p#bkmrk-q2%253A', 'needs_review')])
        self.assertEqual([str(credit) for credit in self.latest(title='Who files?').credits.all()], ['Pacta'])
        self.assertEqual([note for *_, note in ingest.notes], ["evidence rejected contributor='Dasra': name not found in the source"])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.run_items(self.faq()).counts['unchanged'], 1)
        # Editing one answer costs the page's own call and that question's.
        self.answers[extract.SPLIT] = {**self.answers[extract.SPLIT], 'questions': [2]}
        self.run_items(self.faq(html=QuestionTests.HTML.replace('One', 'One more'), updated_at=NOW + timedelta(days=1)))
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(list(KnowledgeItem.objects.order_by('pk').values_list('source_review_required', flat=True)), [False, True])

    def test_an_faq_page_without_questions_goes_to_the_review_list(self):
        self.answers[extract.SPLIT] = {'questions': [], 'contributors': []}
        self.run_items(self.faq())
        self.assertEqual((self.latest().kind, self.latest().review_note.splitlines()[0]), ('', 'No questions were found on this FAQ page.'))

    def test_records_are_flagged_when_a_page_gains_or_loses_its_questions(self):
        flags = lambda: dict(KnowledgeItem.objects.values_list('source_id', 'source_review_required'))
        page = lambda day: self.faq(html=QuestionTests.HTML.replace('One', f'One {day}'), updated_at=NOW + timedelta(days=day))
        none, some = {'questions': [], 'contributors': []}, {'questions': [2], 'contributors': []}
        for day, answer, expected in [(0, none, {'page-5': False}), (1, some, {'page-5': True, 'page-5#bkmrk-q1': False}),
                                      (2, none, {'page-5': False, 'page-5#bkmrk-q1': True})]:
            with self.subTest(day=day):
                self.answers[extract.SPLIT] = answer
                self.run_items(page(day))
                self.assertEqual(flags(), expected)
        # An editor who publishes a record that the page dropped is not asked again at the page's next change.
        gone = KnowledgeItem.objects.get(source_id='page-5#bkmrk-q1')
        gone.latest_revision.publish()
        self.run_items(page(3))
        self.assertEqual(flags(), {'page-5': False, 'page-5#bkmrk-q1': False})

    def test_a_locked_question_holds_back_the_page_but_not_the_other_questions(self):
        self.answers[extract.SPLIT] = {'questions': [2, 4], 'contributors': []}
        self.answers[extract.EXTRACT] = lambda text: draft(title='What is it?' if 'One' in text else 'Who files?', summary='')
        self.run_items(self.faq())
        KnowledgeItem.objects.filter(title='What is it?').update(locked=True)
        self.answers[extract.EXTRACT] = lambda text: draft(title='What is it exactly?' if 'One' in text else 'Who files now?', summary='')
        page = self.faq(html=QuestionTests.HTML.replace('One', 'One exactly').replace('Three', 'Three now'), updated_at=NOW + timedelta(days=1))
        self.run_items(page)
        self.assertEqual(list(KnowledgeItem.objects.order_by('pk').values_list('title', flat=True)), ['What is it?', 'Who files now?'])
        self.assertEqual(self.run_items(page).counts['locked by an editor'], 1)

    def test_a_calendar_becomes_one_deadline_for_each_filing(self):
        filing = lambda name, *dates, **values: {
            'name': name, 'title': name, 'summary': '', 'law_area': '', 'sections': [], 'applies_to': '', 'applies_to_quote': '', 'portal': '',
            'due_dates': [{'date': date, 'label': '', 'quote': quote} for date, quote in dates], **values}
        text = 'April, 2026\n\n15th April: EPF and ESI\n\nMay, 2026\n\n15th May: EPF and ESI\n\nEvery employer files on the EPFO portal.'
        april, may = ('2026-04-15', '15th April: EPF and ESI'), ('2026-05-15', '15th May: EPF and ESI')
        self.answers[extract.DEADLINES] = {'contributors': [], 'filings': [
            filing('EPF', may, april, applies_to='Every employer', applies_to_quote='Every employer files', portal='EPFO portal'),
            filing('ESI', april, ('2026-06-15', '15th May: EPF and ESI')), filing('GST', april)]}
        page = Item(source='library', source_id='page-9', kind='deadline', title='Compliance Calendar', source_url='https://library.example.org/c',
                    updated_at=NOW, published_at=NOW, text=text)
        ingest = self.run_items(page)
        epf, esi = [each.get_latest_revision_as_object() for each in KnowledgeItem.objects.order_by('pk')]
        self.assertEqual((epf.kind, epf.applies_to, epf.portal, epf.source_id), ('deadline', 'Every employer', 'EPFO portal', 'page-9#epf'))
        self.assertEqual([str(due) for due in epf.due_dates.all()], ['2026-04-15', '2026-05-15'])
        self.assertEqual([str(due) for due in esi.due_dates.all()], ['2026-04-15'])
        self.assertNotIn('Names used before', self.calls[-1][2])
        self.assertEqual(len(ingest.notes), 3)  # A date from the wrong line, a filing on nobody's line, and that filing itself.
        self.answers[extract.DEADLINES] = {'contributors': [], 'filings': [filing('EPF', april)]}
        page.updated_at += timedelta(days=1)
        page.text += ' '
        self.run_items(page)
        self.assertTrue(self.calls[-1][2].endswith('Names used before:\nEPF\nESI'))
        self.assertEqual(list(KnowledgeItem.objects.order_by('pk').values_list('source_review_required', flat=True)), [False, True])
        # The same page keeps the whole reading; any change on the page gives every deadline its new one.
        read = lambda title, *dates, **values: {'contributors': [], 'filings': [filing('EPF', *dates, title=title, summary='A filing.', **values)]}
        saved = lambda: ((each := self.latest(source_id='page-9#epf')).title, each.applies_to, each.due_dates.count())
        self.answers[extract.DEADLINES] = read('Fund', april, may, applies_to='Employers', applies_to_quote='Every employer files')
        page.text += '\n\nThe fee is 50.'
        self.run_items(page)
        self.assertEqual(saved(), ('Fund', 'Employers', 2))
        page.updated_at += timedelta(days=1)
        LawArea.objects.update(description='Foreign contributions.')
        self.answers[extract.DEADLINES] = read('Provident fund', april, applies_to='Employers', applies_to_quote='Employers have to file')
        self.assertEqual(self.run_items(page).counts['LLM calls'], 1)
        self.assertEqual(saved(), ('Fund', 'Employers', 2))
        page.text = page.text.replace('The fee is 50.', 'The fee is 100.')
        self.run_items(page)
        self.assertEqual(saved(), ('Provident fund', '', 1))

    def test_every_change_on_a_calendar_reaches_its_deadlines(self):
        for name, date, text, before, after in [
                ('Annual return', '2026-09-30', 'September 2026\n\n30 September: Annual return\n\nSmall trusts are exempt.', 'Small trusts are exempt', 'All trusts must file'),
                ('GSTR 3B', '2026-07-20', 'July 2026\n\n20th July: GSTR 3B; late fee Rs. 50 a day', 'Rs. 50', 'Rs. 100'),
                ('Form 16', '2026-06-15', 'June 2026\n\n15th June: Form 16\n\nIt is a certificate.', 'certificate', 'tax certificate'),
                ('ESI', '2026-06-15', 'June 2026\n\n15th June: Provident fund and ESI\n\nPay online.', 'online', 'at the bank')]:
            with self.subTest(name=name):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                for days, title in enumerate(['Old', 'New']):
                    page = (text.replace(before, after) if days else text) + '\n\nOld. New.'
                    quote = next(line for line in page.splitlines() if ': ' in line)
                    self.answers[extract.DEADLINES] = {'contributors': [], 'filings': [
                        {'name': each, 'title': title, 'summary': 'A filing.', 'law_area': '', 'sections': [], 'applies_to': '', 'applies_to_quote': '',
                         'portal': '', 'due_dates': [{'date': date, 'label': '', 'quote': quote}]} for each in (name, 'Provident fund')]}
                    self.run_items(Item(source='library', source_id='page-9', kind='deadline', title='Compliance Calendar', text=page,
                                        source_url='https://library.example.org/c', updated_at=NOW + timedelta(days=days), published_at=NOW))
                    self.assertEqual(self.latest(pk=KnowledgeItem.objects.earliest('pk').pk).title, title)

    def test_a_locked_deadline_holds_back_the_calendar_but_not_the_other_deadlines(self):
        def calendar(day, days):
            text = f'April, 2026\n\n{day}th April: EPF under Section 6\n\n{day}th April: GSTR 3B'
            filing = lambda name, section='': {
                'name': name, 'title': name, 'summary': '', 'law_area': '', 'applies_to': '', 'applies_to_quote': '', 'portal': '',
                'sections': [{'section': section, 'quote': 'EPF under Section 6'}] if section else [],
                'due_dates': [{'date': f'2026-04-{day}', 'label': '', 'quote': line} for line in text.split('\n\n')[1:] if name in line]}
            self.answers[extract.DEADLINES] = {'contributors': [], 'filings': [filing('EPF', 'Section 6'), filing('GSTR 3B')]}
            return self.run_items(Item(source='library', source_id='page-9', kind='deadline', title='Compliance Calendar', text=text,
                                       source_url='https://library.example.org/c', updated_at=NOW + timedelta(days=days), published_at=NOW))
        due = lambda title: [str(each) for each in self.latest(title=title).due_dates.all()]
        calendar(15, 0)
        # Each filing keeps the quotes behind its own sections.
        self.assertEqual({name: len(found) for name, found in SourceRecord.objects.get().evidence['sections'].items()}, {'EPF': 1, 'GSTR 3B': 0})
        KnowledgeItem.objects.filter(title='EPF').update(locked=True)
        for _ in range(2):  # The page is read again until the lock is gone.
            self.assertEqual(calendar(20, 1).counts['locked by an editor'], 1)
        self.assertEqual((due('EPF'), due('GSTR 3B')), (['2026-04-15'], ['2026-04-20']))
        KnowledgeItem.objects.update(locked=False)
        calendar(20, 1)
        self.assertEqual((due('EPF'), calendar(20, 1).counts['unchanged']), (['2026-04-20'], 1))

    def job(self, pk='1', closes_at=None, **values):
        return Item(**{'source': 'jobs', 'source_id': pk, 'kind': JOB, 'title': 'Accountant', 'source_url': f'https://aikyamjobs.org/jobs/{pk}',
                       'updated_at': NOW, 'published_at': NOW, 'text': 'Keep the books of accounts',
                       'data': {'excerpt': 'Keep', 'location': '', 'job_type': '', 'salary': '', 'skills': ['Tally'], 'closes_at': closes_at}, **values})

    def test_finance_jobs_become_drafts_and_the_rest_are_remembered(self):
        self.answers[extract.RELEVANCE] = lambda text: {'area': 'accounts' if 'books' in text else '', 'quote': 'Keep the books'}
        teacher = self.job('2', text='Teach')
        ingest = self.run_items(self.job(), teacher, self.job('3', closes_at=NOW))
        self.assertEqual(list(JobListing.objects.values_list('source_id', 'area', 'live')), [('1', 'accounts', False)])
        self.assertEqual((ingest.counts['not a finance job'], ingest.counts['closing date passed'], len(self.calls)), (1, 1, 2))
        self.assertEqual(self.run_items(self.job(), teacher).counts['unchanged'], 2)
        # A changed job that is already listed follows the feed without another call, and keeps an editor's area.
        listing = JobListing.objects.get()
        listing.area = 'finance'
        listing.save_revision()
        self.run_items(self.job(title='Senior accountant', updated_at=NOW + timedelta(days=1)))
        saved = JobListing.objects.get().get_latest_revision_as_object()
        self.assertEqual((saved.title, saved.area, len(self.calls)), ('Senior accountant', 'finance', 2))

    def test_a_job_whose_quote_is_not_in_the_advert_is_not_listed(self):
        self.answers[extract.RELEVANCE] = {'area': 'finance', 'quote': 'Manage the finances'}
        ingest = self.run_items(self.job())
        self.assertFalse(JobListing.objects.exists())
        self.assertEqual(SourceRecord.objects.get().outcome, 'review')
        self.assertEqual([reason for *_, reason in ingest.review], ['It may be a finance job, but the quote given for that is not in the advert.'])

    def test_a_published_job_follows_the_closing_date_of_the_feed(self):
        self.answers[extract.RELEVANCE] = {'area': 'accounts', 'quote': 'Keep the books'}
        now = datetime.now(timezone.utc)
        soon, later = now + timedelta(days=1), now + timedelta(days=20)
        self.run_items(self.job(closes_at=soon))
        JobListing.objects.get().latest_revision.publish()
        self.run_items(self.job(closes_at=later, updated_at=NOW + timedelta(days=1)))
        self.assertEqual(JobListing.objects.get().closes_at, later)
        JobListing.objects.get().revisions.earliest('pk').publish()  # An older revision does not bring the old date back.
        self.assertEqual(JobListing.objects.get().closes_at, later)
        JobListing.objects.update(locked=True)
        self.run_items(self.job(closes_at=now, updated_at=NOW + timedelta(days=2)))
        self.assertFalse(JobListing.open_now().exists())

    def test_jobs_are_dropped_when_they_close_or_leave_the_feed(self):
        future = datetime.now(timezone.utc) + timedelta(days=1)
        for pk, closes_at in [('1', None), ('2', future), ('3', NOW), ('4', None)]:
            job = JobListing(source_id=pk, title=pk, area='audit', source_url='https://aikyamjobs.org/x', closes_at=closes_at)
            job.save()
            job.save_revision().publish()
        listed = lambda: set(JobListing.open_now().values_list('source_id', flat=True))
        self.assertEqual(listed(), {'1', '2', '4'})
        ingest = self.run_items()
        ingest.follow_feed({'1', '2', '3'})
        self.assertEqual((listed(), ingest.counts['jobs that left the feed']), ({'1', '2'}, 1))
        # Publishing an older revision does not bring it back; the feed does.
        JobListing.objects.get(source_id='4').latest_revision.publish()
        self.assertEqual(listed(), {'1', '2'})
        ingest.follow_feed({'1', '2', '3', '4'})
        self.assertEqual(listed(), {'1', '2', '4'})

    # The command

    def command(self, *items, options=(), source='forum', is_gone=lambda source_id, url: True):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(type(self.adapter), 'calls', side_effect=lambda: iter(items)), \
                patch.object(type(self.adapter), 'is_gone', side_effect=is_gone, create=True), patch.dict(SOURCES, {'forum': SOURCES['jobs'], 'library': SOURCES['jobs']}):
            try:
                call_command('ingest_source', source, *options, stdout=out, stderr=err)
            except CommandError as error:
                err.write(str(error))
        return out.getvalue(), err.getvalue()

    def test_dry_run_counts_without_calls_or_writes(self):
        self.run_items(self.topic())
        before = len(self.calls), LLMRequest.objects.count(), SourceRecord.objects.count()
        out, err = self.command(self.topic(), self.topic(source_id='8'), self.faq(), self.job(), options=['--dry-run'])
        self.assertIn('unchanged: 1', out)
        self.assertIn('at most: 3 to classify, about 4 to extract', out)
        self.assertEqual((len(self.calls), LLMRequest.objects.count(), SourceRecord.objects.count()), before)
        self.assertEqual((KnowledgeItem.objects.count(), JobListing.objects.count(), err), (1, 0, ''))

    def test_limit_counts_new_items_only_and_the_cost_is_printed(self):
        self.run_items(self.topic())
        out, _ = self.command(self.topic(), *[self.topic(source_id=str(n), text=f'Apply under section 16. {n}') for n in range(8, 11)],
                              options=['--limit', '2'])
        self.assertEqual(KnowledgeItem.objects.count(), 3)
        for line in ('2 new or changed items', 'unchanged: 1', 'LLM calls made: 4', 'input_tokens: 40'):
            self.assertIn(line, out)

    def test_a_record_waits_for_an_editor_once_its_source_is_deleted_or_hidden(self):
        book, faq, topic = self.topic(source='library', source_id='book-5', kind='course', options=(), posts={}), self.faq(), self.topic(source_id='8')
        self.answers[extract.SPLIT] = {'questions': [2, 4], 'contributors': []}
        self.answers[extract.COURSE_DATES] = {'last_day': '', 'last_day_quote': '', 'first_day': '', 'first_day_quote': '', 'length': 0,
                                              'length_unit': '', 'length_quote': ''}
        self.run_items(topic)
        self.command(book, faq, source='library')
        KnowledgeItem.objects.get(source_id='book-5').latest_revision.publish()
        flags = lambda: {item.source_id: item.source_review_required for item in KnowledgeItem.objects.all()}
        before = flags()
        self.assertFalse(any(before.values()))
        children = {source_id for source_id in before if source_id.startswith(faq.source_id)}
        self.assertTrue(children)
        # Nobody can tell from part of the source.
        self.command(faq, source='library', options=['--ids', faq.source_id])
        self.command(self.topic(source='library', source_id='book-6', kind='course', options=(), posts={}), source='library', options=['--limit', '1'])
        self.command(source='library', options=['--dry-run'])
        self.assertFalse(any(flags().values()))
        other = self.topic(source='library', source_id='book-7', kind='course', options=(), posts={})
        out, _ = self.command(other, source='library')
        self.assertEqual({source_id for source_id, flag in flags().items() if flag}, children | {'book-5', 'book-6'})  # Not the forum's.
        self.assertIn('no longer public in the source', out)
        item = KnowledgeItem.objects.get(source_id='book-5')
        self.assertTrue(item.live)  # Taking it off is an editor's decision.
        item.latest_revision.publish()  # Kept on purpose, so not asked again.
        self.command(other, source='library')
        self.assertFalse(flags()['book-5'])
        self.command(book, faq, other, source='library')
        self.assertEqual({source_id for source_id, flag in flags().items() if flag}, {'book-6'})
        self.command(faq, other, source='library')
        self.assertTrue(flags()['book-5'])

    def test_a_record_is_flagged_only_when_its_source_says_that_it_is_gone(self):
        self.answers[extract.COURSE_DATES] = {'last_day': '', 'last_day_quote': '', 'first_day': '', 'first_day_quote': '', 'length': 0,
                                              'length_unit': '', 'length_quote': ''}
        books = [self.topic(source='library', source_id=f'book-{n}', kind='course', options=(), posts={},
                            source_url=f'https://library.example.org/books/{n}') for n in range(1, 5)]
        self.command(*books, source='library')
        KnowledgeItem.objects.create(kind='concept', title='By hand', source='library', source_id='page-7',
                                     source_url='https://library.example.org/page-7')
        flagged = lambda: set(KnowledgeItem.objects.filter(source_review_required=True).values_list('source_id', flat=True))
        with self.subTest('an empty list'):
            self.command(source='library')
            self.assertEqual(flagged(), set())
        asked = []

        def answer(source_id, url):
            asked.append((source_id, url))
            if source_id == broken:
                raise TimeoutError('no answer')
            return source_id == 'book-2'
        with self.subTest('no clear answer about one of them'):
            broken = 'book-4'
            out, err = self.command(books[0], source='library', is_gone=answer)
            self.assertEqual(flagged(), set())
            self.assertIn('no answer', err)
            self.assertFalse(SourceRecord.objects.filter(fingerprint='').exists())
        with self.subTest('a list that is cut short or moved'):
            asked.clear()
            broken = None
            self.command(books[0], source='library', is_gone=answer)
            self.assertEqual(flagged(), {'book-2'})
            # Not the one that an editor made: automated filling cannot tell what its ID stands for.
            self.assertEqual(sorted(asked), [(f'book-{n}', f'https://library.example.org/books/{n}') for n in (2, 3, 4)])

    def test_a_failing_item_is_reported_and_tried_again_and_three_in_a_row_stop_the_run(self):
        self.answers[extract.CLASSIFY] = LLMError('HTTP 500', USAGE)
        items = [self.topic(source_id=str(n), text=str(n)) for n in range(5)]
        out, err = self.command(*items)
        self.assertEqual(len(self.calls), 3)
        self.assertIn('Items that failed: 0, 1, 2', err)
        self.assertIn('input_tokens: 30', out)
        self.assertNotIn('llm-secret', out + err)
        self.assertFalse(SourceRecord.objects.exists() or KnowledgeItem.objects.exists())

    def test_items_that_always_fail_do_not_stop_the_rest(self):
        def answer(text):
            if 'broken' in text:
                raise error
            return {'kind': 'qa', 'reason': ''}
        self.answers[extract.CLASSIFY] = answer
        for error in (LLMError('LLM request exceeds the 250,000-byte input budget.'), ValueError('broken')):
            with self.subTest(error=error):
                KnowledgeItem.objects.all().delete()
                SourceRecord.objects.all().delete()
                items = [self.topic(source_id=str(n), text=f'{"broken" if n < 4 else "Apply under section 16"} {n}') for n in range(7)]
                out, err = self.command(*items, options=['--limit', '2'])
                self.assertEqual(sorted(KnowledgeItem.objects.values_list('source_id', flat=True)), ['4', '5'])
                self.assertIn('2 new or changed items', out)
                self.assertIn('Items that failed: 0, 1, 2, 3', err)

    def test_a_dropped_connection_is_reported_as_what_it_is_and_counted(self):
        self.answers[extract.CLASSIFY] = ConnectionResetError('reset by peer')
        out, err = self.command(*[self.topic(source_id=str(n), text=str(n)) for n in range(5)])
        self.assertIn("ConnectionResetError('reset by peer')", err)
        self.assertIn('LLM calls made: 3', out)

    def test_the_key_has_to_be_set(self):
        with override_settings(ANTHROPIC_API_KEY=''):
            self.assertIn('ANTHROPIC_API_KEY is not set', self.command(self.topic())[1])