import json
import re
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import URLError

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from . import documents
from .templatetags.pattic import new_tab

SECTION = '''<section id="not-for-profit"><h2>Proudly Not For Profit</h2><div class="sec-intro"><p>We are proud.</p></div>
<p class="nfp__stmt">T4G is registered.</p><dl class="facts"><dt>CIN</dt><dd>U1</dd><dt>PAN</dt><dd>A1</dd></dl>
<h3 class="desk__stmt">Documents</h3><section class="desk__grp"><h4 class="desk__grp__h">Tax status</h4><ul>
<li><a class="desk__row" href="https://drive.example/80g?a=1&amp;b=2"><span class="t">80G certificate</span></a></li></ul></section>
<section class="desk__grp"><h4 class="desk__grp__h">CSR</h4><a class="desk__row" href="https://drive.example/c"><span class="t">CSR letter</span></a></section>
<section class="desk__grp"><h4 class="desk__grp__h">Policies</h4><a class="desk__row" href="https://drive.example/p"><span class="t">HR</span></a></section>
<section class="desk__grp"><h4 class="desk__grp__h">Company registration</h4><a class="desk__row" href="https://drive.example/a"><span class="t">Articles</span></a></section>
<h3 class="sub-head">Annual Reports</h3><a class="record__row" href="https://drive.example/r"><span class="record__yr">FY2025–26</span>
<span class="record__t">Report</span></a></section>'''


class UpdateDocumentsTests(SimpleTestCase):
    def setUp(self):
        self.file = Path(self.enterContext(TemporaryDirectory())) / 'documents.json'
        self.enterContext(patch.object(documents, 'FILE', self.file))

    def update(self, page):
        out = StringIO()
        answer = {'side_effect': page} if isinstance(page, Exception) else {'return_value': BytesIO(page.encode())}
        with patch('pattic.management.commands.update_documents.urlopen', **answer):
            call_command('update_documents', stdout=out)
        return out.getvalue()

    def test_the_section_is_copied_and_changes_are_named(self):
        self.assertIn('3 documents', self.update(f'<main>{SECTION}</main>'))
        self.assertEqual(json.loads(self.file.read_text()), {
            'heading': 'Proudly Not For Profit', 'intro': 'We are proud.', 'statement': 'T4G is registered.',
            'facts': [['CIN', 'U1'], ['PAN', 'A1']], 'documents_heading': 'Documents',
            'documents': [['Tax status', [['80G certificate', 'https://drive.example/80g?a=1&b=2']]],
                          ['Company registration', [['Articles', 'https://drive.example/a']]], ['CSR', [['CSR letter', 'https://drive.example/c']]]]})
        out = self.update(SECTION.replace('80G certificate', '80G renewal'))
        self.assertIn('- Tax status: 80G certificate', out)
        self.assertIn('+ Tax status: 80G renewal', out)

    def test_a_page_that_cannot_be_read_changes_nothing(self):
        self.update(SECTION)
        before = self.file.read_text()
        for page in [URLError('down'), '<p>Moved</p>', SECTION.replace('desk__row', 'row'), SECTION.replace('>CSR<', '>Other<'), SECTION.replace('>Policies<', '>CSR<'), SECTION.replace('<dd>A1</dd>', '<dd></dd>'),
                     SECTION.replace('https://drive.example/r', 'javascript:alert(1)'),
                     SECTION.replace('</section>', '<a href="https://drive.example/new">New</a></section>')]:
            with self.subTest(page=page), self.assertRaisesMessage(CommandError, 'nothing was changed'):
                self.update(page)
            self.assertEqual(self.file.read_text(), before)


class PagesTests(TestCase):
    def test_the_documents_page_shows_the_chosen_ones(self):
        page, about = self.client.get('/proudly-not-for-profit/'), documents.load()
        for text in [about['heading'], about['intro'], about['statement'], *(word for fact in about['facts'] for word in fact)]:
            self.assertContains(page, text)
        self.assertEqual([(name, len(rows)) for name, rows in about['documents']], [('Tax status', 3), ('Company registration', 7), ('CSR', 1)])
        self.assertContains(page, new_tab('<a href="https://aikyamhq.com/#not-for-profit">All documents</a>', ''), html=True)
        for title, url in [row for _, rows in about['documents'] for row in rows]:
            self.assertContains(page, title)
            self.assertContains(page, f'href="{url.replace("&", "&amp;")}"', 1)

    def test_contact_and_the_footer(self):
        self.assertContains(self.client.get('/contact/'), new_tab('<a class="button" href="https://aikyamhq.com/#contact">Write to aikyam hq</a>', ''), html=True)
        lines = ['Supported by Samagata Foundation · Rohini Nilekani Philanthropies',
                 'A Proudly Not for profit initiative by aikyam, Saathi &amp; Rohini Nilekani Philanthropies']
        for path in ['/', '/browse/', '/contact/', '/proudly-not-for-profit/', '/grants/']:
            with self.subTest(path=path):
                page = self.client.get(path).content.decode()
                # The last two lines of the footer, neither with a link, below the one on the source code.
                self.assertRegex(page, r'\s*'.join(re.escape(f'<p class="text-light"><small>{line}</small></p>') for line in lines) + r'\s*</div>\s*</footer>')
                self.assertGreater(page.index(lines[0]), page.rindex('mosaichq.org') if 'mosaichq.org' in page else 0)
                self.assertNotIn('https://pattic.org/resources/', page)
        for path in ['/contact/', '/proudly-not-for-profit/']:
            self.assertContains(self.client.get('/'), f'<li><a href="{path}">')
            self.assertContains(self.client.get('/sitemap.xml'), f'{path}</loc>')
