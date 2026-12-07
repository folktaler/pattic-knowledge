from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from . import llm
from .adapters import ADAPTERS
from .models import Extraction, FetchedDocument, Job, Organization, PipelineSettings, Scheme


class RecheckTests(TestCase):
    def setUp(self):
        self.settings = PipelineSettings.objects.create(adapters=[])
        self.org = Organization.objects.create(**ADAPTERS['jsps'].organization)
        self.doc = FetchedDocument.objects.create(url='https://example.org/grant', sha256='test', text='Research funding.')
        self.raw = {name: {'value': None, 'quote': ''} for name in llm.QUOTED}
        for name in ('career_stages', 'restricted_to', 'host_institution_types', 'covered_costs'):
            self.raw[name]['value'] = []
        self.raw.update(grant_type='research_grant', categories=[], applicant_rule='except',
                        applicant_countries={'value': ['JP'], 'quote': 'Japanese nationals are excluded.'},
                        work_rule='only', work_countries={'value': ['JP'], 'quote': 'Research in Japan.'})
        self.record = Extraction.objects.create(status='needs_source', model='original-model', prompt_version='old',
            raw_output=self.raw, output={'name': 'Grant', 'slug': 'jsps-test', 'official_url': self.doc.url})
        self.record.documents.add(self.doc)
        self.job = Job.objects.create(adapter='jsps', organization=self.org, status='failed', found=1, failed=1,
            log=f"jsps-test: failed: ValueError('Evidence needs review (extraction {self.record.pk}); publication withheld.')\n")

    def run_command(self, *args):
        with patch('catalog.llm.extract', side_effect=AssertionError('LLM request')), \
                patch('urllib.request.urlopen', side_effect=AssertionError('network request')), \
                patch('catalog.adapters.base.urlopen', side_effect=AssertionError('source request')):
            call_command('recheck_evidence', *args, stdout=StringIO())

    def test_dry_run_then_publish_preserves_legacy_countries_and_history(self):
        self.run_command()
        self.assertFalse(Scheme.objects.exists())
        self.assertEqual(Job.objects.count(), 1)
        self.run_command('--apply', '--enable')
        scheme = Scheme.objects.get()
        self.assertTrue(scheme.live)
        self.assertEqual((scheme.applicant_rule, scheme.applicant_countries), ('except', ['JP']))
        self.assertEqual((scheme.work_rule, scheme.work_countries), ('only', ['JP']))
        self.assertEqual(Job.objects.get(retry_of=self.job).status, 'success')
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'needs_source')
        applied = scheme.extractions.get()
        self.assertEqual(applied.model, 'original-model')
        self.assertEqual(applied.raw_output, self.raw)
        self.settings.refresh_from_db()
        self.assertIn('jsps', self.settings.adapters)
        self.run_command('--apply')
        self.assertEqual(Job.objects.count(), 2)

    def test_unsupported_deadline_is_still_held_and_adapter_not_enabled(self):
        self.raw['ends_at'] = {'value': '2027-01-31T23:59:59+05:30', 'quote': '31 January 2027'}
        self.record.raw_output = self.raw
        self.record.save()
        self.run_command('--apply', '--enable')
        self.assertFalse(Scheme.objects.exists())
        self.assertEqual(Job.objects.get(retry_of=self.job).status, 'failed')
        self.settings.refresh_from_db()
        self.assertEqual(self.settings.adapters, [])

    def test_existing_draft_is_protected(self):
        Scheme.objects.create(name='Draft', slug='jsps-test', organization=self.org, live=False)
        self.run_command('--apply', '--enable')
        self.assertEqual(Scheme.objects.get().name, 'Draft')
        self.assertFalse(Scheme.objects.get().live)
        self.assertEqual(Job.objects.get(retry_of=self.job).status, 'failed')

