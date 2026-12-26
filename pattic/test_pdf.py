import json
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Thread
from unittest.mock import patch

from django.core.cache import cache, caches
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from . import pdf, settings as pattic_settings
from .models import DueDate, KnowledgeItem
from .test_site import SiteTestCase

MEMORY = {name: {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': f'pattic-test-{name}'}
          for name in ('default', 'pdf')}


class Service(BaseHTTPRequestHandler):
    """typst-service as a card request sees it; `answer` is the status and body to give, `wait` how long that takes,
    `missing` how many promised bytes never come, `stall` a wait between the headers and the body."""
    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append((self.path, dict(self.headers), sent))
        time.sleep(self.server.wait)
        status, body = self.server.answer
        try:
            if status is None:  # Not HTTP at all.
                self.wfile.write(body)
                return
            self.send_response(status)
            self.send_header('Content-Length', str(len(body) + self.server.missing))
            self.end_headers()
            time.sleep(self.server.stall)
            self.wfile.write(body)
        except OSError:  # The caller stopped waiting.
            pass

    def log_message(self, *args):
        pass


@override_settings(CACHES=MEMORY, PATTIC_TYPST_KEY='test-key')
class PdfTests(SiteTestCase):
    def setUp(self):
        cache.clear()
        caches['pdf'].clear()
        self.service = ThreadingHTTPServer(('127.0.0.1', 0), Service)
        self.service.answer, self.service.wait, self.service.requests = (200, b'%PDF-1.7 card'), 0, []
        self.service.missing = self.service.stall = 0
        Thread(target=self.service.serve_forever, daemon=True).start()
        self.addCleanup(self.service.server_close)
        self.addCleanup(self.service.shutdown)
        self.enterContext(override_settings(PATTIC_TYPST_URL=f'http://127.0.0.1:{self.service.server_port}'))

    def get(self, item):
        return self.client.get(reverse(f'{self.route(item)}-pdf', args=[item.slug]))

    def route(self, item):
        return {'qa': 'answers', 'announcement': 'updates', 'deadline': 'deadlines', 'course': 'courses', 'concept': 'concepts'}[item.kind]

    def sent(self, item):
        self.assertEqual(self.get(item).status_code, 200)
        return self.service.requests[-1][2]['data']

    def section(self, data, heading):
        return next((row for row in data['sections'] if row['heading'] == heading), None)

    def assertNoPdf(self, words='Please try again in a few minutes', status=503):
        with self.assertLogs('pattic.views', 'ERROR') as logs:
            response = self.get(self.qa)
        self.assertContains(response, words, status_code=status)
        self.assertContains(response, self.qa.get_absolute_url(), status_code=status)
        self.assertEqual(self.client.get(self.qa.get_absolute_url()).status_code, 200)
        return logs.output[0]

    def test_every_kind_has_a_button_and_a_pdf(self):
        concept = self.item('concept', 'What is a corpus?', 'corpus', body='A **fund** kept whole.')
        for item in [self.qa, self.news, self.deadline, self.course, concept]:
            with self.subTest(item.kind):
                url = f'/{self.route(item)}/{item.slug}.pdf'
                self.assertContains(self.client.get(item.get_absolute_url()), f'href="{url}"')
                response = self.client.get(url)
                self.assertEqual((response.status_code, response['Content-Type'], response.content),
                                 (200, 'application/pdf', b'%PDF-1.7 card'))
                self.assertEqual(response['Content-Disposition'], f'attachment; filename="{item.slug}.pdf"')
                self.assertIn(f'{item.get_absolute_url()}>; rel="canonical"', response['Link'])
        self.assertEqual(self.section(self.sent(concept), 'In plain words')['markdown'], 'A **fund** kept whole.')

    def test_only_public_records_have_one(self):
        hidden = [self.item('qa', 'Draft', 'draft', live=False), self.item('qa', 'Unreviewed', 'unreviewed', status='needs_review')]
        self.item('', 'Unplaced', 'unplaced')
        for slug in [*(item.slug for item in hidden), 'unplaced', 'no-such-record']:
            for route in ['answers', 'updates', 'deadlines', 'courses', 'concepts']:
                self.assertEqual(self.client.get(f'/{route}/{slug}.pdf').status_code, 404)
        self.get(self.qa)
        KnowledgeItem.objects.filter(pk=self.qa.pk).update(live=False)
        self.assertEqual(self.get(self.qa).status_code, 404)  # Also when its PDF is still in the cache.
        self.assertEqual(len(self.service.requests), 1)

    def test_an_address_of_another_kind_leads_to_the_right_one(self):
        self.assertRedirects(self.client.get('/updates/answer.pdf'), '/answers/answer.pdf', fetch_redirect_response=False)

    def test_the_card_says_what_the_page_says(self):
        data = self.sent(self.qa)
        path, headers, request = self.service.requests[0]
        self.assertEqual((path, headers['X-Pattic-Key'], request['version']), ('/pattic-card', 'test-key', pdf.VERSION))
        self.assertNotIn('Python', headers['User-Agent'])
        self.assertEqual((data['title'], data['summary'], data['area'], data['kind']['name']),
                         ('Can a trust use FCRA funds abroad?', 'Summary of answer.', 'FCRA', 'Q&A'))
        details = dict(self.section(data, 'Details')['details'])
        self.assertEqual((details['Answered by'], details['Sections cited'], details['Status']), ('Asha Rao', 'Section 7', 'Current'))
        self.assertIn('Asked', details)
        self.assertNotIn('Unchecked Name', json.dumps(data))
        self.assertEqual([row['url'] for row in data['foot']],
                         ['https://source.example/answer', 'http://testserver/answers/answer/', ''])
        page = self.client.get(self.qa.get_absolute_url()).content.decode()
        self.assertIn(pdf.DISCLAIMER, ' '.join(page.split()))
        for text in [*details, *details.values()]:
            self.assertIn(text, page)

    def test_a_question_and_its_short_answer(self):
        data = self.sent(self.item('qa', 'Approval', 'approval', question='What must we do?', body='- Register'))
        self.assertEqual([section['heading'] for section in data['sections'][:2]], ['Question', 'Short answer'])
        self.assertEqual(self.section(data, 'Question')['lines'], ['What must we do?'])

    def test_a_deadline_lists_every_date(self):
        data = self.sent(self.deadline)
        table = self.section(data, 'Due dates')['table']
        self.assertEqual([row[1:] for row in table['rows']],
                         [['Last year', 'Date passed'], ['This year', ''], ['Next year', '']])
        self.assertEqual(len(table['columns']), 3)
        self.assertEqual(data['boxes'][0]['note'], '')
        self.assertEqual([box['label'] for box in data['boxes']], ['Due', 'Applies to', 'Where to file'])
        self.assertEqual(data['boxes'][0]['value'], pdf.day(self.today + timedelta(days=10)))
        self.assertEqual(data['boxes'][1]['value'], 'Every FCRA holder')

    def test_a_deadline_that_is_over_says_so(self):
        DueDate.objects.filter(due_on__gte=self.today).delete()
        data = self.sent(self.deadline)
        self.assertEqual(data['boxes'][0]['note'], 'Date passed')
        self.assertContains(self.client.get(self.deadline.get_absolute_url()), 'Date passed')
        self.assertIn(' (date passed)', ' '.join(self.section(self.sent(self.qa), 'Related')['lines']))
        DueDate.objects.all().delete()
        DueDate.objects.create(item=self.deadline, due_on=self.today, label='Today')
        data = self.sent(self.deadline)
        self.assertEqual((data['boxes'][0]['note'], self.section(data, 'Due dates')['table']['columns']), ('', ['Date', 'For']))

    def test_angle_brackets_are_sent_as_text(self):
        body = ('Write to <name of the bank>, not \\<this>, `<code>` or <!-- a note -->. See <https://a.example/> or '
                '<help@a.example>.\n\nA lone ` here.\n\nAnd <b>there</b> ` too.')
        self.qa.body = body
        self.qa.save()
        self.assertEqual(self.section(self.sent(self.qa), 'Short answer')['markdown'],
                         ('Write to \\<name of the bank>, not \\<this>, `<code>` or \\<!-- a note -->. See <https://a.example/> or '
                          '<help@a.example>.\n\nA lone ` here.\n\nAnd \\<b>there\\</b> ` too.'))

    def test_pdfs_have_a_cache_of_their_own(self):
        self.get(self.qa)
        cache.clear()
        self.get(self.qa)
        self.assertEqual(len(self.service.requests), 1)
        own, shared = pattic_settings.CACHES['pdf'], pattic_settings.CACHES['default']
        self.assertNotEqual(own['LOCATION'], shared['LOCATION'])
        self.assertGreater(own['OPTIONS']['MAX_ENTRIES'], 300)

    def test_a_pdf_is_made_once_until_the_record_changes(self):
        self.get(self.qa)
        with patch('pattic.pdf.timezone.now', return_value=timezone.now() + timedelta(days=3)):
            self.get(self.qa)
        self.assertEqual(len(self.service.requests), 1)
        self.qa.summary = 'A corrected summary.'
        self.qa.save()
        self.assertEqual(self.sent(self.qa)['summary'], 'A corrected summary.')
        # What the card prints from elsewhere counts too: a name taken down does not live on in a kept PDF.
        self.person.live = False
        self.person.save()
        self.assertNotIn('Asha Rao', json.dumps(self.sent(self.qa)))
        self.assertEqual(len(self.service.requests), 3)

    def test_a_service_that_fails_gives_a_plain_page(self):
        for answer in [(503, b'{"error": "busy"}'), (401, b'{"error": "unauthorized"}'), (302, b''), (200, b'<html>')]:
            with self.subTest(answer):
                caches['pdf'].clear()
                self.service.answer = answer
                self.assertNoPdf()

    def test_an_answer_cut_off_gives_a_plain_page(self):
        self.service.missing = 100
        self.assertIn('IncompleteRead', self.assertNoPdf())
        caches['pdf'].clear()
        self.service.answer = (None, b'not http\r\n\r\n')
        self.assertIn('BadStatusLine', self.assertNoPdf())

    def test_an_error_whose_text_never_comes_gives_a_plain_page(self):
        self.service.answer, self.service.stall = (503, b'{"error": "busy"}'), 1
        with patch('pattic.pdf.TIMEOUT', 0.1):
            self.assertIn('503: TimeoutError', self.assertNoPdf())

    def test_a_failure_is_remembered_for_a_short_time(self):
        self.service.answer = (503, b'{"error": "the card could not be laid out"}')
        self.assertNoPdf()
        with self.assertNoLogs('pattic.views', 'ERROR'):
            self.assertEqual(self.get(self.qa).status_code, 503)
        self.assertEqual(len(self.service.requests), 1)
        self.service.answer = (200, b'%PDF-1.7 card')
        self.assertEqual(self.get(self.news).status_code, 200)  # Another record can still have one.
        with patch('django.core.cache.backends.locmem.time.time', return_value=time.time() + pdf.KEEP_FAILED + 1):
            self.assertEqual(self.get(self.qa).status_code, 200)

    def test_a_service_that_cannot_be_reached_is_left_alone_for_every_record(self):
        with override_settings(PATTIC_TYPST_URL='http://127.0.0.1:9'):
            self.assertNoPdf()
        self.assertEqual(self.get(self.news).status_code, 503)
        self.assertEqual(self.service.requests, [])

    def test_a_slow_answer_holds_back_its_own_record_only(self):
        self.service.wait = 1
        with patch('pattic.pdf.TIMEOUT', 0.1):
            self.assertNoPdf()
        self.service.wait = 0
        self.assertEqual(self.get(self.qa).status_code, 503)
        self.assertEqual(self.get(self.news).status_code, 200)
        self.assertEqual(len(self.service.requests), 2)
        self.assertGreater(pdf.TIMEOUT, 10)  # typst-service lets a card wait that long for its turn.

    def render_together(self, titles):
        """pdf.render in one thread for each title, all at once. The threads cannot see the test's records."""
        start, results = Barrier(len(titles)), []

        def run(title):
            start.wait()
            try:
                results.append(pdf.render(RequestFactory().get('/'), title, '', []))
            except pdf.PdfError as error:
                results.append(str(error))
        with patch('pattic.pdf.card', side_effect=lambda request, item, *_: {'title': item}):
            threads = [Thread(target=run, args=[title]) for title in titles]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        return results

    def test_requests_for_one_record_share_one_layout(self):
        self.service.wait = 0.3
        self.assertEqual(self.render_together(['One', 'One']), [b'%PDF-1.7 card'] * 2)
        self.assertEqual(len(self.service.requests), 1)

    def test_only_two_threads_of_a_process_are_ever_taken(self):
        self.service.wait = 0.5
        results = self.render_together(['One', 'Two', 'Three', 'Four'])
        self.assertEqual((results.count(b'%PDF-1.7 card'), results.count('Too many PDFs are being made.')), (2, 2))
        self.assertEqual(len(self.service.requests), 2)
        self.assertEqual(self.render_together(['Three']), [b'%PDF-1.7 card'])  # The places are free again.

    def test_a_slow_service_is_given_up(self):
        self.service.wait = 1
        with patch('pattic.pdf.TIMEOUT', 0.1):
            self.assertNoPdf()

    def test_a_service_that_is_down_gives_a_plain_page(self):
        with override_settings(PATTIC_TYPST_URL='http://127.0.0.1:9'):
            self.assertNoPdf()

    def test_a_record_the_service_refuses_is_not_offered_again(self):
        self.service.answer = (422, b'{"error": "no font here draws U+0939"}')
        self.assertContains(self.client.get(self.qa.get_absolute_url()), 'Download PDF')
        self.assertNoPdf('This page cannot be made into a PDF.', status=404)
        self.assertNotContains(self.client.get(self.qa.get_absolute_url()), 'Download PDF')
        self.assertContains(self.client.get(self.news.get_absolute_url()), 'Download PDF')
        self.assertEqual(self.get(self.qa).status_code, 404)
        self.assertEqual(len(self.service.requests), 1)
        self.qa.summary = 'Now in English.'
        self.qa.save()
        self.assertContains(self.client.get(self.qa.get_absolute_url()), 'Download PDF')

    @override_settings(PATTIC_TYPST_KEY='')
    def test_without_a_key_there_is_no_button(self):
        self.assertNotContains(self.client.get(self.qa.get_absolute_url()), 'Download PDF')
        self.assertNoPdf()
        self.assertEqual(self.service.requests, [])
