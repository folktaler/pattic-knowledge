from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from .models import Suggestion


class SuggestionClearTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='reviewer', password='test')
        self.user.user_permissions.add(Permission.objects.get(codename='access_admin'))
        self.client.force_login(self.user)
        self.suggestion = Suggestion.objects.create(kind='new_scheme', message='Please add this call.')
        self.url = reverse('catalog_suggestion_clear', args=[self.suggestion.pk])

    def test_requires_delete_permission(self):
        self.assertEqual(self.client.post(self.url, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)
        self.assertTrue(Suggestion.objects.filter(pk=self.suggestion.pk).exists())

    def test_clear_requires_post_and_deletes_only_selected_suggestion(self):
        self.user.user_permissions.add(Permission.objects.get(codename='delete_suggestion'))
        other = Suggestion.objects.create(kind='correction', message='Check the deadline.')
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertTrue(Suggestion.objects.filter(pk=self.suggestion.pk).exists())
        response = self.client.post(self.url)
        self.assertRedirects(response, reverse('wagtailsnippets_catalog_suggestion:list'), fetch_redirect_response=False)
        self.assertFalse(Suggestion.objects.filter(pk=self.suggestion.pk).exists())
        self.assertTrue(Suggestion.objects.filter(pk=other.pk).exists())

    def test_clear_requires_csrf_token(self):
        self.user.user_permissions.add(Permission.objects.get(codename='delete_suggestion'))
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url).status_code, 403)
        self.assertTrue(Suggestion.objects.filter(pk=self.suggestion.pk).exists())
