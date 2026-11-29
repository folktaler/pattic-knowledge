from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from .adapters import ADAPTERS
from .dashboard import CatalogDashboardPanel, token_usage
from .models import Extraction, Job, Organization, PipelineSettings, Scheme


class DashboardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('dashboard')
        self.request = RequestFactory().get('/admin/')
        self.request.user = self.user
        settings = PipelineSettings.objects.create(adapters=['anrf', 'dst'])
        PipelineSettings.objects.filter(pk=settings.pk).update(adapters=['anrf', 'dst', 'removed'])

    def test_metrics_failure_denominator_and_empty_adapters(self):
        now = timezone.now()
        org = Organization.objects.get(slug=ADAPTERS['anrf'].organization['slug'])
        Scheme.objects.create(name='Expired', slug='expired', organization=org, live=True, ends_at=now - timedelta(days=1))
        Scheme.objects.create(name='Soon', slug='soon', organization=org, live=True, ends_at=now + timedelta(days=1))
        for status in ['success', 'failed', 'partial', 'cancelled', 'queued', 'running']:
            Job.objects.create(adapter='anrf', status=status, finished_at=now if status not in ['queued', 'running'] else None)
        Job.objects.create(adapter='anrf', status='failed', finished_at=now - timedelta(days=31))
        context = CatalogDashboardPanel().get_context_data({'request': self.request})
        tiles = {tile['label']: tile.get('value') for group in context['groups'] for tile in group['tiles']}
        blocks = context['groups'][0]['tiles'][0]['blocks']
        self.assertEqual(tiles['Adapters enabled'], f'2 / {len(ADAPTERS)}')
        self.assertEqual({block['label']: block['value'] for block in blocks}, {'Open': 1, 'Closed': 1, 'Total': 2})
        self.assertEqual(len(context['adapters']), 2)
        self.assertEqual(tiles['Closing in 7 days'], 1)
        cards = {tile['label']: tile for group in context['groups'] for tile in group['tiles']}
        self.assertEqual([block['label'] for block in cards['Awaiting editors']['blocks']],
                         ['Source changes', 'Drafts', 'Verification overdue', 'Pending review', 'Suggestions'])
        # Jobs finished before the batch was queued are not part of it.
        self.assertEqual([(row['label'], row['done'], row['total']) for row in cards['Job queue']['progress']], [('Full pipeline', 0, 2)])
        anrf = next(row for row in context['adapters'] if row['name'] == ADAPTERS['anrf'].organization['name'])
        self.assertEqual((anrf['total'], anrf['failed'], anrf['partial'], anrf['rate']), (3, 1, 1, 66.7))
        self.assertIsNotNone(anrf['last_success'])
        never = next(row for row in context['adapters'] if row['name'] == ADAPTERS['dst'].organization['name'])
        self.assertIsNone(never['rate'])
        self.assertEqual(never['status_label'], 'Never run')

    def test_every_number_links_to_a_listing_with_that_count(self):
        now = timezone.now()
        org = Organization.objects.get(slug=ADAPTERS['anrf'].organization['slug'])
        Scheme.objects.create(name='Expired', slug='expired', organization=org, live=True, ends_at=now - timedelta(days=1))
        Scheme.objects.create(name='Soon', slug='soon', organization=org, live=True, ends_at=now + timedelta(days=2),
                              last_verified_at=now)
        Scheme.objects.create(name='Later', slug='later', organization=org, live=True, ends_at=now + timedelta(days=20),
                              source_review_required=True, last_verified_at=now - timedelta(days=40))
        Scheme.objects.create(name='Draft', slug='draft', organization=org, live=False, has_unpublished_changes=True)
        for status in ['success', 'failed', 'partial', 'partial', 'cancelled', 'queued', 'running']:
            Job.objects.create(adapter='anrf', status=status, finished_at=now if status not in ['queued', 'running'] else None)
        Job.objects.create(adapter='dst', status='failed', finished_at=now - timedelta(days=31))
        Job.objects.create(adapter='dst', status='queued', llm_only=True)
        context = CatalogDashboardPanel().get_context_data({'request': self.request})
        checks = []
        for group in context['groups']:
            for tile in group['tiles']:
                if isinstance(tile.get('value'), int):
                    checks.append((tile['value'], tile['url']))
                checks += [(block['value'], block['url']) for block in tile.get('blocks', [])]
                for row in tile.get('progress') or []:
                    checks += [(row['done'], row['done_url']), (row['total'], row['total_url']),
                               (row['total'] - row['done'], row['url'])]
        for row in context['adapters']:
            checks += [(row['total'], row['total_url']), (row['failed'], row['failed_url']),
                       (row['partial'], row['partial_url']), (row['failed'] + row['partial'], row['rate_url'])]
        checks += [(row['total'], row['url']) for row in context['cache']] + [(row['old'], row['old_url']) for row in context['cache']]
        self.assertGreater(len(checks), 20)
        self.client.force_login(self.user)
        for value, url in checks:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['page_obj'].paginator.count, value)

    def test_token_usage_sums_daily_requests_within_the_window(self):
        self.assertIsNone(token_usage(timezone.localdate()))
        usage = {'input_tokens': 900, 'cache_write_tokens': 100, 'cache_read_tokens': 3000, 'output_tokens': 500}
        for days in (0, 0, 2, 90):
            extraction = Extraction.objects.create(doc_kind='new_call', model='m', prompt_version='v', **usage)
            Extraction.objects.filter(pk=extraction.pk).update(created_at=timezone.now() - timedelta(days=days))
        Extraction.objects.create(doc_kind='new_call', model='m', prompt_version='v')  # Reused: no request.
        chart = token_usage(timezone.localdate())
        self.assertEqual([(col['calls'], col['tip']) for col in chart['columns']],
                         [(1, '1:Input:1K|2:Cached input:3K|3:Output:500'), (2, '1:Input:2K|2:Cached input:6K|3:Output:1K')])
        self.assertEqual([s['total'] for s in chart['series']], ['3K', '9K', '1.5K'])
        self.assertEqual([t['text'] for t in chart['ticks']], ['0', '2.5K', '5K', '7.5K', '10K'])

    def test_request_usage_includes_failed_attempts_without_publication(self):
        from .models import LLMRequest
        LLMRequest.objects.create(fingerprint='failed', output=None,
                                  usage={'input_tokens': 10, 'output_tokens': 2})
        LLMRequest.objects.create(fingerprint='success', output={'ok': True},
                                  usage={'input_tokens': 20, 'output_tokens': 3})
        chart = token_usage(timezone.localdate())
        self.assertEqual([s['total'] for s in chart['series']], ['30', '0', '5'])
        self.assertEqual(chart['columns'][0]['calls'], 2)

    def test_home_renders_and_sections_respect_permissions(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('wagtailadmin_home'))
        self.assertContains(response, 'Adapters enabled')
        self.assertContains(response, 'Pipeline outcomes by adapter')
        self.assertNotContains(response, 'LLM token usage')
        Extraction.objects.create(doc_kind='new_call', model='m', prompt_version='v', input_tokens=1, output_tokens=1)
        self.assertContains(self.client.get(reverse('wagtailadmin_home')), 'LLM token usage')
        limited = get_user_model().objects.create_user('editor')
        limited.user_permissions.add(*Permission.objects.filter(codename__in=['access_admin', 'view_scheme']))
        self.client.force_login(limited)
        response = self.client.get(reverse('wagtailadmin_home'))
        self.assertContains(response, 'Closing in 7 days')
        self.assertContains(response, 'Verification overdue')
        self.assertNotContains(response, 'Held evidence')
        self.assertNotContains(response, 'Pipeline outcomes by adapter')
        self.assertNotContains(response, 'Pipeline data')
        self.assertNotContains(response, 'LLM token usage')
