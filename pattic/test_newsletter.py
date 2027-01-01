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
        self.assertContains(page, '<label for="newsletter-email" class="visually-hidden">Your email address</label>', 1, html=True)
        self.assertContains(page, 'data-newsletter=', 1)
        self.assertEqual(self.client.get('/newsletter/').status_code, 405)


# Cloudflare's script as far as our pages use it: a widget in the form, whose token stands in a field that it adds, and the functions that it calls.
WIDGET = '''const box = document.querySelector('form .cf-turnstile[data-sitekey]'), field = document.createElement('input');
            Object.assign(field, {type: 'hidden', name: 'cf-turnstile-response'});
            box.append(field);
            window.turnstile = {
              resets: 0, automatic: AUTOMATIC,
              pass(token) { field.value = token; window[box.dataset.callback](token); },
              expire() { field.value = ''; window[box.dataset.expiredCallback](); },
              fail() { window[box.dataset.errorCallback]('300010'); },
              reset() { this.resets += 1; field.value = ''; if (this.automatic) this.pass('token-' + this.resets); },
            };
            if (turnstile.automatic) turnstile.pass('token');'''
API = 'https://challenges.cloudflare.com/turnstile/v0/api.js'


def widget(automatic=True):
    """automatic: every check passes at once. Without it a test says what happens."""
    body = WIDGET.replace('AUTOMATIC', 'true' if automatic else 'false')
    return {API: lambda route: route.fulfill(body=body, content_type='text/javascript')}


