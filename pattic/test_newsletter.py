import json
import shutil
from io import BytesIO
from unittest import skipUnless
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from django.test import override_settings

from . import newsletter
from .templatetags.pattic import new_tab
from .test_site import SiteTestCase, browser_page

# Cloudflare's published test keys. Nothing here reaches Cloudflare or pattic.org.
KEYS = override_settings(PATTIC_TURNSTILE_SITE_KEY='1x00000000000000000000AA', PATTIC_TURNSTILE_SECRET_KEY='1x0000000000000000000000000000000AA')
LINK = new_tab('<a class="button" href="https://pattic.org/#/portal/signup">Subscribe</a>', '')
INTEGRITY, SEND = f'{newsletter.GHOST}/integrity-token/', f'{newsletter.GHOST}/send-magic-link/'


class SignUpTests(SiteTestCase):
    def setUp(self):
        self.answers = {newsletter.TURNSTILE: '{"success": true}', INTEGRITY: 'ghost-token', SEND: '{}'}
        self.calls = []

        def answer(request, timeout):
            self.calls.append((request.full_url, json.loads(request.data) if request.data else None))
            found = self.answers[request.full_url]
            if isinstance(found, Exception):
                raise found
            return BytesIO(found.encode())
        self.enterContext(patch('pattic.newsletter.urllib.request.build_opener', return_value=MagicMock(open=answer)))

    def sign_up(self, email='asha@example.org', token='XXXX.DUMMY.TOKEN.XXXX'):
        response = self.client.post('/newsletter/', {'email': email, 'token': token})
        self.assertEqual(response.status_code, 200)
        return response.json()['result']

    @KEYS
    def test_ghost_is_asked_after_the_check_has_passed(self):
        self.assertEqual(self.sign_up(' asha@example.org '), 'sent')
        self.assertEqual(self.calls, [
            (newsletter.TURNSTILE, {'secret': '1x0000000000000000000000000000000AA', 'response': 'XXXX.DUMMY.TOKEN.XXXX'}), (INTEGRITY, None),
            (SEND, {'email': 'asha@example.org', 'emailType': 'subscribe', 'integrityToken': 'ghost-token'})])

    @KEYS
    def test_a_refused_check_stops_there(self):
        self.answers[newsletter.TURNSTILE] = '{"success": false, "error-codes": ["invalid-input-response"]}'
        with self.assertLogs('pattic.newsletter', 'WARNING'):
            self.assertEqual(self.sign_up(), 'check')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual((self.sign_up(token=''), self.sign_up(token='x' * 2049), self.sign_up(email='asha'), len(self.calls)), ('check', 'check', 'email', 1))

    @KEYS
    def test_what_ghost_says_is_passed_on_without_the_address_in_the_log(self):
        def refusal(code, said):
            return HTTPError(SEND, code, '', {}, BytesIO(said.encode()))
        self.answers[SEND] = refusal(400, '{"errors": [{"message": "Email is not valid"}]}')
        self.assertEqual(self.sign_up(), 'email')
        self.answers[SEND] = refusal(429, 'Too many different sign-in attempts, try again in 10 minutes')
        with self.assertLogs('pattic.newsletter', 'ERROR'):
            self.assertEqual(self.sign_up(), 'busy')
        for error in [refusal(400, 'Bad Request.'), URLError('down'), TimeoutError()]:
            self.answers[SEND] = error
            with self.subTest(error=error), self.assertLogs('pattic.newsletter', 'ERROR') as log:
                self.assertEqual(self.sign_up(), 'failed')
            self.assertNotIn('asha', ''.join(log.output))

    def test_without_both_keys_the_card_is_the_link(self):
        for keys in [{}, {'PATTIC_TURNSTILE_SITE_KEY': 'x'}, {'PATTIC_TURNSTILE_SECRET_KEY': 'x'}]:
            with self.subTest(keys=keys), override_settings(**{'PATTIC_TURNSTILE_SITE_KEY': '', 'PATTIC_TURNSTILE_SECRET_KEY': ''} | keys):
                page = self.client.get('/', {'keys': ''.join(keys)})
                self.assertContains(page, LINK, 1, html=True)
                self.assertNotContains(page, 'newsletter-email')
                self.assertNotContains(page, 'By subscribing')
                self.assertEqual(self.client.post('/newsletter/', {'email': 'asha@example.org', 'token': 'x'}).status_code, 404)
        self.assertEqual(self.calls, [])

    @KEYS
    def test_the_page_holds_the_public_key_only(self):
        page = self.client.get('/', {'both': 1})
        self.assertContains(page, 'data-newsletter="1x00000000000000000000AA"')
        self.assertNotContains(page, '1x0000000000000000000000000000000AA')
        self.assertContains(page, 'By subscribing you agree to receive PATTIC emails. You can unsubscribe at any time.', 1)
        self.assertNotContains(page, 'type="checkbox"')
        self.assertEqual(self.client.get('/newsletter/').status_code, 405)


