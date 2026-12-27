import base64
import hashlib
import hmac
import http.client
import io
import json
import urllib.error
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from .sources import SOURCES, fulltext
from .sources.jobs import JOB
from .sources.base import Item, NoRedirect
from .sources.ghost import CALENDAR_TITLE, token

GHOST_KEY = 'key-id:' + '0a' * 32
CREDENTIALS = {
    'DISCOURSE_SITE': 'https://forum.example.org/', 'DISCOURSE_API_KEY': 'forum-secret',
    'BOOKSTACK_URL': 'https://library.example.org', 'BOOKSTACK_TOKEN_ID': 'id', 'BOOKSTACK_TOKEN_SECRET': 'library-secret',
    'GHOST_URL': 'https://news.example.org', 'GHOST_ADMIN_API_KEY': GHOST_KEY,
}
T1, T2, T3 = ('2026-01-01T10:00:00.000Z', '2026-01-02T10:00:00.000Z', '2026-01-03T10:00:00.000Z')


def http_error(code):
    return urllib.error.HTTPError('https://forum.example.org/x', code, 'error', {}, io.BytesIO())


@override_settings(**CREDENTIALS)
class SourceTestCase(SimpleTestCase):
    def gone(self, key, source_id, responses, visitor=404):
        """What an adapter says about one item, on recorded responses. visitor: the status that its page gives a visitor."""
        adapter = SOURCES[key](None)

        def get(path):
            if isinstance(responses[path], int):
                raise http_error(responses[path])
            return responses[path]

        with patch.object(adapter, 'get', side_effect=get), \
                patch.object(adapter, 'anonymous', side_effect=None if visitor == 200 else http_error(visitor)) as anonymous:
            result = adapter.is_gone(source_id, adapter.base_url + '/its/page')
        self.assertEqual([call.args for call in anonymous.mock_calls], [('/its/page',)] if 404 in responses.values() else [])
        return result

    def discover(self, key, responses):
        """Run an adapter on recorded responses, keyed by path: data, or an HTTP error code. Others fail the test."""
        adapter = SOURCES[key](None)
        self.requested = []

        def download(path):
            self.requested.append(path)
            if isinstance(responses[path], int):
                raise http_error(responses[path])
            return json.dumps(responses[path]).encode(), {}, adapter.base_url + path

        with patch.object(adapter, 'download', side_effect=download), patch.object(adapter, 'anonymous', return_value=b''):
            return adapter, {item.slug: item for item in adapter.calls()}


def post(number, **values):
    return {'id': 100 + number, 'post_number': number, 'post_type': 1, 'username': f'user{number}', 'name': None,
            'created_at': T1, 'updated_at': T1, 'cooked': f'<p>Post {number} body</p>', 'hidden': False,
            'deleted_at': None, 'user_deleted': False, 'accepted_answer': False, **values}


