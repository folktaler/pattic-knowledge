import hashlib
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from catalog.models import InformationPage, PipelineSettings

from . import menu, pdf, public
from .choices import KIND_PATHS, Kind
from .models import Contributor, Credit, DueDate, JobListing, KnowledgeItem, LawArea
from .templatetags.pattic import FIRST, IN_FOOTER, LANGUAGES, REQUESTED, new_tab


@contextmanager
def browser_page(html, device=None, answers=()):
    """A page of the site in a real browser, with its styles and scripts and no way out. answers: {URL without its query: function(route)}."""
    from playwright.sync_api import sync_playwright

    def answer(route):
        url = urlsplit(route.request.url)
        if found := dict(answers).get(f'{url.scheme}://{url.netloc}{url.path}'):
            found(route)
        elif url.netloc != 'testserver':
            route.abort()
        elif url.path.startswith('/static/'):
            route.fulfill(path=finders.find(url.path.removeprefix('/static/')))
        else:
            route.fulfill(body=html, content_type='text/html')

    with tempfile.TemporaryDirectory() as home, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which('chromium'), args=['--no-sandbox'], env={
            **os.environ, 'HOME': home, 'XDG_CONFIG_HOME': home, 'XDG_CACHE_HOME': home})
        page = browser.new_context(color_scheme='light', **(playwright.devices[device] if device else {})).new_page()
        page.route('**/*', answer)
        page.goto('http://testserver/')
        yield page
        browser.close()


class SiteTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        cls.fcra = LawArea.objects.create(name='FCRA', slug='fcra', aliases=['Foreign Contribution'])
        cls.gst = LawArea.objects.create(name='GST', slug='gst')
        cls.org = Contributor.objects.create(kind='organisation', name='Helpful Trust', slug='helpful-trust')
        cls.person = Contributor.objects.create(kind='person', name='Asha Rao', slug='asha-rao', parent=cls.org)
        cls.flagged = Contributor.objects.create(kind='person', name='Unchecked Name', slug='unchecked-name', parent=cls.org,
                                                 needs_review=True)
        cls.qa = cls.item('qa', 'Can a trust use FCRA funds abroad?', 'answer', law_area=cls.fcra, credited=[cls.person, cls.flagged],
                          sections_cited=['Section 7'], source='forum', source_id='1', answered_at=timezone.now(),
                          asked_at=timezone.now() - timedelta(days=2))
        cls.news = cls.item('announcement', 'New GST rules', 'news', law_area=cls.gst, credited=[cls.org], source='newsletter',
                            source_id='post-1', published_at=timezone.now() - timedelta(days=5))
        cls.deadline = cls.item('deadline', 'FC-4 annual return', 'fc-4', law_area=cls.fcra, applies_to='Every FCRA holder',
                                source='library', source_id='page-1#fc-4',
                                dates=[(-40, 'Last year'), (10, 'This year'), (375, 'Next year')])
        cls.course = cls.item('course', 'Basics of GST', 'gst-basics', law_area=cls.gst, credited=[cls.org])

    @staticmethod
    def item(kind, title, slug, *, credited=(), dates=(), status='current', live=True, **fields):
        item = KnowledgeItem(kind=kind, title=title, slug=slug, status=status, live=live,
                             summary=fields.pop('summary', f'Summary of {slug}.'),
                             source_url=fields.pop('source_url', f'https://source.example/{slug}'), **fields)
        item.credits = [Credit(contributor=contributor) for contributor in credited]
        item.due_dates = [DueDate(due_on=timezone.localdate() + timedelta(days=days), label=label) for days, label in dates]
        item.save()
        return item

    def ld(self, response):
        return [json.loads(part.split('</script>')[0])
                for part in response.content.decode().split('<script type="application/ld+json">')[1:]]

    def slugs(self, url, **params):
        return [row['slug'] for row in self.client.get(url, params).json()['results']]

    def rpc(self, method, **params):
        return self.client.post('/mcp/knowledge/', json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}),
                                content_type='application/json')

    def tool(self, name, **arguments):
        return self.rpc('tools/call', name=name, arguments=arguments).json()['result']


