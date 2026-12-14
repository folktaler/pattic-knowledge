from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse

from catalog.adapters.anrf import ANRF
from catalog.models import Organization, PipelineSettings, Scheme, Suggestion


class GrantURLTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Research Council', slug='council')
        self.scheme = Scheme.objects.create(name='Core Research Grant!', slug='source-opaque', organization=self.org)

    def test_canonical_url_and_redirect(self):
        url = f'/grants/council/{self.scheme.pk}/core-research-grant/'
        self.assertEqual(self.scheme.get_absolute_url(), url)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertRedirects(self.client.get(f'/grants/wrong/{self.scheme.pk}/wrong/'), url, status_code=301)

    def test_renames_redirect_without_changing_source_identity(self):
        old_url = self.scheme.get_absolute_url()
        self.scheme.name = 'New title'
        self.scheme.save()
        self.org.slug = 'renamed-council'
        self.org.save()
        self.assertRedirects(self.client.get(old_url), self.scheme.get_absolute_url(), status_code=301)
        self.scheme.refresh_from_db()
        self.assertEqual(self.scheme.slug, 'source-opaque')

    def test_duplicate_titles_and_empty_slug(self):
        other = Scheme.objects.create(name=self.scheme.name, slug='another-source', organization=self.org)
        self.assertNotEqual(other.get_absolute_url(), self.scheme.get_absolute_url())
        self.assertEqual(self.client.get(other.get_absolute_url()).status_code, 200)
        self.scheme.name = '研究'
        self.scheme.save()
        self.assertEqual(self.scheme.get_absolute_url(), f'/grants/council/{self.scheme.pk}/grant/')
        self.assertEqual(self.client.get(self.scheme.get_absolute_url()).status_code, 200)

    def test_unpublished_and_missing_records_are_not_redirected(self):
        self.assertEqual(self.client.get('/grants/council/0/missing/').status_code, 404)
        for model, obj in [(Scheme, self.scheme), (Organization, self.org)]:
            model.objects.filter(pk=obj.pk).update(live=False)
            for url in [self.scheme.get_absolute_url(),
                        f'/grants/wrong/{self.scheme.pk}/wrong/']:
                self.assertEqual(self.client.get(url).status_code, 404)
            model.objects.filter(pk=obj.pk).update(live=True)


class RecordToolsTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(**ANRF.organization)
        self.scheme = Scheme.objects.create(name='Research grant', slug='anrf-test', organization=self.org)
        self.settings = PipelineSettings.objects.create(notification_emails=['editors@example.com'])
        self.grant_url = self.scheme.get_absolute_url()
        self.correction_url = reverse('grant-correction', args=[self.scheme.slug])

    def enable_turnstile(self):
        self.settings.turnstile_site_key, self.settings.turnstile_secret_key = 'site', 'saved-ts-secret'
        self.settings.save()

    def test_anonymous_page_has_no_admin_tools_or_unconfigured_form(self):
        response = self.client.get(self.grant_url)
        self.assertNotContains(response, 'user-menu')
        self.assertNotContains(response, 'Edit item')
        self.assertNotContains(response, 'correction-dialog')
        self.assertEqual(self.client.post(self.correction_url, {'message': 'Fix'}).status_code, 404)

    def test_editor_sees_menu_and_edit_link(self):
        self.client.force_login(get_user_model().objects.create_superuser('admin', password='test'))
        for url, edit in [(self.grant_url, reverse('wagtailsnippets_catalog_scheme:edit', args=[self.scheme.pk])),
                          (reverse('institution', args=[self.org.slug]),
                           reverse('wagtailsnippets_catalog_organization:edit', args=[self.org.pk]))]:
            response = self.client.get(url)
            self.assertContains(response, 'id="site-menu"')
            self.assertContains(response, f'href="{edit}"')

    def test_correction_is_filed_and_notified(self):
        self.enable_turnstile()
        self.assertContains(self.client.get(self.grant_url), 'data-sitekey="site"')
        with patch('web.corrections.verify_turnstile', return_value=False):
            self.assertEqual(self.client.post(self.correction_url, {'message': 'Fix'}).status_code, 400)
        self.assertEqual(self.client.post(self.correction_url, {'message': ''}).status_code, 400)
        self.assertFalse(Suggestion.objects.exists())

        with patch('web.corrections.verify_turnstile', return_value=True):
            response = self.client.post(self.correction_url, {'message': 'Deadline moved.', 'submitter_email': 'reader@example.com'})
            self.assertEqual(response.status_code, 200)
            self.client.post(reverse('institution-correction', args=[self.org.slug]), {'message': 'New URL.'})
        grant, institution = Suggestion.objects.order_by('pk')
        self.assertEqual((grant.kind, grant.scheme, grant.organization), ('correction', self.scheme, None))
        self.assertEqual(grant.url, 'http://testserver' + self.grant_url)
        self.assertEqual(grant.submitter_email, 'reader@example.com')
        self.assertEqual((institution.scheme, institution.organization), (None, self.org))
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].to, ['editors@example.com'])
        self.assertIn('Deadline moved.', mail.outbox[0].body)
        inspect_url = reverse('wagtailsnippets_catalog_suggestion:inspect', args=[grant.pk])
        self.assertIn(inspect_url, mail.outbox[0].body)

        self.client.force_login(get_user_model().objects.create_superuser('admin', password='test'))
        self.assertContains(self.client.get(reverse('wagtailsnippets_catalog_suggestion:list')), self.org.name)
        self.assertContains(self.client.get(inspect_url), 'Deadline moved.')

    def test_hidden_records_take_no_corrections(self):
        self.enable_turnstile()
        Scheme.objects.filter(pk=self.scheme.pk).update(live=False)
        with patch('web.corrections.verify_turnstile', return_value=True):
            self.assertEqual(self.client.post(self.correction_url, {'message': 'Fix'}).status_code, 404)

    def test_settings_form_keeps_saved_turnstile_secret(self):
        self.enable_turnstile()
        form_class = PipelineSettings.edit_handler.bind_to_model(PipelineSettings).get_form_class()
        self.assertNotIn('saved-ts-secret', str(form_class(instance=self.settings)['turnstile_secret_key']))
        form = form_class(instance=self.settings, data={
            'llm_provider': 'openai', 'model': 'test', 'llm_concurrency': 6,
            'extraction_prompt': 'Default', 'turnstile_site_key': 'site',
            'notification_emails': 'a@example.com\nb@example.com', 'navigation-count': '0'})
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.settings.refresh_from_db()
        self.assertEqual(self.settings.turnstile_secret_key, 'saved-ts-secret')
        self.assertEqual(self.settings.notification_emails, ['a@example.com', 'b@example.com'])


class SearchTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        self.anrf = Organization.objects.create(name='Anusandhan National Research Foundation (ANRF)', slug='anrf',
                                                type='national_govt', aliases=['SERB'])
        self.dst = Organization.objects.create(name='Department of Science and Technology (DST)', slug='dst',
                                               type='national_govt')
        past = timezone.now() - timedelta(days=30)
        for name, slug, org, extra in [
            ('Ramanujan Fellowship', 'ramanujan', self.anrf, {}),
            ('National Post-Doctoral Fellowship', 'npdf', self.anrf, {'ends_at': past}),
            ('INSPIRE Faculty Fellowship', 'inspire', self.dst, {}),
            ('Women Scientist Scheme', 'wos', self.dst, {}),
        ]:
            Scheme.objects.create(name=name, slug=slug, organization=org, **extra)

    def titles(self, url, **params):
        return [item['title'] for item in self.client.get(url, params).json()]

    def test_global_suggestions_match_title_and_institution_prefixes(self):
        self.assertEqual(self.titles('/suggest/', q='insp fell'), ['INSPIRE Faculty Fellowship'])
        self.assertEqual(self.titles('/suggest/', q='nationa'),  # Unstemmed prefix, via the institution; no closed calls.
                         ['Anusandhan National Research Foundation (ANRF)', 'Ramanujan Fellowship'])
        self.assertIn('Ramanujan Fellowship', self.titles('/suggest/', q='serb'))  # Institution alias.
        self.assertEqual(self.titles('/suggest/', q='fellowships dst'), ['INSPIRE Faculty Fellowship'])
        self.assertEqual(self.titles('/suggest/', q='x'), [])
        self.assertEqual(self.titles('/suggest/', q='!!'), [])

    def test_listing_suggestions_follow_its_filters(self):
        self.assertEqual(self.titles('/grants/', q='fellow', format='json'),
                         ['INSPIRE Faculty Fellowship', 'Ramanujan Fellowship'])  # Active only, as the listing.
        self.assertEqual(self.titles('/grants/', q='fellow', status='closed', format='json'),
                         ['National Post-Doctoral Fellowship'])
        self.assertEqual(self.titles('/institutions/dst/', q='fellow', format='json'), ['INSPIRE Faculty Fellowship'])
        self.assertEqual(self.titles('/institutions/', q='serb', format='json'),
                         ['Anusandhan National Research Foundation (ANRF)'])

    def test_listing_results(self):
        response = self.client.get('/grants/', {'q': 'women sci'})
        self.assertContains(response, '1 grant for')
        self.assertContains(response, 'Women Scientist Scheme')
        self.assertContains(self.client.get('/institutions/', {'q': 'science'}), '1 institution for')


class RequirementsTests(TestCase):
    def test_restrictions_read_as_requirements_and_the_rest_as_open(self):
        from web.templatetags.web import requirements
        scheme = Scheme(career_stages=['postdoc', 'early_career_researcher'], employment_requirement='permanent_position',
                        host_institution_types=['public_university', 'government_lab'], age_max=45,
                        restricted_to=['women', 'indigenous'], work_rule='only', work_countries=['US'],
                        applicant_rule='only', applicant_countries=['IN'])
        self.assertEqual(requirements(scheme), {
            'must': ['Be a postdoc or early-career researcher', 'Be 45 or younger', 'Be a woman, or be Indigenous',
                     'Hold a permanent position at a public university or government lab',
                     'Do the work in the United States'],
            'open': ''})
        self.assertEqual(requirements(Scheme(career_stages=['any'])),
                         {'must': [], 'open': 'career stage and work location'})


class AmountFormatTests(TestCase):
    def test_folds_foreign_amounts_into_K_and_M(self):
        from types import SimpleNamespace

        from web.templatetags.web import amount, format_amount

        for value, cur, text in [(950, 'USD', '$950'), (50000, 'EUR', '€50,000'), (150000, 'USD', '$150K'),
                                 (2500000, 'GBP', '£2.5M'), (120000, 'JPY', 'JPY 120K'), (500000, 'INR', '₹5 lakh')]:
            self.assertEqual(format_amount(value, cur), text)
        s = SimpleNamespace(amount_min=50000, amount_max=200000, currency='USD', amount_period='')
        self.assertEqual(amount(s), '$50,000 – $200K')
        s.amount_min = 500000
        s.amount_max = 2000000
        self.assertEqual(amount(s), '$500K – $2M')