class DiscourseTests(SourceTestCase):
    site = {'categories': [{'id': 1, 'name': 'FCRA', 'slug': 'fcra', 'topic_url': '/t/about-the-fcra-category/90', 'read_restricted': False},
                           {'id': 2, 'name': 'Training', 'slug': 'training', 'read_restricted': False},
                           {'id': 5, 'name': 'Site Feedback', 'slug': 'site-feedback', 'read_restricted': False},
                           {'id': 3, 'name': 'Staff', 'read_restricted': True}, {'id': 4, 'name': 'Unknown'}]}

    def listing(self, *topics, more=None):
        return {'topic_list': {'topics': [{'category_id': 1, 'visible': True, **topic} for topic in topics],
                               'more_topics_url': more}}

    def topic(self, pk, posts, **values):
        return {'id': pk, 'title': f'Topic {pk}', 'slug': f'topic-{pk}', 'category_id': 1, 'created_at': T1, 'tags': [],
                'deleted_at': None, 'post_stream': {'posts': posts, 'stream': [p['id'] for p in posts]}, **values}

    def test_question_with_accepted_answer(self):
        posts = [post(1, name='Asha'), post(2, name='Ravi', created_at=T2, updated_at=T3, accepted_answer=True,
                                            cooked='<p>Yes, see <a href="/t/9">this</a></p>')]
        _, items = self.discover('forum', {'/site.json': self.site, '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 7}),
                                           '/t/7.json': self.topic(7, posts)})
        item = items['forum-7']
        self.assertEqual((item.kind, item.options, item.review, item.category), ('', ('qa', 'announcement', 'course', 'none'), '', 'FCRA'))
        self.assertEqual([(number, p.author, p.username, p.accepted) for number, p in item.posts.items()],
                         [(1, 'Asha', 'user1', False), (2, 'Ravi', 'user2', True)])
        self.assertEqual(item.source_url, 'https://forum.example.org/t/topic-7/7')
        self.assertEqual(item.asked_at, datetime(2026, 1, 1, 10, tzinfo=timezone.utc))
        self.assertEqual(item.answered_at, datetime(2026, 1, 2, 10, tzinfo=timezone.utc))
        self.assertEqual(item.updated_at, datetime(2026, 1, 3, 10, tzinfo=timezone.utc))
        self.assertIn('--- Post 2 by Ravi, 2026-01-02, accepted answer ---\nYes, see [this](https://forum.example.org/t/9)',
                      item.text)

    def test_a_reply_that_is_not_accepted_names_nobody_as_the_answerer(self):
        _, items = self.discover('forum', {'/site.json': self.site, '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 7}),
                                           '/t/7.json': self.topic(7, [post(1), post(2)])})
        self.assertIsNone(items['forum-7'].answered_at)
        self.assertFalse(any(p.accepted for p in items['forum-7'].posts.values()))
        self.assertIn('Post 2 by user2', items['forum-7'].text)

    LIST = '/latest.json?order=created&ascending=true&page=0&per_page=100'

    def test_training_is_a_course_and_feedback_and_the_welcome_topic_wait_for_an_editor(self):
        for values, author, kind, reviewed in [({'category_id': 2}, 'user1', 'course', False), ({'category_id': 5}, 'user1', '', True),
                                               ({}, 'system', '', True)]:
            with self.subTest(values=values, author=author):
                _, items = self.discover('forum', {'/site.json': self.site, self.LIST: self.listing({'id': 7, **values}),
                                                   '/t/7.json': self.topic(7, [post(1, username=author)], **values)})
                item = items['forum-7']
                self.assertEqual((item.kind, item.options, bool(item.review)), (kind, (), reviewed))

    def test_category_descriptions_are_left_out_and_only_wanted_topics_are_fetched(self):
        adapter = SOURCES['forum'](None)
        adapter.only = {'8', '90'}
        responses = {'/site.json': self.site, self.LIST: self.listing({'id': 7}, {'id': 8}, {'id': 90}),
                     '/t/8.json': self.topic(8, [post(1)])}
        with patch.object(adapter, 'get', side_effect=responses.__getitem__), patch.object(adapter, 'anonymous'):
            self.assertEqual([item.source_id for item in adapter.calls()], ['8'])
        self.assertEqual(adapter.left_out, {'about a category': 1})

    def test_private_topics_are_never_fetched(self):
        adapter, items = self.discover('forum', {
            '/site.json': self.site,
            '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 1, 'category_id': 3}, {'id': 2, 'category_id': 4},
                                                              {'id': 3, 'visible': False})})
        self.assertEqual(items, {})
        self.assertEqual(adapter.left_out, {'in a restricted category': 2, 'unlisted': 1})
        self.assertFalse([path for path in self.requested if path.startswith('/t/')])

    def test_topic_moved_to_a_restricted_category_during_the_run_is_left_out(self):
        _, items = self.discover('forum', {'/site.json': self.site, '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 7}),
                                           '/t/7.json': self.topic(7, [post(1)], category_id=3)})
        self.assertEqual(items, {})

    def test_posts_only_staff_can_see_are_left_out(self):
        posts = [post(1), post(2, post_type=4, cooked='Whisper'), post(3, hidden=True, cooked='Flagged'),
                 post(4, deleted_at=T2, cooked='Deleted'), post(5, user_deleted=True, cooked='Withdrawn')]
        _, items = self.discover('forum', {'/site.json': self.site, '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 7}),
                                           '/t/7.json': self.topic(7, posts)})
        self.assertEqual(items['forum-7'].text, '--- Post 1 by user1, 2026-01-01 ---\nPost 1 body')

    def test_a_topic_is_gone_when_the_forum_says_so(self):
        def gone(topic, **options):
            return self.gone('forum', '7', {'/site.json': self.site, '/t/7.json': topic}, **options)
        shown = self.topic(7, [post(1)], visible=True)
        self.assertFalse(gone(shown))
        for change in ({'deleted_at': T2}, {'visible': False}, {'category_id': 3}, {'post_stream': {'posts': [], 'stream': []}}):
            with self.subTest(change=change):
                self.assertTrue(gone({**shown, **change}))
        self.assertTrue(gone(404))
        with self.assertRaises(KeyError):  # A category that the list of categories lacks.
            gone({**shown, 'category_id': 6})
        for topic, visitor in [(403, 404), (500, 404), (404, 500), (404, 200)]:  # The last: the key has lost its rights.
            with self.subTest(topic=topic, visitor=visitor), self.assertRaises((urllib.error.HTTPError, ValueError)):
                gone(topic, visitor=visitor)

    def test_the_list_is_read_in_full_and_oldest_first_before_any_topic(self):
        self.discover('forum', {
            '/site.json': self.site,
            '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 7}, more='/latest?page=1'),
            '/latest.json?order=created&ascending=true&page=1&per_page=100': self.listing({'id': 8}),
            '/t/7.json': self.topic(7, [post(1)]), '/t/8.json': self.topic(8, [post(1)])})
        self.assertEqual([path.split('?')[0] for path in self.requested],
                         ['/site.json', '/latest.json', '/latest.json', '/t/7.json', '/t/8.json'])

    def test_a_topic_deleted_during_the_run_does_not_stop_the_others(self):
        responses = {
            '/site.json': self.site,
            '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 7}, {'id': 8}),
            '/t/7.json': 404, '/t/8.json': self.topic(8, [post(1)])}
        adapter, items = self.discover('forum', responses)
        self.assertEqual((list(items), adapter.left_out), (['forum-8'], {'deleted during the run': 1}))
        with self.assertRaises(urllib.error.HTTPError):
            self.discover('forum', {**responses, '/t/7.json': 500})

    def test_long_topics_and_repeated_entries(self):
        posts = [post(n) for n in range(1, 23)]
        topic = self.topic(7, posts[:20])
        topic['post_stream']['stream'] = [p['id'] for p in posts]
        _, items = self.discover('forum', {
            '/site.json': self.site,
            '/latest.json?order=created&ascending=true&page=0&per_page=100': self.listing({'id': 7}, more='/latest?page=1'),
            '/latest.json?order=created&ascending=true&page=1&per_page=100': self.listing({'id': 7}, {'id': 8}),
            '/t/7.json': topic, '/t/7/posts.json?post_ids%5B%5D=121&post_ids%5B%5D=122': {'post_stream': {'posts': posts[20:]}},
            '/t/8.json': self.topic(8, [post(1)])})
        self.assertEqual(list(items), ['forum-7', 'forum-8'])
        self.assertIn('Post 22 body', items['forum-7'].text)