class HiddenRecordTests(SiteTestCase):
    """What waits for an editor appears nowhere: not on a page, in the sitemap, in the API or in MCP."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        shared = {'law_area': cls.fcra, 'credited': [cls.org], 'source': 'forum', 'answered_at': timezone.now(),
                  'dates': [(3, 'Secret period')]}
        cls.hidden = [cls.item('', 'Secret unplaced', 'secret-unplaced', source_id='90', **shared),
                      cls.item('qa', 'Secret draft', 'secret-draft', live=False, source_id='91', **shared),
                      cls.item('deadline', 'Secret unreviewed', 'secret-unreviewed', status='needs_review', source_id='92', **shared)]
        cls.draft_law = LawArea.objects.create(name='Secret law', slug='secret-law', live=False)
        cls.draft_contributor = Contributor.objects.create(kind='person', name='Secret person', slug='secret-person', live=False)
        cls.placed = cls.item('qa', 'On a draft law', 'on-a-draft-law', law_area=cls.draft_law, credited=[cls.draft_contributor])

    def assertHidden(self, response):
        self.assertEqual(response.status_code, 200)
        text = response.content.decode().lower()
        for word in ['secret', 'unchecked']:
            self.assertNotIn(word, text)

    def test_record_law_and_contributor_pages_are_missing(self):
        urls = [f'/{path}/{item.slug}/' for item in self.hidden for path in KIND_PATHS.values()]
        for url in [*urls, '/law/secret-law/', '/contributors/secret-person/', '/contributors/unchecked-name/']:
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_lists_pages_and_the_sitemap_do_not_mention_them(self):
        month = (self.today + timedelta(days=3)).strftime('%Y-%m')
        for url in ['/', '/browse/?status=all&per_page=100', '/answers/', '/deadlines/?status=needs_review', '/deadlines/?status=all',
                    '/law/', '/law/fcra/', '/contributors/', '/contributors/helpful-trust/', self.qa.get_absolute_url(),
                    self.placed.get_absolute_url(), f'/compliance-calendar/?month={month}', '/sitemap.xml']:
            with self.subTest(url=url):
                self.assertHidden(self.client.get(url))
        for url in ['/browse/suggest/', '/browse/', '/answers/', '/compliance-calendar/']:
            self.assertEqual(self.client.get(url, {'q': 'secret', 'format': 'json'}).json(), [], url)

    def test_api_and_mcp_do_not_return_them(self):
        for url in ['/api/knowledge/?status=all', '/api/knowledge/answer/', '/api/knowledge/on-a-draft-law/', '/api/deadlines/?status=all',
                    '/api/contributors/', '/api/contributors/helpful-trust/', '/api/contributors/asha-rao/', '/api/law-areas/']:
            with self.subTest(url=url):
                self.assertHidden(self.client.get(url))
        for url in [*(f'/api/knowledge/{item.slug}/' for item in self.hidden), '/api/contributors/unchecked-name/',
                    '/api/contributors/secret-person/', '/api/law-areas/secret-law/']:
            self.assertEqual(self.client.get(url).status_code, 404, url)
        for name, arguments in [('search_knowledge', {'status': ['all']}), ('list_deadlines', {}), ('search_contributors', {}),
                                ('list_law_areas', {})]:
            self.assertNotIn('secret', json.dumps(self.tool(name, **arguments)).lower())
        self.assertTrue(self.tool('get_record', slug='secret-draft')['isError'])

    def test_unplaced_records_are_not_counted(self):
        self.assertEqual(self.client.get('/api/contributors/helpful-trust/').json()['records'], 2)
        self.assertEqual(self.client.get('/api/law-areas/fcra/').json()['records'], 2)
        self.assertEqual([count['number'] for count in self.client.get('/').context['counts']], [2, 1, 1])  # self.placed is the second Q&A.

    def test_editorial_fields_stay_private(self):
        KnowledgeItem.objects.filter(pk=self.qa.pk).update(review_note='Private note', source_values={'title': 'Private note'})
        for url in ['/api/knowledge/answer/', '/api/knowledge/', self.qa.get_absolute_url()]:
            self.assertNotContains(self.client.get(url), 'Private note')


class RecordPageTests(SiteTestCase):
    def test_every_kind_has_one_address(self):
        for item, url in [(self.qa, '/answers/answer/'), (self.news, '/updates/news/'), (self.deadline, '/deadlines/fc-4/'),
                          (self.course, '/courses/gst-basics/'), (self.item('concept', 'Tax year', 'tax-year'), '/concepts/tax-year/')]:
            self.assertEqual(item.get_absolute_url(), url)
            response = self.client.get(url)
            self.assertContains(response, f'<link rel="canonical" href="http://testserver{url}">')
            self.assertContains(response, f'<meta name="description" content="Summary of {item.slug}.">')
            self.assertContains(response, f'<title>{item.title} · ')
            self.assertContains(response, f'href="https://source.example/{item.slug}"')

    def test_changing_a_kind_and_back_redirects_without_being_remembered(self):
        for kind, old, new in [('course', '/answers/answer/', '/courses/answer/'), ('qa', '/courses/answer/', '/answers/answer/')]:
            KnowledgeItem.objects.filter(pk=self.qa.pk).update(kind=kind)
            self.assertRedirects(self.client.get(old), new, status_code=302)

    def test_the_main_button_names_where_it_leads(self):
        for source, label in [('library', 'Read it in the PATTIC Library'), ('', 'Read the original')]:
            item = self.item('concept', 'Tax year', f'tax-year-{source}', source=source, source_id=source)
            response = self.client.get(item.get_absolute_url())
            self.assertContains(response, f'<span>{label}</span>')
            self.assertNotContains(response, 'Read the Act')

    def test_credits_link_to_contributors_on_pages_and_rows(self):
        for url in [self.qa.get_absolute_url(), '/', '/answers/', '/law/fcra/']:
            self.assertContains(self.client.get(url), '<a href="/contributors/asha-rao/">Asha Rao</a>')

    def test_deadline_page_lists_every_date_and_leads_with_the_next(self):
        response = self.client.get('/deadlines/fc-4/')
        for label in ['Last year', 'This year', 'Next year', '10 days left', 'Date passed', 'Every FCRA holder']:
            self.assertContains(response, label)
        self.assertEqual(response.context['item'].next_due, self.today + timedelta(days=10))

    def test_an_unanswered_question_says_so(self):
        self.item('qa', 'What now?', 'what-now', status='awaiting_answer', source='forum', asked_at=timezone.now())
        response = self.client.get('/answers/what-now/')
        self.assertContains(response, 'Awaiting an answer')
        self.assertContains(response, 'Read the question on the forum')
        self.assertNotContains(response, 'Answered by')
        self.assertEqual(self.ld(response)[0]['mainEntity']['answerCount'], 0)
        self.assertNotIn('acceptedAnswer', self.ld(response)[0]['mainEntity'])

    def test_structured_data(self):
        for item, kind in [(self.qa, 'QAPage'), (self.news, 'Article'), (self.deadline, 'WebPage'), (self.course, 'Course')]:
            data, crumbs = self.ld(self.client.get(item.get_absolute_url()))
            self.assertEqual((data['@type'], crumbs['@type']), (kind, 'BreadcrumbList'))
        question = self.ld(self.client.get('/answers/answer/'))[0]['mainEntity']
        self.assertEqual(question['acceptedAnswer']['text'], 'Summary of answer.')
        self.assertEqual([author['name'] for author in question['acceptedAnswer']['author']], ['Asha Rao'])
        self.assertEqual((question['datePublished'], question['acceptedAnswer']['datePublished']),
                         (self.qa.asked_at.isoformat(), self.qa.answered_at.isoformat()))

    def test_dates_and_authors_of_a_question_in_the_structured_data(self):
        site = PipelineSettings.load()
        site.site_name = 'PATTIC'
        site.save()
        now = timezone.now()
        early, late = now - timedelta(days=9), now - timedelta(days=3)
        pattic = {'@type': 'Organization', 'name': 'PATTIC', 'url': 'http://testserver/'}
        for slug, fields, asked, answered in [
                ('library', {'source': 'library', 'published_at': early, 'first_published_at': late}, early, early),
                ('by-hand', {'first_published_at': late}, late, late),
                ('answered-before-published', {'source': 'forum', 'answered_at': early, 'published_at': late}, early, early),
                ('answered-after-published', {'source': 'forum', 'answered_at': late, 'published_at': early}, early, late),
                ('answer-not-dated', {'source': 'forum', 'asked_at': early, 'published_at': late}, early, None),
                ('library-answer-not-dated', {'source': 'library', 'asked_at': early, 'published_at': late}, early, None),
                ('waiting', {'source': 'forum', 'asked_at': early, 'published_at': early, 'status': 'awaiting_answer'}, early, None)]:
            with self.subTest(slug):
                item = self.item('qa', slug, slug, **fields)
                question = self.ld(self.client.get(item.get_absolute_url()))[0]['mainEntity']
                self.assertEqual((question['datePublished'], question['author']), (asked.isoformat(), pattic))
                self.assertEqual('acceptedAnswer' in question, slug != 'waiting')
                if answer := question.get('acceptedAnswer'):
                    self.assertEqual((answer.get('datePublished'), answer['author']), (answered and answered.isoformat(), pattic))
                    self.assertNotIn('upvoteCount', answer)
        question = self.ld(self.client.get('/answers/answer/'))[0]['mainEntity']
        self.assertEqual(question['author'], pattic)  # Whoever asked is not named, also when the answer has a credit.
        self.assertEqual([author['name'] for author in question['acceptedAnswer']['author']], ['Asha Rao'])

    def test_a_question_and_its_short_answer(self):
        item = self.item('qa', 'Approval', 'approval', question='What must we do first?', body='- Register & file\n- Keep **accounts**',
                         source='forum', source_id='9', answered_at=timezone.now())
        response = self.client.get(item.get_absolute_url())
        self.assertContains(response, '<h2>Question</h2>')
        self.assertContains(response, '<p>What must we do first?</p>', html=True)
        self.assertContains(response, '<strong>accounts</strong>')
        self.assertContains(response, '<meta name="description" content="Summary of approval.">')
        question = self.ld(response)[0]['mainEntity']
        self.assertEqual((question['name'], question['text']), ('Approval', 'What must we do first?'))
        self.assertEqual(question['acceptedAnswer']['text'].split('\n'), ['Register & file', 'Keep accounts'])
        for item in [item, self.qa]:
            self.assertContains(self.client.get(item.get_absolute_url()), 'Read the full answer and follow-up replies', count=1)
        self.assertNotContains(self.client.get(self.qa.get_absolute_url()), '<h2>Question</h2>')
        self.assertEqual(self.client.get('/api/knowledge/approval/').json()['question'], 'What must we do first?')

    def test_text_cannot_leave_the_structured_data_or_the_page(self):
        item = self.item('announcement', 'A </script><script>alert(1)</script>', 'markup', body='<script>alert(2)</script> [x](javascript:alert(3))')
        response = self.client.get(item.get_absolute_url())
        for text in ['<script>alert', 'href="javascript:']:
            self.assertNotContains(response, text)

    def test_editors_get_an_edit_link(self):
        edit = reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[self.qa.pk])
        self.assertNotContains(self.client.get('/answers/answer/'), edit)
        self.client.force_login(get_user_model().objects.create_superuser('admin', password='test'))
        self.assertContains(self.client.get('/answers/answer/'), edit)


class BrowseTests(SiteTestCase):
    def results(self, url, **params):
        return [item.slug for item in self.client.get(url, params).context['results']]

    def test_filters(self):
        self.assertEqual(self.results('/answers/'), ['answer'])
        self.assertCountEqual(self.results('/browse/'), ['answer', 'news', 'fc-4', 'gst-basics'])
        self.assertCountEqual(self.results('/browse/', kind=['qa', 'course']), ['answer', 'gst-basics'])
        self.assertCountEqual(self.results('/browse/', law='gst'), ['news', 'gst-basics'])
        self.assertEqual(self.results('/browse/', source='newsletter'), ['news'])
        self.assertEqual(self.results('/browse/', contributor=['asha-rao', 'unchecked-name']), ['answer'])
        self.assertEqual(self.results('/browse/', contributor='unchecked-name'), [])
        self.assertCountEqual(self.results('/law/gst/'), ['news', 'gst-basics'])
        self.assertCountEqual(self.results('/contributors/helpful-trust/'), ['news', 'gst-basics'])

    def test_a_record_credited_to_two_contributors_is_listed_once(self):
        self.item('course', 'Joint course', 'joint', credited=[self.org, self.person])
        self.assertEqual(self.results('/browse/', contributor=['asha-rao', 'helpful-trust'], kind='course', q='joint'), ['joint'])

    def test_superseded_records_are_shown_when_asked_for(self):
        self.item('qa', 'Old rule', 'old-rule', status='superseded')
        self.assertEqual(self.results('/answers/'), ['answer'])
        self.assertEqual(self.results('/answers/', status='superseded'), ['old-rule'])
        self.assertContains(self.client.get('/answers/old-rule/'), 'Superseded by a newer law')

    def test_counts_match_the_lists_they_link_to(self):
        for source, slug in [('forum', 'old-topic'), ('library', 'old-page')]:
            self.item('qa', 'Old rule', slug, status='superseded', law_area=self.fcra, credited=[self.person], source=source, source_id=slug)
        home = self.client.get('/').context
        filters = next(facet for facet in self.client.get('/browse/').context['facets'] if facet.key == 'kind').options
        filters = {kind['value']: kind['count'] for kind in filters}
        self.assertEqual([count['number'] for count in home['counts']], [filters[kind] for kind in ('qa', 'announcement', 'course')])
        for count in home['counts']:
            self.assertEqual(count['number'], len(self.results(count['url'])), count)
        laws = self.client.get('/law/').context['laws']
        people = [row for _, rows in self.client.get('/contributors/').context['groups'] for row in rows]
        for row in [*home['laws'], *laws, *people]:
            self.assertEqual(row.count, len(self.results(row.get_absolute_url())), row)
        for url, count in [('/api/law-areas/fcra/', 4), ('/api/contributors/asha-rao/', 3)]:
            data = self.client.get(url).json()
            self.assertEqual((data['records'], self.client.get(data['records_url']).json()['total']), (count, count))

    def test_search_covers_titles_sections_law_names_and_summaries(self):
        for text, slug in [('trust abroad', 'answer'), ('section 7', 'answer'), ('foreign contrib annual', 'fc-4'), ('summary gst-basics', 'gst-basics')]:
            self.assertEqual(self.results('/browse/', q=text)[0], slug, text)
        self.assertEqual(self.results('/browse/', q='nothing like this'), [])
        self.assertContains(self.client.get('/browse/', {'q': 'fcra'}), '<meta name="robots" content="noindex, follow">')

    def test_facet_counts_apply_the_other_filters(self):
        facets = {facet.key: {o['value']: o['count'] for o in facet.options}
                  for facet in self.client.get('/browse/', {'law': 'gst'}).context['facets']}
        self.assertEqual(facets['kind'], {'announcement': 1, 'course': 1})
        self.assertEqual(facets['law'], {'fcra': 2, 'gst': 2})
        self.assertEqual(facets['contributor'], {'helpful-trust': 2})

    def test_deadlines_put_the_next_due_first_and_past_ones_last(self):
        self.item('deadline', 'Past', 'past', dates=[(-5, '')])
        self.item('deadline', 'Tomorrow', 'tomorrow', dates=[(1, '')])
        self.assertEqual(self.results('/deadlines/'), ['tomorrow', 'fc-4', 'past'])
        self.assertEqual([item.slug for item in self.client.get('/').context['due']], ['tomorrow', 'fc-4'])

    def test_lists_are_in_the_order_of_the_dates_they_show(self):
        now = timezone.now()
        self.item('qa', 'Library page', 'library-page', source='library', published_at=now - timedelta(days=900),
                  source_updated_at=now + timedelta(minutes=5))
        response = self.client.get('/answers/')
        self.assertEqual([(item.slug, item.shown_date['label']) for item in response.context['results']],
                         [('library-page', 'Updated'), ('answer', 'Answered')])

    def test_bad_values_are_ignored(self):
        for query in ['kind=x', 'law=%00', 'q=%00', 'page=x', 'sort=x', 'status=x']:
            self.assertEqual(self.client.get('/browse/?' + query).status_code, 200, query)

    def test_suggestions(self):
        titles = [row['title'] for row in self.client.get('/browse/suggest/', {'q': 'fcr'}).json()]
        self.assertEqual(titles[0], 'FCRA')
        self.assertIn('Can a trust use FCRA funds abroad?', titles)
        self.assertEqual([row['url'] for row in self.client.get('/browse/suggest/', {'q': 'asha'}).json()], ['/contributors/asha-rao/'])
        self.assertEqual([row['title'] for row in self.client.get('/answers/', {'q': 'fcra', 'kind': 'qa', 'format': 'json'}).json()],
                         ['Can a trust use FCRA funds abroad?'])


class OverTests(SiteTestCase):
    """A course or webinar whose last day has passed says so in words wherever it appears."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        now = timezone.now()
        days = lambda n: cls.today + timedelta(days=n)
        cls.over = cls.item('course', 'Webinar held', 'held', law_area=cls.gst, ends_on=days(-1), published_at=now)
        cls.last = cls.item('course', 'Webinar today', 'last-day', law_area=cls.gst, ends_on=days(0), published_at=now - timedelta(days=2))
        cls.dated = cls.item('course', 'Webinar to come', 'to-come', law_area=cls.gst, ends_on=days(9), published_at=now - timedelta(days=3))

    BADGE = '<span class="badge" data-variant="secondary">Ended</span>'
    SENTENCE = 'This course or webinar has ended'

    def test_its_page_says_so_from_the_day_after(self):
        response = self.client.get('/courses/held/')
        self.assertContains(response, self.SENTENCE)
        self.assertContains(response, '<dd class="stat mb-2">Ended</dd>')
        self.assertNotContains(response, '>Current<')
        for slug in ['last-day', 'to-come', 'gst-basics']:
            response = self.client.get(f'/courses/{slug}/')
            self.assertNotContains(response, self.SENTENCE)
            self.assertContains(response, '<dd class="stat mb-2">Current</dd>')

    def test_every_list_says_so_and_a_date_on_another_kind_means_nothing(self):
        self.item('announcement', 'Once a course', 'once-a-course', law_area=self.gst, ends_on=self.today - timedelta(days=5))
        for url in ['/courses/', '/browse/', '/law/gst/', '/browse/?q=webinar']:
            self.assertContains(self.client.get(url), self.BADGE, 1, msg_prefix=url)
        KnowledgeItem.objects.filter(slug='gst-basics').delete()  # Leaves room for it among the three related records.
        self.assertContains(self.client.get('/courses/last-day/'), self.BADGE, 1)
        found = {row['title']: row['subtitle'] for row in self.client.get('/browse/suggest/', {'q': 'webinar'}).json()}
        self.assertEqual((found['Webinar held'], found['Webinar to come']), ('Course · GST · Ended', 'Course · GST'))

    def related(self, url):
        return self.client.get(url).context['related']

    def test_those_that_are_over_come_last_among_courses_and_related_records(self):
        order = lambda **params: [item.slug for item in self.client.get('/courses/', params).context['results']]
        self.assertEqual(order(), ['last-day', 'to-come', 'gst-basics', 'held'])
        self.assertEqual(order(sort='newest')[0], 'held')
        self.assertEqual([item.slug for item in self.related('/updates/news/')][0], 'last-day')

    def test_structured_data_api_and_mcp_say_the_same_as_the_page(self):
        for slug, over in [('held', True), ('last-day', False), ('to-come', False), ('gst-basics', None)]:
            course = next(row for row in self.ld(self.client.get(f'/courses/{slug}/')) if row['@type'] == 'Course')
            self.assertEqual(course.get('creativeWorkStatus'), 'Ended' if over else None, slug)
            self.assertIs(self.client.get(f'/api/knowledge/{slug}/').json()['over'], over, slug)
            self.assertIs(self.tool('get_record', slug=slug)['structuredContent']['over'], over, slug)
        self.assertIsNone(self.client.get('/api/knowledge/answer/').json()['over'])

    def test_the_pdf_says_so(self):
        request = RequestFactory().get('/')
        data = {}
        with patch('pattic.pdf.render', side_effect=lambda request, item, status, related, words: data.update(pdf.card(request, item, status, related, words)) or b'%PDF'):
            self.client.get('/courses/held.pdf')
            self.assertIn({'label': 'Status', 'value': 'Ended', 'note': ''}, data['boxes'])
        rows = public.with_details(public.items().filter(slug='held'))
        item = public.with_details(public.items()).get(slug='news')
        self.assertIn('Course: Webinar held (ended)', pdf.card(request, item, 'Current', rows)['sections'][-1]['lines'])


