from copy import deepcopy
from dataclasses import replace
from threading import Barrier, get_ident
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from . import llm, pipeline
from .adapters import Call
from .adapters.anrf import ANRF
from .models import Extraction, FetchedDocument, Job, Organization, PipelineSettings, Scheme


class PublicationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(**ANRF.organization)
        self.call = Call(name='Research grant', slug='anrf-test-2026', documents=['https://example.org/call'],
                         official_url='https://example.org/call')
        self.doc = FetchedDocument.objects.create(url=self.call.documents[0], sha256='first', text='Call text')
        self.settings = PipelineSettings(model='test', openai_api_key='unused', extraction_prompt='test')
        self.fields = {'grant_type': 'research_grant', 'excerpt': 'Original', 'tags': ['biology'], 'categories': [],
                       'application_instructions': '- Upload the [PI certificate](https://example.org/pi.pdf).'}

    def apply(self, fields=None, docs=None, version='v1'):
        return pipeline.apply(self.org, self.call, docs or [self.doc], fields or self.fields, {}, self.settings, version)

    def test_publish_and_idempotency(self):
        self.assertEqual(self.apply(), 'created')
        scheme = Scheme.objects.get()
        self.assertTrue(scheme.live)
        self.assertIsNotNone(scheme.live_revision_id)
        self.assertEqual(list(scheme.tags.names()), ['biology'])
        self.assertEqual(scheme.application_instructions, self.fields['application_instructions'])
        self.assertEqual(self.apply(), 'unchanged')
        self.assertEqual(scheme.revisions.count(), 1)
        self.assertEqual(Extraction.objects.count(), 1)

    def test_editorial_corrections_survive_other_source_changes(self):
        self.apply()
        scheme = Scheme.objects.get()
        scheme.excerpt = 'Editor correction'
        scheme.save_revision().publish()
        self.apply({**self.fields, 'description': 'Updated source'})
        scheme.refresh_from_db()
        self.assertEqual(scheme.excerpt, 'Editor correction')
        self.assertEqual(scheme.description, 'Updated source')

    def test_invalid_call_rolls_back(self):
        with self.assertRaises(ValidationError):
            self.apply({**self.fields, 'age_min': 50, 'age_max': 20})
        self.assertFalse(Scheme.objects.exists())
        self.assertFalse(Extraction.objects.exists())

    def test_invalid_update_keeps_published_revision(self):
        self.apply()
        with self.assertRaises(ValidationError):
            self.apply({**self.fields, 'age_min': 50, 'age_max': 20})
        self.assertIsNone(Scheme.objects.get().age_min)
        self.assertEqual(Extraction.objects.count(), 1)

    def test_new_inputs_with_same_output_are_recorded(self):
        self.apply()
        new = FetchedDocument.objects.create(url=self.doc.url, sha256='second', text='Changed text')
        self.assertEqual(self.apply(docs=[new], version='v2'), 'unchanged')
        self.assertEqual(Extraction.objects.count(), 2)
        self.assertEqual(Extraction.objects.first().prompt_version, 'v2')
        self.assertEqual(list(Extraction.objects.first().documents.all()), [new])
        self.assertEqual(Scheme.objects.get().revisions.count(), 1)

    def test_draft_lock_and_withdrawal_are_respected(self):
        self.apply()
        for field in ['locked', 'has_unpublished_changes', 'live']:
            with self.subTest(field=field):
                Scheme.objects.update(**{field: field != 'live'})
                with self.assertRaises(ValueError):
                    self.apply({**self.fields, 'excerpt': 'New source'})
                Scheme.objects.update(**{field: field == 'live'})
        self.assertEqual(Scheme.objects.get().excerpt, 'Original')

    def test_decimal_conversion_and_base_amount(self):
        self.apply({**self.fields, 'amount_max': 1000.10, 'currency': 'INR', 'amount_period': 'total'})
        self.assertEqual(str(Scheme.objects.get().amount_max_base), '1000.10')

    def test_runner_overlaps_llm_calls_and_isolates_failures(self):
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        adapter.workers = 2
        barrier = Barrier(2, timeout=5)
        caller = get_ident()
        calls = [self.call, replace(self.call, name='Broken call', slug='anrf-broken')]
        data = {**self.fields, 'applicant_rule': 'any', 'work_rule': 'any',
                **{name: {'value': [] if llm.FIELDS[name].get('type') == 'array' else None, 'quote': ''}
                   for name in llm.QUOTED}}

        def extract(*args):
            self.assertNotEqual(get_ident(), caller)
            barrier.wait()  # A serial runner cannot get both requests here.
            if 'Broken call' in args[-1]:
                raise RuntimeError('LLM unavailable')
            return deepcopy(data), {}

        def fetch(url):
            self.assertEqual(get_ident(), caller)
            return self.doc

        original_apply = pipeline.apply

        def apply(*args):
            self.assertEqual(get_ident(), caller)
            return original_apply(*args)

        with (patch.object(adapter, 'calls', return_value=calls),
              patch.object(adapter, 'fetch', side_effect=fetch),
              patch('catalog.models.PipelineSettings.load', return_value=self.settings),
              patch('catalog.llm.extract', side_effect=extract) as request,
              patch('catalog.pipeline.apply', side_effect=apply)):
            job = adapter.run()
            job.refresh_from_db()
            self.assertEqual((job.status, job.found, job.created, job.failed), ('partial', 2, 1, 1))
            self.assertEqual(Scheme.objects.get().slug, self.call.slug)
            # A subsequent run reuses the successful extraction without invoking a worker.
            adapter.job = Job.objects.create(adapter='anrf')
            with patch.object(adapter, 'calls', return_value=[self.call]):
                self.assertEqual(adapter.run().status, 'success')
            self.assertEqual(request.call_count, 2)
            self.settings.adapter_prompts = {'anrf': {'prompt': 'Extra', 'override': False}}
            request.side_effect = lambda *args: (deepcopy(data), {})
            adapter.job = Job.objects.create(adapter='anrf')
            with patch.object(adapter, 'calls', return_value=[self.call]):
                self.assertEqual(adapter.run().status, 'success')
            self.assertEqual(request.call_count, 3)
            self.assertEqual(request.call_args.args[2], 'test\n\nExtra')
            self.settings.adapter_prompts['anrf']['override'] = True
            adapter.job = Job.objects.create(adapter='anrf')
            with patch.object(adapter, 'calls', return_value=[self.call]):
                self.assertEqual(adapter.run().status, 'success')
            self.assertEqual(request.call_count, 4)
            self.assertEqual(request.call_args.args[2], 'Extra')


    def test_source_links_survive_as_absolute_markdown(self):
        from .text import to_text
        source = b'<nav><a href="/menu">Menu</a></nav><ul><li>Upload <a href="../forms/PI form.pdf">PI certificate</a></li></ul>'
        text = to_text(source, 'text/html', 'https://example.org/grants/call')
        self.assertEqual(text, '- Upload [PI certificate](https://example.org/forms/PI%20form.pdf)')

    def test_date_cleanup_preserves_following_instructions(self):
        source = (b'<p>Today on <b>25 November, 2026</b>, events between<br>'
                  b'<b>24 January, 2027</b> and <b>23 February, 2027</b> including both these dates.</p>'
                  b'<p>Upload the invitation. Funding up to <strong>Rs. 60 lakh</strong>.</p>')
        text = ANRF(None).to_text(source, 'text/html', 'https://example.org/call')
        self.assertEqual(text, 'Upload the invitation. Funding up to Rs. 60 lakh.')


