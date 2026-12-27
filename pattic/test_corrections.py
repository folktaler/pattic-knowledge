import shutil
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse

from catalog.models import PipelineSettings, Suggestion

from .choices import KIND_PATHS
from .models import KnowledgeItem
from .test_newsletter import KEYS
from .test_site import SiteTestCase, browser_page

URL = '/answers/answer/corrections/'


def human(passes=True):
    return patch('pattic.newsletter.check', return_value='' if passes else 'check')


class CorrectionTests(SiteTestCase):
    def test_without_both_keys_there_is_no_button_and_no_address(self):
        for keys in [{}, {'PATTIC_TURNSTILE_SITE_KEY': 'x'}, {'PATTIC_TURNSTILE_SECRET_KEY': 'x'}]:
            with self.subTest(keys=keys), override_settings(**{'PATTIC_TURNSTILE_SITE_KEY': '', 'PATTIC_TURNSTILE_SECRET_KEY': ''} | keys), human():
                page = self.client.get('/answers/answer/')
                self.assertNotContains(page, 'correction')
                self.assertNotIn('csrftoken', page.cookies)
                self.assertEqual(self.client.post(URL, {'message': 'Fix'}).status_code, 404)
        self.assertFalse(Suggestion.objects.exists())

    @KEYS
    def test_every_kind_of_record_takes_corrections_and_an_editor_finds_them(self):
        self.item('concept', 'What is a trust?', 'trust')
        PipelineSettings.objects.create(notification_emails=['editors@example.com'])
        for kind, route in KIND_PATHS.items():
            item = KnowledgeItem.objects.filter(kind=kind).first()
            with self.subTest(kind=kind):
                url = item.get_absolute_url()
                page = self.client.get(url)
                self.assertContains(page, f'action="{url}corrections/"', 1)
                self.assertContains(page, 'data-sitekey="1x00000000000000000000AA"', 1)
                self.assertContains(page, '<span>Suggest correction</span>', 1)
                self.assertNotContains(page, '1x0000000000000000000000000000000AA')
                with human():
                    response = self.client.post(f'{url}corrections/', {'message': f'Wrong {route}.', 'submitter_email': 'reader@example.com'})
                self.assertEqual(response.json(), {'ok': True})
                saved = Suggestion.objects.get(url=f'http://testserver{url}')
                self.assertEqual((saved.kind, saved.status, saved.message, saved.submitter_email), ('correction', 'new', f'Wrong {route}.', 'reader@example.com'))
                self.assertEqual(mail.outbox[-1].subject, f'Correction: {item.title}')
                self.assertIn(reverse('wagtailsnippets_catalog_suggestion:inspect', args=[saved.pk]), mail.outbox[-1].body)
        self.client.force_login(get_user_model().objects.create_superuser('admin', password='test'))
        inbox = self.client.get(reverse('wagtailsnippets_catalog_suggestion:list'))
        self.assertContains(inbox, 'Wrong answers.')
        self.assertContains(inbox, 'http://testserver/answers/answer/')

    @KEYS
    def test_nothing_is_saved_without_a_message_or_the_check(self):
        with human():
            for sent in [{}, {'message': ' '}, {'message': 'x' * 5001}, {'message': 'Fix', 'submitter_email': 'reader'}]:
                self.assertEqual(self.client.post(URL, sent).status_code, 400)
        with human(False):
            self.assertIn('human', self.client.post(URL, {'message': 'Fix'}).json()['error'])
        self.assertEqual(self.client.post(URL, {'message': 'Fix'}).status_code, 400)  # No token, so Cloudflare is not asked.
        self.assertEqual(self.client.get(URL).status_code, 405)
        self.assertFalse(Suggestion.objects.exists())

    @KEYS
    def test_the_check_uses_this_sites_secret(self):
        PipelineSettings.objects.create(turnstile_site_key='other', turnstile_secret_key='other')
        with patch('pattic.newsletter.call', return_value='{"success": true}') as cloudflare:
            self.assertEqual(self.client.post(URL, {'message': 'Fix', 'cf-turnstile-response': 'token'}).status_code, 200)
        self.assertEqual(cloudflare.call_args[0][1], {'secret': '1x0000000000000000000000000000000AA', 'response': 'token'})

    @KEYS
    def test_a_refused_or_failed_check_is_logged_without_the_reader(self):
        sent = {'message': 'Private words', 'submitter_email': 'reader@example.com', 'cf-turnstile-response': 'token'}
        for answer, said in [({'return_value': '{"success": false, "error-codes": ["invalid-input-secret"]}'}, 'invalid-input-secret'),
                             ({'side_effect': OSError('unreachable')}, 'unreachable')]:
            with self.subTest(said=said), patch('pattic.newsletter.call', **answer), self.assertLogs('pattic.newsletter', 'WARNING') as log:
                self.assertIn('human', self.client.post(URL, sent).json()['error'])
            self.assertIn(said, ''.join(log.output))
            self.assertNotRegex(''.join(log.output), 'Private|reader@|token')
        self.assertFalse(Suggestion.objects.exists())

    @KEYS
    def test_a_correction_arrives_when_the_kind_changed_while_the_page_was_open(self):
        with human():
            self.assertEqual(self.client.post('/updates/answer/corrections/', {'message': 'Fix'}).json(), {'ok': True})
        self.assertEqual(Suggestion.objects.get().url, 'http://testserver/answers/answer/')

    @KEYS
    def test_records_without_a_page_take_none(self):
        self.item('qa', 'Hidden', 'hidden', live=False)
        self.item('qa', 'Unchecked', 'unchecked', status='needs_review')
        with human():
            for path in ['/answers/hidden/', '/answers/unchecked/', '/answers/none/']:
                self.assertEqual(self.client.post(f'{path}corrections/', {'message': 'Fix'}).status_code, 404, path)

    @KEYS
    @override_settings(PATTIC_PUBLIC_HOST='pattic.org', ALLOWED_HOSTS=['testserver', 'pattic.org'], CSRF_TRUSTED_ORIGINS=['https://pattic.org'])
    def test_a_reader_on_the_official_host_can_send_one(self):
        reader = Client(enforce_csrf_checks=True)
        page = reader.get('/answers/answer/')
        sent = {'message': 'Fix', 'csrfmiddlewaretoken': page.context['csrf_token']}
        with human():
            self.assertEqual(reader.post(URL, {'message': 'Fix'}, headers={'origin': 'https://pattic.org'}).status_code, 403)
            self.assertEqual(reader.post(URL, sent, headers={'origin': 'https://elsewhere.example'}).status_code, 403)
            self.assertEqual(reader.post(URL, sent, headers={'origin': 'https://pattic.org'}).status_code, 200)
        self.assertTrue(Suggestion.objects.get().url.endswith('://pattic.org/answers/answer/'))


