from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from .adapters import ADAPTERS
from .dashboard import CatalogDashboardPanel
from .models import Job, Organization, PipelineSettings, Scheme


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
        self.assertEqual({block['label']: block['value'] for block in blocks}, {'Live (published)': 2, 'Expired': 1, 'Total': 2})
        self.assertEqual(len(context['adapters']), 2)
        self.assertEqual(tiles['Closing in 7 days'], 1)
        cards = {tile['label']: tile for group in context['groups'] for tile in group['tiles']}
        self.assertEqual([block['label'] for block in cards['Awaiting editors']['blocks']],
                         ['Source changes', 'Drafts', 'Verification overdue', 'Held evidence', 'Suggestions'])
        # Jobs finished before the batch was queued are not part of it.
        self.assertEqual([(row['label'], row['done'], row['total']) for row in cards['Job queue']['progress']], [('Full pipeline', 0, 2)])
        anrf = next(row for row in context['adapters'] if row['name'] == ADAPTERS['anrf'].organization['name'])
        self.assertEqual((anrf['total'], anrf['failed'], anrf['partial'], anrf['rate']), (3, 1, 1, 66.7))
        self.assertIsNotNone(anrf['last_success'])
        never = next(row for row in context['adapters'] if row['name'] == ADAPTERS['dst'].organization['name'])
        self.assertIsNone(never['rate'])
        self.assertEqual(never['status_label'], 'Never run')

    def test_home_renders_and_sections_respect_permissions(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('wagtailadmin_home'))
        self.assertContains(response, 'Adapters enabled')
        self.assertContains(response, 'Adapter failure rates')
        limited = get_user_model().objects.create_user('editor')
        limited.user_permissions.add(*Permission.objects.filter(codename__in=['access_admin', 'view_scheme']))
        self.client.force_login(limited)
        response = self.client.get(reverse('wagtailadmin_home'))
        self.assertContains(response, 'Live (published)')
        self.assertContains(response, 'Verification overdue')
        self.assertNotContains(response, 'Held evidence')
        self.assertNotContains(response, 'Adapter failure rates')
        self.assertNotContains(response, 'Pipeline data')
