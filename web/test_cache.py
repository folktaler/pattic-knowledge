from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from catalog.models import Organization


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class HomepageCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_anonymous_homepage_is_cached_for_ten_minutes(self):
        with patch('time.time', return_value=1800000000):
            first = self.client.get('/')
        self.assertEqual(first.status_code, 200)
        Organization.objects.create(name='New funder', slug='new-funder', live=True)
        with patch('time.time', return_value=1800000599):
            with patch('web.views.render') as render:
                cached = self.client.get('/')
            render.assert_not_called()
            self.assertEqual(cached.content, first.content)
        with patch('time.time', return_value=1800000601):
            refreshed = self.client.get('/')
        self.assertNotEqual(refreshed.content, first.content)

    def test_authenticated_homepage_bypasses_and_does_not_populate_cache(self):
        user = get_user_model().objects.create_user(username='reviewer', password='test')
        anonymous = self.client.get('/')
        self.client.force_login(user)
        response = self.client.get('/')
        self.assertContains(response, 'reviewer')
        self.assertNotEqual(response.content, anonymous.content)
        cache.clear()
        self.client.get('/')
        self.client.logout()
        response = self.client.get('/')
        self.assertNotContains(response, 'reviewer')

    def test_http_caching_disabled_on_misses_hits_and_authenticated_responses(self):
        user = get_user_model().objects.create_user(username='reviewer', password='test')
        responses = [self.client.get('/'), self.client.get('/')]
        self.client.force_login(user)
        responses.append(self.client.get('/'))
        for response in responses:
            with self.subTest(status=response.status_code):
                for directive in ['private', 'no-store', 'no-cache', 'max-age=0']:
                    self.assertIn(directive, response.headers['Cache-Control'])
