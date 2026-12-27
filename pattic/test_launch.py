"""PATTIC_PUBLIC_HOST and PATTIC_INDEXING, which take the site from its test address to pattic.org. Both are off by default."""
import re
from unittest.mock import patch

from django.core.management import call_command
from django.test import Client, override_settings
from wagtail.models import Site

from catalog.models import InformationPage

from .test_deploy import DEPLOY
from .test_site import SiteTestCase
from .urls import urlpatterns

LAUNCHED = override_settings(PATTIC_PUBLIC_HOST='pattic.org', ALLOWED_HOSTS=['testserver', 'pattic.org'],
                             SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'))


class LaunchTests(SiteTestCase):
    def setUp(self):
        call_command('setup_catalog', verbosity=0)
        # As the box's Caddy passes on what the Worker asks of the test address.
        self.client = Client(headers={'host': 'testserver', 'x-forwarded-proto': 'https'})

    def text(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return response.content.decode()

    def test_without_the_official_host_nothing_changes(self):
        self.assertIn('<link rel="canonical" href="http://testserver/answers/answer/">', Client().get('/answers/answer/').content.decode())
        self.assertIn('href="https://pattic.org/#/portal/signup"', self.text('/'))
        for url in ['/robots.txt', '/knowledge-sitemap.xml']:
            self.assertEqual(self.client.get(url).status_code, 404, url)

    @LAUNCHED
    def test_every_full_address_names_the_official_host(self):
        call_command('setup_pattic')
        self.assertEqual(Site.objects.get(is_default_site=True).root_url, 'https://pattic.org')
        for url, found in [('/', 'value="https://pattic.org/api-mcp?txt"'), ('/', '"url": "https://pattic.org/"'),
                           ('/answers/answer/', '<link rel="canonical" href="https://pattic.org/answers/answer/">'),
                           ('/answers/answer/', '<meta property="og:url" content="https://pattic.org/answers/answer/">'),
                           ('/answers/answer/', '"url": "https://pattic.org/answers/answer/"'),
                           ('/law/fcra/', '<link rel="canonical" href="https://pattic.org/law/fcra/">'),
                           ('/feed/', '<link>https://pattic.org/answers/answer/</link>'),
                           ('/sitemap.xml', '<loc>https://pattic.org/answers/answer/</loc>'),
                           ('/knowledge-sitemap.xml', '<loc>https://pattic.org/answers/answer/</loc>'),
                           ('/api/knowledge/', 'https://pattic.org/'), ('/api-mcp/?txt', 'Base URL: https://pattic.org\n')]:
            with self.subTest(url=url, found=found):
                text = self.text(url)
                self.assertIn(found, text)
                self.assertNotIn('testserver', text)
        self.assertEqual(self.client.get('/answers')['Location'], '/answers/')

    @LAUNCHED
    def test_a_pdf_names_the_official_host(self):
        seen = []

        def lay_out(data):
            seen.append(data)
            return b'%PDF'
        with override_settings(PATTIC_TYPST_KEY='x'), patch('pattic.pdf.lay_out', lay_out):
            response = self.client.get('/answers/answer.pdf')
        self.assertEqual(response['Link'], '<https://pattic.org/answers/answer/>; rel="canonical"')
        self.assertTrue(seen[0]['made'].startswith('pattic.org · '))
        self.assertIn('https://pattic.org/answers/answer/', str(seen))

    @LAUNCHED
    def test_forms_work_at_both_addresses_and_other_hosts_are_refused(self):
        client = Client(enforce_csrf_checks=True, headers={'host': 'testserver', 'x-forwarded-proto': 'https'})
        page = client.get('/admin/login/').content.decode()
        token = re.search('name="csrfmiddlewaretoken" value="(.*?)"', page)[1]
        with override_settings(CSRF_TRUSTED_ORIGINS=['https://testserver', 'https://pattic.org']):
            for origin, code in [('https://pattic.org', 200), ('https://testserver', 200), ('https://elsewhere.example', 403)]:
                sent = client.post('/admin/login/', {'csrfmiddlewaretoken': token, 'username': 'x', 'password': 'x'}, headers={'origin': origin})
                self.assertEqual(sent.status_code, code, origin)
        self.assertEqual(self.client.get('/', headers={'host': 'elsewhere.example'}).status_code, 400)

    @LAUNCHED
    def test_the_sign_up_opens_on_a_page_that_stays_ghosts(self):
        text = self.text('/')
        self.assertIn('href="https://pattic.org/topic/newsletters/#/portal/signup"', text)
        self.assertNotIn('pattic.org/#/portal', text)

    @LAUNCHED
    def test_robots_txt_answers_once_search_engines_are_let_in(self):
        self.assertEqual(self.client.get('/robots.txt').status_code, 404)
        with override_settings(PATTIC_INDEXING=True):
            lines = self.text('/robots.txt').splitlines()
        for line in ['User-agent: *', 'Allow: /', 'Disallow: /ghost/', 'Sitemap: https://pattic.org/sitemap.xml',
                     'Sitemap: https://pattic.org/knowledge-sitemap.xml']:
            self.assertIn(line, lines)

    def test_the_readme_lists_every_address_that_the_worker_has_to_send_here(self):
        listed = (DEPLOY / 'README.md').read_text().split('## Launch at pattic.org')[1]
        call_command('setup_pattic')
        ours = {str(pattern.pattern).split('/')[0] for pattern in urlpatterns} - {'', 'sitemap.xml'}
        for name in [*ours, 'static', *InformationPage.objects.values_list('slug', flat=True)]:
            self.assertRegex(listed, rf'(?m)^\| `/{re.escape(name)}[/`]', name)
