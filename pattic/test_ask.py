import csv
import shutil
from io import BytesIO, StringIO
from unittest import skipUnless
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from openpyxl import load_workbook
from wagtail.admin.rich_text.converters.contentstate import ContentstateConverter
from wagtail.contrib.forms.models import FormSubmission

from web.views import PER_PAGE

from .models import AskField, AskPage, KnowledgeItem
from .test_newsletter import KEYS, widget
from .test_site import browser_page

QUESTION, EMAIL = 'your_question_please_provide_relevant_details', 'email_only_to_reply_to_you_will_not_be_shared_publicly'


class AskTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_catalog', stdout=StringIO())
        call_command('setup_pattic', stdout=StringIO())

    def setUp(self):
        self.answer = '{"success": true}'
        self.checks = 0

        def answer(request, timeout):
            self.checks += 1
            if isinstance(self.answer, Exception):
                raise self.answer
            return BytesIO(self.answer.encode())
        self.enterContext(patch('pattic.newsletter.urllib.request.build_opener', return_value=MagicMock(open=answer)))

    def send(self, question='Is a trust\nliable?', email='asha@example.org', token='XXXX.DUMMY.TOKEN.XXXX', **options):
        return self.client.post('/ask/', {QUESTION: question, EMAIL: email, 'cf-turnstile-response': token}, **options)

    def said(self, response):
        """What the page says is wrong, and what is still filled in."""
        self.assertEqual(response.status_code, 200)
        page = BeautifulSoup(response.content, 'html.parser').select_one('.question-form')
        return [each.get_text() for each in page.select('[role=alert], .error')], page.textarea.get_text().strip('\r\n'), page.select_one('[type=email]').get('value')


