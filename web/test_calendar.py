from datetime import datetime

from django.test import TestCase
from django.utils import timezone

from catalog.models import Organization, Scheme


class CalendarFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name='Research Council', slug='council')
        cls.other = Organization.objects.create(name='Other Council', slug='other')
        cls.start = timezone.make_aware(datetime(2020, 6, 10))
        cls.end = timezone.make_aware(datetime(2020, 6, 20))
        cls.grant = Scheme.objects.create(
            name='Research fellowship', slug='fellowship', organization=cls.org,
            grant_type='fellowship', starts_at=cls.start, ends_at=cls.end,
            currency='INR', amount_max=5000,
        )
        cls.second = Scheme.objects.create(
            name='Other research grant', slug='other-grant', organization=cls.other,
            grant_type='research', ends_at=cls.end,
        )
        Scheme.objects.create(name='Undated', slug='undated', organization=cls.org)
        Scheme.objects.create(name='Outside month', slug='outside', organization=cls.org,
                              ends_at=timezone.make_aware(datetime(2020, 8, 10)))
        Scheme.objects.create(name='Draft', slug='draft', organization=cls.org,
                              ends_at=cls.end, live=False)

    def calendar(self, **filters):
        return self.client.get('/calendar/', {'month': '2020-06', **filters})

    def events(self, response):
        return [(kind, scheme.pk) for week in response.context['weeks']
                for day, events in week for kind, scheme in events]

    def test_historical_calls_and_month_scoped_counts(self):
        response = self.calendar()
        self.assertCountEqual(self.events(response), [
            ('opens', self.grant.pk), ('closes', self.grant.pk), ('closes', self.second.pk),
        ])
        self.assertEqual(response.context['counts'], {'opens': 1, 'closes': 2})
        self.assertEqual(response.context['selected_statuses'], {'open', 'upcoming', 'closed'})
        self.assertFalse(response.context['filtered'])
        institutions = next(f for f in response.context['facets'] if f.key == 'institution')
        self.assertEqual({o['value']: o['count'] for o in institutions.options}, {'council': 1, 'other': 1})

    def test_shared_filters_and_disjunctive_counts(self):
        response = self.calendar(institution='council', type='fellowship', q='research', min='4000')
        self.assertCountEqual(self.events(response), [('opens', self.grant.pk), ('closes', self.grant.pk)])
        self.assertTrue(response.context['filtered'])
        self.assertEqual(self.events(self.calendar(institution='council', max='4000')), [])
        response = self.calendar(institution='council')
        institutions = next(f for f in response.context['facets'] if f.key == 'institution')
        self.assertEqual({o['value'] for o in institutions.options}, {'council', 'other'})

    def test_explicit_status_and_empty_selection(self):
        self.assertEqual(self.events(self.calendar(status='open')), [])
        self.assertEqual(self.events(self.calendar(status='none')), [])
        self.assertEqual(len(self.events(self.calendar(status=['none', 'closed']))), 3)

    def test_calendar_is_not_paginated(self):
        Scheme.objects.bulk_create([
            Scheme(name=f'Grant {i}', slug=f'grant-{i}', organization=self.org, ends_at=self.end)
            for i in range(35)
        ])
        self.assertEqual(self.calendar().context['counts']['closes'], 37)

    def test_search_suggestions_keep_calendar_filters(self):
        response = self.calendar(format='json', q='research', institution='council')
        self.assertEqual([item['title'] for item in response.json()], [self.grant.name])

    def test_navigation_and_form_preserve_state(self):
        response = self.calendar(institution=['council', 'other'])
        self.assertContains(response, 'name="month" value="2020-06"')
        self.assertContains(response, '?month=2020-05&amp;institution=council&amp;institution=other')
        self.assertContains(response, '?month=2020-07&amp;institution=council&amp;institution=other')
        self.assertContains(response, 'href="?institution=council&amp;institution=other">Today')
        self.assertContains(response, 'href="/calendar/?month=2020-06">Clear all')

    def test_invalid_funding_filters(self):
        for filters in [{'min': 'invalid'}, {'currency': 'invalid'}]:
            with self.subTest(filters=filters):
                self.assertEqual(self.calendar(**filters).status_code, 400)
