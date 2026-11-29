from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Extraction, Organization, Scheme
from .review import attach_held, pending_extractions, pending_schemes


class HeldEvidenceReviewTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Funder', slug='review-funder', type='national_govt')
        self.user = get_user_model().objects.create_superuser('reviewer')

    def held(self, slug='review-call', scheme=None):
        return Extraction.objects.create(scheme=scheme, status='needs_source', output={
            'name': 'Held grant', 'slug': slug, 'official_url': 'https://example.org/call',
            'grant_type': 'research_grant', 'description': 'Verified description', 'ends_at': None},
            raw_output={'ends_at': '2027-01-01'}, evidence={
                'ends_at': {'status': 'rejected', 'reason': 'Deadline not supported by source'}})

    def form_data(self, scheme):
        form_class = Scheme.edit_handler.bind_to_model(Scheme).get_form_class()
        form = form_class(instance=scheme.get_latest_revision_as_object())
        data = {name: '' if field.prepare_value(form.initial.get(name)) is None
                else field.prepare_value(form.initial.get(name)) for name, field in form.fields.items()}
        for formset in form.formsets.values():
            for name in formset.management_form.fields:
                data[formset.management_form.add_prefix(name)] = formset.management_form.initial.get(name, '')
        return data

    def test_new_hold_becomes_unpublished_editable_draft_and_links_once(self):
        record = self.held()
        scheme = attach_held(record, self.org)
        self.assertFalse(scheme.live)
        self.assertIsNone(scheme.live_revision_id)
        self.assertTrue(scheme.has_unpublished_changes)
        self.assertEqual(scheme.description, 'Verified description')
        self.assertIsNone(scheme.ends_at)
        self.assertEqual(attach_held(record, self.org).pk, scheme.pk)
        self.assertEqual(Scheme.objects.count(), 1)
        self.assertEqual(pending_schemes(Scheme.objects.all()).get().pk, scheme.pk)
        self.assertEqual(scheme.held_evidence['rejections'][0]['value'], '2027-01-01')

    def test_existing_live_scheme_and_editorial_draft_are_not_overwritten(self):
        record = self.held()
        scheme = attach_held(record, self.org)
        scheme.description = 'Editor correction'
        scheme.save_revision(user=self.user).publish(user=self.user)
        scheme.refresh_from_db()
        held = self.held(scheme=scheme)
        scheme.description = 'Unsaved editorial draft'
        draft = scheme.save_revision(user=self.user)
        attach_held(held, self.org)
        scheme.refresh_from_db()
        self.assertTrue(scheme.live)
        self.assertEqual(scheme.description, 'Editor correction')
        self.assertEqual(scheme.latest_revision_id, draft.pk)
        self.assertTrue(scheme.pending_evidence.exists())

    def test_native_publish_resolves_holds_and_draft_does_not(self):
        record = self.held()
        scheme = attach_held(record, self.org)
        self.client.force_login(self.user)
        url = reverse('wagtailsnippets_catalog_scheme:edit', args=[scheme.pk])
        data = self.form_data(scheme)
        data['description'] = 'Reviewed description'
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertTrue(pending_extractions().filter(pk=record.pk).exists())
        scheme.refresh_from_db()
        data = self.form_data(scheme)
        data['action-publish'] = 'Publish'
        self.assertEqual(self.client.post(url, data).status_code, 302)
        scheme.refresh_from_db()
        self.assertTrue(scheme.live)
        self.assertFalse(scheme.pending_evidence.exists())
        self.assertFalse(pending_schemes(Scheme.objects.all()).exists())
        record.refresh_from_db()
        self.assertEqual(record.status, 'needs_source')  # Audit evidence remains immutable.

    def test_older_revision_cannot_acknowledge_newer_hold(self):
        scheme = attach_held(self.held(), self.org)
        revision = scheme.save_revision(user=self.user)
        fresh = self.held(scheme=scheme)
        revision.publish(user=self.user)
        self.assertEqual(list(pending_extractions()), [fresh])

    def test_stale_editor_form_is_rejected(self):
        scheme = attach_held(self.held(), self.org)
        data = self.form_data(scheme)
        self.held(scheme=scheme)
        form_class = Scheme.edit_handler.bind_to_model(Scheme).get_form_class()
        form = form_class(data={**data, 'action-publish': 'Publish'}, instance=scheme)
        self.assertFalse(form.is_valid())
        self.assertIn('Reload', str(form.non_field_errors()))

    def test_newer_success_supersedes_old_holds_and_cleanup_keeps_pending(self):
        from .jobs import clear_history
        scheme = attach_held(self.held(), self.org)
        old = scheme.extractions.get()
        Extraction.objects.create(scheme=scheme, status='applied')
        self.assertFalse(scheme.pending_evidence.exists())
        fresh = self.held(scheme=scheme)
        self.assertEqual(list(scheme.pending_evidence), [fresh])
        past = timezone.now() - timedelta(days=150)
        Extraction.objects.filter(scheme=scheme).update(created_at=past)
        # A pending hold with no later applied extraction survives history cleanup.
        Extraction.objects.filter(pk=fresh.pk).update(created_at=past + timedelta(seconds=1))
        clear_history(timezone.now() - timedelta(days=120))
        self.assertTrue(Extraction.objects.filter(pk=fresh.pk).exists())
        self.assertFalse(Extraction.objects.filter(pk=old.pk).exists())