@KEYS
class QuestionTests(AskTestCase):
    def test_the_form_has_the_words_of_the_tally_form(self):
        response = self.client.get('/ask/')
        page = BeautifulSoup(response.content, 'html.parser')
        form = page.select_one('.question-form form')
        self.assertEqual(form.p.get_text(), 'Questions submitted here may be posted anonymously on our forum (opens in a new tab) so the wider community can learn from them.')
        self.assertEqual((form.u.get_text(), form.p.a['href']), ('anonymously', 'https://forum.pattic.org/'))
        self.assertEqual([' '.join(label.get_text().split()) for label in form.select('label')],
                         ['Your question (Please provide relevant details) *', 'Email (Only to reply to you, Will not be shared publicly) *'])
        self.assertEqual([(field.name, field['placeholder'], field.has_attr('required')) for field in form.select('textarea, [type=email]')],
                         [('textarea', 'Type here..', True), ('input', 'name@example.com', True)])
        self.assertEqual(form.button.get_text(), 'Submit')
        link = page.select_one('.question-form > a')
        self.assertEqual((link['href'], link.get_text().replace(' (opens in a new tab)', '')), ('https://pattic.org/submit-a-question/', 'Ask on pattic.org'))
        self.assertEqual((page.title.get_text(), page.h1.get_text()), ('Ask a question · PATTIC', 'Ask a question'))
        self.assertNotIn('tally', str(page.main or page.body).lower())
        self.assertNotContains(response, '1x0000000000000000000000000000000AA')
        self.assertNotIn('Set-Cookie', response)

    def test_the_list_of_answers_opens_with_the_same_form(self):
        parts = lambda url: BeautifulSoup(self.client.get(url).content, 'html.parser')
        page = parts('/answers/')
        self.assertEqual(str(page.select_one('.question-form')), str(parts('/ask/').select_one('.question-form')))
        self.assertEqual(page.select_one('.question-form form')['action'], '/ask/')
        self.assertEqual([each.get_text() for each in page.select('h1')], ['Q&A'])
        self.assertLess(str(page).index('question-form'), str(page).index('id="results-count"'))
        self.assertNotIn('Set-Cookie', self.client.get('/answers/'))
        for number in range(PER_PAGE + 1):
            KnowledgeItem.objects.create(kind='qa', title=f'Question {number}', slug=f'question-{number}', status='current')
        for url, form in [('/answers/', 1), ('/answers/?page=1', 1), ('/answers/?utm_source=x', 1), ('/answers/?page=2', 0), ('/answers/?q=question', 0),
                          ('/answers/?law=fcra', 0), ('/browse/?kind=qa', 0), ('/browse/', 0), ('/updates/', 0)]:
            with self.subTest(url=url):
                page = parts(url)
                self.assertEqual((len(page.select('.question-form')), len(page.select('h1'))), (form, 1))

    def test_a_question_is_kept_and_loading_the_next_page_again_does_not_send_it_twice(self):
        response = self.send(' Is a trust\nliable? ')
        self.assertRedirects(response, '/ask/?sent')
        self.assertEqual([entry.form_data for entry in FormSubmission.objects.all()], [{QUESTION: 'Is a trust\nliable?', EMAIL: 'asha@example.org'}])
        page = BeautifulSoup(self.client.get('/ask/?sent').content, 'html.parser').select_one('.question-form')
        self.assertEqual(page.h2.get_text(), 'Your question has been submitted!')
        self.assertEqual(page.p.get_text().replace(' (opens in a new tab)', ''), 'Our team will review your question and post it to the forum within 36-48 business hours. '
                         'You can browse others’ compliance questions on the forum while you wait.')
        self.assertIsNone(page.form)
        self.assertNotIn('data-question', page.attrs)  # So no check runs beside the words.
        self.assertEqual(FormSubmission.objects.count(), 1)

    def test_what_is_wrong_is_said_and_nothing_typed_is_lost(self):
        for values, words in [({'question': ' '}, 'This field is required.'), ({'email': 'asha'}, 'Enter a valid email address.'),
                              ({'question': 'x' * 10_001}, 'Ensure this value has at most 10000 characters (it has 10001).'),
                              ({'question': '\0\x0b'}, 'This field is required.')]:
            with self.subTest(words=words):
                wrong, question, email = self.said(self.send(**values))
                self.assertEqual((wrong, email), ([words], values.get('email', 'asha@example.org')))
        self.assertEqual(self.checks, 0)  # Cloudflare's token is not used up on them.
        for answer, token, words in [('{"success": false, "error-codes": ["timeout-or-duplicate"]}', 'x', 'Security check failed. Try again.'),
                                     ('{}', '', 'Security check failed. Try again.'), (URLError('down'), 'x', 'That did not go through. Trying again is safe.'),
                                     ('<html>', 'x', 'That did not go through. Trying again is safe.')]:
            self.answer = answer
            with self.subTest(answer=answer, token=token):
                if token:
                    with self.assertLogs('pattic.newsletter') as log:
                        said = self.said(self.send(token=token))
                    self.assertNotIn('asha', ''.join(log.output))
                else:
                    said = self.said(self.send(token=token))
                self.assertEqual(said, ([words], 'Is a trust\nliable?', 'asha@example.org'))
        self.assertFalse(FormSubmission.objects.exists())

    def test_without_both_keys_or_the_page_the_tally_form_is_back(self):
        for change in [{'PATTIC_TURNSTILE_SITE_KEY': ''}, {'PATTIC_TURNSTILE_SECRET_KEY': ''}, {}]:
            if not change:
                AskPage.objects.get().unpublish()
            with self.subTest(change=change), override_settings(**change):
                for response in [self.client.get('/ask/'), self.client.get('/ask/?sent'), self.send(), self.client.get('/answers/')]:
                    self.assertContains(response, 'https://tally.so/embed/nGNbap')
                    self.assertNotContains(response, 'data-question')
        self.assertFalse(FormSubmission.objects.exists())

    def test_setting_the_site_up_again_keeps_what_editors_changed(self):
        page = AskPage.objects.get()
        page.intro = '<p>Edited</p>'
        page.save()
        call_command('setup_pattic', stdout=StringIO())
        self.assertEqual((AskPage.objects.get().intro, AskField.objects.count()), ('<p>Edited</p>', 2))

    def test_questions_are_read_and_exported_in_the_admin(self):
        self.send()
        self.client.force_login(get_user_model().objects.create_superuser('owner', password='x'))
        page = AskPage.objects.get()
        listed = f'/admin/forms/submissions/{page.pk}/'
        self.assertContains(self.client.get('/admin/'), '/admin/forms/')
        self.assertContains(self.client.get('/admin/forms/'), listed)
        self.assertContains(self.client.get(listed), 'asha@example.org')
        rows = list(csv.reader(StringIO(b''.join(self.client.get(listed, {'export': 'csv'}).streaming_content).decode())))
        self.assertEqual([rows[0][1:], rows[1][1:]], [['Your question (Please provide relevant details)', 'Email (Only to reply to you, Will not be shared publicly)'],
                                                      ['Is a trust\nliable?', 'asha@example.org']])
        self.assertEqual(self.client.get(f'/admin/pages/{page.pk}/edit/').status_code, 200)
        for mode, words in [('form', 'Questions submitted here'), ('landing', 'Your question has been submitted!')]:
            request = page.make_preview_request(preview_mode=mode)
            self.assertIn(words, request.render().content.decode() if hasattr(request, 'render') else request.content.decode())

    def exported(self, kind):
        self.client.force_login(get_user_model().objects.get_or_create(username='owner', is_superuser=True)[0])
        response = self.client.get(f'/admin/forms/submissions/{AskPage.objects.get().pk}/', {'export': kind})
        return b''.join(response.streaming_content)

    def test_control_characters_do_not_stop_the_export(self):
        self.send('One\0\x0btwo\tthree\x1f\uffff\nfour ❤ 😀')
        [[_, question, _]] = load_workbook(BytesIO(self.exported('xlsx'))).active.iter_rows(min_row=2, values_only=True)
        self.assertEqual(question, 'Onetwo\tthree\nfour ❤ 😀')

    def test_a_question_is_never_a_formula_in_the_export(self):
        texts = ['=HYPERLINK("https://evil.example/")', '+1', '-1', '@SUM(1)', 'Is 1=1?']
        for text in texts:
            self.send(text)
        rows = list(csv.reader(StringIO(self.exported('csv').decode())))[1:]
        self.assertEqual([row[1] for row in rows], [*("'" + text for text in texts[:4]), texts[4]])
        view = AskPage.objects.get().get_submissions_list_view_class()()
        self.assertEqual([view.preprocess_field_value('x', text, 'csv') for text in ['\t=1', '\r=1', ['=1', 'b'], None]], ["'\t=1", "'\r=1", "'=1, b", None])
        cells = [row[1] for row in load_workbook(BytesIO(self.exported('xlsx'))).active.iter_rows(min_row=2)]
        self.assertEqual([(cell.value, cell.data_type) for cell in cells], [(text, 's') for text in texts])

    def test_the_editor_keeps_the_underlined_word(self):
        converter = ContentstateConverter(AskPage._meta.get_field('intro').features)
        self.assertIn('<u>anonymously</u>', converter.to_database_format(converter.from_database_format(AskPage.objects.get().intro)))