class BookStackTests(SourceTestCase):
    INHERIT = {'role_permissions': [], 'fallback_permissions': {'inheriting': True, 'view': None}}
    HIDDEN = {'role_permissions': [], 'fallback_permissions': {'inheriting': False, 'view': False}}

    def library(self, pages, chapters=(), rules=None, permissions=('page-view-all', 'book-view-all'), replies=None):
        books = [{'id': 1, 'slug': 'book', 'name': 'FCRA', 'description': 'About FCRA', 'created_at': T1, 'updated_at': T1}]
        pages = [{'name': f'Lesson {p["id"]}', 'slug': f'page-{p["id"]}', 'book_id': 1, 'chapter_id': None, 'draft': False,
                  'template': False, 'priority': p['id'], 'created_at': T1, 'updated_at': T2, **p} for p in pages]
        listing = lambda rows: {'data': list(rows), 'total': len(rows)}
        responses = {f'/api/{name}?count=500&offset=0&sort=id': listing(rows) for name, rows in [
            ('books', books), ('pages', pages), ('chapters', chapters),
            ('roles', [{'id': 1, 'system_name': 'admin'}, {'id': 4, 'system_name': 'public'}])]}
        responses['/api/roles/4'] = {'id': 4, 'permissions': list(permissions)}
        for kind, rows in [('page', pages), ('chapter', chapters), ('book', books)]:
            for row in rows:
                key = f'{kind}/{row["id"]}'
                responses[f'/api/content-permissions/{key}'] = (rules or {}).get(key, self.INHERIT)
        for page in pages:
            html = page.get('html', f'<p>Text {page["id"]}</p>')
            responses[f'/api/pages/{page["id"]}'] = {'html': html, 'raw_html': page.get('raw_html', html)}
        return self.discover('library', {**responses, **(replies or {})})

    def test_pages_become_questions_deadlines_and_one_course(self):
        _, items = self.library([
            {'id': 1, 'priority': 9}, {'id': 2, 'name': 'FAQ: FCRA'}, {'id': 3, 'name': 'Compliance Calendar for FY 26-27'},
            {'id': 4, 'priority': 1, 'html': '<iframe src="https://video.example/1"></iframe><p>Watch</p>'}])
        self.assertEqual({slug: item.kind for slug, item in items.items()},
                         {'library-page-2': 'qa', 'library-page-3': 'deadline', 'library-book-1': 'course'})
        course = items['library-book-1']
        self.assertEqual(course.source_url, 'https://library.example.org/books/book')
        self.assertEqual(course.updated_at, datetime(2026, 1, 2, 10, tzinfo=timezone.utc))
        self.assertTrue(course.text.startswith('About FCRA'))
        self.assertIn('<https://video.example/1>', course.text)
        self.assertLess(course.text.index('Lesson 4'), course.text.index('Lesson 1'))
        self.assertNotIn('Text 2', course.text)
        self.assertEqual(items['library-page-2'].source_url, 'https://library.example.org/books/book/page/page-2')

    def test_a_course_keeps_the_full_text_of_its_pages(self):
        html = ('<h2 id="bkmrk-a" class="x" onclick="run()">Part</h2><h4>Step</h4><h3></h3><p style="color:red">See <strong>this</strong> '
                '<a href="#bkmrk-a" onclick="run()">part</a>, <a href="/books/x">that</a> or <a href="java\tscript:run()">it</a> &lt;b&gt;</p>'
                '<ol start="3" type="a" class="y"><li>Three<ul><li>Inner</li></ul></li></ol>'
                '<table style="width:1px"><colgroup><col></colgroup><tbody><tr><td colspan="2"></td><td>Cell</td></tr></tbody></table>'
                '<p><a href="https://x.example/big.png"><img src="https://x.example/small.png" alt="picture.png"></a></p>'
                '<p><iframe src="https://video.example/1"></iframe></p><script>run()</script><style>p{}</style><!-- note --><hr>')
        _, items = self.library([{'id': 1, 'name': 'A & B', 'html': html}, {'id': 2, 'name': 'FAQ'}, {'id': 3}])
        url = 'https://library.example.org/books/book/page/page-'
        self.assertEqual(items['library-book-1'].data, {'full_text': (
            f'<h3><a href="{url}1">A &amp; B</a></h3>\n<h4>Part</h4><h5>Step</h5> <p>See <strong>this</strong> <a href="{url}1#bkmrk-a">part</a>, '
            '<a href="https://library.example.org/books/x">that</a> or <a>it</a> &lt;b&gt;</p>'
            '<ol start="3" type="a"><li>Three<ul><li>Inner</li></ul></li></ol>'
            '<div class="table"><table><tbody><tr><td colspan="2"></td><td>Cell</td></tr></tbody></table></div> <hr/>\n'
            f'<h3><a href="{url}3">Lesson 3</a></h3>\n<p>Text 3</p>')})
        self.assertEqual(items['library-page-2'].data, {})

    def test_a_page_cannot_put_a_script_in_the_full_text(self):
        attack = '><img src=x onerror=alert(1)>'
        for html in [f'<![CDATA[{attack}]]>', f'<!--{attack}-->', f'<!DOCTYPE {attack}>', f'<!ELEMENT {attack}>', f'<?php {attack}?>', f'<![if x]{attack}<![endif]>',
                     f'<![CDATA[<![CDATA[{attack}]]>', f'<svg><![CDATA[{attack}]]></svg>', '<img src=x onerror=alert(1)>',
                     '<p onclick="alert(1)">x</p>', '<noscript><p title="</noscript><img src=x onerror=alert(1)>"></noscript>',
                     '<a href="java&#9;script:alert(1)">x</a>', '<a href="data:text/html,<script>alert(1)</script>">x</a>']:
            with self.subTest(html=html):
                text = fulltext.page('Lesson', 'https://library.example.org/x', f'<p>Before</p>{html}<p>After</p>')
                tags = BeautifulSoup(text, 'html.parser').find_all(True)
                self.assertLessEqual({tag.name for tag in tags}, {'h3', 'a', 'p'})
                self.assertLessEqual({name for tag in tags for name in tag.attrs}, {'href'})
                self.assertNotRegex(text, r'<[!?]|<img|(?i:href="(?!https://library))')
                self.assertTrue('Before' in text and 'After' in text)

    def test_the_words_of_the_full_text_stay_apart(self):
        for html, expected in [
                ('<p>Section<strong>&nbsp;</strong>12A</p>', '<p>Section\xa012A</p>'),
                ('<p>file<span> </span>Form<em><b> </b></em>10B</p>', '<p>file Form 10B</p>'),
                ('<p>Sec<span></span>tion</p>', '<p>Section</p>'),
                ('<p>one<img src="x.png">two</p>', '<p>one two</p>'),
                ('One<p> </p>two', 'One two'),
                ('<section>One</section><section>Two</section>', '<div>One</div><div>Two</div>'),
                ('<details><summary>One</summary>Two</details>', '<div><div>One</div>Two</div>'),
                ('<dl><dt>FCRA</dt><dd>Foreign</dd></dl>', '<dl><dt>FCRA</dt><dd>Foreign</dd></dl>'),
                ('<p><s>1</s> <del datetime="x">2</del> <strike>3</strike> 4</p>', '<p><s>1</s> <del>2</del> <strike>3</strike> 4</p>'),
                ('<p>By <span style="text-decoration: line-through;">30 <b>June</b></span> 31 July</p>', '<p>By <s>30 </s><b><s>June</s></b> 31 July</p>'),
                ('<ul style="text-decoration:line-through"><li>Old</li></ul>', '<ul><li><s>Old</s></li></ul>')]:
            with self.subTest(html=html):
                self.assertEqual(fulltext.page('L', 'https://x.example/', html).split('</h3>\n')[1], expected)

    def test_drafts_and_templates_are_left_out(self):
        adapter, items = self.library([{'id': 1, 'draft': True}, {'id': 2, 'template': True}])
        self.assertEqual(items, {})
        self.assertEqual(adapter.left_out, {'draft or template pages': 2, 'books with no public page': 1})

    def test_hidden_content_is_never_fetched(self):
        chapter = {'id': 5, 'priority': 1}
        for hidden in ('page/1', 'chapter/5', 'book/1'):
            with self.subTest(hidden=hidden):
                adapter, items = self.library([{'id': 1, 'chapter_id': 5}], [chapter], {hidden: self.HIDDEN})
                self.assertEqual(items, {})
                self.assertEqual(adapter.left_out['pages not public'], 1)
                self.assertNotIn('/api/pages/1', self.requested)

    def test_text_included_from_hidden_pages_is_dropped(self):
        includes = {'id': 1, 'html': '<p>Own text</p><p>Secret</p>', 'raw_html': '<p>Own text</p><p>{{@2#part}}</p>'}
        for middle, rules in [('<p>Secret</p>', {'page/2': self.HIDDEN}),  # Directly.
                              ('<p>{{@3}}</p>', {'page/3': self.HIDDEN})]:  # Through a public page.
            with self.subTest(middle=middle):
                adapter, items = self.library([includes, {'id': 2, 'raw_html': middle}, {'id': 3}], rules=rules)
                text = items['library-book-1'].text
                self.assertIn('Own text', text)
                self.assertNotIn('Secret', text)
                self.assertNotIn('{{@', text.split('Lesson 2')[0])
                self.assertTrue(adapter.left_out['includes on pages that include hidden text'])
        # A draft or missing page is not known to be public either.
        self.assertNotIn('Secret', self.library([includes, {'id': 2, 'draft': True}])[1]['library-book-1'].text)

    def test_text_included_from_public_pages_is_kept(self):
        page = {'id': 1, 'html': '<p>Shared</p>', 'raw_html': '<p>{{@2}}</p>'}
        looped = {'id': 2, 'raw_html': '<p>{{@1}}</p>'}
        adapter, items = self.library([page, looped])
        self.assertIn('Shared', items['library-book-1'].text)
        self.assertEqual(adapter.left_out, {})

    def test_a_hidden_book_is_not_named_by_its_public_pages(self):
        public = {'role_permissions': [{'role_id': 4, 'view': True}], 'fallback_permissions': {'inheriting': True, 'view': None}}
        adapter, items = self.library([{'id': 1, 'name': 'FAQ: One'}, {'id': 2}],
                                      rules={'page/1': public, 'page/2': public, 'book/1': self.HIDDEN})
        item, = items.values()
        self.assertEqual((item.slug, item.category, item.source_url),
                         ('library-page-1', '', 'https://library.example.org/link/1'))
        self.assertEqual(adapter.left_out, {'course pages in a hidden book': 1})

    def test_records_deleted_during_the_run_do_not_stop_the_others(self):
        for path in ('/api/pages/1', '/api/content-permissions/page/1'):
            with self.subTest(path=path):
                adapter, items = self.library([{'id': 1}, {'id': 2, 'name': 'FAQ: Two'}], replies={path: 404})
                self.assertEqual((list(items), adapter.left_out), (['library-page-2'], {'deleted during the run': 1}))
        with self.assertRaises(urllib.error.HTTPError):
            self.library([{'id': 1}], replies={'/api/roles/4': 404})

    def test_a_page_or_book_is_gone_when_the_library_says_so(self):
        page = {'id': 1, 'book_id': 1, 'chapter_id': None, 'draft': False, 'template': False}
        second = {**page, 'id': 2, 'chapter_id': 3}
        loose = {name: value for name, value in page.items() if name != 'chapter_id'}  # As the library gives it.
        book = {'id': 1, 'contents': [{**loose, 'type': 'page'}, {'id': 3, 'type': 'chapter', 'pages': [second]}]}

        def gone(source_id, rules=None, **replies):
            responses = {
                '/api/roles?count=500&offset=0&sort=id': {'data': [{'id': 4, 'system_name': 'public'}], 'total': 1},
                '/api/roles/4': {'id': 4, 'permissions': ['page-view-all', 'book-view-all']},
                **{f'/api/content-permissions/{key}': (rules or {}).get(key, self.INHERIT) for key in ('page/1', 'page/2', 'chapter/3', 'book/1')},
                '/api/pages/1': replies.get('page', page), '/api/books/1': replies.get('book', book)}
            return self.gone('library', source_id, responses)
        self.assertFalse(gone('page-1') or gone('book-1'))
        self.assertTrue(gone('page-1', page=404) and gone('book-1', book=404))
        self.assertTrue(gone('page-1', {'page/1': self.HIDDEN}) and gone('page-1', page={**page, 'draft': True}))
        self.assertTrue(gone('book-1', {'book/1': self.HIDDEN}))
        self.assertFalse(gone('book-1', {'page/1': self.HIDDEN}))  # The page in the chapter is still public.
        self.assertTrue(gone('book-1', {'page/1': self.HIDDEN, 'chapter/3': self.HIDDEN}))
        with self.assertRaises(urllib.error.HTTPError):
            gone('page-1', page=403)

    def test_public_role_rule_overrides_the_level_above(self):
        rule = lambda role, view: {**self.HIDDEN, 'role_permissions': [{'role_id': role, 'view': view}]}
        self.assertTrue(self.library([{'id': 1, 'name': 'FAQ'}], rules={'page/1': rule(4, True), 'book/1': self.HIDDEN})[1])
        self.assertFalse(self.library([{'id': 1}], rules={'page/1': rule(4, False)})[1])
        self.assertFalse(self.library([{'id': 1}], rules={'page/1': rule(1, True)})[1])

    def test_library_that_needs_sign_in_yields_nothing(self):
        self.assertFalse(self.library([{'id': 1}], permissions=())[1])