class OtherPageTests(SiteTestCase):
    def test_the_button_to_ask_is_on_the_list_of_answers_and_where_a_search_ends(self):
        button = '<a class="button" href="/ask/">Ask a question</a>'
        for url, count in [('/', 0), ('/answers/', 1), ('/browse/?kind=qa', 1), ('/answers/?q=fcra', 1), ('/courses/', 0), ('/browse/', 0), ('/browse/?q=zzzz', 1), ('/browse/?q=fcra', 0),
                           ('/answers/?q=zzzz', 2), ('/courses/?law=fcra', 0)]:
            page = self.client.get(url)
            self.assertContains(page, button, count, msg_prefix=url, html=True)
            self.assertContains(page, '<a class="button ghost tool qa" href="/answers/"', 1, msg_prefix=url)
            self.assertContains(page, 'pattic.org/submit-a-question', 0, msg_prefix=url)
        self.assertContains(self.client.get('/courses/gst-basics/'), 'href="/ask/"', 2)  # In the footer and on the card.

    def test_the_question_page_has_a_link_for_readers_without_scripts(self):
        self.assertContains(self.client.get('/ask/'), new_tab('<a class="button" href="https://pattic.org/submit-a-question/">Ask a question</a>', ''),
                            1, html=True)
        self.assertContains(self.client.get('/sitemap.xml'), '/ask/</loc>', 1)

    def test_the_full_text_of_a_book_is_on_its_own_page_only(self):
        KnowledgeItem.objects.filter(slug='gst-basics').update(source='library', full_text='<h3>Lesson</h3><ul><li>Zebra</li></ul>')
        page = self.client.get('/courses/gst-basics/')
        self.assertContains(page, '<h2>Full text</h2><div class="prose"><h3>Lesson</h3><ul><li>Zebra</li></ul></div>', 1, html=True)
        self.assertContains(page, 'Full text of a book on')
        self.assertNotContains(page, 'Summary of a page')
        self.assertNotContains(self.client.get('/courses/'), 'Zebra')
        self.assertNotIn('Zebra', self.client.get('/api/knowledge/gst-basics/').content.decode())
        item = public.with_details(public.items()).get(slug='gst-basics')
        self.assertNotIn('Zebra', json.dumps(pdf.card(RequestFactory().get('/'), item, 'Current', [])))
        self.assertNotContains(self.client.get('/updates/news/'), 'Full text')

    def test_no_list_loads_the_text_of_whole_books(self):
        for url in ['/', '/courses/', '/browse/?q=gst', '/law/', '/law/fcra/', '/contributors/helpful-trust/', '/knowledge-feed/', '/sitemap.xml',
                    '/compliance-calendar/', '/api/knowledge/', '/api/deadlines/', '/api/law-areas/fcra/', '/api/contributors/helpful-trust/']:
            with self.subTest(url=url), CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(url).status_code, 200)
                self.assertFalse([query['sql'][:300] for query in queries if '"full_text"' in query['sql'] or '"source_values"' in query['sql']])

    def test_the_home_page_opens_with_the_counts_and_the_sign_up_and_without_the_description(self):
        site = PipelineSettings.load()
        site.site_name, site.hero_description = 'PATTIC', 'Answers and deadlines.'
        site.save()
        page = BeautifulSoup(self.client.get('/').content, 'html.parser')
        self.assertNotIn('Answers and deadlines.', page.body.get_text())
        self.assertEqual(page.find('meta', attrs={'name': 'description'})['content'], 'Answers and deadlines.')
        counts = [' '.join(count.get_text().split()) for count in page.select('.hero-stats > span:not([aria-hidden])')]
        self.assertEqual(counts, ['1 Q&As', '1 Announcements', '1 Courses and handbooks', f'read in {len(LANGUAGES)} languages'])
        self.assertEqual([link['href'] for link in page.select('.hero-stats a')], ['/answers/', '/updates/', '/courses/'])
        parts = page.select('.home-stage :is(h1, .hero-stats, .hero-join, .button, .agent-line)')
        self.assertEqual([part.get('class', ['h1'])[0] for part in parts], ['h1', 'hero-stats', 'hero-join', 'button', 'agent-line'])
        self.assertEqual(page.find(id=page.select_one('.home-stage section')['aria-labelledby']).get_text(), 'Join 30,000 active members')
        self.assertEqual(page.get_text().count('30,000'), 1)
        laws = page.select_one('.home-stage [aria-labelledby=law-heading]')
        self.assertEqual([laws.h2.get_text(), *(' '.join(law.get_text(' ').split()) for law in laws.select('li'))], ['By law', 'FCRA 2', 'GST 2'])
        self.assertEqual([link['href'] for link in laws.select('a')], ['/law/fcra/', '/law/gst/', '/law/'])
        self.assertEqual([heading.get_text() for heading in page.main.select('h2')], ['By law', 'Latest answers', 'Announcements', 'Due soon'])

    def test_library_books_under_courses_are_marked_as_handbooks(self):
        self.item('course', 'CSR law', 'csr-law', source='library', source_id='book-2')
        for number in (21, 25, 176):
            self.item('course', f'Book {number}', f'book-{number}', source='library', source_id=f'book-{number}')
        self.item('course', 'Forum course', 'forum-course', source='forum', source_id='9')
        self.item('concept', 'A library concept', 'library-concept', source='library', source_id='page-9')
        badge = '<span class="badge" data-variant="secondary">Handbook</span>'
        rows = BeautifulSoup(self.client.get('/courses/').content, 'html.parser').select('.grant-list > li')
        self.assertEqual({row.h3.get_text(): str(row).count(badge) for row in rows}, {
            'CSR law': 1, 'Forum course': 0, 'Basics of GST': 0, 'Book 21': 0, 'Book 25': 0, 'Book 176': 0})
        for url, marked in [('/courses/csr-law/', 1), ('/courses/forum-course/', 0), ('/courses/gst-basics/', 0), ('/courses/book-21/', 0),
                            ('/courses/book-25/', 0), ('/courses/book-176/', 0), ('/concepts/library-concept/', 0)]:
            with self.subTest(url=url):
                response = self.client.get(url)
                head = str(BeautifulSoup(response.content, 'html.parser').select_one('header.stage'))
                self.assertEqual((head.count(badge), self.ld(response)[0].get('learningResourceType')), (marked, 'Handbook' if marked else None))
        self.assertContains(self.client.get('/courses/csr-law/'), '<dd class="stat mb-2">Current</dd>')

    def test_the_feed_has_the_latest_answers_and_announcements(self):
        self.item('qa', 'Waiting & open?', 'waiting', status='awaiting_answer', asked_at=timezone.now())
        self.item('qa', 'Library question?', 'library-question', source='library', source_updated_at=timezone.now())
        self.item('announcement', 'Draft news', 'draft-news', live=False, published_at=timezone.now())
        site = PipelineSettings.load()
        site.site_name, site.hero_description = 'PATTIC', 'Answers.'
        site.save()
        link = BeautifulSoup(self.client.get('/').content, 'html.parser').find('link', type='application/rss+xml')
        self.assertEqual(link['title'], 'PATTIC: Q&A and announcements')
        response = self.client.get(link['href'], secure=True)
        self.assertEqual(response['Content-Type'], 'application/rss+xml; charset=utf-8')
        channel = ElementTree.fromstring(response.content).find('channel')
        self.assertEqual([channel.findtext(name) for name in ('title', 'link', 'description')],
                         ['PATTIC: Q&A and announcements', 'https://testserver/', 'Answers.'])
        self.assertEqual([[item.findtext(name) for name in ('title', 'link', 'description', 'category')] for item in channel.iter('item')], [
            ['Can a trust use FCRA funds abroad?', 'https://testserver/answers/answer/', 'Summary of answer.', 'Q&A'],
            ['New GST rules', 'https://testserver/updates/news/', 'Summary of news.', 'Announcement']])
        self.assertEqual(parsedate_to_datetime(channel.find('item').findtext('pubDate')), self.qa.answered_at.replace(microsecond=0))

    def test_a_title_in_the_feed_is_escaped_once(self):
        KnowledgeItem.objects.filter(slug='news').update(title="What's new in GST & FCRA?")
        channel = ElementTree.fromstring(self.client.get(reverse('feed')).content).find('channel')
        self.assertIn("What's new in GST & FCRA?", [item.findtext('title') for item in channel.iter('item')])

    def test_an_earlier_image_can_still_add_a_record(self):
        # After a rollback the code does not know the columns that a later one added, so the database has to fill them.
        later = {'full_text', 'seo_title', 'search_description'}
        names = [field.column for field in KnowledgeItem._meta.concrete_fields if field.name not in later | {'id', 'slug', 'latest_revision'}]
        columns = ', '.join(f'"{name}"' for name in names)
        with connection.cursor() as cursor:
            cursor.execute(f'INSERT INTO pattic_knowledgeitem (slug, {columns}) SELECT %s, {columns} FROM pattic_knowledgeitem WHERE slug = %s',
                           ['copy', 'news'])
        copy = KnowledgeItem.objects.get(slug='copy')
        self.assertEqual((copy.full_text, copy.seo_title, copy.search_description), ('', '', ''))

    def test_search_engines_get_an_editors_title_and_description(self):
        def head(url):
            page = BeautifulSoup(self.client.get(url).content, 'html.parser')
            return [page.title.text.split(' · ')[0], page.find('meta', attrs={'name': 'description'})['content'],
                    page.find('meta', property='og:title')['content'], page.find('meta', property='og:description')['content'], page.h1.text]
        self.assertEqual(head('/updates/news/'), ['New GST rules', 'Summary of news.', 'New GST rules', 'Summary of news.', 'New GST rules'])
        KnowledgeItem.objects.filter(slug='news').update(seo_title='GST & NGOs', search_description='What changed.')
        self.assertEqual(head('/updates/news/'), ['GST & NGOs', 'What changed.', 'GST & NGOs', 'What changed.', 'New GST rules'])

    def test_visits_are_counted_only_once_the_site_has_a_name_in_plausible(self):
        self.assertNotContains(self.client.get('/contact/'), 'analytics')
        with override_settings(PATTIC_PLAUSIBLE_DOMAIN='pattic.org, pattic.universe'):
            for url in ['/contact/', '/answers/answer/', '/browse/?q=zzzz', '/saved/']:
                script = BeautifulSoup(self.client.get(url).content, 'html.parser').find('script', attrs={'data-domain': True})
                self.assertEqual((script['data-domain'], urlsplit(script['src']).netloc, script.has_attr('defer')),
                                 ('pattic.org, pattic.universe', 'analytics.aikyamhq.com', True), url)

    def test_links_that_leave_the_site_open_in_a_new_tab_and_the_others_do_not(self):
        self.item('qa', 'Where is the form?', 'form', law_area=self.fcra, credited=[self.org], source='forum', source_id='7',
                  source_url='https://forum.pattic.org/t/form/7', answered_at=timezone.now(),
                  body='See [the **form**](https://fcraonline.nic.in/a?b=1&c=2), www.incometax.gov.in, a@example.org or '
                       '[our answer](http://testserver/answers/answer/).')
        KnowledgeItem.objects.filter(slug='fc-4').update(portal='https://fcraonline.nic.in/home')
        Contributor.objects.filter(slug='helpful-trust').update(url='https://helpful.example/')
        seen = set()
        for url in ['/', '/answers/form/', '/deadlines/fc-4/', '/contributors/helpful-trust/', '/contact/', '/ask/', '/proudly-not-for-profit/',
                    '/browse/?q=zzzz', '/saved/']:
            for link in BeautifulSoup(self.client.get(url).content, 'html.parser').find_all('a'):
                href = link.get('href', '')
                away = href.startswith('http') and urlsplit(href).netloc != 'testserver'
                with self.subTest(url=url, href=href):
                    self.assertEqual((link.get('target'), 'noopener' in link.get('rel', []), link.text.count('(opens in a new tab)')),
                                     ('_blank', True, 1) if away else (None, 'noopener' in link.get('rel', []), 0))
                seen.add(href)
        self.assertLessEqual({'https://fcraonline.nic.in/a?b=1&c=2', 'https://www.incometax.gov.in', 'mailto:a@example.org',
                              'http://testserver/answers/answer/', 'https://fcraonline.nic.in/home', 'https://helpful.example/',
                              'https://forum.pattic.org/t/form/7'}, seen)

    def test_the_footer_has_four_links_under_pattic(self):
        columns = BeautifulSoup(self.client.get('/contact/').content, 'html.parser').select('.site-footer nav > div')
        self.assertEqual([link['href'] for link in columns[1].select('a')],
                         ['/ask/', 'https://whatsapp.com/channel/0029Vaveemh2phHL8rh4uZ1V', '/proudly-not-for-profit/', '/contact/'])

    def test_calendar_shows_each_due_date_on_its_day(self):
        day = self.today + timedelta(days=10)
        response = self.client.get('/compliance-calendar/', {'month': day.strftime('%Y-%m')})
        events = {d: [event.name for _, event in rows] for week in response.context['weeks'] for d, rows in week if rows}
        self.assertEqual(events, {day: ['FC-4 annual return']})
        self.assertContains(response, 'href="/deadlines/fc-4/"')
        self.assertEqual(self.client.get('/compliance-calendar/', {'month': day.strftime('%Y-%m'), 'law': 'gst'}).context['count'], 0)
        for month in ['x', '0001-01', '9999-12']:
            self.assertEqual(self.client.get('/compliance-calendar/', {'month': month}).status_code, 200, month)

    def test_contributor_page_shows_parent_and_public_members(self):
        self.assertContains(self.client.get('/contributors/asha-rao/'), 'Part of <a href="/contributors/helpful-trust/">')
        response = self.client.get('/contributors/helpful-trust/')
        self.assertContains(response, 'Members: <a href="/contributors/asha-rao/">Asha Rao</a></p>')

    def test_the_jobs_page_links_open_jobs_to_aikyam_jobs(self):
        everywhere = new_tab('<a href="https://aikyamjobs.org/">All jobs on Aikyam Jobs →</a>', '')
        empty = self.client.get('/jobs/')
        self.assertContains(empty, 'No finance jobs are open right now.')
        self.assertContains(empty, everywhere, html=True)
        now = timezone.now()
        for number, fields in enumerate([{}, {'closes_at': now - timedelta(days=1)}, {'left_feed_at': now}, {'live': False}]):
            JobListing.objects.create(source_id=str(number), title=f'Accountant {number}', area='accounts',
                                      source_url=f'https://aikyamjobs.org/jobs/{number}', **fields)
        for number in range(10, 20):  # More than the home page once had.
            JobListing.objects.create(source_id=str(number), title=f'Auditor {number}', area='audit', source_url=f'https://aikyamjobs.org/jobs/{number}')
        response = self.client.get('/jobs/')
        self.assertContains(response, '<h1>Finance jobs at non-profits</h1>', html=True)
        self.assertNotContains(response, 'No finance jobs')
        self.assertContains(response, '>Auditor ', 10)
        self.assertContains(response, '<a class="unstyled" href="https://aikyamjobs.org/jobs/0" target="_blank" rel="noopener">Accountant 0'
                                      '<span class="visually-hidden"> (opens in a new tab)</span></a>', html=True)
        self.assertContains(response, everywhere, html=True)
        for number in '123':
            self.assertNotContains(response, f'Accountant {number}')
        home = self.client.get('/')
        self.assertNotContains(home, 'aikyamjobs.org')
        page = home.content.decode()
        order = [page.index(f'id="{name}-heading"') for name in ['law', 'qa', 'an', 'due']]
        self.assertEqual(order, sorted(order))

    @override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'pattic-home'}})
    def test_home_is_kept_for_ten_minutes_for_visitors_only(self):
        with patch('time.time', return_value=1800000000):
            first = self.client.get('/')
        self.item('announcement', 'Fresh news', 'fresh-news', published_at=timezone.now())
        with patch('time.time', return_value=1800000599):
            self.assertEqual(self.client.get('/').content, first.content)
        with patch('time.time', return_value=1800000601):
            self.assertContains(self.client.get('/'), 'Fresh news')
        self.item('announcement', 'Newest news', 'newest-news', published_at=timezone.now())
        self.client.force_login(get_user_model().objects.create_user('reviewer', password='test'))
        self.assertContains(self.client.get('/'), 'Newest news')

    def test_saved_page_and_buttons(self):
        self.assertContains(self.client.get('/saved/'), 'data-saved-list')
        self.assertContains(self.client.get('/answers/answer/'), 'data-url="/answers/answer/" data-title="Can a trust use FCRA funds abroad?"')

    def test_languages(self):
        codes = dict(LANGUAGES)
        self.assertLessEqual({*codes, *FIRST, *IN_FOOTER}, set(REQUESTED.split(',')))
        self.assertEqual((len(codes), 'ur' in REQUESTED.split(',')), (15, False))
        response = self.client.get('/answers/answer/')
        self.assertContains(response, f"includedLanguages: '{REQUESTED}'")
        self.assertContains(response, 'https://translate.google.com/translate_a/element.js?cb=googleTranslateElementInit')
        for code in codes:
            self.assertContains(response, f'data-language="{code}"')

    def test_sitemap_lists_the_public_pages(self):
        response = self.client.get('/sitemap.xml')
        self.assertEqual(response['Content-Type'], 'application/xml')
        for path in ['/', '/answers/', '/answers/answer/', '/updates/news/', '/deadlines/fc-4/', '/courses/gst-basics/', '/law/fcra/',
                     '/contributors/asha-rao/', '/jobs/']:
            self.assertContains(response, f'<loc>http://testserver{path}</loc>')
        self.assertNotContains(response, '/concepts/')  # Empty for now.


