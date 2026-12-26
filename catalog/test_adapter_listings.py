import json
from unittest.mock import patch

from django.test import SimpleTestCase

from .adapters import ADAPTERS
from .health import SourceError
from .text import within_budget


class AdapterListingTests(SimpleTestCase):
    def discover(self, key, html):
        adapter = ADAPTERS[key](None)
        url = adapter.base_url + adapter.listings[0].url if adapter.listings else adapter.base_url
        with patch.object(adapter, 'download', return_value=(html.encode(), {}, url)):
            return list(adapter.calls())

    def test_meity_division_uses_only_the_named_sections_current_pdf(self):
        adapter = ADAPTERS['meity'](None)
        title = 'Call for project proposals in Cyber Security'
        path = '/ministry/our-groups/details/cyber-security-division-gNxIDOtQWa'
        feed = [{'id': 30287, 'acf': {'title': title, 'internal_link': path}}]
        pdf = adapter.base_url + '/current.pdf'
        sections = [
            {'title': 'Other', 'details': [{'upload_document': {'url': '/unrelated.pdf'}}]},
            {'title': title, 'details': [{'upload_document': {'url': pdf}, 'file': [42]}]},
        ]

        def download(url):
            if 'whats_new' in url:
                return json.dumps(feed).encode(), {}, url
            if 'central_documents' in url:
                return b'[]', {}, url
            self.assertIn('our_division?slug=cyber-security-division&', url)
            return json.dumps([{'acf': {'category': sections}}]).encode(), {}, url

        with patch.object(adapter, 'download', side_effect=download):
            call, = adapter.calls()
            self.assertEqual(call.slug, 'meity-30287')
            self.assertEqual(call.source_url, adapter.base_url + path)
            self.assertEqual((call.official_url, call.documents), (pdf, [pdf]))
            sections.append(sections[-1])
            with self.assertRaises(SourceError):
                list(adapter.calls())

    def test_bsf_extracts_programme_and_faq_from_redirected_page(self):
        adapter = ADAPTERS['bsf'](None)
        call, = adapter.calls()
        body = b'<header>Menu</header><main id="PAGES_CONTAINER"><section>Small Grants Programme</section><section>Who can apply?</section></main>'
        final = adapter.base_url + '/small-grants-programme'
        with patch.object(adapter, 'download', return_value=(body, {'Content-Type': 'text/html'}, final)):
            doc, = adapter.documents(call)
        self.assertIn('Who can apply?', doc.text)
        self.assertNotIn('Menu', doc.text)
        self.assertEqual(call.slug, 'bsf-fdf3ad6020dc5979')

    def test_runx1_does_not_replace_alsf_with_an_unrelated_award(self):
        page = '<main>RUNX1 RESEARCHERS<section data-section-id="1">{}</section></main>'
        self.assertEqual(self.discover('runx1', page.format('Blood Cancer UK Project Grant')), [])
        call, = self.discover('runx1', page.format('<a href="/RRP-ALSF-guidelines.pdf">Grant</a>'))
        self.assertEqual(call.slug, 'runx1-1bdbb85fc8181318')
        with self.assertRaises(SourceError):
            self.discover('runx1', page.format('ALSF Early Career Investigator Grant'))

    def test_frias_static_export_preserves_scheme_identity_and_excludes_africa(self):
        html = """<main><a href="../../call-for-applications-frias-early-career-fellowship-2027-28/index.html">Read more</a>
            <a href="../../call-for-applications-frias-africa/index.html">Read more</a></main>"""
        call, = self.discover('frias', html)
        self.assertEqual(call.slug, 'frias-9d53d17fbde1d154')

    def test_easia_groups_each_form_with_its_guidelines_and_keeps_unpaired_calls(self):
        html = """<table><tr><td><a href="pdf/cfp16/guide.pdf">Call Guidelines</a>
            <a href="pdf/cfp16/official_e-asia_16th-call_common-application-form_agriculture.docx">Common Application Form</a></td></tr>
            <tr><td><a href="pdf/cfp17/new.pdf">Call Guidelines</a></td></tr>
            <tr><td><a href="pdf/cfp15/results.pdf">Review Results</a></td></tr></table>"""
        current, new = self.discover('easia', html)
        self.assertEqual(current.slug, 'easia-ea18af597afdf4e3')
        self.assertEqual(current.documents, [current.official_url, 'https://www.the-easia.org/jrp/pdf/cfp16/guide.pdf'])
        self.assertTrue(new.official_url.endswith('/new.pdf'))
        from .models import FetchedDocument
        docs = [FetchedDocument(url=url, text='x' * size) for url, size in zip(current.documents, (21748, 139776))]
        self.assertEqual(within_budget(docs, ADAPTERS['easia'].context_limit), (docs, []))

    def test_gdn_uses_card_title_and_excludes_closed_calls(self):
        card = '<div><a class="mobile-h6" href="/calls-and-grants/call-{}">{}</a><p>{}</p></div>'
        html = '<main>' + card.format('ideas', 'Call for Ideas', 'Applications Closed') + card.format(
            'research', 'Call for Research Teams', 'Apply now') + card.format('blogs', 'Call for Blogs', 'Research') + '</main>'
        call, = self.discover('gdn', html)
        self.assertEqual(call.official_url, 'https://www.gdn.int/calls-and-grants/call-research')

    def test_optional_rounds_preserve_standing_programmes(self):
        sff = '<a href="/rolling-application">Rolling Application</a><a href="/2026/application">2026 Round (closed)</a>'
        self.assertEqual(len(self.discover('sff', sff)), 1)
        self.assertEqual(len(self.discover('sff', sff + '<a href="/2027/application">2027 Grant Round</a>')), 2)
        aspire = '<main><h1>ASPIRE Award</h1>{}</main>'
        self.assertEqual(len(self.discover('markfoundation', aspire.format(''))), 3)
        self.assertEqual(len(self.discover('markfoundation', aspire.format('<a href="/request-for-proposals/">RFP</a>'))), 4)

    def test_empty_listings_still_require_recognizable_markup(self):
        pages = {
            'apn': '<a class="c-card" href="/news/1"><span class="c-card__title-text">[CLOSED] Call for Proposals</span></a>',
            'maxweber': '<div class="news-list-view"><div class="article"><h4>Vacancy</h4></div></div>',
            'nmhs': '<a href="PDF/Advertisement/Project_Call/guidelines.pdf">NMHS Guidelines</a>',
            'czi': '<main><h2>Open funding opportunities</h2><a href="/funding/rfa-one">Biohub RFA</a></main>',
        }
        for key, page in pages.items():
            with self.subTest(key=key):
                self.assertTrue(ADAPTERS[key].empty_message)
                self.assertEqual(self.discover(key, page), [])
        for key in [*pages, 'gdn', 'runx1', 'sff', 'markfoundation']:
            with self.subTest(key=key), self.assertRaises(SourceError):
                self.discover(key, '<main>Unavailable</main>')