class GhostTests(SourceTestCase):
    def entry(self, pk, *tags, **values):
        return {'id': pk, 'title': pk, 'slug': pk, 'html': f'<p>{pk} text</p>', 'url': f'https://news.example.org/{pk}/',
                'status': 'published', 'visibility': 'public', 'created_at': T1, 'published_at': T1, 'updated_at': T2,
                'tags': [{'slug': tag} for tag in tags], **values}

    def path(self, name, page=1):
        return (f'/ghost/api/admin/{name}/?filter=status:published&formats=html&fields=id,title,slug,html,url,status,'
                f'visibility,created_at,updated_at,published_at&include=tags&limit=100&page={page}')

    def test_posts_become_records_and_pages_do_not(self):
        paged = lambda name, rows, following=None: {name: rows, 'meta': {'pagination': {'next': following}}}
        adapter, items = self.discover('newsletter', {
            self.path('posts'): paged('posts', [self.entry('news', 'newsletters', 'fcra'),
                                                self.entry('dates', 'newsletters', 'compliance-calendar')], 2),
            self.path('posts', 2): paged('posts', [self.entry('other'), self.entry('emailed', 'newsletters', status='sent'),
                                                   self.entry('members', 'newsletters', visibility='members'),
                                                   self.entry('faq', 'hash-faq'), self.entry('answers', 'forum-library'),
                                                   self.entry('october', 'newsletters', title='October Compliance Calendar'),
                                                   self.entry('webinar', title='Webinar: How to build your compliance calendar'),
                                                   self.entry('about', 'hash-faq', title='How to use the PATTIC Compliance Calendar'),
                                                   self.entry('year', 'hash-faq', title='Compliance Calendar')])})
        calendar = ('announcement', ())
        choice = ('', ('announcement', 'course'))
        self.assertEqual({slug: (item.kind, item.options) for slug, item in items.items()}, {
            'newsletter-post-news': choice, 'newsletter-post-dates': calendar, 'newsletter-post-other': choice, 'newsletter-post-webinar': choice,
            'newsletter-post-october': calendar, 'newsletter-post-year': calendar})
        self.assertEqual(items['newsletter-post-news'].text, 'news text')
        self.assertEqual(adapter.left_out, {'not public': 2, 'about PATTIC itself': 3})
        for title, issue in [
                ('November Compliance Calendar for NPOs', True), ('Compliance Calendar October 2025', True), ('December Compliance Calendar 2025', True),
                ('October 2026 Compliance Calendar for Non Profits', True), ('Compliance Calendar for FY 2026-27', True),
                ('Compliance calendar basics: a course', False), ('Our October 2026 webinar on the compliance calendar', False)]:
            with self.subTest(title=title):
                self.assertEqual(bool(CALENDAR_TITLE.fullmatch(title)), issue)

    def test_a_post_is_gone_when_the_newsletter_says_so(self):
        path = '/ghost/api/admin/posts/news/?fields=id,title,slug,html,url,status,visibility,created_at,updated_at,published_at'
        gone = lambda reply: self.gone('newsletter', 'post-news', {path: reply})
        self.assertFalse(gone({'posts': [self.entry('news')]}))
        self.assertTrue(gone({'posts': [self.entry('news', status='draft')]}) and gone({'posts': [self.entry('news', visibility='members')]}))
        self.assertTrue(gone(404))
        with self.assertRaises(urllib.error.HTTPError):
            gone(401)

    def test_token_is_a_short_lived_admin_jwt(self):
        head, claims, signature = token(GHOST_KEY).split('.')
        decode = lambda part: base64.urlsafe_b64decode(part + '=' * (-len(part) % 4))
        self.assertEqual(json.loads(decode(head)), {'alg': 'HS256', 'typ': 'JWT', 'kid': 'key-id'})
        claims_data = json.loads(decode(claims))
        self.assertEqual((claims_data['aud'], claims_data['exp'] - claims_data['iat']), ('/admin/', 300))
        self.assertEqual(decode(signature), hmac.new(bytes.fromhex('0a' * 32), f'{head}.{claims}'.encode(), hashlib.sha256).digest())