class HeaderTests(SiteTestCase):
    def menus(self, url, place='nav .nav-menu'):
        """{menu: {row: (address, line)}} of the header, or of its one menu on a narrow screen."""
        page = BeautifulSoup(self.client.get(url).content, 'html.parser').select_one('.site-header')
        return {' '.join((group.button or group.summary).get_text().split()): {
                    ' '.join(row.select_one('.menu-name').get_text().split()): (row['href'], row.small.get_text())
                    for row in group.select('.menu-row')} for group in page.select(place)}

    def test_the_three_menus_and_what_they_count(self):
        found = self.menus('/contact/')
        self.assertEqual(found, {
            'Library': {'Courses and handbooks': ('/courses/', '1 training sessions, videos and handbooks'),
                        'Announcements': ('/updates/', '1 changes in law and rules')},
            'Calendar': {'Compliance calendar': ('/compliance-calendar/', 'Month by month: 1 due in the next 30 days'),
                         'All deadlines': ('/deadlines/', '1 filings, the next due first')},
            'Laws': {'FCRA': ('/law/fcra/', '2 items'), 'GST': ('/law/gst/', '2 items'), 'All laws': ('/law/', 'The full list')}})
        self.assertEqual(self.menus('/contact/', '.menu-nav > details'), found)

    def test_concepts_are_in_the_menus_once_there_is_one_to_read(self):
        self.item('concept', 'What a trust is', 'trust', live=False)
        self.assertNotIn('Concepts', self.menus('/contact/')['Library'])
        KnowledgeItem.objects.filter(slug='trust').update(live=True)
        cache.clear()  # Ten minutes later.
        for place in ['nav .nav-menu', '.menu-nav > details']:
            self.assertEqual([*self.menus('/contact/', place)['Library'].items()][0], ('Concepts', ('/concepts/', 'The law in plain words')))

    def test_every_word_of_the_header_has_an_icon_that_screen_readers_pass_over(self):
        LawArea.objects.create(name='New law', slug='new-law')
        self.item('qa', 'About the new law', 'about-new', law_area=LawArea.objects.get(slug='new-law'))
        cache.clear()
        header = BeautifulSoup(self.client.get('/contact/').content, 'html.parser').select_one('.site-header')
        for part in header.select('.tool, .menu-row, summary, search button'):
            with self.subTest(part=part.get_text(' ', strip=True)):
                self.assertIn('lucide', part.svg['class'])
        self.assertEqual({icon.get('aria-hidden') for icon in header.select('svg')}, {'true'})
        self.assertEqual([bool(button.select('.lucide-chevron-down')) for button in header.select('.nav-menu > button, .header-tools .tool')],
                         [True] * 4)  # Where a menu opens: the three, and My PATTIC.
        self.assertTrue(header.select_one('[href="/law/new-law/"] .lucide-scale'))  # A law without an icon of its own.
        self.assertTrue(header.select_one('[href="/law/gst/"] .lucide-percent'))

    def test_my_pattic_holds_what_a_reader_set_and_an_editors_links(self):
        rows = lambda: [' '.join(row.get_text().split()) for row in BeautifulSoup(self.client.get('/contact/').content, 'html.parser').select('#my-pattic .menu-row')]
        reader = ['Saved Kept on this browser', 'Language English', 'Theme Light Dark Auto',
                  'WhatsApp channel Updates on your phone (opens in a new tab)', 'Contributors 2 people and organisations credited here',
                  'Jobs Finance jobs at non-profits']
        self.assertEqual(rows(), reader)
        self.client.force_login(get_user_model().objects.create_user('editor'))
        self.assertEqual(rows(), [*reader, 'Dashboard', 'Log out editor'])
        header = BeautifulSoup(self.client.get('/saved/').content, 'html.parser').select_one('.site-header')
        group = header.select_one('#my-pattic .menu-rows')
        self.assertEqual(header.find(id=group['aria-labelledby']).get_text(), 'Community')
        self.assertFalse(header.select('[href*="forum.pattic.org"], [href*="library.pattic.org"], [href*="/newsletters/"]'))
        self.assertEqual([(each.name, each['aria-current']) for each in header.select('[aria-current]')], [('button', 'true'), ('a', 'page')])

    def test_the_header_has_the_only_search_and_keeps_the_words(self):
        places = lambda url: BeautifulSoup(self.client.get(url).content, 'html.parser').find_all('search')
        self.assertEqual([place['aria-label'] for place in places('/')], ['Site', 'Site'])  # One of the two is shown.
        for place in places('/browse/?q=fcra'):
            self.assertEqual((place.form['action'], place.input['name'], place.input['value'], place.input['data-suggest']),
                             ('/browse/', 'q', 'fcra', '/browse/suggest/'))

    def test_q_and_a_stands_after_the_search_and_before_the_menus(self):
        header = BeautifulSoup(self.client.get('/contact/').content, 'html.parser').select_one('.site-header')
        link = header.select_one('.qa')
        self.assertEqual((link['href'], link.get_text(strip=True), link.get('aria-label')), ('/answers/', 'Q&A', None))
        self.assertTrue(link.select_one('.lucide-badge-question-mark'))
        self.assertEqual([each.get_text(strip=True) for each in header.select('.hstack > .search-menu .word, .qa, nav[aria-label=Main] .word, .header-tools .word')],
                         ['Search', 'Q&A', 'Library', 'Calendar', 'Laws', 'My PATTIC'])

    def test_a_law_without_public_records_is_only_in_the_full_list(self):
        LawArea.objects.create(name='Empty law', slug='empty-law')
        LawArea.objects.create(name='Draft law', slug='draft-law', live=False)
        self.assertEqual([*self.menus('/contact/')['Laws']], ['FCRA', 'GST', 'All laws'])

    def test_this_page_is_marked(self):
        for url, group, row, value in [
                ('/answers/', 'Q&A', '/answers/', 'page'), ('/answers/answer/', 'Q&A', '/answers/', 'true'),
                ('/browse/?kind=qa', 'Q&A', '/answers/', 'true'), ('/updates/', 'Library', '/updates/', 'page'), ('/deadlines/fc-4/', 'Calendar', '/deadlines/', 'true'),
                ('/compliance-calendar/', 'Calendar', '/compliance-calendar/', 'page'), ('/law/', 'Laws', '/law/', 'page'),
                ('/law/gst/', 'Laws', '/law/gst/', 'page'), ('/contributors/', 'My PATTIC', '/contributors/', 'page'),
                ('/contributors/asha-rao/', 'My PATTIC', '/contributors/', 'true'), ('/jobs/', 'My PATTIC', '/jobs/', 'page'),
                ('/', None, None, None), ('/browse/', None, None, None), ('/contact/', None, None, None)]:
            with self.subTest(url=url):
                header = BeautifulSoup(self.client.get(url).content, 'html.parser').select_one('.site-header')
                places = 0 if not group else 1 if group in ('My PATTIC', 'Q&A') else 2  # The phone's menu has the others once more.
                self.assertEqual([button.get_text(strip=True) for button in header.select(':is(button, summary)[aria-current=true]')],
                                 [group] * (places if group != 'Q&A' else 0))
                self.assertEqual([(link['href'], link['aria-current']) for link in header.select('a[aria-current]')], [(row, value)] * places)

    def test_the_counts_are_read_once_for_all_pages(self):
        self.client.get('/contact/')
        with patch('pattic.menu._count') as count, CaptureQueriesContext(connection) as queries:
            self.client.get('/contact/')
        count.assert_not_called()
        self.assertFalse([query['sql'] for query in queries if '"pattic_knowledgeitem"' in query['sql']])
        number = menu.counts()['kinds']['announcement']
        self.item('announcement', 'More news', 'more-news')
        self.assertContains(self.client.get('/'), f'<strong>{number}</strong></a> Announcements')  # As the menu beside it still says.


