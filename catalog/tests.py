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