class JobsTests(SourceTestCase):
    def path(self, page):
        return f'/api/jobs?pagination%5Bpage%5D={page}&pagination%5BpageSize%5D=100'

    def feed(self, *jobs, pages=1, total=None):
        return {'data': [{'title': f'Job {pk}', 'slug': f'job-{pk}', 'updatedAt': T1, 'publishedAt': T1, 'closingDate': None,
                          'location': None, 'salary': None, 'skills': ['Tally'], 'excerpt': 'Keep books', 'jobType': 'full-time',
                          'description': 'Long text', 'id': pk} for pk in jobs],
                'meta': {'pagination': {'pageCount': pages, 'total': total or len(jobs)}}}

    def test_every_page_is_read(self):
        adapter, items = self.discover('jobs', {self.path(1): self.feed(1, pages=2, total=2), self.path(2): self.feed(2, pages=2, total=2)})
        item = items['jobs-2']
        self.assertEqual((item.kind, item.source_url), (JOB, 'https://aikyamjobs.org/jobs/job-2'))
        self.assertEqual((item.data['location'], item.data['skills'], item.data['closes_at']), ('', ['Tally'], None))
        self.assertEqual(adapter.listed, {'1', '2'})

    def test_an_incomplete_feed_is_an_error(self):
        # Jobs missing from the feed are dropped, so half a feed must not pass for a whole one.
        for feed in (self.feed(1, total=2), self.feed()):
            with self.assertRaisesMessage(ValueError, 'The jobs feed gave'):
                self.discover('jobs', {self.path(1): feed})