@skipUnless(shutil.which('chromium'), 'needs Chromium, which the image has')
@override_settings(STORAGES={'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
@KEYS
class DialogTests(SiteTestCase):
    def test_a_reader_sends_a_correction_and_stays_on_the_page(self):
        sent, asked = [], []

        def answer(route):
            sent.append(route.request.post_data)
            route.fulfill(**({'status': 400, 'json': {'error': 'Could not verify that you are human. Please try again.'}} if len(sent) == 1 else {'json': {'ok': True}}))

        def script(route):
            asked.append(route.request.url)
            route.fulfill(body='window.turnstile = {reset() {}};', content_type='text/javascript')
        with browser_page(self.client.get('/answers/answer/').content.decode(), 'Pixel 7', answers={
                f'http://testserver{URL}': answer, 'https://challenges.cloudflare.com/turnstile/v0/api.js': script}) as page:
            self.assertEqual(asked, [])  # Nothing from Cloudflare until the dialog is opened.
            page.click('[data-correction-open]')
            page.fill('#correction-dialog textarea', 'The rule changed.')
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            page.click('#correction-dialog [type=submit]')
            page.get_by_text('Could not verify that you are human').wait_for()
            page.click('#correction-dialog [type=submit]')
            page.get_by_text('Thank you. Your correction has been sent.').wait_for()
            page.locator('#correction-dialog').wait_for(state='hidden')
        self.assertEqual((len(asked), len(sent)), (1, 2))
        self.assertIn('The rule changed.', sent[1])