@skipUnless(shutil.which('chromium'), 'needs Chromium, which the image has')
@override_settings(STORAGES={'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
class BrowserTests(SiteTestCase):
    def test_the_laws_stand_beside_the_sign_up_on_a_desktop_and_below_it_on_narrow_screens(self):
        with browser_page(self.client.get('/').content.decode()) as page:
            for width, beside in [(320, False), (390, False), (768, False), (769, False), (900, False), (901, True), (1024, True), (1440, True)]:
                with self.subTest(width=width):
                    page.set_viewport_size({'width': width, 'height': 900})
                    heading, agent, laws, answers, join = (page.locator(selector).bounding_box() for selector in [
                        'h1', '.agent-line', '[aria-labelledby=law-heading]', '[aria-labelledby=qa-heading]', '.hero-join'])
                    if beside:
                        self.assertAlmostEqual(laws['y'], heading['y'], delta=1)
                        self.assertGreater(laws['x'], heading['x'] + heading['width'])
                    else:
                        self.assertGreater(laws['y'], agent['y'] + agent['height'])
                        self.assertEqual((laws['x'], laws['width']), (answers['x'], answers['width']))
                    self.assertAlmostEqual(laws['x'] + laws['width'], answers['x'] + answers['width'], delta=1)  # The lists are as wide as the page.
                    self.assertEqual(answers['x'], join['x'])
                    self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))

    def test_the_prompt_for_an_ai_agent_is_copied_from_a_line_of_small_text(self):
        with browser_page(self.client.get('/').content.decode(), 'Pixel 7') as page:
            page.evaluate('Object.defineProperty(navigator, "clipboard", {value: {writeText: async (text) => { window.copied = text; }}})')
            button = page.get_by_role('button', name='Copy prompt: http://testserver/api-mcp?txt', exact=True)
            seen = lambda: button.locator('span').evaluate_all('(all) => all.filter((each) => each.checkVisibility({visibilityProperty: true})).map((each) => each.textContent)')
            said = lambda: page.locator('[data-copy-status]').text_content()
            self.assertEqual((seen(), said()), (['http://testserver/api-mcp?txt'], ''))
            before = button.bounding_box()
            button.press('Enter')
            page.wait_for_function('window.copied')
            page.locator('[data-copy-agent].copied').wait_for()
            self.assertEqual((seen(), said(), button.bounding_box()), (['Copied'], 'Copied', before))
            page.locator('[data-copy-agent]:not(.copied)').wait_for()
            self.assertEqual((seen(), said()), (['http://testserver/api-mcp?txt'], ''))
            self.assertTrue(page.evaluate('copied').endswith('compliance research assistant: http://testserver/api-mcp?txt'))
            box = button.bounding_box()
            self.assertGreaterEqual(min(box['width'], box['height']), 44)

    def test_language_list_opens_on_screen_from_the_card(self):
        html = self.client.get('/answers/answer/').content.decode()
        with browser_page(html, 'Pixel 7') as page:
            page.locator('[aria-labelledby=lang-card] [data-open-languages]').tap()
            page.locator('#my-pattic:popover-open').wait_for()
            self.assertTrue(page.locator('#languages [data-language=ta]').is_visible())
            page.wait_for_timeout(500)  # The opening animation.
            menu, header, screen = page.evaluate('''() => [...['#my-pattic', '.site-header'].map((selector) =>
                document.querySelector(selector).getBoundingClientRect().toJSON()), {width: innerWidth, height: innerHeight}]''')
        self.assertEqual(header['top'], 0)  # It stays, also for a reader down at the card.
        self.assertGreaterEqual(menu['top'], header['bottom'] - 1)
        self.assertGreater(menu['height'], 100)
        self.assertGreaterEqual(min(menu['top'], menu['left']), 0)
        self.assertLessEqual(menu['bottom'], screen['height'])
        self.assertLessEqual(menu['right'], screen['width'])

    def test_a_header_menu_opens_and_closes_by_keyboard(self):
        with browser_page(self.client.get('/answers/').content.decode()) as page:
            button, opened = page.locator('[popovertarget=menu-knowledge]'), page.locator('#menu-knowledge:popover-open')
            state = lambda: (opened.count(), button.get_attribute('aria-expanded'))
            self.assertEqual(state(), (0, 'false'))
            button.press('Enter')
            opened.wait_for()
            page.wait_for_function('document.querySelector("[popovertarget=menu-knowledge]").ariaExpanded === "true"')
            page.keyboard.press('Tab')
            self.assertEqual(page.evaluate('document.activeElement.getAttribute("href")'), '/courses/')
            page.keyboard.press('Escape')
            page.wait_for_function('document.querySelector("[popovertarget=menu-knowledge]").ariaExpanded === "false"')
            self.assertEqual((state(), button.evaluate('(each) => each === document.activeElement')), ((0, 'false'), True))
            button.press('Enter')
            opened.wait_for()
            for _ in range(3):  # Past its two rows.
                page.keyboard.press('Tab')
            page.wait_for_function('document.querySelector("[popovertarget=menu-knowledge]").ariaExpanded === "false"')
            self.assertEqual((state(), page.evaluate('document.activeElement.getAttribute("popovertarget")')), ((0, 'false'), 'menu-deadlines'))

    def test_header_menus_are_on_screen_and_large_enough_for_a_finger(self):
        html = self.client.get('/answers/').content.decode()
        for device, names in [(None, ['menu-knowledge', 'menu-deadlines', 'menu-laws', 'my-pattic']), ('Pixel 7', ['search-panel', 'menu-knowledge', 'menu-deadlines', 'menu-laws', 'my-pattic'])]:
            with browser_page(html, device) as page:
                for name in names:
                    with self.subTest(name=name):
                        page.locator(f'[popovertarget={name}]').click()
                        page.locator(f'#{name}:popover-open').wait_for()
                        page.wait_for_timeout(500)  # The opening animation.
                        box, screen, small = page.evaluate('''(name) => {
                            const menu = document.getElementById(name);
                            return [menu.getBoundingClientRect().toJSON(), {width: innerWidth, height: innerHeight},
                                    [document.querySelector(`[popovertarget=${name}]`), ...menu.querySelectorAll('a, button, input, summary')].filter((each) =>
                                        each.checkVisibility() && Math.min(each.offsetWidth, each.offsetHeight) < 44).map((each) => each.outerHTML)]}''', name)
                        self.assertGreaterEqual(min(box['top'], box['left']), 0)
                        self.assertLessEqual(box['bottom'], screen['height'])
                        self.assertLessEqual(box['right'], screen['width'])
                        self.assertEqual(small, [])

    def test_a_phone_opens_the_search_beside_the_logo(self):
        with browser_page(self.client.get('/browse/?q=gst').content.decode(), 'Pixel 7',
                          {'http://testserver/browse/suggest/': lambda route: route.fulfill(json=[{'title': 'FC-4', 'subtitle': '', 'badge': '', 'icon': '', 'url': '/x/'}])}) as page:
            focused = lambda: page.evaluate('document.activeElement.id')
            self.assertEqual(focused(), '')  # Nothing opens the keyboard by itself.
            self.assertFalse(page.locator('#site-search').is_visible())
            page.mouse.wheel(0, 600)
            page.wait_for_function('scrollY > 100')
            button = page.locator('.site-header').get_by_role('button', name='Search', exact=True)
            button.tap()
            page.locator('#search-panel:popover-open').wait_for()
            self.assertEqual((focused(), page.locator('#panel-search').input_value()), ('panel-search', 'gst'))
            page.locator('#panel-search').fill('fc')
            page.locator('#search-panel').get_by_role('option').wait_for()
            self.assertEqual(page.locator('#search-panel:popover-open').count(), 1)
            for _ in range(3):  # The suggestions, then the words, which is the browser's own rule for a search field, then the panel.
                page.keyboard.press('Escape')
            page.wait_for_function('document.activeElement.getAttribute("popovertarget") === "search-panel"')
            self.assertEqual(page.locator('#search-panel:popover-open').count(), 0)

    def test_the_bar_has_every_menu_on_one_line_from_360_pixels(self):
        with browser_page(self.client.get('/answers/answer/').content.decode()) as page:
            for width, search, field, menus, one in [(320, True, False, False, True), (359, True, False, False, True), (360, True, False, True, False),
                                                     (390, True, False, True, False), (767, True, False, True, False), (768, False, True, True, False),
                                                     (900, False, True, True, False), (901, False, True, True, False), (1440, False, True, True, False)]:
                with self.subTest(width=width):
                    page.set_viewport_size({'width': width, 'height': 800})
                    shown, tops, small, cut = page.evaluate('''() => {
                        const shown = (selector) => document.querySelector(selector).checkVisibility();
                        const tools = [...document.querySelectorAll('.site-header .tool')].filter((each) => each.checkVisibility());
                        return [['.search-menu > button', '#site-search', '[popovertarget=menu-laws]', '.site-menu > button', '.qa', '[popovertarget=my-pattic]'].map(shown),
                                new Set(tools.map((each) => Math.round(each.getBoundingClientRect().top))).size,
                                tools.filter((each) => Math.min(each.offsetWidth, each.offsetHeight) < 44 && innerWidth <= 900).length,
                                tools.filter((each) => each.querySelector('.word').scrollWidth > each.querySelector('.word').clientWidth).length]}''')
                    self.assertEqual((shown, tops, small, cut), ([search, field, menus, one, True, True], 1, 0, 0))
                    self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                    if menus:
                        page.locator('[popovertarget=menu-laws]').click()
                        page.locator('[popovertarget=menu-laws][aria-expanded=true]').wait_for()
                        page.evaluate("Promise.all(document.querySelector('#menu-laws').getAnimations().map((each) => each.finished))")
                        box = page.locator('#menu-laws').bounding_box()
                        self.assertTrue(box['x'] >= 0 and box['x'] + box['width'] <= width, box)
                        page.keyboard.press('Escape')

    def test_a_phones_menus_are_as_wide_as_the_screen_and_one_is_open_at_a_time(self):
        with browser_page(self.client.get('/answers/').content.decode(), 'Pixel 7') as page:
            opened = lambda: page.evaluate('[...document.querySelectorAll(":popover-open")].map((each) => [each.id, each.offsetWidth === document.documentElement.clientWidth])')
            for name in ['menu-knowledge', 'menu-laws', 'my-pattic', 'search-panel']:
                page.locator(f'[popovertarget={name}]').tap()
                self.assertEqual(opened(), [[name, True]])
            page.touchscreen.tap(200, 700)
            self.assertEqual(opened(), [])

    def test_the_groups_of_the_phone_menu_open_one_by_one_and_fit_the_screen_when_closed(self):
        with browser_page(self.client.get('/answers/').content.decode(), 'Pixel 7') as page:
            page.set_viewport_size({'width': 320, 'height': 568})  # Wider phones have the three in the bar.
            page.locator('[popovertarget=site-menu]').tap()
            page.locator('#site-menu:popover-open').wait_for()
            shown = lambda: page.locator('#site-menu .menu-row').evaluate_all('(rows) => rows.filter((row) => row.checkVisibility()).length')
            self.assertEqual((shown(), page.locator('#site-menu summary').all_inner_texts()), (0, ['Library', 'Calendar', 'Laws']))
            self.assertTrue(page.locator('#site-menu').evaluate('(menu) => menu.scrollHeight <= menu.clientHeight'))
            page.locator('#site-menu summary').nth(1).tap()
            self.assertEqual(shown(), 2)
            page.locator('#site-menu summary').nth(1).press('Enter')
            self.assertEqual(shown(), 0)

    def test_a_reader_chooses_the_theme(self):
        html = self.client.get('/answers/').content.decode()
        for device in [None, 'Pixel 7']:
            with self.subTest(device=device), browser_page(html, device) as page:
                look = lambda: page.evaluate('''() => [localStorage.getItem('theme'), getComputedStyle(document.body).backgroundColor,
                    ...['.on-light', '.on-dark'].map((logo) => document.querySelector('.site-footer ' + logo).checkVisibility()),
                    [...document.querySelectorAll('[data-theme-set][aria-pressed=true]')].map((each) => each.textContent).join()]''')
                paper, dark = ['rgb(241, 240, 236)', True, False], ['rgb(9, 9, 11)', False, True]
                choose = lambda name: page.locator('#my-pattic').get_by_role('button', name=name, exact=True).click()
                self.assertEqual(look(), [None, *paper, 'Auto'])
                page.locator('[popovertarget=my-pattic]').click()
                for name, theme, colours in [('Light', 'light', paper), ('Dark', 'dark', dark)]:
                    choose(name)
                    self.assertEqual(look(), [theme, *colours, name])
                page.reload()
                self.assertEqual(look(), ['dark', *dark, 'Dark'])
                page.locator('[popovertarget=my-pattic]').click()
                choose('Auto')
                self.assertEqual(look(), [None, *paper, 'Auto'])
                page.emulate_media(color_scheme='dark')  # Auto follows the device.
                self.assertEqual(look(), [None, *dark, 'Auto'])

    def test_the_languages_open_inside_my_pattic_by_keyboard(self):
        with browser_page(self.client.get('/answers/').content.decode()) as page:
            button, menu, languages = (page.locator(each) for each in ['[popovertarget=my-pattic]', '#my-pattic:popover-open', '#languages'])
            focused = lambda: page.evaluate('document.activeElement.closest("summary, [data-language], [data-theme-set], a, button").textContent.trim().split("\\n")[0]')
            button.press('Enter')
            menu.wait_for()
            for _ in range(2):  # Saved, then Language.
                page.keyboard.press('Tab')
            page.keyboard.press('Enter')
            page.keyboard.press('Tab')
            self.assertEqual((menu.count(), languages.evaluate('(each) => each.open'), focused()), (1, True, LANGUAGES[0][1]))
            self.assertEqual(page.locator('[data-language][aria-current]').all_inner_texts(), ['English'])
            for _ in LANGUAGES:  # Out of the list again, to the theme.
                page.keyboard.press('Tab')
            self.assertEqual((menu.count(), focused()), (1, 'Light'))
            page.keyboard.press('Escape')
            page.wait_for_function('document.querySelector("[popovertarget=my-pattic]").ariaExpanded === "false"')
            self.assertEqual((menu.count(), button.evaluate('(each) => each === document.activeElement')), (0, True))

    def test_today_can_be_read_among_the_days_of_the_month_before(self):
        with patch('pattic.views.timezone.localdate', return_value=date(2026, 12, 27)):
            html = self.client.get('/compliance-calendar/', {'month': '2027-01'}).content.decode()
        self.assertRegex(html, r'class="day outside" aria-current="date"')
        with browser_page(html) as page:
            ink, paper = page.locator('.calendar .day[aria-current] time').first.evaluate(
                '(today) => [getComputedStyle(today).color, getComputedStyle(today).backgroundColor]')
        self.assertEqual((ink, paper), ('rgb(248, 247, 244)', 'rgb(86, 98, 86)'))

    def test_the_question_form_comes_from_tally_or_else_a_link_takes_its_place(self):
        html = self.client.get('/ask/').content.decode()
        script = 'https://tally.so/widgets/embed.js'
        tally = {script: lambda route: route.fulfill(content_type='text/javascript', body='window.Tally = {loadEmbeds() {'
                     'for (const frame of document.querySelectorAll("iframe[data-tally-src]")) frame.src = frame.dataset.tallySrc; }}'),
                 'https://tally.so/embed/nGNbap': lambda route: route.fulfill(content_type='text/html', body='<script>parent.postMessage('
                     'JSON.stringify({event: "Tally.FormLoaded", payload: {formId: "nGNbap"}}), "*")</script>A form')}
        for answers, shown in [(tally, 'iframe'), ({}, 'a')]:
            with self.subTest(shown=shown), browser_page(html, answers=answers) as page:
                page.locator('[data-ask] > ' + shown).wait_for()
                page.wait_for_load_state('networkidle')
                self.assertEqual([page.locator(f'[data-ask] > {each}').is_visible() for each in ('iframe', 'a')],
                                 [shown == 'iframe', shown == 'a'])

    def test_the_question_form_gets_the_height_that_tally_gives_it(self):
        html = self.client.get('/ask/').content.decode()
        tally = {'https://tally.so/widgets/embed.js': lambda route: route.fulfill(content_type='text/javascript', body='window.Tally = {loadEmbeds() {'
                     'const frame = document.querySelector("iframe[data-tally-src]"); frame.src = frame.dataset.tallySrc; frame.style.height = "900px"; }}'),
                 'https://tally.so/embed/nGNbap': lambda route: route.fulfill(content_type='text/html', body='<script>parent.postMessage('
                     'JSON.stringify({event: "Tally.FormLoaded", payload: {formId: "nGNbap"}}), "*")</script>A form')}
        for device in [None, 'Pixel 7']:
            with self.subTest(device=device), browser_page(html, device=device, answers=tally) as page:
                page.locator('[data-ask] > iframe').wait_for()
                page.wait_for_load_state('networkidle')
                self.assertEqual(page.frames[1].evaluate('innerHeight'), 900)
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                self.assertEqual(*page.evaluate('[...document.querySelectorAll("[data-ask], [data-ask] > iframe")].map((each) => Math.round(each.getBoundingClientRect().width))'))

    def test_a_narrow_header_has_the_kits_p_and_a_wide_one_the_word(self):
        html = self.client.get('/answers/').content.decode()
        for device, theme, file in [('Pixel 7', 'light', 'icon/favicon.svg'), ('Pixel 7', 'dark', 'icon/favicon.svg'),
                                    (None, 'light', 'logo/pattic-logo-moss.svg'), (None, 'dark', 'logo/pattic-logo-cream.svg')]:
            with self.subTest(device=device, theme=theme), browser_page(html, device) as page:
                page.emulate_media(color_scheme=theme)
                link = page.locator('.site-header').get_by_role('link', name='PATTIC', exact=True)
                self.assertEqual(link.get_attribute('href'), '/')
                seen = link.locator('img').evaluate_all('(all) => all.filter((each) => each.checkVisibility()).map((each) => each.getAttribute("src"))')
                self.assertEqual([src.endswith(file) for src in seen], [True])
                if device:
                    box = link.bounding_box()
                    self.assertGreaterEqual(min(box['width'], box['height']), 44)

    def test_what_is_under_the_pointer_can_be_read_on_paper(self):
        with browser_page(self.client.get('/').content.decode()) as page:
            for selector, name in [('.site-footer a[href="/contact/"]', 'color'), ('.home-stage a.button', 'backgroundColor')]:
                page.locator(selector).hover()
                page.wait_for_timeout(500)  # The change of colour.
                self.assertEqual(page.locator(selector).evaluate('(link, name) => getComputedStyle(link)[name]', name), 'rgb(65, 74, 65)')