@patch('pattic.sources.base.cooldown')
@patch('pattic.sources.base.pace')
class RequestTests(SourceTestCase):
    def test_credentials_and_agent_are_sent_only_to_the_source(self, *_):
        adapter = SOURCES['forum'](None)
        response = SimpleNamespace(read=lambda size: b'{"ok": 1}', headers={}, url='https://forum.example.org/x')
        with patch('pattic.sources.base.urlopen', return_value=nullcontext(response)) as opened:
            self.assertEqual(adapter.get('/x'), {'ok': 1})
            request, = opened.call_args.args
            self.assertEqual((request.get_method(), request.get_header('Api-key'), request.get_header('Api-username')),
                             ('GET', 'forum-secret', 'system'))
            self.assertNotIn('urllib', request.get_header('User-agent').lower())
            for url in ('https://evil.example/x', 'http://forum.example.org/x', 'https://forum.example.org.evil.example/x'):
                with self.subTest(url=url), self.assertRaisesMessage(ValueError, 'Refusing'):
                    adapter.get(url)
            with self.assertRaisesMessage(ValueError, 'read-only'):
                adapter.download('/x', data=b'write')
            self.assertEqual(opened.call_count, 1)
        self.assertIsNone(NoRedirect().redirect_request(request, None, 302, '', {}, 'https://evil.example/'))

    def test_sites_that_ask_visitors_to_sign_in_are_refused(self, *_):
        for key, code in [('forum', 403), ('library', 302)]:
            adapter = SOURCES[key](None)
            with self.subTest(key=key), patch('pattic.sources.base.urlopen', side_effect=http_error(code)) as opened, \
                    self.assertRaisesMessage(ValueError, 'asks visitors to sign in'):
                list(adapter.calls())
            request, = opened.call_args.args  # One request, without the key.
            self.assertEqual(opened.call_count, 1)
            self.assertFalse({'Api-key', 'Api-username', 'Authorization'} & set(request.headers))

    def test_refusals_are_not_retried_in_a_browser(self, *_):
        adapter = SOURCES['forum'](None)
        with patch('pattic.sources.base.urlopen', side_effect=http_error(403)) as opened, \
                patch.object(adapter, 'browser_download') as browser, self.assertRaises(urllib.error.HTTPError):
            adapter.get('/x')
        self.assertEqual(opened.call_count, 1)
        browser.assert_not_called()

    def test_rate_limits_and_network_errors_are_retried(self, _, cooldown):
        adapter = SOURCES['forum'](None)
        response = SimpleNamespace(read=lambda size: b'{}', headers={}, url='https://forum.example.org/x')
        with patch('pattic.sources.base.urlopen', side_effect=[http_error(429), TimeoutError(), nullcontext(response)]):
            self.assertEqual(adapter.get('/x'), {})
        self.assertEqual(cooldown.call_count, 2)
        def cut_off(size):
            raise http.client.IncompleteRead(b'{')
        with patch('pattic.sources.base.urlopen', side_effect=[nullcontext(SimpleNamespace(read=cut_off)), nullcontext(response)]):
            self.assertEqual(adapter.get('/y'), {})

    def test_missing_settings_are_named(self, *_):
        with override_settings(DISCOURSE_SITE=''), self.assertRaisesMessage(ValueError, 'DISCOURSE_SITE'):
            SOURCES['forum'](None)
        with override_settings(DISCOURSE_API_KEY=''), self.assertRaisesMessage(ValueError, 'DISCOURSE_API_KEY'):
            SOURCES['forum'](None).get('/x')


