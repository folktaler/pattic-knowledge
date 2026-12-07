"""Persistent caching across actual discovery → download → parse paths."""
from email.message import Message
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.test import SimpleTestCase, TestCase

from .adapters.anrf import ANRF
from .adapters.listing import ListingAdapter
from .models import FetchedDocument, Job, SourceResource

URL = 'https://example.org/call'
BODY = b'<main><p>Grant rules</p><a href="/guide.pdf">Guidelines</a></main>'


def response(body=BODY, headers=None, url=URL):
    result = BytesIO(body)
    result.url = url
    result.headers = Message()
    for name, value in (headers if headers is not None else {'Content-Type': 'text/html', 'ETag': 'v1'}).items():
        result.headers[name] = value
    return result


class ResourceCacheTests(TestCase):
    def setUp(self):
        self.pacing = patch('catalog.adapters.base.pace')
        self.pacing.start()
        self.addCleanup(self.pacing.stop)

    def adapter(self, cls=ListingAdapter):
        return cls(Job.objects.create(adapter='anrf'))

    def test_discovery_revalidates_and_document_fetch_reuses_parsing(self):
        first = self.adapter()
        with patch('catalog.adapters.base.urlopen', return_value=response()) as request:
            soup, _ = first.page(URL)
            self.assertEqual(soup.select_one('a')['href'], '/guide.pdf')
            document = first.fetch(URL)
            self.assertEqual(request.call_count, 1)
        second = self.adapter()
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 304, 'Unchanged', {}, None)) as request, \
                patch.object(second, 'to_text', side_effect=AssertionError('must not reparse')):
            soup, _ = second.page(URL)
            self.assertEqual(soup.select_one('a')['href'], '/guide.pdf')
            self.assertEqual(second.fetch(URL).pk, document.pk)
            self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0].get_header('If-none-match'), 'v1')
        self.assertEqual(bytes(SourceResource.objects.get().body), BODY)
        self.assertIn('304', Job.objects.get(pk=second.job.pk).log)
        self.assertIn('reusing parsed text', second.job.log)

    def test_last_modified_and_304_headers_are_preserved_case_insensitively(self):
        headers = {'content-type': 'text/html', 'last-modified': 'Wed, 25 Nov 2026 00:00:00 GMT', 'X-WP-TotalPages': '3'}
        with patch('catalog.adapters.base.urlopen', return_value=response(headers=headers)):
            self.adapter().download(URL)
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 304, 'Unchanged', {'etag': 'v2'}, None)) as request:
            body, info, _ = self.adapter().download(URL)
        self.assertEqual(request.call_args.args[0].get_header('If-modified-since'), headers['last-modified'])
        self.assertEqual(info.get('Content-Type'), 'text/html')
        self.assertEqual(info.get('X-WP-TotalPages'), '3')
        self.assertEqual(info.get('ETag'), 'v2')
        self.assertEqual(body, BODY)
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 304, 'Unchanged', {}, None)) as request:
            self.adapter().download(URL)
        self.assertEqual(request.call_args.args[0].get_header('If-none-match'), 'v2')

    def test_identical_pdf_bytes_skip_expensive_parser_without_validators(self):
        headers = {'Content-Type': 'application/pdf'}
        with patch('catalog.adapters.base.urlopen', side_effect=lambda request, **kw: response(b'%PDF-example', headers)), \
                patch('catalog.text.document_text', return_value='--- Page 1 ---\nGrant rules') as parse:
            first = self.adapter().fetch(URL)
            second = self.adapter().fetch(URL)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(SourceResource.objects.count(), 1)

    def test_changed_bytes_are_parsed_but_unchanged_text_keeps_document_identity(self):
        with patch('catalog.adapters.base.urlopen', return_value=response()):
            first = self.adapter().fetch(URL)
        changed = BODY.replace(b'Grant rules', b'Grant   rules')
        with patch('catalog.adapters.base.urlopen', return_value=response(changed)):
            second = self.adapter().fetch(URL)
        self.assertEqual(first.pk, second.pk)
        self.assertNotEqual(first.body_sha256, second.body_sha256)
        with patch('catalog.adapters.base.urlopen', return_value=response(b'<main>Different rules</main>')):
            third = self.adapter().fetch(URL)
        self.assertNotEqual(first.pk, third.pk)
        self.assertEqual(FetchedDocument.objects.count(), 2)
        self.assertEqual(bytes(SourceResource.objects.get().body), b'<main>Different rules</main>')

    def test_parser_upgrade_reparses_cached_bytes_after_304(self):
        with patch('catalog.adapters.base.urlopen', return_value=response()):
            old = self.adapter().fetch(URL)
        adapter = self.adapter()
        with patch('catalog.adapters.base.TEXT_VERSION', 'new-parser'), \
                patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 304, 'Unchanged', {}, None)) as request, \
                patch.object(adapter, 'to_text', wraps=adapter.to_text) as parse:
            new = adapter.fetch(URL)
        self.assertEqual(parse.call_count, 1)
        self.assertNotEqual(old.parser_version, new.parser_version)
        self.assertEqual(request.call_args.args[0].get_header('If-none-match'), 'v1')

    def test_changed_selector_reparses_even_when_bytes_are_identical(self):
        source = b'<aside>Other rules</aside><main>Grant rules</main>'
        with patch('catalog.adapters.base.urlopen', return_value=response(source)):
            first = self.adapter().fetch(URL)
        second = self.adapter()
        second.content = 'aside'
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 304, 'Unchanged', {}, None)):
            changed = second.fetch(URL)
        self.assertEqual(first.text, 'Grant rules')
        self.assertEqual(changed.text, 'Other rules')

    def test_redirect_or_content_type_change_reparses_identical_bytes(self):
        with patch('catalog.adapters.base.urlopen', return_value=response()):
            original = self.adapter().fetch(URL)
        for headers, final in [({'Content-Type': 'text/html'}, 'https://other.org/call'),
                               ({'Content-Type': 'text/plain'}, URL)]:
            adapter = self.adapter()
            with patch('catalog.adapters.base.urlopen', return_value=response(headers=headers, url=final)), \
                    patch.object(adapter, 'to_text', wraps=adapter.to_text) as parse:
                document = adapter.fetch(URL)
            self.assertEqual(parse.call_count, 1)
            self.assertNotEqual(original.text, document.text)

    def test_errors_do_not_replace_cache_or_silently_serve_stale_data(self):
        with patch('catalog.adapters.base.urlopen', return_value=response()):
            self.adapter().fetch(URL)
        cached = SourceResource.objects.get()
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 404, 'Missing', {}, None)), self.assertRaises(HTTPError):
            self.adapter().download(URL)
        cached.refresh_from_db()
        self.assertEqual(bytes(cached.body), BODY)
        self.assertEqual(FetchedDocument.objects.count(), 1)

    def test_304_without_cached_body_fails(self):
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 304, 'Unchanged', {}, None)), self.assertRaises(HTTPError):
            self.adapter().download(URL)
        self.assertFalse(SourceResource.objects.exists())

    def test_browser_response_is_rendered_again_and_identical_dom_skips_parsing(self):
        adapter = self.adapter()
        with patch('catalog.adapters.base.urlopen', side_effect=HTTPError(URL, 403, 'Blocked', {}, None)), \
                patch.object(adapter, 'browser_download', return_value=(BODY, {'Content-Type': 'text/html'}, URL)):
            first = adapter.fetch(URL)
        self.assertTrue(SourceResource.objects.get().rendered)
        again = self.adapter()
        with patch('catalog.adapters.base.urlopen', side_effect=AssertionError('must re-render, not validate origin HTML')), \
                patch.object(again, 'browser_download', return_value=(BODY, {'Content-Type': 'text/html'}, URL)) as render, \
                patch.object(again, 'to_text', side_effect=AssertionError('must reuse parsed text')):
            self.assertEqual(again.fetch(URL).pk, first.pk)
        render.assert_called_once_with(URL)

    def test_post_requests_are_refetched_and_separated_by_method_and_body(self):
        with patch('catalog.adapters.base.urlopen', side_effect=lambda request, **kw: response(headers={'Content-Type': 'application/json', 'ETag': 'v1'})) as request:
            self.adapter().download(URL, data=b'{}')
            self.adapter().download(URL, data=b'{}')
            self.assertNotIn('If-none-match', request.call_args.args[0].headers)
            self.assertEqual(request.call_args.args[0].get_method(), 'POST')
            adapter = self.adapter()
            adapter.download(URL, data=b'{"page": 2}')
            adapter.download(URL)
        self.assertEqual(request.call_count, 4)
        self.assertEqual(SourceResource.objects.count(), 3)

    def test_wagtail_cache_inspection_does_not_load_or_expose_binary_bodies(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from django.urls import reverse
        with patch('catalog.adapters.base.urlopen', return_value=response(b'BINARY-BODY-SENTINEL')):
            self.adapter().download(URL)
        resource = SourceResource.objects.get()
        user = get_user_model().objects.create_user('cache-reader')
        user.user_permissions.add(*Permission.objects.filter(codename__in=['access_admin', 'view_sourceresource']))
        self.client.force_login(user)
        with CaptureQueriesContext(connection) as queries:
            listing = self.client.get(reverse('wagtailsnippets_catalog_sourceresource:list'))
        self.assertContains(listing, URL)
        self.assertFalse(any('"catalog_sourceresource"."body"' in query['sql'] for query in queries))
        detail = self.client.get(reverse('wagtailsnippets_catalog_sourceresource:inspect', args=[resource.pk]))
        self.assertContains(detail, resource.sha256)
        self.assertNotContains(detail, 'BINARY-BODY-SENTINEL')

    def test_india_alliance_uses_shared_post_cache_and_virtual_document_urls(self):
        import json
        from .adapters import ADAPTERS
        IndiaAllianceAdapter = ADAPTERS['indiaalliance']
        data = {'extras': {'Data': [{'Title': 'Fellowship', 'All_Content_Information': [
            {'Content_Title': 'ECF', 'Content_Body': '<p>Grant rules</p>'}]}]}}
        with patch('catalog.adapters.base.urlopen', side_effect=lambda request, **kw: response(json.dumps(data).encode(), {'Content-Type': 'application/json'}, IndiaAllianceAdapter.api)) as request:
            for llm_only in (False, False, True):
                adapter = self.adapter(IndiaAllianceAdapter)
                adapter.job.llm_only = llm_only
                call, = adapter.calls()
                document, = adapter.documents(call)
                self.assertEqual(document.text, 'Grant rules')
                self.assertTrue(document.url.endswith('?tab=ECF'))
        self.assertEqual(request.call_count, 2)
        self.assertEqual(SourceResource.objects.count(), 1)
        self.assertEqual(FetchedDocument.objects.count(), 1)


class DiscoveryCacheTests(SimpleTestCase):
    def test_discovery_can_download_and_parse_without_database_access(self):
        with patch('catalog.adapters.base.pace'), patch('catalog.adapters.base.urlopen', return_value=response()):
            doc = ANRF(None).fetch(URL)
        self.assertIsNone(doc.pk)
        self.assertIn('Grant rules', doc.text)