class LookTests(SiteTestCase):
    # The logo kit's own files: they are used as supplied, never edited.
    KIT = {
        'logo/pattic-logo-moss.svg': '1d79c2a42fa0b40262fd7a84d57d334fe95e21793b00c48dfbccf1a9f285609f',
        'logo/pattic-logo-cream.svg': 'afe0c6e35e44072190cc43f42ef8a2fb49f54d5461ac9a1a737609ae4488d134',
        'icon/favicon.ico': 'aed1cbb5935fc6b06af9d64c5613839f6c3eb3e707c37bee0700d565d451e66d',
        'icon/favicon.svg': 'd2a62c0ebd2a31cf43803957bbbfb62bce81d94adc39a2fec0ded16bff32a045',
        'icon/favicon-32.png': '9fa089d8c7909b31276a8e913ee42935c38527359d04df534c18f3c538c206e9',
        'icon/apple-touch-icon.png': 'bb0303b5cef9d2ca197c0890a5e86e59ba6f2ff8780b120a270d32475ee6aecf',
        'icon/icon-192.png': '5dfb9fa1d76044bda03b200f3cbcfaff9fa438538885dda248e9f14e38985b33',
        'icon/icon-512.png': 'a6561eb1b13a40062b5d21cf6fff27bfea98dffc0e6bb8601abf6efaa48b9621',
    }

    def test_logo_and_icon_files_are_the_kits_own(self):
        for name, digest in self.KIT.items():
            with self.subTest(name=name), open(finders.find(f'pattic/{name}'), 'rb') as file:
                self.assertEqual(hashlib.sha256(file.read()).hexdigest(), digest)

    def test_every_page_has_the_logo_and_the_icon(self):
        for path in ['/', '/browse/', '/answers/answer/']:
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertContains(page, 'alt="PATTIC"', 5)  # Header and footer, each for a light and a dark page, and the P of a narrow header.
                self.assertContains(page, 'rel="icon"', 2)
                self.assertContains(page, 'rel="apple-touch-icon"', 1)

    def test_colours_can_be_read_in_both_themes(self):
        with open(finders.find('pattic/pattic.css')) as file:
            tokens = dict(re.findall(r'^  --([\w-]+): (light-dark.+?|var.+?);', file.read(), re.M))

        def colour(name, theme):
            value = tokens[name]
            if other := re.fullmatch(r'var\(--([\w-]+)\)', value):
                return colour(other[1], theme)
            value = re.fullmatch(r'light-dark\(#(\w{6}), #(\w{6})\)', value)[theme]
            return [int(value[i:i + 2], 16) for i in (0, 2, 4)]

        def light(name, theme):
            parts = [c / 255 / 12.92 if c / 255 <= .04045 else ((c / 255 + .055) / 1.055) ** 2.4 for c in colour(name, theme)]
            return .2126 * parts[0] + .7152 * parts[1] + .0722 * parts[2]

        # Dark is India Grants' own, as its two stylesheets have it. They must not drift apart.
        with open(finders.find('web/vendor/oat.min.css')) as oat, open(finders.find('web/site.css')) as site:
            theirs = dict(re.findall(r'--([\w-]+): ?light-dark\(#\w+, (#\w+)\)', oat.read() + site.read()))
        for name in tokens:
            if name in theirs:
                with self.subTest(name=name):
                    self.assertEqual('#{:02x}{:02x}{:02x}'.format(*colour(name, 2)), theirs[name])

        text = [(ink, paper, 4.5) for paper in ('background', 'card', 'muted', 'secondary', 'accent')
                for ink in ('foreground', 'primary', 'muted-foreground', 'success', 'warning', 'danger')]
        pairs = [*text, ('primary-foreground', 'primary', 4.5), ('danger-foreground', 'danger', 4.5),
                 ('secondary-foreground', 'secondary', 4.5)]
        paper_edges = [('input', 'background', 3), ('input', 'card', 3)]
        for theme in (1, 2):
            for ink, paper, least in pairs + (paper_edges if theme == 1 else []):
                with self.subTest(theme=theme, ink=ink, paper=paper):
                    low, high = sorted([light(ink, theme), light(paper, theme)])
                    self.assertGreaterEqual((high + .05) / (low + .05), least)
        for name in tokens:  # On paper only the logo has a colour.
            with self.subTest(name=name):
                self.assertLessEqual(max(colour(name, 1)) - min(colour(name, 1)), 12)


