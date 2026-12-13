from copy import deepcopy
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from . import pipeline
from .adapters import Call
from .adapters.anrf import ANRF
from .editorial import FUNDING
from .models import Category, Extraction, FetchedDocument, Organization, PipelineSettings, Scheme


class EditorialFixture(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(**ANRF.organization)
        self.call = Call(name='Research grant', slug='anrf-test-2026', documents=['https://example.org/call'],
                         official_url='https://example.org/call')
        self.doc = FetchedDocument.objects.create(url=self.call.official_url, sha256='one', text='Original source')
        self.fields = {'grant_type': 'research_grant', 'excerpt': 'Original', 'description': 'Source description',
                       'categories': [], 'age_max': 35,
                       'amount_max': 1000, 'currency': 'INR', 'amount_period': 'total'}
        self.settings = PipelineSettings(model='test', llm_secret='unused')
        self.apply()
        self.scheme = Scheme.objects.get()
        self.user = get_user_model().objects.create_superuser('editor', 'editor@example.org', 'unused')

    def apply(self, fields=None, docs=None, version='v1'):
        return pipeline.apply(self.org, self.call, docs or [self.doc], fields or self.fields, {}, self.settings, version)

    def edit(self, **values):
        self.scheme.refresh_from_db()
        for name, value in values.items():
            setattr(self.scheme, name, value)
        revision = self.scheme.save_revision(user=self.user)
        revision.publish(user=self.user)
        self.scheme.refresh_from_db()
        return revision


class EditorialOwnershipTests(EditorialFixture):
    def test_published_text_and_numeric_corrections_survive_changed_extractions(self):
        self.assertEqual(self.scheme.protected_fields, [])
        self.edit(description='Editorial rewrite', age_max=40, amount_max=2000)
        self.assertEqual(set(self.scheme.protected_fields), {'description', 'age_max'} | FUNDING)
        self.apply({**self.fields, 'description': 'LLM paraphrase', 'age_max': 36, 'amount_max': 500, 'currency': 'USD', 'amount_period': 'per_year', 'excerpt': 'Updated source summary'})
        self.scheme.refresh_from_db()
        self.assertEqual(self.scheme.description, 'Editorial rewrite')
        self.assertEqual(self.scheme.age_max, 40)
        self.assertEqual((self.scheme.amount_max, self.scheme.currency, self.scheme.amount_period), (2000, 'INR', 'total'))
        self.assertEqual(self.scheme.excerpt, 'Updated source summary')
        self.assertEqual(Extraction.objects.first().output['description'], 'LLM paraphrase')
        self.assertFalse(self.scheme.source_review_required)

    def test_browser_line_endings_do_not_mark_untouched_text_as_edited(self):
        self.apply({**self.fields, 'description': 'Paragraph one\n\nParagraph two'})
        self.scheme.refresh_from_db()
        self.scheme.description = 'Paragraph one\r\n\r\nParagraph two'
        self.scheme.save_revision(user=self.user).publish(user=self.user)
        self.assertEqual(Scheme.objects.get().protected_fields, [])

    def test_draft_protection_is_not_live_until_publish(self):
        self.scheme.description = 'Draft correction'
        draft = self.scheme.save_revision(user=self.user)
        self.scheme.refresh_from_db()
        self.assertEqual(self.scheme.description, 'Source description')
        self.assertEqual(self.scheme.protected_fields, [])
        self.assertIn('description', draft.content['protected_fields'])
        with self.assertRaises(ValueError):
            self.apply()
        draft.publish(user=self.user)
        self.scheme.refresh_from_db()
        self.assertIn('description', self.scheme.protected_fields)

    def test_categories_keep_editor_ownership(self):
        category = Category.objects.create(name='Science', slug='science')
        self.scheme.categories.set([category])
        self.scheme.save_revision(user=self.user).publish(user=self.user)
        self.apply({**self.fields, 'categories': []})
        self.scheme.refresh_from_db()
        self.assertEqual(list(self.scheme.categories.all()), [category])
        self.assertIn('categories', self.scheme.protected_fields)

    def form_data(self):
        form_class = Scheme.edit_handler.bind_to_model(Scheme).get_form_class()
        self.scheme.refresh_from_db()
        self.scheme = self.scheme.get_latest_revision_as_object()
        form = form_class(instance=self.scheme)
        data = {}
        for name, field in form.fields.items():
            prepared = field.prepare_value(form.initial.get(name))
            data[name] = '' if prepared is None else prepared
        for formset in form.formsets.values():
            for name, field in formset.management_form.fields.items():
                data[formset.management_form.add_prefix(name)] = formset.management_form.initial.get(name, '')
        return form_class, data

    def test_native_form_accepts_proposal_and_keeps_protection(self):
        self.edit(description='Editorial rewrite')
        self.apply({**self.fields, 'description': 'Paraphrase'}, version='new-prompt')
        self.scheme.refresh_from_db()
        self.assertFalse(self.scheme.source_review_required)
        changed = FetchedDocument.objects.create(url=self.doc.url, sha256='two', text='New rules')
        self.apply({**self.fields, 'description': 'Source proposal'}, docs=[changed])
        self.scheme.refresh_from_db()
        self.assertTrue(self.scheme.source_review_required)
        form_class, data = self.form_data()
        data.update({'action-publish': 'accept', 'source-description': 'source'})
        form = form_class(data=data, instance=self.scheme)
        self.assertTrue(form.is_valid(), form.errors)
        instance = form.save(commit=False)
        instance.save_revision(user=self.user).publish(user=self.user)
        self.scheme.refresh_from_db()
        self.assertEqual(self.scheme.description, 'Source proposal')
        self.assertIn('description', self.scheme.protected_fields)
        self.assertFalse(self.scheme.source_review_required)
        self.apply({**self.fields, 'description': 'Another paraphrase'}, docs=[changed], version='another-prompt')
        self.scheme.refresh_from_db()
        self.assertEqual(self.scheme.description, 'Source proposal')
        self.assertFalse(self.scheme.source_review_required)

    def test_native_publish_and_resume_controls_use_the_live_revision_baseline(self):
        self.client.force_login(self.user)
        url = reverse('wagtailsnippets_catalog_scheme:edit', args=[self.scheme.pk])
        _, data = self.form_data()
        data.update(description='Published from UI', **{'action-publish': 'Publish'})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.scheme.refresh_from_db()
        self.assertEqual(self.scheme.protected_fields, ['description'])
        self.assertEqual(self.scheme.description, 'Published from UI')
        self.apply({**self.fields, 'description': 'Updated source'})
        _, data = self.form_data()
        data.update(protected_fields=[], **{'action-publish': 'Publish'})
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.apply({**self.fields, 'description': 'Updated source'})
        self.scheme.refresh_from_db()
        self.assertEqual(self.scheme.description, 'Updated source')
        self.assertEqual(self.scheme.protected_fields, [])

    def test_restoring_old_revision_preserves_editor_ownership(self):
        old = self.scheme.live_revision
        self.edit(description='Correction')
        restored = old.as_object()
        restored.save_revision(user=self.user, previous_revision=old).publish(user=self.user)
        self.scheme.refresh_from_db()
        self.assertIn('description', self.scheme.protected_fields)
        self.apply({**self.fields, 'description': 'Reworded source'})
        self.assertEqual(Scheme.objects.get().description, self.fields['description'])

    def test_native_form_rejects_stale_proposals_and_partial_funding_unprotection(self):
        self.edit(description='Editorial rewrite', amount_max=2000)
        form_class, data = self.form_data()
        data.update({'action-publish': 'accept', 'source-description': 'source', 'source_extraction_id': 0})
        form = form_class(data=data, instance=self.scheme)
        self.assertFalse(form.is_valid())
        self.assertIn('Reload', str(form.non_field_errors()))
        data.update({'action-publish': '', 'protected_fields': ['amount_max']})
        form = form_class(data=data, instance=self.scheme)
        self.assertFalse(form.is_valid())
        self.assertIn('protected_fields', form.errors)

    def test_source_proposals_are_escaped(self):
        self.edit(description='Editorial rewrite')
        self.apply({**self.fields, 'description': '<script>unsafe proposal</script>'})
        self.client.force_login(self.user)
        page = self.client.get(reverse('wagtailsnippets_catalog_scheme:edit', args=[self.scheme.pk]))
        self.assertContains(page, '&lt;script&gt;unsafe proposal&lt;/script&gt;')
        self.assertNotContains(page, '<script>unsafe proposal</script>')

    def test_imported_identity_cannot_change(self):
        self.scheme.slug = 'changed-identity'
        with self.assertRaises(ValidationError):
            self.scheme.save_revision(user=self.user)

    def test_legacy_backfill_and_old_drafts_preserve_corrections(self):
        import importlib
        from django.db.migrations.executor import MigrationExecutor
        Scheme.objects.filter(pk=self.scheme.pk).update(description='Existing correction')
        state = MigrationExecutor(connection).loader.project_state([
            ('catalog', '0013_scheme_protected_fields_and_more')])
        # This test runs against today's schema, where the obsolete converted
        # amount column has been removed. It is unrelated to field ownership.
        state.remove_field('catalog', 'scheme', 'amount_max_base')
        historical = state.apps
        migration = importlib.import_module('catalog.migrations.0013_scheme_protected_fields_and_more')
        migration.protect_existing_corrections(historical, SimpleNamespace(connection=connection))
        self.scheme.refresh_from_db()
        self.assertIn('description', self.scheme.protected_fields)
        old = deepcopy(self.scheme.live_revision.content)
        old.pop('protected_fields')
        old.pop('source_review_required')
        old['excerpt'] = 'Old pending draft correction'
        restored = self.scheme.with_content_json(old)
        self.assertTrue({'description', 'excerpt'} <= set(restored.protected_fields))
        self.apply({**self.fields, 'description': 'New generated description'})
        self.assertEqual(Scheme.objects.get().description, 'Existing correction')


class BulkReviewTests(EditorialFixture):
    """Approve and Dismiss bulk actions on the scheme listing."""

    def flag(self, **fields):
        """Protect the description and funding, then change the source so the scheme needs review."""
        self.edit(description='Editorial rewrite', amount_max=2000)
        changed = FetchedDocument.objects.create(url=self.doc.url, sha256='two', text='New rules')
        self.apply({**self.fields, 'description': 'Source proposal', 'amount_max': 500, 'currency': 'USD', **fields},
                   docs=[changed])
        self.scheme.refresh_from_db()
        self.assertTrue(self.scheme.source_review_required)

    def bulk(self, action, *schemes):
        from urllib.parse import urlencode
        self.client.force_login(self.user)
        url = reverse('wagtail_bulk_action', args=('catalog', 'scheme', action))
        url += '?' + urlencode([('id', s.pk) for s in schemes] + [('next', '/admin/')])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        response = self.client.post(url, follow=True)
        self.scheme.refresh_from_db()
        return page, response

    def test_approve_takes_source_values_and_publishes(self):
        self.flag()
        page, _ = self.bulk('approve', self.scheme)
        self.assertContains(page, 'taking source Description')
        self.assertEqual(self.scheme.description, 'Source proposal')
        self.assertEqual((self.scheme.amount_max, self.scheme.currency), (500, 'USD'))
        self.assertFalse(self.scheme.source_review_required)
        self.assertFalse(self.scheme.has_unpublished_changes)
        self.assertIn('description', self.scheme.protected_fields)
        self.assertEqual(self.scheme.live_revision.user, self.user)

    def test_approve_publishes_editorial_draft(self):
        self.scheme.excerpt = 'Draft excerpt'
        self.scheme.save_revision(user=self.user)
        self.bulk('approve', self.scheme)
        self.assertEqual(self.scheme.excerpt, 'Draft excerpt')
        self.assertFalse(self.scheme.has_unpublished_changes)

    def test_dismiss_keeps_current_values(self):
        self.flag()
        page, _ = self.bulk('dismiss', self.scheme)
        self.assertContains(page, 'keep current Description')
        self.assertEqual(self.scheme.description, 'Editorial rewrite')
        self.assertEqual((self.scheme.amount_max, self.scheme.currency), (2000, 'INR'))
        self.assertFalse(self.scheme.source_review_required)
        self.assertIn('description', self.scheme.protected_fields)

    def test_ineligible_schemes_are_skipped(self):
        from .review import bulk_review
        # Nothing pending.
        page, response = self.bulk('approve', self.scheme)
        self.assertContains(page, 'nothing to approve')
        self.assertContains(response, 'Skipped 1')
        # Dismiss never publishes an unreviewed draft.
        self.flag()
        self.scheme.excerpt = 'Draft excerpt'
        self.scheme.save_revision(user=self.user)
        self.bulk('dismiss', self.scheme)
        self.assertTrue(self.scheme.source_review_required)
        self.assertNotEqual(self.scheme.excerpt, 'Draft excerpt')
        # Held evidence always goes through the editor.
        Extraction.objects.create(scheme=self.scheme, status='needs_source', output={}, evidence={})
        with self.assertRaisesRegex(ValueError, 'held source evidence'):
            bulk_review(self.scheme, 'approve', self.user)

    def test_invalid_source_values_are_skipped(self):
        self.flag(age_max=None)
        self.edit(age_min=30)
        self.apply({**self.fields, 'description': 'Source proposal', 'age_min': 50, 'age_max': 40},
                   docs=[FetchedDocument.objects.create(url=self.doc.url, sha256='three', text='Newer rules')])
        self.scheme.refresh_from_db()
        _, response = self.bulk('approve', self.scheme)
        self.assertContains(response, 'Maximum age is below the minimum')
        self.assertTrue(self.scheme.source_review_required)
        self.assertEqual(self.scheme.description, 'Editorial rewrite')

    def test_bulk_publish_requires_publish_permission(self):
        from django.contrib.auth.models import Permission
        self.flag()
        editor = get_user_model().objects.create_user('viewer', password='unused')
        editor.user_permissions.add(*Permission.objects.filter(codename__in=['access_admin', 'view_scheme', 'change_scheme']))
        self.user = editor
        self.bulk('approve', self.scheme)
        self.assertTrue(self.scheme.source_review_required)