class SystemSettingsTests(TestCase):
    def test_adapter_prompt_resolution(self):
        settings = PipelineSettings(extraction_prompt='Default')
        self.assertEqual(settings.prompt_for('anrf'), 'Default')
        settings.adapter_prompts = {'anrf': {'prompt': 'Specific', 'override': False}}
        self.assertEqual(settings.prompt_for('anrf'), 'Default\n\nSpecific')
        self.assertEqual(settings.prompt_for('another'), 'Default')
        settings.adapter_prompts['anrf']['override'] = True
        self.assertEqual(settings.prompt_for('anrf'), 'Specific')
        settings.adapter_prompts['anrf']['prompt'] = ''
        self.assertEqual(settings.prompt_for('anrf'), '')

    def test_settings_form_round_trip(self):
        settings = PipelineSettings.objects.create(
            openai_api_key='saved-secret', adapters=['anrf'],
            adapter_prompts={'anrf': {'prompt': 'Existing', 'override': True}})
        form_class = PipelineSettings.edit_handler.bind_to_model(PipelineSettings).get_form_class()
        form = form_class(instance=settings)
        self.assertTrue(form.initial['anrf_enabled'])
        self.assertEqual(form.initial['anrf_prompt'], 'Existing')
        self.assertTrue(form.initial['anrf_override'])
        self.assertNotIn('saved-secret', str(form['openai_api_key']))
        form = form_class(instance=settings, data={
            'model': 'test', 'extraction_prompt': 'Default', 'anrf_prompt': 'Extra',
        })
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        settings.refresh_from_db()
        self.assertEqual(settings.adapters, [])
        self.assertEqual(settings.openai_api_key, 'saved-secret')
        self.assertEqual(settings.prompt_for('anrf'), 'Default\n\nExtra')

    def test_native_settings_page(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        self.client.force_login(get_user_model().objects.create_superuser('admin', password='test'))
        response = self.client.get(reverse('wagtailsettings:edit', args=['catalog', 'pipelinesettings']), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'System')
        self.assertContains(response, 'LLM')
        self.assertContains(response, 'Adapters')
        self.assertContains(response, 'name="anrf_enabled"')
        self.assertContains(response, 'name="anrf_prompt"')
        self.assertContains(response, 'Override default prompt?')


class ListingTests(TestCase):
    def adapter(self):
        from .adapters.listing import ListingAdapter
        adapter = ListingAdapter(None)
        adapter.base_url = 'https://example.org/'
        adapter.organization = {'slug': 'example'}
        return adapter

    def test_listing_pagination_identity_and_attachments(self):
        from .adapters.listing import Listing
        adapter = self.adapter()
        adapter.listings = (Listing('/calls', 'tr', 'a', 'td', next_page='a.next', pages=3),)
        pages = {
            '/calls': b'<table><tr><td>Research grant</td><td><a href="/call?id=1">Apply</a><a href="/guide.pdf">Guide</a></td></tr><tr><td>Results announced</td><td><a href="/results">Results</a></td></tr></table><a class="next" href="/page2">Next</a>',
            '/page2': b'<table><tr><td>Renamed grant</td><td><a href="/call?id=1">Apply</a></td></tr><tr><td>Other round</td><td><a href="/call?id=2">Apply</a></td></tr></table><a class="next" href="/calls">Next</a>',
        }
        with patch.object(adapter, 'download', side_effect=lambda url: (pages[url.removeprefix(adapter.base_url[:-1])], {}, url)):
            calls = list(adapter.calls())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].documents, ['https://example.org/call?id=1', 'https://example.org/guide.pdf'])
        self.assertNotEqual(calls[0].slug, calls[1].slug)
        self.assertEqual(calls[0].slug, adapter.make_call('Changed title', calls[0].official_url, '').slug)

    def test_attachment_scope_and_www_alias(self):
        adapter = self.adapter()
        call = adapter.make_call('Grant', 'https://example.org/call', '')
        html = b'<nav><a href="/unrelated.pdf">Menu</a></nav><main><a href="https://www.example.org/form.docx">Form</a><a href="https://other.org/file.pdf">Other</a><a href="/guide.pdf">Guide</a><a href="/guide.pdf">Duplicate</a></main>'
        with patch.object(adapter, 'download', return_value=(html, {}, call.official_url)), patch.object(adapter, 'fetch', side_effect=lambda url: url):
            self.assertEqual(adapter.documents(call), [call.official_url, 'https://www.example.org/form.docx', 'https://example.org/guide.pdf'])

    def test_missing_selectors_and_error_pages_fail(self):
        from .adapters.listing import Listing
        adapter = self.adapter()
        adapter.listings = (Listing('/', 'article a'),)
        for html in [b'<p>Changed layout</p>', b'<title>Error | Awards</title><article><a href="/error">Error</a></article>']:
            with patch.object(adapter, 'download', return_value=(html, {}, adapter.base_url)), self.assertRaises(ValueError):
                list(adapter.calls())

    def test_aspnet_form_retains_call_text(self):
        from .text import to_text
        text = to_text(b'<form><input value="secret"><p>Research grant eligibility</p></form>', 'text/html')
        self.assertEqual(text, 'Research grant eligibility')

    def test_document_dates_do_not_override_authoritative_dates(self):
        adapter = self.adapter()
        call = adapter.make_call('Grant', 'https://example.org/call', '')
        self.assertNotIn('ends_at', call.facts)
        self.assertNotIn('dates_from_documents', call.facts)
        call.dates_from_documents = False
        self.assertIsNone(call.facts['ends_at'])

    def test_ministry_resolves_central_documents(self):
        import json
        from .adapters.ministry import MinistryAdapter
        adapter = MinistryAdapter(None)
        adapter.base_url = 'https://example.org/'
        adapter.organization = {'slug': 'ministry'}
        responses = [
            ([{'id': 42, 'title': {'rendered': 'Call for proposals'}, 'acf': {'file': [123]}}], {'X-WP-TotalPages': '1'}),
            ({'acf': {'pdf': {'url': 'https://example.org/call.pdf'}}}, {}),
        ]
        with patch.object(adapter, 'download', side_effect=[(json.dumps(body).encode(), headers, '') for body, headers in responses]):
            call, = adapter.calls()
        self.assertEqual(call.slug, 'ministry-42')
        self.assertEqual(call.documents, ['https://example.org/call.pdf'])