@skipUnless(shutil.which('chromium'), 'needs Chromium, which the image has')
@override_settings(STORAGES={'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
@KEYS
class CardTests(SiteTestCase):
    def page(self, results=(), answers=()):
        """The home page in a browser. results: what the server answers, one after the other."""
        self.sent, results = [], iter(results)

        def answer(route):
            self.sent.append(route.request.post_data)
            route.fulfill(json={'result': next(results)})
        # An address of its own for each test, for the home page is cached.
        html = self.client.get('/', {'card': self.id()}).content.decode()
        return browser_page(html, answers={'http://testserver/newsletter/': answer, **dict(answers)})

    def assertForm(self, page, words=None, link=False, button=True):
        """The field can be used, the button too or not, with these words and the link to pattic.org under them, or without."""
        self.assertTrue(page.locator('#newsletter-email').is_editable())
        self.assertTrue(page.locator('[data-newsletter] button').is_visible())
        self.assertEqual(page.locator('[data-newsletter] button').is_enabled(), button)
        self.assertEqual(page.locator('[data-newsletter] button').inner_text(), 'Subscribe')
        shown = page.locator('#newsletter-message')
        self.assertEqual((shown.inner_text() if shown.is_visible() else None, page.locator('[data-newsletter] > a').is_visible()), (words, link))

    def test_the_field_and_its_button_are_26_rem_wide_on_a_desktop_and_as_wide_as_a_phone_allows(self):
        with self.page(answers=widget()) as page:
            for width, full in [(390, True), (768, True), (769, False), (901, False), (1024, False), (1440, False)]:
                with self.subTest(width=width):
                    page.set_viewport_size({'width': width, 'height': 900})
                    row, around, field, button, check = (page.locator(selector).bounding_box() for selector in [
                        '[data-newsletter] fieldset', '[data-newsletter]', '#newsletter-email', '[data-newsletter] button', '.cf-turnstile'])
                    self.assertAlmostEqual(row['width'], around['width'] if full else min(around['width'], 416), delta=1)
                    self.assertEqual((row['x'], check['x'], check['width']), (around['x'], around['x'], row['width']))
                    self.assertAlmostEqual(field['x'] + field['width'], button['x'], delta=2)
                    self.assertGreater(field['width'], 200)

    def test_the_reader_stays_on_the_page_and_is_told_what_happened(self):
        refused = {'email': 'That address did not work — check it for a typo.', 'check': 'Security check failed. Try again.',
                   'failed': 'That did not go through. Trying again is safe.', '?': 'That did not go through. Trying again is safe.'}
        with self.page([*refused, 'sent'], widget()) as page:
            page.wait_for_function('window.turnstile')  # With the page: nobody has touched the form.
            self.assertForm(page)
            page.fill('#newsletter-email', 'asha@example.org')
            for number, (result, words) in enumerate(refused.items(), 1):
                with self.subTest(result=result):
                    page.click('[data-newsletter] button')
                    page.wait_for_function(f'turnstile.resets === {number}')
                    self.assertEqual(page.evaluate('document.activeElement.id'), 'newsletter-email' if result == 'email' else 'newsletter-message')
                    self.assertForm(page, words)
            page.click('[data-newsletter] button')
            page.get_by_text('Great! Check your inbox and click the link to confirm your subscription.').wait_for()
            page.evaluate('turnstile.fail()')
            self.assertFalse(page.locator('#newsletter-email').is_visible())
            self.assertFalse(page.locator('[data-newsletter] > a').is_visible())
            self.assertEqual(page.url, 'http://testserver/')
        self.assertEqual(self.sent, [f'email=asha%40example.org&token={token}' for token in ['token', 'token-1', 'token-2', 'token-3', 'token-4']])

    def test_the_button_is_disabled_while_there_is_no_token(self):
        with self.page(['check', 'sent'], widget(automatic=False)) as page:
            page.wait_for_function('window.turnstile')
            page.fill('#newsletter-email', 'asha@example.org')
            self.assertForm(page, button=False)
            page.press('#newsletter-email', 'Enter')
            self.assertForm(page, button=False)
            page.evaluate("turnstile.pass('first')")
            self.assertForm(page)
            page.evaluate('turnstile.expire()')
            self.assertForm(page, button=False)
            page.press('#newsletter-email', 'Enter')
            self.assertEqual(self.sent, [])
            page.evaluate("turnstile.pass('second')")
            page.press('#newsletter-email', 'Enter')
            page.wait_for_function('turnstile.resets === 1')
            self.assertForm(page, 'Security check failed. Try again.', button=False)
            page.evaluate("turnstile.pass('third')")
            self.assertForm(page, 'Security check failed. Try again.')
            page.click('[data-newsletter] button')
            page.get_by_text('Great! Check your inbox').wait_for()
        self.assertEqual(self.sent, ['email=asha%40example.org&token=second', 'email=asha%40example.org&token=third'])

    def test_the_link_stands_under_the_form_while_the_check_fails(self):
        with self.page(answers=widget(automatic=False)) as page:
            page.wait_for_function('window.turnstile')
            page.evaluate('turnstile.fail()')
            self.assertForm(page, link=True, button=False)
            page.evaluate("turnstile.pass('token')")
            self.assertForm(page)

    def test_the_link_stands_under_the_form_when_cloudflares_script_is_blocked(self):
        with self.page() as page:
            page.locator('[data-newsletter] > a').wait_for()
            self.assertIn('Subscribe on pattic.org', page.locator('[data-newsletter] > a').inner_text())
            self.assertForm(page, link=True, button=False)

    def test_the_link_is_shown_when_no_token_comes_for_ten_seconds(self):
        silent = {API: lambda route: route.fulfill(body='', content_type='text/javascript')}
        for name, answers in {'check': widget(automatic=False), 'script': silent}.items():  # Which of the two says nothing.
            with self.subTest(name), self.page(answers=answers) as page:
                page.clock.install()
                page.reload()
                page.clock.run_for(9000)
                self.assertForm(page, button=False)
                page.clock.run_for(1500)
                self.assertForm(page, link=True, button=False)
                page.evaluate("checkPassed('token')")
                self.assertForm(page)
        with self.page(answers=widget()) as page:
            page.clock.install()
            page.reload()
            page.clock.run_for(11000)
            self.assertForm(page)

    def test_the_ten_seconds_start_again_with_every_wait_for_a_token(self):
        with self.page(['failed'], widget(automatic=False)) as page:
            page.clock.install()
            page.reload()
            page.fill('#newsletter-email', 'asha@example.org')
            words = None
            for waits in ["turnstile.expire()", "document.querySelector('[data-newsletter] button').click()"]:
                with self.subTest(waits=waits):
                    page.evaluate("turnstile.pass('token')")
                    page.clock.run_for(60000)
                    self.assertForm(page, words)
                    page.evaluate(waits)
                    if 'click' in waits:
                        words = 'That did not go through. Trying again is safe.'
                        page.get_by_text(words).wait_for()
                    page.clock.run_for(9000)
                    self.assertForm(page, words, button=False)
                    page.clock.run_for(1500)
                    self.assertForm(page, words, link=True, button=False)
            page.evaluate("turnstile.pass('late')")
            self.assertForm(page, words)

    def test_a_button_that_a_browser_brings_back_enabled_sends_nothing(self):
        with self.page() as page:  # Without Cloudflare's script.
            self.assertEqual(page.get_attribute('[data-newsletter] button', 'autocomplete'), 'off')
            page.fill('#newsletter-email', 'asha@example.org')
            page.evaluate("document.querySelector('[data-newsletter] button').disabled = false")
            page.click('[data-newsletter] button')
            page.wait_for_timeout(300)
            self.assertForm(page, link=True)
        self.assertEqual(self.sent, [])
        html = self.client.get('/', {'card': 'enabled'}).content.decode().replace('autocomplete="off" disabled', '')
        with browser_page(html, answers=widget(automatic=False)) as page:
            page.wait_for_function('window.turnstile')
            self.assertForm(page, button=False)  # pattic.js has disabled it.

    def test_a_reader_is_sent_to_pattic_org_when_ghost_has_had_enough(self):
        with self.page(['busy', 'sent'], widget()) as page:
            page.wait_for_function('window.turnstile')
            page.fill('#newsletter-email', 'asha@example.org')
            page.click('[data-newsletter] button')
            page.locator('[data-newsletter] > a[href="https://pattic.org/#/portal/signup"]').wait_for()
            page.evaluate("turnstile.fail(); turnstile.pass('token')")  # pattic.org is still busy.
            self.assertForm(page, 'Too many sign-ups here at the moment. Subscribe on pattic.org, or try again later.', link=True)
            page.click('[data-newsletter] button')
            page.get_by_text('Great! Check your inbox').wait_for()
            self.assertFalse(page.locator('[data-newsletter] > a').is_visible())

    def test_a_new_token_does_not_send_twice(self):
        waiting = []
        with self.page(answers={**widget(), 'http://testserver/newsletter/': waiting.append}) as page:
            page.wait_for_function('window.turnstile')
            page.fill('#newsletter-email', 'asha@example.org')
            with page.expect_request('**/newsletter/'):
                page.evaluate("const button = document.querySelector('[data-newsletter] button'); button.click(); button.click()")
            page.evaluate("turnstile.expire(); turnstile.pass('new')")
            self.assertFalse(page.locator('[data-newsletter] button').is_enabled())
            waiting[0].fulfill(json={'result': 'sent'})
            page.get_by_text('Great! Check your inbox').wait_for()
        self.assertEqual(len(waiting), 1)
