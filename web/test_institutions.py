from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from catalog.models import Organization, Scheme


class InstitutionActiveTests(TestCase):
    def test_active_counts_sorting_and_destination(self):
        now = timezone.now()
        org = Organization.objects.create(name='Upcoming council', slug='upcoming-council')
        other = Organization.objects.create(name='Open council', slug='open-council')
        Scheme.objects.create(name='Open', slug='open', organization=other)
        for i in range(2):
            Scheme.objects.create(name=f'Upcoming {i}', slug=f'upcoming-{i}', organization=org,
                                  starts_at=now + timedelta(days=1))
        Scheme.objects.create(name='Closed', slug='closed', organization=org,
                              ends_at=now - timedelta(days=1))
        Scheme.objects.create(name='Draft', slug='draft', organization=org, live=False)

        for sort in ['', 'active', 'open']:
            response = self.client.get('/institutions/', {'sort': sort})
            self.assertEqual([(row.slug, row.active_count, row.total) for row in response.context['results']],
                             [('upcoming-council', 2, 3), ('open-council', 1, 1)])
            self.assertContains(response, 'href="/institutions/upcoming-council/?status=open&amp;status=upcoming"')
        for sort in ['-active', '-open']:
            response = self.client.get('/institutions/', {'sort': sort})
            self.assertEqual([row.slug for row in response.context['results']],
                             ['open-council', 'upcoming-council'])

        response = self.client.get('/institutions/upcoming-council/', {'status': ['open', 'upcoming']})
        self.assertEqual({row.slug for row in response.context['results']}, {'upcoming-0', 'upcoming-1'})
