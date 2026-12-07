import json
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from catalog.models import Category, Organization, Scheme


class PublicAPITests(TestCase):
    def test_invalid_amounts_are_bad_requests_on_all_listings(self):
        for path in ['/grants/', '/institutions/council/', '/api/grants/']:
            for key in ['min', 'max']:
                for value in ['NaN', 'sNaN', 'Infinity', '-1', '1e999999', 'garbage']:
                    with self.subTest(path=path, key=key, value=value):
                        self.assertEqual(self.client.get(path, {key: value}).status_code, 400)

    def setUp(self):
        self.org = Organization.objects.create(name='Research Council', slug='council', country='IN')
        self.hidden = Organization.objects.create(name='Private', slug='private', live=False)
        self.grant = Scheme.objects.create(name='Research fellowship', slug='fellowship', organization=self.org,
            grant_type='fellowship', currency='INR', amount_max=Decimal('5000'), description='Public description')
        Scheme.objects.create(name='Draft', slug='draft', organization=self.org, live=False)
        Scheme.objects.create(name='Hidden org', slug='hidden-org', organization=self.hidden)

    def test_visibility_and_explicit_fields(self):
        data = self.client.get('/api/grants/?status=all').json()
        self.assertEqual([r['slug'] for r in data['results']], ['fellowship'])
        detail = self.client.get('/api/grants/fellowship/').json()
        self.assertEqual(detail['amount_max'], '5000.00')
        self.assertEqual(detail['description'], 'Public description')
        self.assertEqual(detail['url'], 'http://testserver' + self.grant.get_absolute_url())
        self.assertNotIn('protected_fields', detail)
        for path in ['/api/grants/draft/', '/api/grants/hidden-org/', '/api/institutions/private/']:
            self.assertEqual(self.client.get(path).status_code, 404)
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_superuser('editor', password='test'))
        self.assertEqual(self.client.get('/api/grants/draft/').status_code, 404)

    def test_filters_pagination_and_errors(self):
        Scheme.objects.create(name='Closed', slug='closed', organization=self.org, ends_at=timezone.now()-timedelta(days=1))
        self.assertEqual(self.client.get('/api/grants/').json()['total'], 1)
        data = self.client.get('/api/grants/?status=all&per_page=1&sort=name').json()
        self.assertEqual(data['total'], 2)
        self.assertIn('status=all', data['next'])
        self.assertIsNone(self.client.get(data['next']).json()['next'])
        self.assertEqual(self.client.get('/api/grants/?q=fellow&min=1000').json()['total'], 1)
        self.assertEqual(self.client.get('/api/grants/?institution=private').json()['total'], 0)
        for query in ['page=0', 'per_page=101', 'page=no', 'min=NaN', 'max=Infinity', 'status=no', 'sort=no']:
            self.assertEqual(self.client.get('/api/grants/?'+query).status_code, 400, query)
        self.assertEqual(self.client.get('/api/grants/?page=999').status_code, 404)
        self.assertEqual(self.client.post('/api/grants/').status_code, 405)
        self.assertEqual(self.client.get('/api/filters/')['Access-Control-Allow-Origin'], '*')
        self.assertEqual(self.client.get('/api/filters/').json()['base_currency'], 'INR')

    def test_category_and_institution_links(self):
        parent = Category.objects.create(name='Science', slug='science')
        child = Category.objects.create(name='Physics', slug='physics', parent=parent)
        self.grant.categories.add(child)
        self.grant.save()
        self.assertEqual(self.client.get('/api/grants/?field=science').json()['total'], 1)
        self.assertEqual(self.client.get('/api/institutions/?country=IN').json()['total'], 1)
        self.assertEqual(self.client.get('/api/institutions/council/').json()['children'], [])

    def rpc(self, method, params=None, **headers):
        return self.client.post('/mcp/', json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method,
                                                   'params': params or {}}), content_type='application/json', **headers)

    def test_active_status_defaults_and_aliases(self):
        now = timezone.now()
        Scheme.objects.create(name='Upcoming award', slug='upcoming', organization=self.org,
                              starts_at=now + timedelta(days=2), ends_at=now + timedelta(days=20))
        Scheme.objects.create(name='Closed award', slug='closed', organization=self.org,
                              ends_at=now - timedelta(days=2))
        expected = {'fellowship', 'upcoming'}
        for statuses in [None, ['active'], ['open', 'upcoming'], ['upcoming', 'open'],
                         ['active', 'open', 'upcoming']]:
            params = {'status': statuses} if statuses else {}
            with self.subTest(statuses=statuses):
                for path in ['/grants/', '/institutions/council/']:
                    response = self.client.get(path, params)
                    self.assertEqual({s.slug for s in response.context['results']}, expected)
                    self.assertEqual(response.context['selected_statuses'], {'open', 'upcoming'})
                    self.assertFalse(response.context['filtered'])
                    self.assertEqual(response.context['statuses'][0], ('open', 'Open', 1))
                    self.assertContains(response, 'type="checkbox" name="status" value="open" checked')
                    self.assertContains(response, 'type="checkbox" name="status" value="upcoming" checked')
                data = self.client.get('/api/grants/', params).json()
                self.assertEqual({s['slug'] for s in data['results']}, expected)
                self.assertEqual({s['status'] for s in data['results']}, {'open', 'upcoming'})
                result = self.rpc('tools/call', {'name': 'search_grants', 'arguments': params}).json()['result']
                self.assertFalse(result['isError'])
                self.assertEqual(result['structuredContent'], data)
        for status, expected in [('open', {'fellowship'}), ('upcoming', {'upcoming'}),
                                 ('closed', {'closed'}), ('all', {'fellowship', 'upcoming', 'closed'})]:
            with self.subTest(status=status):
                response = self.client.get('/grants/', {'status': status})
                self.assertEqual({s.slug for s in response.context['results']}, expected)
                self.assertEqual(response.context['selected_statuses'],
                                 {'open', 'upcoming', 'closed'} if status == 'all' else {status})
                self.assertTrue(response.context['filtered'])
        for statuses, expected in [(['none'], set()),
                                   (['none', 'open', 'closed'], {'fellowship', 'closed'}),
                                   (['none', 'open', 'upcoming', 'closed'], {'fellowship', 'upcoming', 'closed'})]:
            for path in ['/grants/', '/institutions/council/']:
                response = self.client.get(path, {'status': statuses})
                self.assertEqual({s.slug for s in response.context['results']}, expected)
                self.assertEqual(response.context['selected_statuses'], set(statuses) - {'none'})
        filters = self.client.get('/api/filters/').json()
        self.assertEqual(filters['status'][0], {'value': 'active', 'label': 'Active'})

    def test_active_status_counts_follow_filters_and_feeds(self):
        now = timezone.now()
        Scheme.objects.create(name='Research award', slug='upcoming', organization=self.org,
                              starts_at=now + timedelta(days=2))
        other_org = Organization.objects.create(name='Other Council', slug='other-council')
        Scheme.objects.create(name='Other award', slug='other', organization=other_org,
                              starts_at=now + timedelta(days=2))
        Scheme.objects.create(name='Research closed', slug='closed', organization=self.org,
                              ends_at=now - timedelta(days=2))
        response = self.client.get('/grants/', {'q': 'Research'})
        counts = {key: count for key, label, count in response.context['statuses']}
        self.assertEqual(counts, {'open': 1, 'upcoming': 1, 'closed': 1})
        suggestions = self.client.get('/grants/', {'q': 'Research', 'format': 'json'}).json()
        self.assertEqual({s['title'] for s in suggestions}, {'Research fellowship', 'Research award'})
        from xml.etree import ElementTree
        for params in [{'format': 'rss'}, {'format': 'rss', 'status': ['open', 'upcoming']}]:
            feed = ElementTree.fromstring(self.client.get('/grants/', params).content)
            self.assertEqual({item.findtext('title') for item in feed.findall('./channel/item')},
                             {'Research fellowship', 'Research award', 'Other award'})

    def test_mcp_lifecycle_and_api_parity(self):
        self.assertEqual(self.rpc('initialize', {'protocolVersion': '2025-11-25'}).json()['result']['protocolVersion'], '2025-11-25')
        self.assertEqual(len(self.rpc('tools/list').json()['result']['tools']), 5)
        response = self.rpc('tools/call', {'name': 'search_grants', 'arguments': {'status': ['all']}}).json()['result']
        self.assertFalse(response['isError'])
        self.assertEqual(response['structuredContent'], self.client.get('/api/grants/?status=all').json())
        self.assertEqual(self.rpc('tools/call', {'name': 'get_grant', 'arguments': {'slug': 'draft'}}).json()['result']['isError'], True)

    def test_mcp_malformed_inputs(self):
        for args in [{'page': True}, {'page': 0}, {'status': 'all'}, {'unknown': 1}, {'q': {}}]:
            self.assertTrue(self.rpc('tools/call', {'name': 'search_grants', 'arguments': args}).json()['result']['isError'])
        self.assertEqual(self.rpc('tools/call', {'name': []}).json()['error']['code'], -32602)
        self.assertEqual(self.rpc('ping', HTTP_ORIGIN='https://evil.example').status_code, 403)
        self.assertEqual(self.rpc('ping', HTTP_MCP_PROTOCOL_VERSION='bad').status_code, 400)
        self.assertEqual(self.client.get('/mcp/').status_code, 405)
        self.assertEqual(self.client.post('/mcp/', '{', content_type='application/json').json()['error']['code'], -32700)
        self.assertEqual(self.client.post('/mcp/', json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}), content_type='application/json').status_code, 202)

    def test_documentation_tables_render(self):
        from .templatetags.web import documentation_markdown
        html = documentation_markdown('| Endpoint | Description |\n| --- | --- |\n| `/api/` | Directory |')
        self.assertIn('<table>', html)
        self.assertIn('<code>/api/</code>', html)