class DiscoverCommandTests(SourceTestCase):
    def run_command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        try:
            call_command('discover_sources', *args, stdout=out, stderr=err)
        except CommandError as error:
            err.write(str(error))
        return out.getvalue(), err.getvalue()

    def item(self, pk, kind='qa'):
        return Item(source='forum', source_id=pk, kind=kind, title=f'Title {pk}', source_url='', text='Text',
                    updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc))

    def test_prints_counts_and_samples_without_a_database(self):
        # SimpleTestCase fails on any query.
        items = [self.item('1'), self.item('2'), self.item('3', 'announcement')]
        with patch.object(SOURCES['forum'], 'calls', return_value=items):
            out, err = self.run_command('forum', '--samples', '1')
        self.assertIn('forum: 3 items', out)
        self.assertIn('Q&A: 2', out)
        self.assertIn('Title 1', out)
        self.assertNotIn('Title 2', out)
        self.assertEqual(err, '')

    def test_one_failing_source_does_not_hide_the_others(self):
        with patch.object(SOURCES['forum'], 'calls', side_effect=ValueError('down')), \
                patch.object(SOURCES['library'], 'calls', return_value=[self.item('1')]):
            out, err = self.run_command('forum', 'library')
        self.assertIn('library: 1 items', out)
        self.assertIn('Sources with failures: forum', err)
        self.assertIn('Unknown source: other', self.run_command('other')[1])