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

from .models import AskField, AskPage
from .test_newsletter import KEYS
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
                for response in [self.client.get('/ask/'), self.client.get('/ask/?sent'), self.send()]:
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
    API = 'https://challenges.cloudflare.com/turnstile/v0/api.js'
    PASSES = '''window.turnstile = {render(box, options) { options.callback('token'); return 'w'; }, reset() {}};'''

    def page(self, script=None):
        self.sent = []

        def answer(route):
            self.sent.append(route.request.post_data)
            route.fulfill(body='The next page', content_type='text/html')
        script = script and (lambda route, body=script: route.fulfill(body=body, content_type='text/javascript'))
        return browser_page(self.client.get('/ask/').content.decode(), answers={'http://testserver/ask/': answer, **({self.API: script} if script else {})})

    def fill(self, page):
        page.fill('textarea', 'Is a trust liable?')
        page.fill('[type=email]', 'asha@example.org')

    def test_a_question_goes_with_the_token(self):
        with self.page(self.PASSES) as page:
            self.assertFalse(page.locator('.question-form > a').is_visible())
            self.fill(page)
            page.click('.question-form button')
            page.get_by_text('The next page').wait_for()
        self.assertEqual(self.sent, [f'{QUESTION}=Is+a+trust+liable%3F&{EMAIL}=asha%40example.org&cf-turnstile-response=token'])

    def assertUsable(self, page):
        """Every field and the button can be seen and used."""
        for selector in ['textarea', '[type=email]', '.question-form button']:
            page.focus(selector)
            self.assertTrue(page.locator(selector).is_visible() and page.locator(selector).evaluate('(each) => each === document.activeElement'), selector)

    def test_the_link_stands_under_the_form_when_cloudflare_cannot_be_reached(self):
        with self.page() as page:
            page.locator('.question-form > a[href="https://pattic.org/submit-a-question/"]').wait_for()
            self.assertUsable(page)
            self.fill(page)
            page.click('.question-form button')  # No wait for a check that cannot come.
            page.get_by_text('Ask on pattic.org, or try again later.').wait_for(timeout=5000)
            self.assertUsable(page)
            self.assertEqual((self.sent, page.input_value('textarea')), ([], 'Is a trust liable?'))

    def test_the_form_stays_and_works_when_a_check_passes_after_an_error(self):
        script = 'window.turnstile = {render(box, options) { window.check = options; return "w"; }, reset() {}};'
        for typed_first in [False, True]:
            with self.subTest(typed_first=typed_first), self.page(script) as page:
                page.wait_for_function('window.check')
                if typed_first:
                    self.fill(page)
                page.evaluate('check["error-callback"]()')
                self.assertTrue(page.locator('.question-form > a').is_visible())
                self.assertUsable(page)
                if typed_first:
                    page.click('.question-form button')
                    page.get_by_text('Ask on pattic.org, or try again later.').wait_for()
                page.evaluate('check.callback("token")')
                # What was not sent still says so.
                self.assertEqual((page.locator('.question-form > a').is_visible(), page.locator('[data-message]').is_visible()), (False, typed_first))
                if not typed_first:
                    self.fill(page)
                page.click('.question-form button')
                page.get_by_text('The next page').wait_for()
                self.assertTrue(self.sent[0].endswith('=token'))

    def test_a_token_that_is_there_is_used_after_an_error(self):
        script = 'window.turnstile = {render(box, options) { window.check = options; options.callback("token"); return "w"; }, reset() {}};'
        with self.page(script) as page:
            page.wait_for_function('window.check')
            self.fill(page)
            page.evaluate('check["error-callback"]()')
            page.click('.question-form button')
            page.get_by_text('The next page').wait_for()
            self.assertTrue(self.sent[0].endswith('=token'))

    def test_a_typed_question_stays_when_the_check_does_not_come(self):
        for script, words, link in [('window.turnstile = {render() { return "w"; }, reset() {}};', 'That did not go through. Trying again is safe.', False),
                                    ('window.turnstile = {render(box, options) { window.fail = options["error-callback"]; return "w"; }, reset() {}};',
                                     'That did not go through. Ask on pattic.org, or try again later.', True)]:
            with self.subTest(words=words), self.page(script) as page:
                page.clock.install()
                page.wait_for_function('window.turnstile')
                self.fill(page)
                if link:
                    page.evaluate('fail()')
                page.click('.question-form button')
                page.clock.run_for(21000)
                page.get_by_text(words).wait_for()
                self.assertEqual((page.input_value('textarea'), page.locator('.question-form > a').is_visible(), self.sent), ('Is a trust liable?', link, []))
                self.assertEqual(page.locator('.question-form button').inner_text(), 'Submit')