class SetupTests(TestCase):
    def setUp(self):
        call_command('setup_catalog', stdout=StringIO())
        call_command('setup_pattic', stdout=StringIO())

    def test_site_name_menu_and_api_page(self):
        response = self.client.get('/')
        self.assertContains(response, '<title>PATTIC</title>')
        self.assertContains(response, '<h1>Simplifying compliance for India’s non-profits</h1>')
        self.assertContains(response, '<li><a href="/updates/">Announcements</a></li>')
        self.assertContains(self.client.get('/api-mcp/'), '/mcp/knowledge/')
        self.assertTrue(self.client.get('/api-mcp/?txt')['Content-Type'].startswith('text/plain'))

    def test_running_it_again_keeps_what_editors_changed(self):
        settings = PipelineSettings.load()
        settings.hero_title = 'Edited'
        settings.save()
        InformationPage.objects.filter(slug='api-mcp').update(body='Edited')
        call_command('setup_pattic', stdout=StringIO())
        self.assertEqual(PipelineSettings.load().hero_title, 'Edited')
        self.assertEqual(InformationPage.objects.get(slug='api-mcp').body, 'Edited')

    def test_source_code_link_appears_once_an_address_is_set(self):
        with override_settings(PATTIC_SOURCE_URL=''):
            self.assertNotContains(self.client.get('/api-mcp/'), 'Source code')
        with override_settings(PATTIC_SOURCE_URL='https://code.example/pattic'):
            self.assertContains(self.client.get('/api-mcp/'), new_tab('<p class="mt-8"><a href="https://code.example/pattic">Source code</a></p>', ''), html=True)
            # In the footer of every page, also of those that India Grants serves, whose links open as they do there.
            link = ('<p class="text-light"><small><a href="https://code.example/pattic">Source code</a> (AGPL-3.0). Built on '
                    '<a href="https://git.samagata.org/mosaic/india-grants">India Grants</a> by <a href="https://mosaichq.org">Mosaic</a>.</small></p>')
            for path in ['/', '/browse/', '/law/', '/saved/', '/api-mcp/', '/grants/', '/institutions/', '/calendar/', '/fields/']:
                with self.subTest(path=path):
                    page = self.client.get(path).content.decode()
                    theirs = path in ['/grants/', '/institutions/', '/calendar/', '/fields/']
                    self.assertInHTML(link if theirs else new_tab(link, ''), page, 1)
                    # The last lines, below the columns: this one, then the two that test_documents checks.
                    self.assertRegex(page, r'(?s)</nav>\s*</div>\s*<div class="container mt-8">\s*<p[^>]*><small><a href="https://code.example/pattic"[^>]*>.*?</p>'
                                           r'\s*<p[^>]*><small>Supported by [^<]*</small></p>\s*<p[^>]*><small>A Proudly Not for profit [^<]*</small></p>\s*</div>\s*</footer>')

    def test_the_india_grants_layout_is_theirs_with_one_line_more(self):
        theirs, ours = [(settings.BASE_DIR / app / 'templates/web/base.html').read_text() for app in ('web', 'pattic')]
        self.assertEqual(ours.replace("    {% include 'pattic/includes/source-code.html' %}\n", ''), theirs)
        self.assertNotEqual(ours, theirs)