@skipUnless(shutil.which('chromium'), 'needs Chromium, which the image has')
@override_settings(STORAGES={'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
@KEYS
class CardTests(SiteTestCase):
    API = 'https://challenges.cloudflare.com/turnstile/v0/api.js'
    PASSES = '''window.turnstile = {resets: 0, render(box, options) { this.options = options; options.callback('token'); return 'w'; },
                reset() { this.resets += 1; this.options.callback('token-' + this.resets); }, remove(id) { this.removed = id; }};'''

    def test_the_reader_stays_on_the_page_and_is_told_what_happened(self):
        results, sent = ['email', 'failed', 'sent'], []

        def answer(route):
            sent.append(route.request.post_data)
            route.fulfill(json={'result': results[len(sent) - 1]})
        script = lambda route: route.fulfill(body=self.PASSES, content_type='text/javascript')
        with browser_page(self.client.get('/', {'card': 1}).content.decode(), answers={
                'http://testserver/newsletter/': answer, self.API: script}) as page:
            self.assertEqual(page.evaluate('typeof turnstile'), 'undefined')  # Nothing from Cloudflare until the box is used.
            self.assertFalse(page.locator('[data-newsletter] > a').is_visible())
            page.fill('#newsletter-email', 'asha@example.org')
            message = page.locator('#newsletter-message')
            for words in ['That address did not work — check it for a typo.', 'That did not go through. Trying again is safe.',
                          'Great! Check your inbox and click the link to confirm your subscription.']:
                page.click('[data-newsletter] button')
                message.get_by_text(words).wait_for()
            self.assertFalse(page.locator('#newsletter-email').is_visible())
            self.assertEqual((page.url, page.evaluate('turnstile.removed')), ('http://testserver/', 'w'))  # No later check touches the words.
        self.assertEqual(sent, [f'email=asha%40example.org&token={token}' for token in ['token', 'token-1', 'token-2']])

    def assertUsable(self, page):
        """The field and the button can be seen and used."""
        for selector in ['[data-newsletter] button', '#newsletter-email']:
            page.focus(selector)
            self.assertTrue(page.locator(selector).is_visible() and page.locator(selector).evaluate('(each) => each === document.activeElement'), selector)

    def test_the_link_stands_under_the_form_when_cloudflare_cannot_be_reached(self):
        with browser_page(self.client.get('/', {'card': 2}).content.decode()) as page:
            page.focus('#newsletter-email')
            page.locator('[data-newsletter] > a').wait_for()
            self.assertIn('Subscribe on pattic.org', page.locator('[data-newsletter] > a').inner_text())
            self.assertUsable(page)
            page.fill('#newsletter-email', 'asha@example.org')
            page.click('[data-newsletter] button')  # No wait for a check that cannot come.
            page.get_by_text('That did not go through. Subscribe on pattic.org, or try again later.').wait_for(timeout=5000)
            self.assertUsable(page)

    def test_a_reader_is_sent_to_pattic_org_when_ghost_has_had_enough(self):
        script = lambda route: route.fulfill(body=self.PASSES, content_type='text/javascript')
        with browser_page(self.client.get('/', {'card': 3}).content.decode(), answers={
                'http://testserver/newsletter/': lambda route: route.fulfill(json={'result': 'busy'}), self.API: script}) as page:
            page.fill('#newsletter-email', 'asha@example.org')
            page.click('[data-newsletter] button')
            page.get_by_text('Too many sign-ups here at the moment. Subscribe on pattic.org, or try again later.').wait_for()
            self.assertTrue(page.locator('[data-newsletter] > a[href="https://pattic.org/#/portal/signup"]').is_visible())
            self.assertUsable(page)
            # The check breaks and then passes. pattic.org is still busy.
            page.evaluate('turnstile.options["error-callback"](); turnstile.options.callback("token")')
            self.assertTrue(page.get_by_text('Too many sign-ups here at the moment.').is_visible())
            self.assertTrue(page.locator('[data-newsletter] > a').is_visible())
            self.assertUsable(page)

    def test_a_wrong_address_can_be_corrected_when_the_check_breaks_while_it_is_sent(self):
        for result, words in [('email', 'That address did not work — check it for a typo.'), ('check', 'Security check failed. Try again.'),
                              ('failed', 'That did not go through. Trying again is safe.')]:
            waiting = []
            script = '''window.turnstile = {render(box, options) { window.check = options; options.callback('token'); return 'w'; }, reset() {}, remove() {}};'''
            with self.subTest(result=result), browser_page(self.client.get('/', {'card': 7}).content.decode(), answers={
                    'http://testserver/newsletter/': waiting.append,
                    self.API: lambda route, body=script: route.fulfill(body=body, content_type='text/javascript')}) as page:
                page.fill('#newsletter-email', 'asha@exmaple')
                with page.expect_request('**/newsletter/'):
                    page.click('[data-newsletter] button')
                page.evaluate('check["error-callback"]()')
                self.assertUsable(page)
                waiting[0].fulfill(json={'result': result})
                page.get_by_text(words).wait_for()
                focused = page.evaluate('document.activeElement.id')
                self.assertEqual(focused, 'newsletter-email' if result == 'email' else 'newsletter-message')
                self.assertTrue(page.locator('[data-newsletter] > a').is_visible())
                self.assertUsable(page)

    def test_a_sign_up_that_was_not_sent_keeps_its_message_when_the_check_passes_after_all(self):
        script = 'window.turnstile = {render(box, options) { window.check = options; return "w"; }, reset() {}, remove() {}};'
        waiting = []
        with browser_page(self.client.get('/', {'card': 6}).content.decode(), answers={
                'http://testserver/newsletter/': waiting.append,
                self.API: lambda route: route.fulfill(body=script, content_type='text/javascript')}) as page:
            page.fill('#newsletter-email', 'asha@example.org')
            page.wait_for_function('window.check')
            page.click('[data-newsletter] button')
            page.evaluate('check["error-callback"]()')
            message = page.get_by_text('That did not go through. Subscribe on pattic.org, or try again later.')
            message.wait_for()
            self.assertTrue(page.locator('[data-newsletter] > a').is_visible())
            self.assertUsable(page)
            page.evaluate('check.callback("token")')
            self.assertEqual((message.is_visible(), page.input_value('#newsletter-email')), (True, 'asha@example.org'))
            self.assertTrue(page.locator('#newsletter-email').is_visible())
            self.assertFalse(page.locator('[data-newsletter] > a').is_visible())
            with page.expect_request('**/newsletter/'):
                page.click('[data-newsletter] button')
            page.evaluate('check["error-callback"]()')  # While pattic.org is answering.
            waiting[0].fulfill(json={'result': 'sent'})
            page.get_by_text('Great! Check your inbox').wait_for()
            self.assertFalse(message.is_visible())
            self.assertFalse(page.locator('[data-newsletter] > a').is_visible())

    def test_a_slow_check_is_waited_for_and_is_not_called_a_failed_one(self):
        # The script arrives at once and its answer when the page says so.
        slow = '''window.turnstile = {resets: 0, render(box, options) { window.answer = options.callback; return 'w'; }, reset() { this.resets += 1; }, remove() {}};'''
        sent = []

        def answer(route):
            sent.append(route.request.post_data)
            route.fulfill(json={'result': 'sent'})
        with browser_page(self.client.get('/', {'card': 4}).content.decode(), answers={
                'http://testserver/newsletter/': answer, self.API: lambda route: route.fulfill(body=slow, content_type='text/javascript')}) as page:
            page.clock.install()
            page.fill('#newsletter-email', 'asha@example.org')
            page.wait_for_function('window.turnstile')
            page.click('[data-newsletter] button')
            page.clock.run_for(19000)
            self.assertFalse(page.locator('#newsletter-message').is_visible())
            page.clock.run_for(2000)
            page.get_by_text('That did not go through. Trying again is safe.').wait_for()
            self.assertEqual((sent, page.evaluate('turnstile.resets')), ([], 0))
            page.evaluate("answer('late-token')")
            page.click('[data-newsletter] button')
            page.get_by_text('Great! Check your inbox').wait_for()
        self.assertEqual(sent, ['email=asha%40example.org&token=late-token'])

    def test_the_link_stands_under_the_form_until_a_late_script_comes(self):
        waiting = []
        with browser_page(self.client.get('/', {'card': 5}).content.decode(), answers={self.API: waiting.append}) as page:
            page.clock.install()
            page.fill('#newsletter-email', 'asha@example.org')
            page.click('[data-newsletter] button')
            page.clock.run_for(21000)
            page.get_by_text('That did not go through. Subscribe on pattic.org, or try again later.').wait_for()
            self.assertTrue(page.locator('[data-newsletter] > a').is_visible())
            self.assertUsable(page)
            waiting[0].fulfill(body=self.PASSES, content_type='text/javascript')
            page.locator('[data-newsletter] > a').wait_for(state='hidden')
            self.assertEqual(page.input_value('#newsletter-email'), 'asha@example.org')
            self.assertTrue(page.locator('#newsletter-message').is_visible())  # Until the reader tries again.
            self.assertFalse(page.locator('[data-newsletter] > a').is_visible())