class BrowserFallbackTests(TestCase):
    def response(self, body=b'<main>Research funding</main>', content_type='text/html'):
        from io import BytesIO
        from email.message import Message
        response = BytesIO(body)
        response.headers = Message()
        response.headers['Content-Type'] = content_type
        response.url = 'https://example.org/call'
        return response

    def test_403_uses_shared_browser_once_and_caches(self):
        from urllib.error import HTTPError
        adapter = ANRF(None)
        result = (b'<main>Grant</main>', {'Content-Type': 'text/html'}, 'https://example.org/call')
        with patch('urllib.request.urlopen', side_effect=HTTPError(result[2], 403, 'Forbidden', {}, None)), patch.object(adapter, 'browser_download', return_value=result) as render:
            self.assertEqual(adapter.download(result[2]), result)
            self.assertEqual(adapter.download(result[2]), result)
        render.assert_called_once_with(result[2])

    def test_200_challenge_uses_browser_but_normal_html_does_not(self):
        url = 'https://example.org/call'
        for html, expected in [(b'<title>Just a moment...</title>', 1), (b'<main>Research funding</main>', 0)]:
            adapter = ANRF(None)
            with patch('urllib.request.urlopen', return_value=self.response(html)), patch.object(adapter, 'browser_download', return_value=(b'Grant', {}, url)) as render:
                adapter.download(url)
                self.assertEqual(render.call_count, expected)

    def test_404_does_not_launch_browser(self):
        from urllib.error import HTTPError
        adapter = ANRF(None)
        with patch('urllib.request.urlopen', side_effect=HTTPError('https://example.org', 404, 'Not Found', {}, None)), patch.object(adapter, 'browser_download') as render:
            with self.assertRaises(HTTPError):
                adapter.download('https://example.org')
        render.assert_not_called()

    def test_failed_browser_does_not_save_a_document(self):
        from urllib.error import HTTPError
        from .adapters.browser import SourceBlocked
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        with patch('urllib.request.urlopen', side_effect=HTTPError('https://example.org', 403, 'Forbidden', {}, None)), patch.object(adapter, 'browser_download', side_effect=SourceBlocked('Challenge persisted')):
            with self.assertRaises(SourceBlocked):
                adapter.fetch('https://example.org')
        self.assertFalse(FetchedDocument.objects.exists())
        self.assertFalse(adapter._responses)

    def test_challenge_detection_does_not_reject_an_article_about_cloudflare(self):
        from .adapters.browser import challenged
        self.assertFalse(challenged(b'<title>Research grant</title><p>Cloudflare supports this project.</p>', {'Content-Type': 'text/html'}))
        self.assertTrue(challenged(b'', {'cf-mitigated': 'challenge'}))
        self.assertTrue(challenged(b'<form id="challenge-form"></form>', {'Content-Type': 'text/html'}))

    def test_blocked_host_is_not_retried_in_same_adapter_run(self):
        from .adapters.browser import SourceBlocked
        adapter = ANRF(None)
        with patch('catalog.adapters.browser.fetch', side_effect=SourceBlocked('Challenge persisted')) as render:
            for url in ['https://example.org/one', 'https://example.org/two']:
                with self.assertRaises(SourceBlocked):
                    adapter.browser_download(url)
            self.assertEqual(render.call_count, 1)
            with self.assertRaises(SourceBlocked):
                adapter.browser_download('https://another.org/call')
            self.assertEqual(render.call_count, 2)