@skipUnless(shutil.which('chromium'), 'needs Chromium, which the image has')
@override_settings(STORAGES={'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
@KEYS
class QuestionInBrowserTests(AskTestCase):
    def page(self, answers=(), url='/ask/'):
        self.sent = []

        def answer(route):
            self.sent.append(route.request.post_data)
            route.fulfill(body='The next page', content_type='text/html')
        return browser_page(self.client.get(url).content.decode(), answers={'http://testserver/ask/': answer, **dict(answers)})

    def fill(self, page):
        page.fill('textarea', 'Is a trust liable?')
        page.fill('[type=email]', 'asha@example.org')

    def assertForm(self, page, link=False, button=True):
        """Every field can be used, the button too or not, with the link to pattic.org under them or without."""
        for field in ['textarea', '[type=email]']:
            self.assertTrue(page.locator(field).is_editable())
        self.assertTrue(page.locator('.question-form button').is_visible())
        self.assertEqual((page.locator('.question-form button').is_enabled(), page.locator('.question-form > a').is_visible()), (button, link))

    def test_a_question_goes_once_with_the_token(self):
        for url in ['/ask/', '/answers/']:
            with self.subTest(url=url), self.page(widget(), url) as page:
                page.wait_for_function('window.turnstile')
                self.assertForm(page)
                page.set_viewport_size({'width': 390, 'height': 844})
                self.assertGreaterEqual(page.evaluate("Math.min(...[...document.querySelectorAll('.question-form :is(textarea, input:not([type=hidden]), button)')].map((each) => each.offsetHeight))"), 44)
                self.fill(page)
                page.evaluate("const button = document.querySelector('.question-form button'); button.click(); button.click()")
                page.get_by_text('The next page').wait_for()
            self.assertEqual(self.sent, [f'{QUESTION}=Is+a+trust+liable%3F&{EMAIL}=asha%40example.org&cf-turnstile-response=token'])

    def test_what_the_server_says_has_the_focus(self):
        focused = 'document.activeElement.getAttribute("role") || document.activeElement.type'
        for response, place in [(self.client.get('/ask/'), None), (self.client.get('/answers/'), None), (self.client.get('/ask/?sent'), 'status'),
                                (self.send(email='asha'), 'email'), (self.send(question=''), 'textarea'), (self.send(token=''), 'alert')]:
            with self.subTest(place=place), browser_page(response.content.decode(), answers=widget()) as page:
                page.wait_for_load_state('load')
                self.assertEqual(page.evaluate(focused), place)

    def test_the_button_is_disabled_while_there_is_no_token(self):
        with self.page(widget(automatic=False)) as page:
            page.wait_for_function('window.turnstile')
            self.fill(page)
            for happens, button, link in [('', False, False), ("turnstile.pass('first')", True, False), ('turnstile.expire()', False, False),
                                          ('turnstile.fail()', False, True)]:
                with self.subTest(happens=happens):
                    page.evaluate(happens)
                    self.assertForm(page, link, button)
                    if not button:
                        page.press('[type=email]', 'Enter')
                        self.assertEqual(self.sent, [])
            page.evaluate("turnstile.pass('second')")
            self.assertForm(page)
            page.press('[type=email]', 'Enter')
            page.get_by_text('The next page').wait_for()
        self.assertTrue(self.sent[0].endswith('=second'))

    def test_the_link_stands_under_the_form_when_cloudflares_script_is_blocked(self):
        with self.page() as page:
            page.locator('.question-form > a[href="https://pattic.org/submit-a-question/"]').wait_for()
            self.assertForm(page, link=True, button=False)
            self.assertEqual(page.get_attribute('.question-form button', 'autocomplete'), 'off')
            self.fill(page)
            page.evaluate("document.querySelector('.question-form button').disabled = false")  # As a browser may after a reload.
            page.click('.question-form button')
            page.wait_for_timeout(300)
            self.assertForm(page, link=True)
            self.assertEqual((self.sent, page.input_value('textarea')), ([], 'Is a trust liable?'))
