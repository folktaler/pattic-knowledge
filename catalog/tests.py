from copy import deepcopy
from dataclasses import replace
from threading import Barrier, get_ident
from unittest.mock import Mock, patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from . import llm, pipeline
from .adapters import Call
from .adapters.anrf import ANRF
from .models import Extraction, FetchedDocument, Job, Organization, PipelineSettings, Scheme


class TextCleanupTests(SimpleTestCase):
    def test_elementor_content_hidden_on_every_device_is_not_evidence(self):
        from .text import html_to_text
        body = '''<main>Current deadline: 5 November 2026
            <div class="elementor-hidden-desktop elementor-hidden-tablet elementor-hidden-mobile">
              Application opens 20 September 2025
              <div class="elementor-hidden-desktop elementor-hidden-tablet elementor-hidden-mobile">Old terms</div>
            </div>
            <div class="elementor-hidden-mobile">Desktop eligibility</div>
            <div class="elementor-hidden-desktop elementor-hidden-tablet">Mobile eligibility</div>
            </main>'''
        text = html_to_text(body, content='main')
        self.assertIn('5 November 2026', text)
        self.assertNotIn('2025', text)
        self.assertNotIn('Old terms', text)
        self.assertIn('Desktop eligibility', text)
        self.assertIn('Mobile eligibility', text)

    def test_ms_handbook_keeps_shared_policies_and_discovered_programmes(self):
        from .adapters.international import NationalMSAdapter
        pages = ['Policies and Procedures:\nNational Multiple Sclerosis Society',
                 'INTRODUCTION\nInternational eligibility', 'RESEARCH GRANTS\nGrant terms',
                 'REQUESTS FOR APPLICATIONS (RFA)\nTargeted call terms',
                 'POSTDOCTORAL RESEARCH FELLOWSHIPS\nUnrelated stipend']
        source = '\n'.join(f'--- Page {i} ---\n{page}\n' for i, page in enumerate(pages, 1))
        with patch('catalog.adapters.base.Adapter.to_text', return_value=source):
            result = NationalMSAdapter(None).to_text(b'', 'application/pdf')
        self.assertIn('International eligibility', result)
        self.assertIn('Grant terms', result)
        self.assertIn('Targeted call terms', result)
        self.assertNotIn('Unrelated stipend', result)
        changed = source.replace('RESEARCH GRANTS\n', 'NEW PROGRAMME\n')
        with patch('catalog.adapters.base.Adapter.to_text', return_value=changed):
            self.assertEqual(NationalMSAdapter(None).to_text(b'', 'application/pdf'), changed)

    def test_cookie_consent_overlays_are_not_funding_evidence(self):
        from .text import html_to_text
        body = ('<body><div id="CybotCookiebotDialog">Marketing trackers expire after 180 days</div>'
                '<div id="onetrust-consent-sdk"><div id="onetrust-banner-sdk">Consent settings</div></div>'
                '<main>Research grants provide £5,000 for six months.</main></body>')
        text = html_to_text(body, 'https://example.org/grant', content='body')
        self.assertIn('Research grants provide £5,000 for six months.', text)
        self.assertNotIn('trackers', text)
        self.assertNotIn('Consent', text)

    def test_prose_and_markdown_structure(self):
        from .text import clean_text
        self.assertEqual(clean_text('\ufeffApply   for\u200b funding\u00ad.  \r\n  \r\n\r\nNext\rline'),
                         'Apply for funding.\n\nNext\nline')
        source = '- Parent\n  - Child   text\n\n    code    value\n\n```\na   b\n\n\nc\n```'
        self.assertEqual(clean_text(source), source.replace('Child   text', 'Child text'))

    def test_clean_title(self):
        from .text import clean_title
        for title, expected in [
            ('BIRAC Announces 24th Call for Proposals under the Biotechnology Ignition Grant BIG Scheme - Last Date is '
             'extended till 10th June 2024 05:30 PM...', '24th Call for Proposals under the Biotechnology Ignition Grant BIG Scheme'),
            ('BIRAC Announces Call for under Proposal Early Translational Accelerator...',
             'Call for Proposals under Early Translational Accelerator'),
            ('BIRAC Announces Call for Proposals under SBIRI 15th October â€“ 30th November, 2018...',
             'Call for Proposals under SBIRI (Oct–Nov 2018)'),
            ('BIRAC announces fourth Call of SPARSH on Ageing and Health 15th Aug - 30th Sept, 2016...',
             'Fourth Call of SPARSH on Ageing and Health (Aug–Sep 2016)'),
            ('NBM invites proposal for Follow-on Funding for projects Biotherapeutics| Call Starts 17 April 2023 till 17 May 2023...',
             'Follow-on Funding for projects Biotherapeutics'),
            ('Call for Investigator-Initiated Research Proposals for First in World Challenge Grants (2026) Last Date: '
             'November 30, 2026, 17:30 hrs', 'Call for Investigator-Initiated Research Proposals for First in World Challenge Grants (2026)'),
            ('EXTENSION OF LAST DATE FOR CALL FOR RESEARCH PROPOSALS FOR THE YEAR 2026-27', 'CALL FOR RESEARCH PROPOSALS FOR THE YEAR 2026-27'),
            ('Notification: Post-Doctoral Fellowship (PDF) 2026-27', 'Post-Doctoral Fellowship (PDF) 2026-27'),
            # Rules that would leave too little are skipped; plain names are untouched.
            ('BIRAC invites Proposals in the area of GUAR-GUM...', 'BIRAC invites Proposals in the area of GUAR-GUM'),
            ('Mental Health Award: Transforming early intervention for anxiety, depression and psychosis in young people',
             'Mental Health Award: Transforming early intervention for anxiety, depression and psychosis in young people'),
            ('Scheme for Transformational and Advanced Research in Sciences (STARS)', 'Scheme for Transformational and Advanced Research in Sciences (STARS)'),
        ]:
            self.assertEqual(clean_title(title), expected)

    def test_content_selection_and_links(self):
        from .adapters.listing import ListingAdapter
        adapter = ListingAdapter(None)
        source = b'<aside>Sidebar</aside><main><article><p>Apply   now</p><a href="/form">Form</a></article></main>'
        text = adapter.to_text(source, 'text/html', 'https://example.org/call')
        self.assertNotIn('Sidebar', text)
        self.assertEqual(text.count('Apply now'), 1)
        self.assertIn('[Form](https://example.org/form)', text)
        self.assertEqual(adapter.to_text(b'<p>Fallback content</p>', 'text/html'), 'Fallback content')

    def test_structured_data_is_unchanged(self):
        from .text import to_text
        for content_type in ('application/json', 'application/javascript', 'application/xml'):
            body = b'{"value": "a   b"}'
            self.assertEqual(to_text(body, content_type), body.decode())

    def test_duplicate_documents_retain_all_urls(self):
        from .text import document_context
        docs = [FetchedDocument(url=url, text='Grant rules') for url in
                ('https://example.org/a', 'https://example.org/b')]
        text = document_context(docs)
        self.assertEqual(text.count('Grant rules'), 1)
        for doc in docs:
            self.assertIn(doc.url, text)

    def test_pdf_columns_use_reading_order(self):
        from types import SimpleNamespace
        from .text import document_text
        layout = '\n'.join(f'Item {i}    Amount {i}' for i in range(6)) + '\n\n\n'
        raw = '\n'.join(f'Item {i} Amount {i}' for i in range(6)) + '\n\n\n'
        with patch('catalog.text.subprocess.run', side_effect=[
                SimpleNamespace(stdout=b'Pages: 1'), SimpleNamespace(stdout=layout.encode()),
                SimpleNamespace(stdout=raw.encode())]):
            text = document_text(b'%PDF-mocked', '.pdf')
        self.assertEqual(text, '--- Page 1 ---\n' + raw.strip())

    def test_repeated_pdf_lines_and_padding(self):
        from .text import clean_text, strip_repeated
        pages = [f'Institution letterhead\nBody {i}\nPage {i} of 4' for i in range(4)]
        self.assertEqual(strip_repeated(pages), [f'Body {i}' for i in range(4)])
        self.assertEqual(strip_repeated(pages[:2]), pages[:2])
        self.assertEqual(clean_text('  Item      Amount', layout=True), '  Item  Amount')

    def test_context_budget(self):
        from .text import within_budget
        docs = [FetchedDocument(url=f'https://example.org/{n}', text='x' * n) for n in (100, 300, 200, 100)]
        with patch('catalog.text.MAX_CONTEXT', 450):
            kept, dropped = within_budget(docs)
            self.assertEqual(([d.url for d in kept], [d.url for d in dropped]),
                             (['https://example.org/100', 'https://example.org/200', 'https://example.org/100'],
                              ['https://example.org/300']))
        with patch('catalog.text.MAX_CONTEXT', 50), self.assertRaises(ValueError):
            within_budget(docs)

    def test_parser_changes_do_not_invalidate_identical_extraction_inputs(self):
        old = llm.prompt_version('prompt', {})
        with patch('catalog.text.VERSION', 'next-version'):
            self.assertEqual(old, llm.prompt_version('prompt', {}))

    def test_source_budget_can_retain_a_complete_long_rfp(self):
        from .text import within_budget
        page = FetchedDocument(url='https://example.org/call', text='p' * 6000)
        rfp = FetchedDocument(url='https://example.org/call-rfp.pdf', text='r' * 73000)
        self.assertEqual(within_budget([page, rfp])[1], [rfp])
        self.assertEqual(within_budget([page, rfp], limit=100000), ([page, rfp], []))
        with self.assertRaises(ValueError):
            within_budget([page, rfp], limit=1000000)

    def test_budget_keeps_rfa_before_forms_and_general_faq(self):
        from .text import within_budget
        page = FetchedDocument(url='https://example.org/call', text='p' * 60)
        faq = FetchedDocument(url='https://example.org/grants-faq.pdf', text='f' * 200)
        form = FetchedDocument(url='https://example.org/template.docx', text='t' * 40)
        rfa = FetchedDocument(url='https://example.org/program-rfa-2027.pdf', text='r' * 330)
        duplicate = FetchedDocument(url='https://example.org/program-rfa-2026.pdf', text=rfa.text)
        with patch('catalog.text.MAX_CONTEXT', 450):
            kept, dropped = within_budget([page, faq, form, rfa, duplicate])
        self.assertEqual(kept, [page, form, rfa, duplicate])
        self.assertEqual(dropped, [faq])
        rfa.url = 'https://example.org/EIPOD-Guide-For-Applicants-2026.pdf'
        with patch('catalog.text.MAX_CONTEXT', 450):
            self.assertIn(rfa, within_budget([page, faq, form, rfa])[0])
        rfa.url = 'https://example.org/2027%20RFA%20Overview.pdf'
        with patch('catalog.text.MAX_CONTEXT', 450):
            self.assertIn(rfa, within_budget([page, faq, form, rfa])[0])
        rfa.url = 'https://example.org/JF-NichibunkenFW_Instructions.pdf'
        with patch('catalog.text.MAX_CONTEXT', 450):
            self.assertIn(rfa, within_budget([page, faq, form, rfa])[0])


class PublicationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(**ANRF.organization)
        self.call = Call(name='Research grant', slug='anrf-test-2026', documents=['https://example.org/call'],
                         official_url='https://example.org/call')
        self.doc = FetchedDocument.objects.create(url=self.call.documents[0], sha256='first', text='Call text')
        self.settings = PipelineSettings(model='test', llm_secret='unused', extraction_prompt='test')
        self.fields = {'grant_type': 'research_grant', 'excerpt': 'Original', 'categories': [],
                       'application_instructions': '- Upload the [PI certificate](https://example.org/pi.pdf).'}

    def apply(self, fields=None, docs=None, version='v1'):
        return pipeline.apply(self.org, self.call, docs or [self.doc], fields or self.fields, {}, self.settings, version)

    def test_explicitly_retired_call_is_withheld_before_extraction(self):
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        with patch.object(adapter, 'documents', return_value=[self.doc]):
            for text in ('This scheme is discontinued.', 'This Honor Has Been Retired',
                         'This programme has been discontinued.', 'This program has been discontinued.'):
                self.doc.text = text
                with self.subTest(text=text), self.assertRaises(pipeline.WithdrawnCall):
                    pipeline.prepare(adapter, self.call, 'v1')
            self.doc.text = 'Applications are closed for this round. Retired researchers may apply next year.'
            self.assertEqual(pipeline.prepare(adapter, self.call, 'v1'), ([self.doc], None))

    def test_locked_scheme_is_rejected_before_fetching(self):
        self.apply()
        Scheme.objects.update(locked=True)
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        with patch.object(adapter, 'documents') as fetch:
            with self.assertRaisesMessage(ValueError, 'locked'):
                pipeline.prepare(adapter, self.call, 'v1')
        fetch.assert_not_called()

    def test_publish_and_idempotency(self):
        self.assertEqual(self.apply(), 'created')
        scheme = Scheme.objects.get()
        self.assertTrue(scheme.live)
        self.assertIsNotNone(scheme.live_revision_id)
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

    def test_decimal_conversion(self):
        self.apply({**self.fields, 'amount_max': 1000.10, 'currency': 'INR', 'amount_period': 'total'})
        self.assertEqual(str(Scheme.objects.get().amount_max), '1000.10')

    def test_runner_overlaps_llm_calls_and_isolates_failures(self):
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        self.settings.llm_concurrency = 2
        barrier = Barrier(2, timeout=5)
        caller = get_ident()
        calls = [self.call, replace(self.call, name='Broken call', slug='anrf-broken')]
        data = {**self.fields, 'applicant_rule': 'any', 'applicant_countries': [], 'work_rule': 'any', 'work_countries': [],
                **{name: {'value': [] if llm.FIELDS[name].get('type') == 'array' else None, 'quote': ''}
                   for name in llm.QUOTED}}

        def extract(*args, **kwargs):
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

        from django.db import connections
        close_connections = connections.close_all

        def close_worker_connections():
            self.assertNotEqual(get_ident(), caller)
            close_connections()

        with (patch.object(adapter, 'calls', return_value=calls),
              patch.object(adapter, 'fetch', side_effect=fetch),
              patch('catalog.models.PipelineSettings.load', return_value=self.settings),
              patch('catalog.llm.extract', side_effect=extract) as request,
              patch('catalog.pipeline.apply', side_effect=apply),
              patch('catalog.adapters.base.connections.close_all', side_effect=close_worker_connections) as close):
            job = adapter.run()
            self.assertEqual(close.call_count, 2)
            job.refresh_from_db()
            self.assertEqual((job.status, job.found, job.created, job.failed), ('partial', 2, 1, 1))
            self.assertEqual(Scheme.objects.get().slug, self.call.slug)
            # A subsequent run reuses the successful extraction without invoking a worker.
            adapter.job = Job.objects.create(adapter='anrf')
            with patch.object(adapter, 'calls', return_value=[self.call]):
                self.assertEqual(adapter.run().status, 'success')
            self.assertEqual(request.call_count, 2)
            # LLM-only maintenance bypasses an otherwise reusable extraction.
            request.side_effect = lambda *args, **kwargs: (deepcopy(data), {})
            adapter.job = Job.objects.create(adapter='anrf', llm_only=True)
            with patch.object(adapter, 'calls', return_value=[self.call]):
                self.assertEqual(adapter.run().status, 'success')
            self.assertEqual(request.call_count, 3)
            self.settings.adapter_prompts = {'anrf': {'prompt': 'Extra', 'override': False}}
            request.side_effect = lambda *args, **kwargs: (deepcopy(data), {})
            adapter.job = Job.objects.create(adapter='anrf')
            with patch.object(adapter, 'calls', return_value=[self.call]):
                self.assertEqual(adapter.run().status, 'success')
            self.assertEqual(request.call_count, 4)
            self.assertEqual(request.call_args.args[3], 'test\n\nExtra')
            self.settings.adapter_prompts['anrf']['override'] = True
            adapter.job = Job.objects.create(adapter='anrf')
            with patch.object(adapter, 'calls', return_value=[self.call]):
                self.assertEqual(adapter.run().status, 'success')
            self.assertEqual(request.call_count, 5)
            self.assertEqual(request.call_args.args[3], 'Extra')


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
            llm_secret='saved-secret', adapters=['anrf'],
            adapter_prompts={'anrf': {'prompt': 'Existing', 'override': True}})
        form_class = PipelineSettings.edit_handler.bind_to_model(PipelineSettings).get_form_class()
        form = form_class(instance=settings)
        self.assertNotIn('anrf_enabled', form.fields)
        self.assertNotIn('saved-secret', str(form['llm_secret']))
        form = form_class(instance=settings, data={
            'llm_provider': 'gemini', 'model': 'gemini-3.8-flash', 'llm_concurrency': 8,
            'extraction_prompt': 'Default', 'anrf_prompt': 'Extra', 'navigation-count': 0,
        })
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        settings.refresh_from_db()
        self.assertEqual((settings.llm_provider, settings.llm_concurrency), ('gemini', 8))
        self.assertEqual(settings.adapters, ['anrf'])
        self.assertEqual(settings.prompt_for('anrf'), 'Existing')
        from .settings_views import adapter_panels
        form_class = adapter_panels.get_form_class()
        form = form_class(instance=settings)
        self.assertTrue(form.initial['anrf_enabled'])
        self.assertEqual(form.initial['anrf_prompt'], 'Existing')
        self.assertTrue(form.initial['anrf_override'])
        form = form_class(instance=settings, data={'anrf_prompt': 'Extra'})
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        settings.refresh_from_db()
        self.assertEqual(settings.adapters, [])
        self.assertEqual((settings.llm_provider, settings.llm_concurrency), ('gemini', 8))
        self.assertEqual(settings.llm_secret, 'saved-secret')
        self.assertEqual(settings.prompt_for('anrf'), 'Default\n\nExtra')

    def test_native_settings_page(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        self.client.force_login(get_user_model().objects.create_superuser('admin', password='test'))
        response = self.client.get(reverse('wagtailsettings:edit', args=['catalog', 'pipelinesettings']), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Portal')
        self.assertContains(response, 'LLM')
        self.assertNotContains(response, 'name="anrf_enabled"')
        response = self.client.get(reverse('catalog_adapter_settings'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Adapters')
        self.assertContains(response, 'name="anrf_enabled"')
        self.assertContains(response, 'name="anrf_prompt"')
        self.assertContains(response, 'Override default prompt?')


class ListingTests(TestCase):
    def test_mext_keeps_external_research_guidelines_not_blank_forms(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['mext'](None)
        call = next(adapter.calls())
        guideline = 'https://www.studyinjapan.go.jp/en/2027_Research_Guidelines_E.pdf'
        body = f'''<body><a href="{guideline}">APPLICATION GUIDELINES - RESEARCH STUDENTS</a>
            <a href="/Education/Preliminary_Application_Form_2027.docx">Application Form</a>
            <a href="/Education/2027%20APPLICATION%20FORM.pdf">Application Form</a>
            <a href="/Education/2027%20CERTIFICATE%20OF%20HEALTH.pdf">Certificate of Health</a></body>'''.encode()
        with patch.object(adapter, 'download', return_value=(body, {'Content-Type': 'text/html'}, call.official_url)), \
                patch.object(adapter, 'fetch', side_effect=lambda url: url):
            self.assertEqual(adapter.documents(call), [call.official_url, guideline])

    def test_serendipity_uses_card_headings_and_filters_nonresearch_grants(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['serendipity'](None)
        overview = b'''<a href="/grant_type/2026/">2026</a>
            <a href="/grant_type/2028/">2028</a>
            <a href="https://other.example/grant_type/2099/">Other archive</a>'''
        body = b'''<main>
            <div class="gl-right"><h2>Food Matters Grant 2028</h2>
              <a href="/grant/food-matters-grant-2028"><img src="arrow.png"></a></div>
            <div class="gl-right"><h2>Independent Music Production Grant</h2>
              <a href="/grant/music"><img src="arrow.png"></a></div>
            </main>'''
        archive = adapter.base_url + '/grant_type/2028/'
        with patch.object(adapter, 'download', side_effect=[
                (overview, {}, adapter.base_url + '/grants/'), (body, {}, archive)]) as download:
            calls = list(adapter.calls())
        self.assertEqual(download.call_args.args[0], archive)
        self.assertEqual(adapter.listings[0].url, '/grants/')
        self.assertEqual([(c.name, c.official_url) for c in calls], [
            ('Food Matters Grant 2028', 'https://serendipityarts.org/grant/food-matters-grant-2028')])

    def test_serendipity_missing_archive_or_research_cards_is_an_error(self):
        from .adapters import ADAPTERS
        from .health import SourceError
        adapter = ADAPTERS['serendipity'](None)
        with patch.object(adapter, 'download', return_value=(b'<main>Login</main>', {}, adapter.base_url)):
            with self.assertRaises(SourceError):
                list(adapter.calls())
        with patch.object(adapter, 'download', side_effect=[
                (b'<a href="/grant_type/2028/">2028</a>', {}, adapter.base_url),
                (b'<main><div class="gl-right"><a href="/grant/music">Music</a></div></main>', {}, adapter.base_url)]):
            with self.assertRaises(SourceError):
                list(adapter.calls())

    def test_gates_timeline_excludes_us_only_round_without_losing_other_pages(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['gatescambridge'](None)
        body = b'''<main><article>
            <section id="us-citizens-resident-in-the-usa">US deadline: October 14</section>
            <section id="all-other-eligible-applicants">International deadline: January 7</section>
            </article></main>'''
        text = adapter.to_text(body, 'text/html', 'https://www.gatescambridge.org/apply/timeline/')
        self.assertIn('International deadline: January 7', text)
        self.assertNotIn('October 14', text)
        text = adapter.to_text(b'<main>PhD scholarship eligibility</main>', 'text/html',
                               'https://www.gatescambridge.org/apply/eligibility/')
        self.assertIn('PhD scholarship eligibility', text)

    def test_daksh_extracts_current_cohort_without_historical_sections(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['daksh'](None)
        body = b'''<body>
            <section class="elementor-top-section"><h2>Inaugural Cohort</h2>
              <div class="elementor-widget">Old terms</div></section>
            <section class="elementor-top-section">
              <div class="elementor-widget"><h2>About the Third Cohort</h2>Current terms</div>
              <div class="c-popup"><div class="elementor-widget">Obsolete eligibility</div></div>
              <div class="c-popup" id="faqpopup"><div class="elementor-widget">Current FAQ</div></div>
            </section>
            </body>'''
        text = adapter.to_text(body, 'text/html', adapter.base_url)
        self.assertIn('Current terms', text)
        self.assertNotIn('Old terms', text)
        self.assertNotIn('Obsolete eligibility', text)
        self.assertIn('Current FAQ', text)

    def test_pmml_discovers_full_notices_without_results_or_duplicate_advert(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['pmml'](None)
        body = b'''<main>
            <a href="https://admin.pmml.gov.in/uploads/cms/fellowships/advert.pdf">Advertisement 2026 (English)</a>
            <a href="https://admin.pmml.gov.in/uploads/cms/fellowships/programme.pdf">PMML Fellowship Programme</a>
            <a href="https://admin.pmml.gov.in/uploads/cms/fellowships/programme.pdf">Download PDF</a>
            <a href="https://admin.pmml.gov.in/uploads/cms/fellowships/atal.pdf">Atal Bihari Vajpayee Fellowship</a>
            <a href="https://admin.pmml.gov.in/uploads/cms/fellowships/residence.pdf">Scholar in Residence Programme</a>
            <a href="https://admin.pmml.gov.in/uploads/cms/fellowships/results.pdf">Fellowship Result 2026</a>
            <a href="https://admin.pmml.gov.in/uploads/cms/fellowships/tagore.pdf">Guidelines-Tagore National Fellowship</a>
            </main>'''
        with patch.object(adapter, 'download', return_value=(body, {}, adapter.base_url)):
            calls = list(adapter.calls())
        self.assertEqual([c.official_url.rsplit('/', 1)[-1] for c in calls],
                         ['programme.pdf', 'atal.pdf', 'residence.pdf'])
        self.assertEqual(len({c.slug for c in calls}), 3)

    def test_culture_discovers_application_notices_not_payment_lists(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['culture'](None)
        body = b'''<a href="/notice/fellowships-2027/">Advertisement for Senior/Junior Fellowships 2027</a>
            <a href="/notice/fellowships-2027/">Advertisement for Senior/Junior Fellowships 2027</a>
            <a href="/notice/results/">Selected Senior/Junior Fellowships</a>
            <a href="/uploads/Fellowship-2022-23.pdf">Fellowship payments</a>
            <a href="/notice/artists/">Advertisement for Young Artists</a>'''
        with patch.object(adapter, 'download', return_value=(body, {}, 'https://ccrtindia.gov.in/')):
            calls = list(adapter.calls())
        self.assertEqual(len(calls), 2)  # Tagore programme and one CCRT application notice.
        call = calls[1]
        self.assertEqual(call.official_url, 'https://ccrtindia.gov.in/notice/fellowships-2027/')
        notice = b'''<nav><a href="/annual-report.pdf">Annual report</a></nav>
            <section class="inner-pages"><a href="/instructions.pdf">Instructions</a></section>'''
        with patch.object(adapter, 'download', return_value=(notice, {'Content-Type': 'text/html'}, call.official_url)), \
                patch.object(adapter, 'fetch', side_effect=lambda url: url):
            self.assertEqual(adapter.documents(call), [call.official_url, 'https://ccrtindia.gov.in/instructions.pdf'])

    def test_nantes_repairs_same_origin_attachment_links(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['ieanantes'](None)
        broken = '/index%2ephp/https%3A//www.iea-nantes.fr/files/call%20details.pdf'
        foreign = '/index.php/https://untrusted.example/guide.pdf'
        body = f'<main><a href="{broken}">Call</a><a href="{foreign}">Other</a><a href="/normal">Normal</a></main>'.encode()
        with patch.object(adapter, 'download', return_value=(body, {}, adapter.base_url)):
            soup, _ = adapter.page('/call')
        self.assertEqual([a['href'] for a in soup.select('a')],
                         ['https://www.iea-nantes.fr/files/call%20details.pdf', foreign, '/normal'])

    def test_michael_j_fox_feed_decoding_filtering_and_deduplication(self):
        import json
        from .adapters.international import MichaelJFoxAdapter
        from .adapters.listing import Programme
        adapter = MichaelJFoxAdapter(None)
        adapter.base_url = 'https://example.org'
        adapter.organization = {'slug': 'mjff'}
        adapter.programmes = (Programme('Safra Fellowship', '/safra'),)
        markup = '<div class="list-lists">'
        for name, path in [('Safra Fellowship', '/safra'), ('Other grant', '/grant'), ('Duplicate grant', '/grant'), ('Bridge Funding for Disrupted US Research', '/bridge')]:
            markup += f'<div class="wideCards-item"><div class="wideCard-section_main"><b class="txt_bold">{name}</b></div><div class="wideCard-subsection_cta"><a href="{path}">Apply</a></div></div>'
        markup += '</div>'
        for encoded in (markup, json.dumps(markup)[1:-1].replace('<', r'\u003C')):
            with patch.object(adapter, 'download', return_value=(json.dumps({'markup': encoded}).encode(), {}, adapter.base_url)):
                calls = list(adapter.calls())
                self.assertEqual([c.official_url for c in calls], ['https://example.org/safra', 'https://example.org/grant'])
        with patch.object(adapter, 'download', return_value=(b'{"markup":"<p>Changed feed</p>"}', {}, adapter.base_url)), self.assertRaises(ValueError):
            list(adapter.calls())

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

    def test_heading_replaces_truncated_listing_title(self):
        import urllib.error
        from .adapters.listing import Listing
        adapter = self.adapter()
        adapter.listings = (Listing('/calls', 'a.call', heading='h4.heading'),)
        pages = {
            '/calls': b'<a class="call" href="/call?id=1">BIRAC Announces Call for Proposals under BioE3 Poli...</a>'
                      b'<a class="call" href="/call?id=2">Grant without heading</a><a class="call" href="/call?id=3">Gone grant</a>',
            '/call?id=1': b'<h4 class="heading">BIRAC Announces Call for Proposals under BioE3 Policy Last Date : 10th May, 2025</h4>',
            '/call?id=2': b'<p>No heading</p>',
        }

        def download(url):
            path = url.removeprefix(adapter.base_url[:-1])
            if path not in pages:
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
            return pages[path], {}, url
        with patch.object(adapter, 'download', side_effect=download):
            names = [call.name for call in adapter.calls()]
        self.assertEqual(names, ['Call for Proposals under BioE3 Policy', 'Grant without heading', 'Gone grant'])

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

    def test_ministry_schemes_use_cms_json_text(self):
        import json
        from .adapters.ministry import MinistryAdapter
        adapter = MinistryAdapter(None)
        adapter.base_url = 'https://example.org/'
        adapter.organization = {'slug': 'ministry'}
        adapter.schemes = ('fellowship',)
        scheme = [{'title': {'rendered': 'Short'}, 'acf': {'long_title': 'Women Fellowship', 'scheme_image': {'mime_type': 'image/jpeg', 'alt': 'x'},
                                                         'components': [{'description': '<p>Eligibility: <b>women</b></p>'}], 'link': 'https://example.org/x'}}]
        with patch.object(adapter, 'download', side_effect=[(json.dumps(scheme).encode(), {}, ''), (b'[]', {'X-WP-TotalPages': '1'}, '')]):
            call, = adapter.calls()
        self.assertEqual((call.name, call.official_url), ('Women Fellowship', 'https://example.org/fellowship'))
        self.assertEqual(adapter.to_text(json.dumps(scheme).encode(), 'application/json', call.documents[-1]), 'Women Fellowship\n\nEligibility: women')
        with patch.object(adapter, 'fetch', side_effect=lambda url: url):
            self.assertEqual(adapter.documents(call), [call.documents[-1]])

    def test_ministry_initiative_resolves_guidelines_instead_of_webinar_shell(self):
        import json
        from .adapters.ministry import MinistryAdapter
        adapter = MinistryAdapter(None)
        adapter.base_url = 'https://example.org/'
        adapter.organization = {'slug': 'ministry'}
        title = 'Online Webinar on the Upcoming Call for Proposals'
        pdf = 'https://example.org/guidelines.pdf'
        feed = [{'id': 42411, 'title': {'rendered': title}, 'acf': {
            'internal_link': 'offerings/initiative/details/webinar-encoded', 'file': None}}]
        responses = [feed, [{'id': 42296, 'title': {'rendered': title}}],
                     {'posts': {'acf_data': {'detailed_documents': [
                         {'choose_from_below': 'Link', 'file': [999]},
                         {'choose_from_below': 'Document', 'file': [42297, 42297]},
                     ]}}},
                     {'acf': {'title': 'Guidelines for Centre for Policy Research', 'pdf': {'url': pdf}}}]
        with patch.object(adapter, 'download', side_effect=[(json.dumps(body).encode(), {}, '') for body in responses]) as download:
            call, = adapter.calls()
        self.assertEqual(call.slug, 'ministry-42411')
        self.assertEqual(call.name, 'Guidelines for Centre for Policy Research')
        self.assertEqual(call.official_url, pdf)
        self.assertEqual(call.documents, [pdf])
        self.assertEqual(download.call_count, 4)
        self.assertIn('/post-page/post?id=42296', download.call_args_list[2].args[0])
        self.assertIn('/central_documents/42297', download.call_args_list[3].args[0])
        for matches in ([], [{'id': n, 'title': {'rendered': title}} for n in (1, 2)]):
            with patch.object(adapter, 'download', side_effect=[(json.dumps(body).encode(), {}, '') for body in (feed, matches)]):
                with self.assertRaisesRegex(ValueError, 'not uniquely found'):
                    list(adapter.calls())

    def test_india_alliance_calls_and_text_come_from_api_tabs(self):
        import json
        from .adapters import ADAPTERS
        adapter = ADAPTERS['indiaalliance'](None)
        data = {'extras': {'Data': [
            {'Title': 'Competitions at a Glance', 'All_Content_Information': [{'Content_Title': None, 'Content_Body': 'Intro'}]},
            {'Title': 'Research Fellowships', 'All_Content_Information': [{'Content_Title': 'Early Career & Basic', 'Content_Body': '<p>ECF rules</p>'}]},
            {'Title': 'Research Management Programme', 'All_Content_Information': [{'Content_Title': '', 'Content_Body': '<p>RM rules</p>'}]},
        ]}}
        adapter._phase3 = json.dumps(data).encode(), {}
        calls = list(adapter.calls())
        self.assertEqual([c.name for c in calls], ['India Alliance Early Career & Basic', 'India Alliance Research Management Programme'])
        self.assertEqual(calls[0].official_url, 'https://www.indiaalliance.org/phase-iii/competitions')
        body, headers, url = adapter.download(calls[0].documents[0])
        self.assertEqual(adapter.to_text(body, 'application/json', url), 'ECF rules')

    def test_csir_resolves_rotating_content_ids_by_menu(self):
        from .adapters import ADAPTERS
        from .adapters.listing import Programme
        adapter = ADAPTERS['csir'](None)
        adapter.programmes = (Programme('Research Associateship', '56'),)
        html = b'<div class="main-nav"><a href="/Home/Index/1/Default/3374/56">RA</a></div><p><a href="/Home/Index/1/Default/9/56">Notice</a></p>'
        with patch.object(adapter, 'download', return_value=(html, {}, 'https://csirhrdg.res.in/Home/Index/1')):
            call, = adapter.calls()
        self.assertEqual((call.slug, call.official_url), ('csir-menu-56', 'https://csirhrdg.res.in/Home/Index/1/Default/3374/56'))
        adapter.programmes = (Programme('Missing', '99'),)
        with patch.object(adapter, 'download', return_value=(html, {}, 'https://csirhrdg.res.in/Home/Index/1')), self.assertRaises(ValueError):
            list(adapter.calls())


    def test_india_health_fund_pairs_headings_with_the_following_link(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['indiahealthfund'](None)

        def card(title, href=''):
            link = f'<a href="{href}">Know More</a>' if href else ''
            return f'<div class="elementor-widget-heading"><h3>{title}</h3></div><div class="elementor-widget-button">{link}</div>'
        body = ('<main>' + card('Nexa Lighthouse RFP', '/rfp.pdf') + card('Primary Care (CLOSED)', '/primary-care/')
                + card('No link yet') + card('Same RFP again', '/rfp.pdf') + card('Results of the 2025 RFP', '/results/')
                + card('TB innovations', '/tb/') + '</main>').encode()
        with patch.object(adapter, 'download', return_value=(body, {}, 'https://www.indiahealthfund.org/request-for-proposals/')):
            calls = [(call.name, call.official_url) for call in adapter.calls()]
        self.assertEqual(calls, [('Nexa Lighthouse RFP', 'https://www.indiahealthfund.org/rfp.pdf'),
                                 ('TB innovations', 'https://www.indiahealthfund.org/tb/')])

    def test_india_health_fund_keeps_nexa_eligibility_appendix(self):
        from .adapters import ADAPTERS
        from .adapters.listing import ListingAdapter
        adapter = ADAPTERS['indiahealthfund'](None)
        text = ('--- Page 1 ---\nDeadline: November 17, 2026\n'
                '--- Page 5 ---\nTable of Contents\nAppendix B: Eligible countries\n'
                '--- Page 21 ---\nNexa: Funding Opportunity | Appendix A\nFunder background\n'
                '--- Page 26 ---\nNexa: Funding Opportunity | Appendix B\nEligible countries: India\n'
                '--- Page 27 ---\nNexa: Funding Opportunity | Appendix C\nReview criteria\n'
                '--- Page 29 ---\nNexa: Funding Opportunity | Appendix D\nPrivacy notice\n')
        with patch.object(ListingAdapter, 'to_text', return_value=text):
            result = adapter.to_text(b'', 'application/pdf', 'https://example.org/EN_Nexa-Lighthouse-RFP_Oct-2026.pdf')
            self.assertIn('Deadline: November 17, 2026', result)
            self.assertIn('--- Page 26 ---', result)
            self.assertIn('Eligible countries: India', result)
            self.assertIn('Review criteria', result)
            for omitted in ('Table of Contents', 'Funder background', 'Privacy notice'):
                self.assertNotIn(omitted, result)
            self.assertEqual(adapter.to_text(b'', 'application/pdf', 'https://example.org/another-rfp.pdf'), text.strip())

    def test_biohub_keeps_call_details_without_questionnaire_or_impact_reports(self):
        from .adapters import ADAPTERS
        adapter = ADAPTERS['biohub'](None)
        url = 'https://biohub.org/funding/rfa-test/'
        body = b'''<main><div class="single-template-header"><h1>Research call</h1><p>Deadline: December 15</p></div>
            <div class="single-opportunity-content"><p>Call summary</p><div class="wp-block-accordion">
            <div class="wp-block-accordion-item"><h3 id="eligibility">Eligibility</h3><p>India eligible</p></div>
            <div class="wp-block-accordion-item"><h3 id="application-requirements">Apply</h3><p>Funding: $600,000</p>
            <a href="/guidelines.pdf">Guidelines</a><a href="/rao-impact-report-2025.pdf">Impact report</a></div>
            <div class="wp-block-accordion-item"><h3 id="detailed-application-instructions">Questionnaire</h3>
            <p>Long form questions</p><a href="/questionnaire.pdf">Form</a></div></div></div>
            <div class="single-opportunity-sidebar"><a href="https://apply.example.org">Apply now</a></div></main>'''
        text = adapter.to_text(body, 'text/html', url)
        for detail in ('Research call', 'December 15', 'India eligible', '$600,000', 'https://apply.example.org'):
            self.assertIn(detail, text)
        self.assertNotIn('Long form questions', text)
        with patch.object(adapter, 'download', return_value=(body, {}, url)), patch.object(adapter, 'fetch') as fetch:
            adapter.documents(adapter.make_call('Research call', url, url))
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [url, 'https://biohub.org/guidelines.pdf'])

    def test_dst_portal_calls_follow_the_feed_and_portal_failures_are_warnings(self):
        from .adapters import ADAPTERS
        from .adapters.ministry import MinistryAdapter
        job = Mock(health={})
        adapter = ADAPTERS['dst'](job)
        portal = 'https://onlinedst.gov.in/Projectproposalformat.aspx?Id='
        feed = [adapter.make_call('Feed call', url, adapter.base_url) for url in ('https://www.dst.gov.in/call', portal + '1')]
        table = b'''<table><tr><th>S.No.</th><th>Programme or Scheme</th><th>Division</th></tr>
            <tr><td>1.</td><td><a href="Projectproposalformat.aspx?Id=1">Joint call</a></td><td>International</td></tr>
            <tr><td>2.</td><td><a href="Projectproposalformat.aspx?Id=2">Year-round call</a></td><td>International</td></tr></table>'''
        with patch.object(MinistryAdapter, 'calls', return_value=iter(feed)), \
                patch.object(adapter, 'download', side_effect=lambda url, *args, **kwargs: (table, {}, url)):
            urls = [call.official_url for call in adapter.calls()]
        self.assertEqual(urls, ['https://www.dst.gov.in/call', portal + '1', portal + '2'])
        self.assertNotIn('warnings', job.health)
        with patch.object(MinistryAdapter, 'calls', return_value=iter(feed)), \
                patch.object(adapter, 'download', side_effect=OSError('portal down')):
            self.assertEqual(len(list(adapter.calls())), 2)
        self.assertEqual(len(job.health['warnings']), 1)

    def test_dbt_json_feed_preserves_url_slugs_and_parses_ist_dates(self):
        import json
        from .adapters import ADAPTERS
        from .health import SourceError
        adapter = ADAPTERS['dbt'](None)
        pdf = 'https://dbt.gov.in/storage/media/WKbbTLFeepwa0BDj5ZGM9yBHK7JyAFPTxFQWBYE4.pdf'
        dated_pdf = 'https://dbt.gov.in/storage/media/dated.pdf'
        payload = json.dumps([
            {'title': 'Rolling Advertisement: Translational Networks', 'start_date': '07-09-2026', 'end_date': '07-09-2027', 'file_url': pdf},
            {'title': 'Call for Proposals on Genomics', 'start_date': '01-11-2026', 'end_date': '15-01-2027', 'file_url': dated_pdf},
            {'title': 'Result Notice of Shortlisted Candidates', 'start_date': '01-10-2026', 'end_date': '31-10-2026', 'file_url': 'https://dbt.gov.in/r.pdf'},
            {'title': 'Call without file', 'start_date': '01-10-2026', 'end_date': '31-10-2026', 'file_url': None},
        ]).encode()
        with patch.object(adapter, 'download', return_value=(payload, {'Content-Type': 'application/json'}, adapter.base_url + adapter.feed)):
            calls = list(adapter.calls())
        self.assertEqual([c.official_url for c in calls], [pdf, dated_pdf])
        self.assertEqual(calls[0].slug, 'dbt-7c7309e894b52849')
        self.assertEqual(calls[0].starts_at.strftime('%Y-%m-%d %Z'), '2026-09-07 IST')
        self.assertIsNone(calls[0].ends_at)
        self.assertEqual(calls[1].ends_at.strftime('%Y-%m-%d %H:%M:%S %Z'), '2027-01-15 23:59:59 IST')
        with patch.object(adapter, 'download', return_value=(b'<html>Blocked</html>', {}, adapter.base_url + adapter.feed)), \
                self.assertRaisesRegex(SourceError, 'Unexpected DBT feed'):
            list(adapter.calls())


class BrowserFallbackTests(TestCase):
    def test_chromium_launch_has_a_deadline_and_cleans_up_after_attach_failure(self):
        from .adapters import browser
        process, playwright = Mock(), Mock()
        process.pid = 12345
        process.poll.return_value = None
        playwright.chromium.connect_over_cdp.side_effect = RuntimeError('attach failed')
        with patch.object(browser.subprocess, 'Popen', return_value=process) as launch, patch.object(browser, 'chromium_user_agent', return_value='Chromium'), patch.object(browser.os, 'pread', return_value=b'DevTools listening on ws://127.0.0.1:1234/devtools/browser/example\n'), patch.object(browser.os, 'killpg') as kill, patch.object(browser.threading, 'Timer') as timer:
            with self.assertRaisesRegex(RuntimeError, 'attach failed'), browser.chromium_context(playwright, '/tmp/profile'):
                self.fail('Attachment must succeed before yielding a context')
            args = launch.call_args.args[0]
            port = next(arg for arg in args if arg.startswith('--remote-debugging-port='))
            self.assertNotEqual(port, '--remote-debugging-port=0')
            self.assertNotIn('--enable-automation', args)
            self.assertIn('--ignore-certificate-errors', args)
            self.assertIn('--proxy-bypass-list=<-loopback>', args)
            self.assertTrue(any(arg.startswith('--proxy-server=http://127.0.0.1:') for arg in args))
            self.assertEqual(timer.call_args.args[0], 120)
            timer.return_value.start.assert_called_once()
            timer.return_value.cancel.assert_called_once()
            process.wait.assert_called_once_with(timeout=10)
            kill.assert_any_call(process.pid, browser.signal.SIGTERM)
            kill.assert_any_call(process.pid, browser.signal.SIGKILL)

    def test_adapter_http_disables_certificate_verification_for_get_and_post(self):
        import ssl
        for data in (None, b'query=grant'):
            with self.subTest(data=data):
                response = self.response(b'Grant', 'text/plain')
                with patch('catalog.adapters.base.urlopen', return_value=response) as request:
                    self.assertEqual(ANRF(None).download(response.url, data=data)[0], b'Grant')
                context = request.call_args.kwargs['context']
                self.assertEqual(context.verify_mode, ssl.CERT_NONE)
                self.assertFalse(context.check_hostname)

    def test_gzip_response_is_decoded_before_challenge_detection(self):
        import gzip
        for body, expected in [(b'<main>Research funding</main>', 0), (b'<title>Just a moment...</title>', 1)]:
            response = self.response(gzip.compress(body))
            response.headers['Content-Encoding'] = 'gzip'
            adapter = ANRF(None)
            with patch('catalog.adapters.base.urlopen', return_value=response), patch.object(adapter, 'browser_download', return_value=(b'Grant', {}, response.url)) as render:
                result = adapter.download(response.url)
                self.assertEqual(render.call_count, expected)
                self.assertEqual(result[0], b'Grant' if expected else body)
                self.assertNotIn('Content-Encoding', result[1])

    def test_transport_failure_retries_before_browser_and_preserves_post(self):
        from urllib.error import URLError
        result = (b'Grant', {'Content-Type': 'text/html'}, 'https://example.org/call')
        for data in (None, b'query=grant'):
            adapter = ANRF(None)
            with patch('catalog.adapters.base.urlopen', side_effect=URLError('connection reset')) as request, patch('catalog.adapters.base.cooldown'), patch('catalog.adapters.base.pace'), patch.object(adapter, 'browser_download', return_value=result) as render:
                if data is None:
                    self.assertEqual(adapter.download(result[2]), result)
                    render.assert_called_once_with(result[2])
                else:
                    with self.assertRaises(URLError):
                        adapter.download(result[2], data=data)
                    render.assert_not_called()
                self.assertEqual(request.call_count, 3)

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
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(result[2], 403, 'Forbidden', {}, None)), patch.object(adapter, 'browser_download', return_value=result) as render:
            self.assertEqual(adapter.download(result[2]), result)
            self.assertEqual(adapter.download(result[2]), result)
        render.assert_called_once_with(result[2])

    def test_200_challenge_uses_browser_but_normal_html_does_not(self):
        url = 'https://example.org/call'
        for html, expected in [(b'<title>Just a moment...</title>', 1), (b'<main>Research funding</main>', 0)]:
            adapter = ANRF(None)
            with patch('catalog.adapters.base.urlopen', return_value=self.response(html)), patch.object(adapter, 'browser_download', return_value=(b'Grant', {}, url)) as render:
                adapter.download(url)
                self.assertEqual(render.call_count, expected)

    def test_404_does_not_launch_browser(self):
        from urllib.error import HTTPError
        adapter = ANRF(None)
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError('https://example.org', 404, 'Not Found', {}, None)), patch.object(adapter, 'browser_download') as render:
            with self.assertRaises(HTTPError):
                adapter.download('https://example.org')
        render.assert_not_called()

    def test_challenge_http_statuses_use_browser_without_replaying_posts(self):
        from urllib.error import HTTPError
        url = 'https://example.org/call'
        for status, headers in [(307, {'X-Sucuri-ID': '18002'}),
                                (405, {'x-amzn-waf-action': 'challenge'})]:
            for data in (None, b'{}'):
                adapter = ANRF(None)
                with self.subTest(status=status, data=data), \
                        patch('catalog.adapters.base.urlopen', side_effect=HTTPError(url, status, 'Challenge', headers, None)), \
                        patch.object(adapter, 'browser_download', return_value=(b'Grant', {}, url)) as render:
                    if data is None:
                        self.assertEqual(adapter.download(url)[0], b'Grant')
                        render.assert_called_once_with(url)
                    else:
                        with self.assertRaises(HTTPError):
                            adapter.download(url, data=data)
                        render.assert_not_called()

    def test_failed_browser_does_not_save_a_document(self):
        from urllib.error import HTTPError
        from .adapters.browser import SourceBlocked
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError('https://example.org', 403, 'Forbidden', {}, None)), patch.object(adapter, 'browser_download', side_effect=SourceBlocked('Challenge persisted')):
            with self.assertRaises(SourceBlocked):
                adapter.fetch('https://example.org')
        self.assertFalse(FetchedDocument.objects.exists())
        self.assertFalse(adapter._responses)

    def test_challenge_detection_does_not_reject_an_article_about_cloudflare(self):
        from .adapters.browser import challenged
        self.assertFalse(challenged(b'<title>Research grant</title><p>Cloudflare supports this project.</p>', {'Content-Type': 'text/html'}))
        self.assertTrue(challenged(b'', {'cf-mitigated': 'challenge'}))
        self.assertTrue(challenged(b'<form id="challenge-form"></form>', {'Content-Type': 'text/html'}))
        self.assertTrue(challenged(b'<title>Pardon Our Interruption</title>', {'Content-Type': 'text/html'}))
        f5 = b'<script src="/TSPD/challenge?type=10"></script><noscript>Please enable JavaScript to view the page content. Your support ID is: 12345.</noscript>'
        self.assertTrue(challenged(f5, {'Content-Type': 'text/html'}))
        self.assertFalse(challenged(f5 + b'<main>Research grants and eligibility.</main>', {'Content-Type': 'text/html'}))
        self.assertTrue(challenged(b'', {'x-amzn-waf-action': 'challenge'}))
        self.assertTrue(challenged(b'<script id="anubis_challenge" type="application/json">{}</script>',
                                  {'Content-Type': 'text/html'}))
        self.assertTrue(challenged(b'<title>You are being redirected...</title><script>var sucuri_cloudproxy_js="";</script>',
                                  {'Content-Type': 'text/html'}))
        self.assertFalse(challenged(b'<title>Research</title><main>Anubis and sucuri_cloudproxy_js are discussed here.</main>',
                                   {'Content-Type': 'text/html'}))
        self.assertTrue(challenged(b'<iframe src="/_Incapsula_Resource?abc"></iframe>', {'Content-Type': 'text/html'}))
        script = b'<script src="/_Incapsula_Resource?abc"></script>'
        self.assertTrue(challenged(b'<html><head>' + script + b'</head><body> </body></html>',
                                  {'Content-Type': 'text/html'}))
        self.assertFalse(challenged(script + b'<main>Grant eligibility and application details.</main>',
                                   {'Content-Type': 'text/html'}))

    def test_browser_404_does_not_suppress_the_host(self):
        from urllib.error import HTTPError
        adapter = ANRF(None)
        result = (b'Grant', {'Content-Type': 'text/html'}, 'https://example.org/live')
        with patch('catalog.adapters.browser.fetch', side_effect=[HTTPError('https://example.org/gone', 404, 'Not Found', {}, None), result]):
            with self.assertRaises(HTTPError):
                adapter.browser_download('https://example.org/gone')
            self.assertEqual(adapter.browser_download(result[2]), result)
        self.assertFalse(adapter._blocked_hosts)

    def test_browser_http_errors_preserve_status_and_cooldown(self):
        from urllib.error import HTTPError
        from .adapters.browser import check_status
        with patch('catalog.adapters.browser.cooldown') as cooldown, patch('catalog.adapters.browser.retry_delay', return_value=120) as delay:
            for status in (404, 429, 503):
                with self.subTest(status=status), self.assertRaises(HTTPError) as error:
                    check_status('https://example.org', status, {'Retry-After': '120'})
                self.assertEqual(error.exception.code, status)
            self.assertEqual(cooldown.call_count, 2)
            delay.assert_called_with(0, {'Retry-After': '120'})

    def test_checkbox_uses_closed_shadow_dom_and_frame_offset(self):
        from .adapters.browser import challenge_checkbox
        page, frame, session = Mock(), Mock(), Mock()
        page.frames = [frame]
        frame.url = 'https://challenges.cloudflare.com/widget'
        frame.frame_element.return_value.bounding_box.return_value = {'x': 400, 'y': 150, 'width': 300, 'height': 65}
        page.context.new_cdp_session.return_value = session
        session.send.side_effect = [
            {'root': {'shadowRoots': [{'children': [{'nodeName': 'INPUT', 'attributes': ['type', 'checkbox'], 'backendNodeId': 7}]}]}},
            {'model': {'border': [9, 20, 191, 20, 191, 44, 9, 44]}},
        ]
        self.assertTrue(challenge_checkbox(page))
        page.mouse.click.assert_called_once_with(500, 182)
        session.detach.assert_called_once()
        page.mouse.click.reset_mock()
        frame.url = 'https://challenges.cloudflare.com.example.org/widget'
        self.assertFalse(challenge_checkbox(page))
        page.mouse.click.assert_not_called()

    def test_challenge_click_requires_a_successful_document(self):
        self.check_challenge_flow(403, {'Content-Type': 'text/html', 'cf-mitigated': 'challenge'})

    def test_405_waf_challenge_requires_a_successful_document(self):
        self.check_challenge_flow(405, {'Content-Type': 'text/html', 'x-amzn-waf-action': 'challenge'})

    def check_challenge_flow(self, status, headers):
        from .adapters import browser
        url = 'https://example.org/call'
        context, page = Mock(), Mock()
        context.pages = [page]
        page.url = url
        page.main_frame = object()
        page.evaluate.return_value = {'ready': 'complete', 'uri': url}

        def response(status, headers):
            result = Mock(status=status, headers=headers, url=url)
            result.request.is_navigation_request.return_value = True
            result.frame = page.main_frame
            return result

        challenge = response(status, headers)
        success = response(200, {'Content-Type': 'text/html'})
        page.goto.side_effect = lambda *a, **kw: page.on.call_args.args[1](challenge)
        for clears in (True, False):
            with self.subTest(clears=clears), patch('playwright.sync_api.sync_playwright'), patch.object(browser, 'chromium_context') as launch, patch.object(browser, 'pace'), patch.object(browser, 'challenge_checkbox', return_value=True) as click:
                launch.return_value.__enter__.return_value = context
                responses = iter([challenge, challenge] + [success if clears else challenge] * 13)
                page.wait_for_timeout.side_effect = lambda _: page.on.call_args.args[1](next(responses))
                page.content.side_effect = ['<title>Just a moment...</title>'] * 2 + ['<main>Grant</main>' if clears else '<title>Just a moment...</title>'] * 13
                if clears:
                    self.assertEqual(browser.fetch(url, '/unused', ready_selector='#loaded'),
                                     (b'<main>Grant</main>', {'Content-Type': 'text/html'}, url))
                    page.wait_for_selector.assert_called_once_with('#loaded', state='attached', timeout=30000)
                else:
                    with self.assertRaises(browser.SourceBlocked):
                        browser.fetch(url, '/unused')
                click.assert_called_once_with(page)

        # An HTTPS error after a redirect must not be saved as the earlier HTTP response.
        page.evaluate.return_value = {'ready': 'complete', 'uri': 'chrome-error://chromewebdata/'}
        page.wait_for_timeout.side_effect = lambda _: page.on.call_args.args[1](success)
        with patch('playwright.sync_api.sync_playwright'), patch.object(browser, 'chromium_context') as launch, patch.object(browser, 'pace'):
            launch.return_value.__enter__.return_value = context
            with self.assertRaisesRegex(ValueError, 'Chromium could not load'):
                browser.fetch(url, '/unused')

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


class EvidenceTests(TestCase):
    def test_currency_qualified_million_abbreviations(self):
        from .evidence import present, contradicts
        self.assertTrue(present('amount_min', 250000, 'Award Amount: Between $250K-$2M.'))
        self.assertTrue(present('amount_max', 2000000, 'Award Amount: Between $250K-$2M.'))
        self.assertTrue(present('amount_max', 2500000, 'USD 2.5M'))
        self.assertTrue(present('amount_max', 1000000000, 'EUR 1B'))
        self.assertFalse(present('amount_max', 2000000, 'Distance: 2 m'))
        self.assertTrue(contradicts('amount_max', 5000000, 'upwards of $5M'))

    def test_french_months_support_source_dates(self):
        from .evidence import present
        self.assertTrue(present('ends_at', '2024-05-31T23:59:59+02:00', '15 mars - 31 mai 2024'))
        self.assertTrue(present('ends_at', '2027-02-19T23:59:59+01:00', '19 février 2027'))
        self.assertFalse(present('ends_at', '2027-06-19T23:59:59+02:00', '19 juillet 2027'))

    def doc(self, text, pk=1):
        from types import SimpleNamespace
        return SimpleNamespace(pk=pk, url=f'https://example.org/{pk}', text=text)

    def test_formatting_and_indian_amount_units(self):
        from .evidence import locate, present
        for source, quote, value in [
            ('Funding up to ₹1.5 crore.', 'Funding up to Rs. 150 lakh.', 15000000),
            ('Grant: INR 50,00,000', 'Grant: INR 50 lakh', 5000000),
            ('Maximum Rs. 2 cr.', 'Maximum Rs. 2 crore.', 20000000),
        ]:
            with self.subTest(source=source):
                self.assertIsNotNone(locate(quote, [self.doc(source)]))
                self.assertTrue(present('amount_max', value, quote))
                self.assertFalse(present('amount_max', value // 10, quote))
        for text in ('Awards of $20k', 'Awards of USD 20 000', 'Awards of 20,000 dollars'):
            self.assertTrue(present('amount_max', 20000, text))
        self.assertIsNotNone(locate('The scientific fellowship requires endorsement.', [self.doc(
            '--- Page 2 ---\nThe scientiﬁc fellow-\nship requires [endorsement](https://example.org/form).')]))

    def test_evidence_does_not_change_numbers_negation_or_source(self):
        from .evidence import locate
        for quote in ('Applicants must be aged 50.', 'Applicants are eligible.', 'Applicants … eligible.'):
            self.assertIsNone(locate(quote, [self.doc('Applicants must be aged 35. Applicants are not eligible.')]))
        self.assertIsNone(locate('Indian researchers can apply', [self.doc('Indian researchers'), self.doc('can apply', 2)]))
        self.assertIsNone(locate('India', [self.doc('Indian')]))

    def test_value_checks(self):
        from .evidence import contradicts, present
        for field, good, bad, quote in [
            ('duration_months', 36, 3, 'Tenure is three years.'),
            ('age_max', 35, 50, 'Maximum age is 35 years.'),
            ('currency', 'INR', 'USD', 'Funding of Rs. 5 lakh.'),
            ('starts_at', '2026-11-25T00:00:00+05:30', '2027-11-25T00:00:00+05:30', 'Applications open on 25th November 2026.'),
        ]:
            with self.subTest(field=field):
                self.assertTrue(present(field, good, quote))
                self.assertFalse(present(field, bad, quote))
        self.assertTrue(contradicts('requires_endorsement', True, 'Institutional endorsement is not required.'))
        self.assertTrue(contradicts('requires_endorsement', False, 'The application must be forwarded by the head of the institution.'))
        self.assertEqual(contradicts('requires_endorsement', True, 'Submit by the last date, not later than 5 pm, with endorsement.'), '')
        self.assertEqual(contradicts('requires_endorsement', True, 'Applicants who do not receive the necessary endorsement will not be considered.'), '')

    def test_date_formats(self):
        from .evidence import date_precision
        for text in ('31st January, 2027', 'January 31, 2027', '31.01.2027', '31/1/27', '2027-01-31', 'Jan. 31st 2027', '31-Jan-2027'):
            with self.subTest(text=text):
                self.assertEqual(date_precision('2027-01-31T23:59:00+05:30', 'Last date: ' + text), 'day')
        self.assertEqual(date_precision('2027-01-31T00:00:00+05:30', 'Deadline 31 January'), 'day_without_year')
        self.assertEqual(date_precision('2027-03-31T00:00:00+05:30', 'Applications close in March 2027'), 'month')
        self.assertEqual(date_precision('2026-01-26T00:00:00+05:30', 'Opens in late January 2026'), 'month')
        self.assertEqual(date_precision('2026-02-10T00:00:00+05:30', 'Last date is 10th Februrary 2026'), 'day')
        self.assertIsNone(date_precision('2027-04-15T00:00:00+05:30', 'Applications close in March 2027'))

    def test_normalized_ordinal_date_keeps_day_precision(self):
        from .evidence import canonical, date_precision
        for date, quote in [('2026-11-05', '5th November 2026'), ('2026-09-11', '11th September 2026')]:
            with self.subTest(quote=quote):
                self.assertEqual(date_precision(date + 'T23:59:59+05:30', canonical(quote)), 'day')

    def test_shared_year_in_month_range(self):
        from .evidence import date_precision
        for separator in ('–', '-', '—', 'to'):
            source = f'A call was made during September {separator} October 2024.'
            self.assertEqual(date_precision('2024-09-01T00:00:00+05:30', source), 'month')
            self.assertEqual(date_precision('2024-10-31T23:59:59+05:30', source), 'month')
            self.assertIsNone(date_precision('2025-09-01T00:00:00+05:30', source))
        self.assertIsNone(date_precision('2024-12-01T00:00:00+05:30', 'December – January 2024'))

    def test_values_outside_the_quote_are_inferred_and_absent_values_rejected(self):
        from .evidence import check
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        data['ends_at'] = {'value': '2027-01-31T00:00:00+05:30', 'quote': 'Applications are due at the end of January.'}
        data['amount_max'] = {'value': 20000, 'quote': 'paraphrased text that is not in the source'}
        data['age_max'] = {'value': 50, 'quote': ''}
        fields, evidence, _ = check(data, [self.doc('Applications are due at the end of January.\n\nThe deadline is 31 Jan 2027. Awards of up to $20,000.')])
        self.assertEqual((evidence['ends_at']['status'], evidence['ends_at']['inference']), ('inferred', 'value found in the page'))
        self.assertEqual(evidence['amount_max']['status'], 'inferred')
        self.assertEqual(fields['amount_max'], 20000)
        self.assertIsNone(fields['currency'])  # A bare $ cannot tell which dollar.
        self.assertEqual(evidence['age_max']['reason'], 'value not found in any source document')

    def test_missing_currency_uses_the_only_currency_in_the_sources(self):
        from .evidence import check
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        data['amount_max'] = {'value': 500000, 'quote': 'up to 5 lakh'}
        fields, evidence, _ = check(data, [self.doc('Support of up to 5 lakh. All payments in INR.')])
        self.assertEqual((fields['currency'], evidence['currency']['status']), ('INR', 'inferred'))

    def test_raw_evidence_and_rejections_are_retained(self):
        from .evidence import check
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        data['age_max'] = {'value': 50, 'quote': 'Maximum age 35 years.'}
        data['amount_max'] = {'value': 15000000, 'quote': 'Funding up to Rs. 1.5 cr.'}
        fields, evidence, notes = check(data, [self.doc('--- Page 3 ---\nMaximum age 35 years. Funding up to Rs. 1.5 cr.')])
        self.assertIsNone(fields['age_max'])
        self.assertEqual(data['age_max']['value'], 50)
        self.assertEqual(evidence['age_max']['status'], 'rejected')
        self.assertEqual(evidence['amount_max']['page'], 3)
        self.assertEqual(evidence['amount_max']['document'], 1)
        self.assertTrue(notes)

    def test_malformed_llm_output_retries_without_accepting_extra_json(self):
        import json
        with patch('catalog.llm._openai', side_effect=[json.JSONDecodeError('Extra data', '{}{}', 2), ({'ok': True}, {})]) as request, \
                patch('catalog.llm.unpack', side_effect=lambda data: data):
            self.assertEqual(llm.extract('openai', '', '', '', {}, ''), ({'ok': True}, {}))
            self.assertEqual(request.call_count, 2)
        with patch('catalog.llm._openai', side_effect=json.JSONDecodeError('Extra data', '{}{}', 2)):
            with self.assertRaises(llm.LLMError):
                llm.extract('openai', '', '', '', {}, '')

    def test_anthropic_request_and_response(self):
        response = {'stop_reason': 'end_turn', 'usage': {'input_tokens': 5},
                    'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': '{"ok": true}'}]}
        with patch('catalog.llm._post', return_value=response) as post, patch('catalog.llm.unpack', side_effect=lambda data: data):
            self.assertEqual(llm.extract('anthropic', 'key', 'claude-haiku-5-5', 'Prompt', {'type': 'object'}, 'Text'),
                             ({'ok': True}, {'input_tokens': 5, 'cache_read_tokens': 0, 'cache_write_tokens': 0, 'output_tokens': 0}))
        url, body, headers = post.call_args.args
        self.assertEqual(url, 'https://api.anthropic.com/v1/messages')
        self.assertEqual((body['system'], body['messages'], body['output_config']['format']['schema']),
                         ([{'type': 'text', 'text': 'Prompt', 'cache_control': {'type': 'ephemeral'}}],
                          [{'role': 'user', 'content': 'Text'}], {'type': 'object'}))
        self.assertEqual(headers['x-api-key'], 'key')
        with patch('catalog.llm._post', return_value={**response, 'stop_reason': 'refusal', 'stop_details': {'category': 'cyber'}}):
            with self.assertRaises(llm.LLMError):
                llm.extract('anthropic', 'key', 'claude-haiku-5-5', 'Prompt', {}, 'Text')

    def test_approved_date_inference_preserves_precision(self):
        from .evidence import check, present
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        quote = 'Applications open in the first week of November 2026.'
        data['starts_at'] = {'value': '2026-11-01T00:00:00+05:30', 'quote': quote}
        fields, evidence, _ = check(data, [self.doc(quote)])
        self.assertEqual(fields['starts_at'], data['starts_at']['value'])
        self.assertEqual(evidence['starts_at']['status'], 'inferred')
        self.assertEqual(evidence['starts_at']['precision'], 'week_start')
        self.assertFalse(present('starts_at', '2026-12-01T00:00:00+05:30', quote))
        self.assertFalse(present('starts_at', '2027-11-01T00:00:00+05:30', quote))

    def test_closed_undated_calls_cannot_be_published_as_rolling(self):
        from .evidence import check
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        for notice in ('Applications Closed', '## Applications are now closed.', 'Application window is closed',
                       '- Applications are closed for the Adobe India AI Research Fellowship',
                       '**Application deadline:** Closed', '| Online application | Currently closed |',
                       'ADDF has closed this round and are no longer accepting unsolicited applications.',
                       'Not Currently Accepting Nominations.', 'This grant has now closed for 2026.',
                       '## The 2026 Barakat Trust Grant Cycle Has Closed',
                       'Proposals no longer being accepted for 2027.',
                       'Applications for the 2027 Residency Program are now closed.',
                       'Grant application submissions are currently closed.', 'Not accepting applications at this time',
                       'STATUS:\n\nClosed'):
            with self.subTest(notice=notice):
                _, records, _ = check(data, [self.doc(notice)])
                self.assertEqual(records['ends_at']['status'], 'rejected')
        _, records, _ = check(data, [self.doc('Applications accepted year-round.'), self.doc('Applications Closed', 2)])
        self.assertEqual(records['ends_at']['status'], 'unspecified')
        dated = {**data, 'ends_at': {'value': '2025-01-31T23:59:59+00:00', 'quote': 'Deadline: 31 January 2025'}}
        _, records, _ = check(dated, [self.doc('Applications Closed\nDeadline: 31 January 2025')])
        self.assertEqual(records['ends_at']['status'], 'supported')
        reopening = {**data, 'starts_at': {'value': '2999-01-01T00:00:00+00:00', 'quote': 'Reopens 1 January 2999.'}}
        _, records, _ = check(reopening, [self.doc('Applications closed. Reopens 1 January 2999.')])
        self.assertEqual(records['ends_at']['status'], 'unspecified')
        _, records, _ = check(data, [self.doc('The museum is temporarily closed. Changes are no longer possible after submission.')])
        self.assertEqual(records['ends_at']['status'], 'unspecified')

    def test_exclusive_age_bounds_and_amount_bound_direction(self):
        from .evidence import contradicts, present
        self.assertTrue(present('age_max', 39, 'Applicants must be under 40 years of age.'))
        self.assertTrue(present('age_max', 40, 'Applicants must be under 40 years of age.'))
        self.assertTrue(contradicts('amount_max', 100000, 'Minimum grant Rs. 1 lakh.'))
        self.assertTrue(contradicts('amount_min', 100000, 'Maximum grant Rs. 1 lakh.'))
        self.assertEqual(contradicts('amount_max', 500000, 'Minimum Rs. 1 lakh and maximum Rs. 5 lakh.'), '')

    def test_explicitly_excluded_costs_are_dropped(self):
        from .evidence import check
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        quote = 'Travel costs are covered. Equipment is not covered.'
        data['covered_costs'] = {'value': ['travel', 'equipment', 'consumables'], 'quote': quote}
        fields, evidence, _ = check(data, [self.doc(quote)])
        self.assertEqual(fields['covered_costs'], ['travel', 'consumables'])
        self.assertEqual(evidence['covered_costs']['status'], 'supported')

    def test_malformed_head_does_not_discard_main_content(self):
        from .text import to_text
        text = to_text(b'<html><head><title>ISRO</title><script>menu()</script><main>Research grants pay for equipment.</main></html>', 'text/html')
        self.assertIn('Research grants pay for equipment.', text)
        self.assertNotIn('menu()', text)

    def test_unavailable_optional_attachment_keeps_primary_document(self):
        from urllib.error import HTTPError
        from .adapters.listing import ListingAdapter
        adapter = ListingAdapter(Job(adapter='birac'))
        adapter.organization = {'slug': 'example'}
        call = adapter.make_call('Grant', 'https://example.org/grant', '')
        body = b'<main><a href="/guidelines.pdf">Guidelines</a><a href="/results.pdf">Results</a></main>'
        def fetch(url):
            if url.endswith('.pdf'):
                raise HTTPError(url, 404, 'Not Found', {}, None)
            return 'primary'
        with patch.object(adapter, 'download', return_value=(body, {'Content-Type': 'text/html'}, call.official_url)), patch.object(adapter, 'fetch', side_effect=fetch) as request:
            self.assertEqual(adapter.documents(call), ['primary'])
        self.assertEqual(request.call_count, 2)
        self.assertIn('Optional attachment unavailable', adapter.job.log)

    def test_source_can_retain_application_instructions_bundled_with_terms(self):
        from .adapters.listing import ListingAdapter
        adapter = ListingAdapter(None)
        adapter.organization = {'slug': 'example'}
        adapter.attachment_include = r'application.instructions'
        call = adapter.make_call('Grant', 'https://example.org/grant', '')
        body = (b'<main><a href="/instructions.pdf">Application Instructions and Terms and Conditions</a>'
                b'<a href="/terms.pdf">Terms and Conditions</a>'
                b'<a href="https://untrusted.example/instructions.pdf">Application Instructions</a></main>')
        with patch.object(adapter, 'download', return_value=(body, {'Content-Type': 'text/html'}, call.official_url)), patch.object(adapter, 'fetch', side_effect=lambda url: url):
            self.assertEqual(adapter.documents(call), [call.official_url, 'https://example.org/instructions.pdf'])

    def test_rejected_deadline_evidence_does_not_publish(self):
        org = Organization.objects.create(**ANRF.organization)
        call = Call(name='Grant', slug='anrf-review', official_url='https://example.org', documents=['https://example.org'], dates_from_documents=True)
        doc = FetchedDocument.objects.create(url='https://example.org', sha256='review', text='Funding is available.')
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        data.update(applicant_rule='only', applicant_countries=['IN'], work_rule='any', work_countries=[])
        data['ends_at'] = {'value': '2027-01-31T00:00:00+05:30', 'quote': 'Last date is 31 January 2027.'}
        settings = PipelineSettings(llm_secret='test', model='test')
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        with patch.object(adapter, 'calls', return_value=[call]), patch.object(adapter, 'fetch', return_value=doc), patch('catalog.models.PipelineSettings.load', return_value=settings), patch('catalog.llm.extract', return_value=(data, {})):
            self.assertEqual(adapter.run().status, 'failed')
        scheme = Scheme.objects.get()
        self.assertFalse(scheme.live)
        self.assertTrue(scheme.has_unpublished_changes)
        record = Extraction.objects.get()
        self.assertEqual(record.scheme_id, scheme.pk)
        self.assertEqual(record.status, 'needs_source')
        self.assertEqual(record.output['applicant_countries'], ['IN'])
        self.assertEqual(record.evidence['ends_at']['reason'], 'value not found in any source document')

    def test_flat_model_output_is_unpacked_to_quoted_fields(self):
        data = {name: '' if name in ('starts_at', 'ends_at', 'currency') else None for name in llm.QUOTED}
        data.update(ends_at='2027-03-31T23:59:59', currency='INR', amount_max=50000, min_qualification=9, starts_at='late 2026',
                    quotes=[{'field': 'amount_max', 'quote': 'Rs. 50,000'}, {'field': 'amount_max', 'quote': 'later'},
                            {'field': 'currency', 'quote': 'Rs.'}, {'field': 'age_max', 'quote': 'no value'}])
        data = llm.unpack(data)
        self.assertNotIn('quotes', data)
        self.assertEqual(data['amount_max'], {'value': 50000, 'quote': 'Rs. 50,000'})
        self.assertEqual(data['ends_at']['value'], '2027-03-31T23:59:59+05:30')
        self.assertEqual(data['starts_at'], {'value': None, 'quote': ''})
        self.assertEqual(data['min_qualification']['value'], None)
        self.assertEqual(data['age_max'], {'value': None, 'quote': ''})

    def test_countries_are_not_evidence_checked_and_rules_stay_consistent(self):
        from .pipeline import verify
        data = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        data.update(applicant_rule='only', applicant_countries=['in', 'IN', 'XX'], work_rule='only', work_countries=[])
        fields, evidence, _ = verify(data, [])
        self.assertEqual((fields['applicant_rule'], fields['applicant_countries']), ('only', ['IN']))
        self.assertEqual((fields['work_rule'], fields['work_countries']), ('any', []))
        self.assertNotIn('applicant_countries', evidence)

    def test_context_recovery_checks_values_and_polarity(self):
        from types import SimpleNamespace
        from .evidence import recover
        doc = SimpleNamespace(pk=1, url='https://example.org', text='Each selected project receives funding up to Rs. 5 lakh for two years.')
        evidence = recover('amount_max', 500000, 'Funding available up to Rs. 5 lakh per project.', [doc])
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence['method'], 'recovered_context')
        doc.text = 'Funding is not available up to Rs. 5 lakh per project.'
        self.assertIsNone(recover('amount_max', 500000, 'Funding available up to Rs. 5 lakh per project.', [doc]))
        doc.text = 'Funding is available up to Rs. 50 lakh per project.'
        self.assertIsNone(recover('amount_max', 500000, 'Funding available up to Rs. 5 lakh per project.', [doc]))

    def test_currency_forms_and_contradictions(self):
        from .evidence import contradicts, present
        for code, text in [('INR', 'Maximum funding of 5 lakh.'), ('USD', 'Up to $20,000 for PhD candidates'),
                           ('CAD', 'Awards of 100,000 dollars'), ('JPY', 'Monthly allowance of JPY387,800'),
                           ('CHF', 'CHF120,000 per year'), ('EUR', '€ 1,200 per month')]:
            with self.subTest(code=code):
                self.assertTrue(present('currency', code, text))
        self.assertTrue(contradicts('currency', 'INR', 'Maximum funding of US$ 5,000.'))
        self.assertTrue(contradicts('currency', 'USD', 'Up to €20,000'))
        self.assertEqual(contradicts('currency', 'INR', 'Rs 5 lakh (about $6,000)'), '')
        self.assertFalse(present('amount_max', 50, 'The grant covers 50% of costs.'))
        for value, text in [(362000, 'JPY362,000 per month'), (1500, 'Minimum is 1.500 € per month'), (10750000, 'Total support 107.5 (INR in lakhs)')]:
            self.assertTrue(present('amount_max', value, text))

    def test_legacy_documents_without_raw_hash_are_reparsed(self):
        FetchedDocument.objects.create(url='https://example.org', sha256='old', text='', etag='old-etag', parser_version='old')
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        with patch.object(adapter, 'download', return_value=(b'<p>Valid grant text</p>', {'Content-Type': 'text/html'}, 'https://example.org')) as request:
            doc = adapter.fetch('https://example.org')
        request.assert_called_once_with('https://example.org')
        self.assertEqual(doc.parser_version, adapter.parser_version)
        self.assertIn('Valid grant text', doc.text)

    def test_amount_ranges_share_units(self):
        from .evidence import canonical, present
        self.assertEqual(canonical('Rs. 5–10 lakh'), canonical('INR 500000 to 1000000'))
        self.assertTrue(present('amount_min', 500000, 'Funding of Rs. 5–10 lakh'))
        self.assertTrue(present('amount_max', 1000000, 'Funding of Rs. 5–10 lakh'))

    def test_rejected_new_fact_preserves_published_value(self):
        org = Organization.objects.create(**ANRF.organization)
        call = Call(name='Grant', slug='anrf-preserve', official_url='https://example.org', documents=[])
        settings = PipelineSettings(model='test')
        doc = FetchedDocument.objects.create(url='https://example.org', sha256='preserve', text='Maximum age 35 years.')
        fields = {'grant_type': 'research_grant', 'age_max': 35}
        pipeline.apply(org, call, [doc], fields, {}, settings, 'old')
        rejected = {'age_max': {'status': 'rejected', 'value': 50, 'reason': 'unsupported'}}
        pipeline.apply(org, call, [doc], {**fields, 'age_max': None}, rejected, settings, 'new')
        self.assertEqual(Scheme.objects.get().age_max, 35)
        self.assertEqual(Extraction.objects.first().evidence['age_max']['retained_previous'], 35)

    def test_retained_amount_keeps_its_currency_and_period(self):
        org = Organization.objects.create(**ANRF.organization)
        call = Call(name='Grant', slug='anrf-funding', official_url='https://example.org', documents=[])
        settings = PipelineSettings(model='test')
        doc = FetchedDocument.objects.create(url='https://example.org', sha256='funding', text='INR 100000 total.')
        fields = {'grant_type': 'research_grant', 'amount_max': 100000, 'currency': 'INR', 'amount_period': 'total'}
        pipeline.apply(org, call, [doc], fields, {}, settings, 'old')
        rejected = {'amount_max': {'status': 'rejected', 'value': 10000}}
        pipeline.apply(org, call, [doc], {**fields, 'amount_max': None, 'currency': 'USD', 'amount_period': 'per_year'}, rejected, settings, 'new')
        scheme = Scheme.objects.get()
        self.assertEqual((scheme.amount_max, scheme.currency, scheme.amount_period), (100000, 'INR', 'total'))


class JobControlTests(TestCase):
    def setUp(self):
        from types import SimpleNamespace
        self.settings_patch = patch('catalog.jobs.PipelineSettings.load', return_value=SimpleNamespace(adapters=['anrf']))
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.original = Job.objects.create(adapter='anrf', status='failed', log='Original failure\n')

    def test_retry_preserves_history_and_deduplicates_active_jobs(self):
        from .jobs import enqueue
        retry, created = enqueue('anrf', self.original)
        duplicate, created_again = enqueue('anrf', self.original)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(retry.pk, duplicate.pk)
        self.assertEqual(retry.retry_of, self.original)
        self.assertEqual(retry.status, 'queued')
        self.original.refresh_from_db()
        self.assertEqual(self.original.log, 'Original failure\n')
        self.assertEqual(self.original.status, 'failed')

    def test_cancel_only_queued_and_disabled_adapter_rejected(self):
        from .jobs import cancel, enqueue
        with self.assertRaises(ValueError):
            enqueue('dst')
        with self.assertRaises(ValueError):
            cancel(self.original.pk)
        retry, _ = enqueue('anrf', self.original)
        cancel(retry.pk)
        retry.refresh_from_db()
        self.assertEqual(retry.status, 'cancelled')
        self.assertIsNotNone(retry.finished_at)
        self.assertTrue(enqueue('anrf', self.original)[1])

    def test_worker_recovers_interrupted_jobs_and_executes_queue(self):
        from .jobs import enqueue, execute_next
        stale = Job.objects.create(adapter='dst', status='running')
        retry, _ = enqueue('anrf', self.original)
        def run(adapter):
            self.assertEqual(adapter.job.pk, retry.pk)
            adapter.job.status = 'success'
            adapter.job.save()
            return adapter.job
        with patch.object(ANRF, 'run', run):
            self.assertEqual(execute_next().status, 'success')
        stale.refresh_from_db()
        self.assertEqual(stale.status, 'failed')
        self.assertIn('Interrupted', stale.log)
        self.assertIsNone(execute_next())

    def test_disabled_queued_adapter_fails_without_scraping(self):
        from types import SimpleNamespace
        from .jobs import enqueue, execute_next
        enqueue('anrf', self.original)
        with patch('catalog.jobs.PipelineSettings.load', return_value=SimpleNamespace(adapters=[])), patch.object(ANRF, 'run') as run:
            self.assertEqual(execute_next().status, 'failed')
        run.assert_not_called()

    def test_unexpected_exception_is_saved_and_lock_released(self):
        from .jobs import enqueue, execute_next
        enqueue('anrf', self.original)
        with patch.object(ANRF, 'run', side_effect=RuntimeError('worker error')):
            failed = execute_next()
        self.assertEqual(failed.status, 'failed')
        self.assertIn('worker error', failed.log)
        self.assertIsNone(execute_next())

    def test_queue_command_runs_only_queued_jobs_and_reports_failure(self):
        from django.core.management import call_command, CommandError
        from .jobs import enqueue
        retry, _ = enqueue('anrf', self.original)
        with patch.object(ANRF, 'run', side_effect=RuntimeError('temporary failure')):
            with self.assertRaises(CommandError):
                call_command('scrape', queued=True)
        retry.refresh_from_db()
        self.assertEqual(retry.status, 'failed')
        self.assertEqual(Job.objects.count(), 2)
        with self.assertRaises(CommandError):
            call_command('scrape', watch=True)

    def test_enqueue_command_deduplicates_without_running_adapters(self):
        from django.core.management import call_command, CommandError
        with patch.object(ANRF, 'run') as run:
            call_command('scrape', 'anrf', enqueue=True)
            call_command('scrape', 'anrf', enqueue=True)
        run.assert_not_called()
        self.assertEqual(Job.objects.filter(adapter='anrf', status='queued').count(), 1)
        with self.assertRaises(CommandError):
            call_command('scrape', enqueue=True, queued=True)
        with self.assertRaises(CommandError):
            call_command('scrape', enqueue=True, discover=True)

    def test_full_preparation_queues_sources_without_scraping(self):
        from django.core.management import call_command
        with patch.object(ANRF, 'run') as run:
            call_command('scrape', mode='full', prepare=True)
            call_command('scrape', mode='full', prepare=True)
        run.assert_not_called()
        self.assertEqual(Job.objects.filter(status='queued').count(), 1)

    def test_partial_preparation_skips_empty_and_delayed_work(self):
        from datetime import timedelta
        from django.core.management import call_command, CommandError
        from django.utils import timezone
        from .jobs import enqueue
        with self.assertRaises(CommandError) as error:
            call_command('scrape', mode='partial', prepare=True)
        self.assertEqual(error.exception.returncode, 3)
        self.assertEqual(Job.objects.count(), 1)
        job, _ = enqueue('anrf', self.original)
        job.available_at = timezone.now() + timedelta(hours=12)
        job.save()
        with self.assertRaises(CommandError) as error:
            call_command('scrape', mode='partial', prepare=True)
        self.assertEqual(error.exception.returncode, 3)
        job.available_at = timezone.now()
        job.save()
        call_command('scrape', mode='partial', prepare=True)
        job.refresh_from_db()
        self.assertEqual(job.status, 'queued')

    def test_partial_mode_never_enqueues_sources(self):
        from django.core.management import call_command
        with patch.object(ANRF, 'run') as run:
            call_command('scrape', mode='partial')
        run.assert_not_called()
        self.assertEqual(Job.objects.count(), 1)

    def test_invalid_mode_options_do_not_change_queue(self):
        from django.core.management import call_command, CommandError
        for options in ({'prepare': True}, {'mode': 'full', 'queued': True},
                        {'mode': 'full', 'concurrency': 0}, {'mode': 'partial', 'watch': True}):
            with self.subTest(options=options), self.assertRaises(CommandError):
                call_command('scrape', **options)
        self.assertEqual(Job.objects.count(), 1)

    def test_log_is_persisted_immediately(self):
        self.original.write('Fetching source')
        self.assertIn('Fetching source', Job.objects.get(pk=self.original.pk).log)

    def test_wagtail_actions_permissions_csrf_and_redirects(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission
        from django.test import Client
        from django.urls import reverse
        user = get_user_model().objects.create_user('operator', password='unused')
        user.is_staff = True
        user.save()
        user.user_permissions.add(*Permission.objects.filter(codename__in=['access_admin', 'view_job']))
        self.client.force_login(user)
        url = reverse('catalog_job_retry', args=[self.original.pk])
        denied = self.client.post(url)
        self.assertEqual(denied.status_code, 302)
        self.assertEqual(Job.objects.count(), 1)
        user.user_permissions.add(Permission.objects.get(codename='retry_job'))
        self.assertEqual(self.client.get(url).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(user)
        self.assertEqual(strict.post(url).status_code, 403)
        listing = self.client.get(reverse('wagtailsnippets_catalog_job:list'))
        self.assertContains(listing, url)
        strict.get(reverse('wagtailsnippets_catalog_job:list'))
        token = strict.cookies['csrftoken'].value
        response = strict.post(url, {'csrfmiddlewaretoken': token})
        retry = Job.objects.get(retry_of=self.original)
        self.assertRedirects(response, reverse('wagtailsnippets_catalog_job:inspect', args=[retry.pk]))
        cancel_url = reverse('catalog_job_cancel', args=[retry.pk])
        self.assertContains(self.client.get(reverse('wagtailsnippets_catalog_job:list')), cancel_url)
        self.assertEqual(self.client.post(cancel_url).status_code, 302)
        retry.refresh_from_db()
        self.assertEqual(retry.status, 'cancelled')


class RetryTimingTests(SimpleTestCase):
    def setUp(self):
        from . import http
        self.previous = http._NEXT.copy()
        http._NEXT.clear()
        self.addCleanup(http._NEXT.update, self.previous)
        self.addCleanup(http._NEXT.clear)

    def test_retry_after_seconds_and_http_date(self):
        from .http import retry_delay
        with patch('catalog.http.random.uniform', return_value=0), patch('catalog.http.time.time', return_value=0):
            self.assertEqual(retry_delay(0, {'Retry-After': '120'}), 120)
            self.assertEqual(retry_delay(0, {'Retry-After': 'Thu, 01 Jan 1970 00:02:00 GMT'}), 120)
            self.assertEqual(retry_delay(1, {'Retry-After': 'bad'}), 20)

    def test_llm_retries_share_rate_limit_cooldown(self):
        from io import BytesIO
        from urllib.error import HTTPError
        response = BytesIO(b'{"ok": true}')
        url = 'https://api.example.org/messages'
        clock = [0]
        with patch('urllib.request.urlopen', side_effect=[HTTPError(url, 429, 'Limited', {'Retry-After': '90'}, BytesIO(b'limited')), response]), \
                patch('catalog.http.time.monotonic', side_effect=lambda: clock[0]), \
                patch('catalog.http.time.sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)) as sleep:
            self.assertEqual(llm._post(url, {}, {}), {'ok': True})
        self.assertIn(90, [call.args[0] for call in sleep.call_args_list])

    def test_cooldown_shared_by_host_and_long_delays_do_not_fetch(self):
        from .http import cooldown, pace
        clock = [0]
        with patch('catalog.http.time.monotonic', side_effect=lambda: clock[0]), \
                patch('catalog.http.time.sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)) as sleep:
            cooldown('https://example.org/first', 90)
            pace('https://example.org/second')
            sleep.assert_called_once_with(90)
            cooldown('https://example.org/first', 600)
            with self.assertRaises(ValueError):
                pace('https://example.org/third')
            pace('https://other.org/')
            self.assertEqual(sleep.call_count, 1)

    def test_sleeping_request_observes_extended_cooldown(self):
        from .http import cooldown, pace
        clock, waits = [0], []
        def sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds
            if len(waits) == 1:
                cooldown('https://example.org/', 30)
        with patch('catalog.http.time.monotonic', side_effect=lambda: clock[0]), patch('catalog.http.time.sleep', side_effect=sleep):
            cooldown('https://example.org/', 10)
            pace('https://example.org/')
        self.assertEqual(waits, [10, 30])

    def test_source_retries_rate_limit_and_honors_header(self):
        from urllib.error import HTTPError
        from io import BytesIO
        response = BytesIO(b'Grant')
        response.headers, response.url = {}, 'https://example.org/grant'
        clock = [0]
        with patch('catalog.adapters.base.urlopen', side_effect=[HTTPError(response.url, 429, 'Limited', {'Retry-After': '90'}, None), response]), \
                patch('catalog.http.time.monotonic', side_effect=lambda: clock[0]), \
                patch('catalog.http.time.sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)) as sleep:
            ANRF(None).download(response.url)
        self.assertIn(90, [call.args[0] for call in sleep.call_args_list])


class JobLockTests(TransactionTestCase):
    def test_different_sources_execute_concurrently_without_recovering_live_jobs(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from django.db import connections
        from .jobs import execute_next, clear_history
        from django.utils import timezone
        jobs = [Job.objects.create(adapter=key, status='queued') for key in ('anrf', 'dst')]
        barrier = Barrier(2)
        test = self
        class Adapter:
            def __init__(self, job):
                self.job = job
            def run(self):
                barrier.wait(timeout=10)
                test.assertEqual(Job.objects.filter(status='running').count(), 2)
                with test.assertRaisesMessage(ValueError, 'A pipeline is running'):
                    clear_history(timezone.now())
                barrier.wait(timeout=10)
                self.job.status = 'success'
                self.job.save()
                return self.job
        def execute():
            try:
                return execute_next().pk
            finally:
                connections.close_all()
        with patch('catalog.jobs.ADAPTERS', {'anrf': Adapter, 'dst': Adapter}), \
                patch('catalog.jobs.PipelineSettings.load', return_value=SimpleNamespace(adapters=['anrf', 'dst'])), \
                ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(execute) for _ in jobs]
            self.assertEqual({f.result(timeout=15) for f in futures}, {j.pk for j in jobs})
        self.assertEqual(Job.objects.filter(status='success').count(), 2)

    def test_live_job_lock_protects_source_while_other_stale_jobs_are_recovered(self):
        from django.db import connection
        from types import SimpleNamespace
        from .jobs import JOB_LOCK, RUN_LOCK, execute_next
        live = Job.objects.create(adapter='anrf', status='running')
        duplicate = Job.objects.create(adapter='anrf', status='queued')
        stale = Job.objects.create(adapter='birac', status='running')
        queued = Job.objects.create(adapter='dst', status='queued')
        other = connection.copy()
        try:
            with other.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_lock_shared(%s)', [RUN_LOCK])
                cursor.execute('SELECT pg_advisory_lock(%s, %s)', [JOB_LOCK, live.pk])
            def run(adapter):
                adapter.job.status = 'success'
                adapter.job.save()
                return adapter.job
            from .adapters import ADAPTERS
            with patch('catalog.jobs.PipelineSettings.load', return_value=SimpleNamespace(adapters=['anrf', 'dst'])), \
                    patch.object(ADAPTERS['dst'], 'run', run):
                self.assertEqual(execute_next().pk, queued.pk)
            for job, status in [(live, 'running'), (duplicate, 'queued'), (stale, 'failed')]:
                job.refresh_from_db()
                self.assertEqual(job.status, status)
        finally:
            other.close()

    def test_live_executor_prevents_claiming_or_recovering_jobs(self):
        from django.db import connection
        from .jobs import RUN_LOCK, execute_next
        running = Job.objects.create(adapter='anrf', status='running')
        queued = Job.objects.create(adapter='dst', status='queued')
        other = connection.copy()
        try:
            with other.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_lock(%s)', [RUN_LOCK])
            self.assertIsNone(execute_next())
            running.refresh_from_db()
            queued.refresh_from_db()
            self.assertEqual(running.status, 'running')
            self.assertEqual(queued.status, 'queued')
        finally:
            other.close()

    def test_simultaneous_enqueue_creates_one_job(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from django.db import connections
        from .jobs import enqueue
        barrier = Barrier(2)
        def submit():
            try:
                barrier.wait(timeout=10)
                job, _ = enqueue('anrf')
                return job.pk
            finally:
                connections.close_all()
        with patch('catalog.jobs.PipelineSettings.load', return_value=SimpleNamespace(adapters=['anrf'])), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            self.assertEqual(futures[0].result(timeout=15), futures[1].result(timeout=15))
        self.assertEqual(Job.objects.count(), 1)


class LLMCacheTests(TestCase):
    def test_extraction_slots_serve_waiters_in_arrival_order(self):
        from concurrent.futures import ThreadPoolExecutor
        order = []
        def run(number):
            with llm.extraction_slot(1):
                order.append(number)
        with ThreadPoolExecutor(max_workers=3) as pool:
            with llm.extraction_slot(1):
                futures = []
                for number in range(3):
                    futures.append(pool.submit(run, number))
                    with llm._EXTRACTIONS:
                        self.assertTrue(llm._EXTRACTIONS.wait_for(
                            lambda: len(llm._waiting_extractions) == number + 1, timeout=5))
            for future in futures:
                future.result(timeout=5)
        self.assertEqual(order, [0, 1, 2])

    def test_extraction_limit_is_shared_across_sources_and_released_after_errors(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Lock
        entered, release = Event(), Event()
        lock = Lock()
        active, maximum = 0, 0
        def run():
            nonlocal active, maximum
            with llm.extraction_slot(2):
                with lock:
                    active += 1
                    maximum = max(maximum, active)
                    if active == 2:
                        entered.set()
                release.wait(timeout=5)
                with lock:
                    active -= 1
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(run) for _ in range(8)]
            try:
                self.assertTrue(entered.wait(timeout=5))
                self.assertEqual(maximum, 2)
            finally:
                release.set()
            for future in futures:
                future.result(timeout=5)
        self.assertEqual(maximum, 2)
        with self.assertRaises(ValueError), llm.extraction_slot(1):
            raise ValueError('failed extraction')
        self.assertEqual(llm._active_extractions, 0)

    def complete(self, **options):
        return llm.complete('openai', 'secret', 'model', 'prompt', {}, 'source', cache=True, **options)

    def test_result_survives_downstream_failure_and_force_refreshes(self):
        from .models import LLMRequest
        with patch('catalog.llm._openai', return_value=({'description': 'Summary'}, {'input_tokens': 20})) as request:
            data, usage = self.complete()
            data['description'] = 'Mutated downstream'
            self.assertEqual(self.complete(), ({'description': 'Summary'}, {}))
            self.assertEqual(request.call_count, 1)
            self.complete(force=True)
            self.assertEqual(request.call_count, 2)
        self.assertEqual(LLMRequest.objects.count(), 2)
        self.assertEqual(usage, {'input_tokens': 20})

    def test_changed_inputs_miss_cache(self):
        with patch('catalog.llm._openai', return_value=({'ok': True}, {})) as request:
            self.complete()
            llm.complete('openai', 'secret', 'model', 'prompt', {}, 'changed source', cache=True)
            llm.complete('openai', 'secret', 'model2', 'prompt', {}, 'source', cache=True)
            self.assertEqual(request.call_count, 3)

    def test_retry_usage_and_failed_response_are_persisted(self):
        from .models import LLMRequest
        import json
        error = json.JSONDecodeError('Invalid', 'bad', 0)
        error.usage = {'input_tokens': 10}
        with patch('catalog.llm._openai', side_effect=[error, ({'ok': True}, {'input_tokens': 20})]):
            self.assertEqual(self.complete()[1], {'input_tokens': 30})
        self.assertEqual(list(LLMRequest.objects.order_by('pk').values_list('usage', flat=True)),
                         [{'input_tokens': 10}, {'input_tokens': 20}])
        self.assertEqual(LLMRequest.objects.filter(output__isnull=True).count(), 1)

    def test_budget_counts_multibyte_input_and_schema(self):
        with patch('catalog.llm.MAX_REQUEST_BYTES', 100), patch('catalog.llm._openai') as request:
            with self.assertRaises(llm.LLMError):
                llm.complete('openai', '', '', '', {}, 'अ' * 40)
            with self.assertRaises(llm.LLMError):
                llm.complete('openai', '', '', '', {'description': 'x' * 100}, '')
            request.assert_not_called()

    def test_categorization_uses_summaries_and_subjects_only(self):
        from . import categories
        from .models import Category
        Category.objects.create(slug='natural-sciences', name='Natural sciences')
        adapter = ANRF(None)
        summary = {'description': 'Summary', 'eligibility_description': 'Researchers',
                   'subjects': ['Ecology']}
        settings = PipelineSettings(model='test', llm_secret='unused')
        with patch('catalog.llm.complete', return_value=({'subjects': [], 'categories': []}, {})) as request:
            categories.classify(settings, adapter, 'Call title', summary)
        text = request.call_args.args[5]
        for phrase in ('Summary', 'Researchers', 'Ecology', 'Call title', adapter.organization['name']):
            self.assertIn(phrase, text)
        self.assertNotIn('Source text:', text)

    def test_timeout_is_not_automatically_resent(self):
        with patch('catalog.llm.pace'), patch('catalog.llm.urllib.request.urlopen', side_effect=TimeoutError) as request:
            with self.assertRaises(llm.LLMError):
                llm._post('https://example.org', {}, {})
        self.assertEqual(request.call_count, 1)

    def test_extraction_is_reused_after_categorization_failure(self):
        adapter = ANRF(Job.objects.create(adapter='anrf'))
        call = Call(name='Call', slug='anrf-cache', documents=[], official_url='https://example.org')
        settings = PipelineSettings(model='test', llm_secret='unused')
        with (patch('catalog.llm._openai', return_value=({'description': 'Summary'}, {'input_tokens': 20})) as request,
              patch('catalog.llm.unpack', side_effect=lambda data: data),
              patch('catalog.categories.classify', side_effect=[RuntimeError('Unavailable'), ([], {}, {})])):
            with self.assertRaises(RuntimeError):
                adapter.extract_call(settings, 'prompt', {}, call, 'source')
            data, usage, _ = adapter.extract_call(settings, 'prompt', {}, call, 'source')
        self.assertEqual(request.call_count, 1)
        self.assertEqual(data['description'], 'Summary')
        self.assertEqual(usage, {})