class ApiTests(SiteTestCase):
    def test_index_adds_to_the_existing_one(self):
        data = self.client.get('/api/').json()
        self.assertEqual(data['knowledge'], 'http://testserver/api/knowledge/')
        self.assertIn('grants', data)

    def test_record(self):
        data = self.client.get('/api/knowledge/answer/').json()
        self.assertEqual((data['law_area']['slug'], [row['name'] for row in data['credits']], data['sections_cited']),
                         ('fcra', ['Asha Rao'], ['Section 7']))
        self.assertEqual(data['source_url'], 'https://source.example/answer')
        self.assertEqual(self.client.post('/api/knowledge/').status_code, 405)

    def test_filters_sorts_and_errors(self):
        self.assertEqual(self.slugs('/api/knowledge/', kind='deadline'), ['fc-4'])
        self.assertCountEqual(self.slugs('/api/knowledge/', law='gst'), ['news', 'gst-basics'])
        self.assertEqual(self.slugs('/api/knowledge/', q='fcra abroad'), ['answer'])
        self.assertEqual(self.slugs('/api/knowledge/', sort='due')[0], 'fc-4')
        self.assertEqual(self.slugs('/api/contributors/', q='asha'), ['asha-rao'])
        self.assertEqual(self.slugs('/api/law-areas/'), ['fcra', 'gst'])
        for query in ['kind=x', 'status=needs_review', 'source=x', 'sort=x', 'sort=relevance', 'per_page=1000']:
            self.assertEqual(self.client.get('/api/knowledge/?' + query).status_code, 400, query)
        self.assertEqual(self.client.get('/api/deadlines/?from=soon').status_code, 400)

    def test_deadlines_are_one_result_per_date_from_today(self):
        labels = lambda **params: [row['label'] for row in self.client.get('/api/deadlines/', params).json()['results']]
        self.assertEqual(labels(), ['This year', 'Next year'])
        self.assertEqual(labels(**{'from': '2000-01-01', 'to': str(self.today)}), ['Last year'])
        self.assertEqual(labels(law='gst'), [])


class McpTests(SiteTestCase):
    def test_describes_itself_and_its_own_tools(self):
        info = self.rpc('initialize', protocolVersion='2025-06-18').json()['result']
        self.assertEqual((info['serverInfo']['name'], info['protocolVersion']), ('pattic-knowledge', '2025-06-18'))
        names = [tool['name'] for tool in self.rpc('tools/list').json()['result']['tools']]
        self.assertEqual(names, ['search_knowledge', 'get_record', 'list_deadlines', 'search_contributors', 'get_contributor', 'list_law_areas'])

    def test_tools_return_what_the_api_returns(self):
        for name, arguments, url in [
                ('search_knowledge', {'q': 'fcra', 'kind': ['qa']}, '/api/knowledge/?q=fcra&kind=qa'),
                ('get_record', {'slug': 'answer'}, '/api/knowledge/answer/'),
                ('list_deadlines', {'from': '2000-01-01'}, '/api/deadlines/?from=2000-01-01'),
                ('search_contributors', {}, '/api/contributors/'), ('get_contributor', {'slug': 'asha-rao'}, '/api/contributors/asha-rao/'),
                ('list_law_areas', {}, '/api/law-areas/')]:
            result = self.tool(name, **arguments)
            self.assertFalse(result['isError'], name)
            self.assertEqual(result['structuredContent'], self.client.get(url).json())

    def test_bad_requests(self):
        for arguments in [{'kind': ['x']}, {'unknown': 1}, {'q': 5}]:
            self.assertTrue(self.tool('search_knowledge', **arguments)['isError'])
        self.assertTrue(self.tool('get_record')['isError'])
        for params in [{'name': 'search_grants', 'arguments': {}}, {'name': []}, {'name': 'get_record', 'arguments': 'x'}]:
            self.assertEqual(self.rpc('tools/call', **params).json()['error']['code'], -32602, params)
        self.assertEqual(self.client.get('/mcp/knowledge/').status_code, 405)
        self.assertEqual(self.client.post('/mcp/knowledge/', '{', content_type='application/json').json()['error']['code'], -32700)
        self.assertEqual(self.client.post('/mcp/knowledge/', '{}', content_type='application/json',
                                          headers={'origin': 'https://elsewhere.example'}).status_code, 403)
        notice = json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        self.assertEqual(self.client.post('/mcp/knowledge/', notice, content_type='application/json').status_code, 202)


class KindTests(TestCase):
    def test_every_kind_has_a_path(self):
        self.assertEqual(set(KIND_PATHS), set(Kind))
