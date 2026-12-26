"""Official Indian funding sources. Shared parsing lives in listing.py and ministry.py."""
import json
import re
from copy import copy
from dataclasses import dataclass, replace
from datetime import datetime
from urllib.parse import parse_qs, quote, urlsplit
from zoneinfo import ZoneInfo

from ..health import SourceError, observe
from ..text import html_to_text
from .base import Adapter
from .browser import SourceBlocked
from .listing import Listing, ListingAdapter, NOISE, Programme, absolute
from .ministry import MinistryAdapter

IST = ZoneInfo('Asia/Kolkata')

# Broad subject fields (Category slugs); a source's `fields` is its remit, see catalog.categories.
N, E, M, A, S, H = ('natural-sciences', 'engineering-and-technology', 'medical-and-health-sciences',
                    'agricultural-and-veterinary-sciences', 'social-sciences', 'humanities-and-the-arts')
SCIENCE = (N, E, M, A)
BIOTECH = ('biological-sciences', 'medical-biotechnology', 'industrial-biotechnology', 'agricultural-biotechnology',
           'environmental-biotechnology')


class CSIRAdapter(ListingAdapter):
    """HRDG page URLs embed content IDs that rotate; menu IDs (the programmes' `url`) are stable."""

    def calls(self):
        soup, final = self.page('/Home/Index/1')
        menu = {match[1]: absolute(final, link['href']) for link in soup.select('.main-nav a[href]')
                if (match := re.search(r'/Default/\d+/(\d+)$', link['href']))}
        for programme in self.programmes:
            if programme.url not in menu:
                raise ValueError(f'CSIR menu {programme.url} ({programme.name}) not found at {final}')
            call = self.make_call(programme.name, menu[programme.url], final)
            call.slug = f'csir-menu-{programme.url}'
            yield call


class IndiaAllianceAdapter(ListingAdapter):
    """Programme pages are stubs; the competitions page loads every scheme's text from a POST-only JSON API."""
    api = 'https://api.indiaalliance.org/web/Fetch_All_Phase3'
    documents = Adapter.documents

    def download(self, url, headers=None):
        if not url.startswith(self.api):
            return super().download(url, headers)
        if not hasattr(self, '_phase3'):
            body, info, _ = super().download(self.api, headers=headers, data=b'{}')
            self._phase3 = body, info
        return *self._phase3, url

    def tabs(self, body):
        return {item['Content_Title'] or page['Title']: item['Content_Body'] for page in json.loads(body)['extras']['Data']
                if page['Title'] not in ('Competitions at a Glance', 'FAQs') for item in page['All_Content_Information']}

    def calls(self):
        for name in self.tabs(self.download(self.api)[0]):
            call = self.make_call(f'India Alliance {name}', f'{self.api}?tab={quote(name)}', self.base_url)
            call.official_url = absolute(self.base_url, '/phase-iii/competitions')
            yield call

    def to_text(self, body, content_type, url=''):
        if not url.startswith(self.api):
            return super().to_text(body, content_type, url)
        return html_to_text(self.tabs(body)[parse_qs(urlsplit(url).query)['tab'][0]], url)


class MeitYAdapter(MinistryAdapter):
    """Division pages load their call PDFs from WordPress accordion sections."""

    def calls(self):
        for call in super().calls():
            match = re.fullmatch(r'/ministry/our-groups/details/(.+)-[^/]+', urlsplit(call.official_url).path)
            if not match:
                yield call
                continue
            endpoint = f'/cms/wp-json/wp/v2/our_division?slug={quote(match[1])}&acf_format=standard'
            divisions = json.loads(self.download(endpoint)[0])
            sections = [section for division in divisions for section in division['acf']['category']
                        if section['title'].strip().casefold() == call.name.casefold()]
            if len(sections) != 1:
                raise SourceError('selector_missing', f'Expected one division section for {call.name}', call.official_url)
            urls = [absolute(self.base_url, pdf['url']) for item in sections[0]['details']
                    if (pdf := item.get('upload_document') or item.get('upload_document_both'))]
            if not urls or not all(urls):
                raise SourceError('document_missing', f'No division PDF for {call.name}', call.official_url)
            call.source_url = call.official_url
            call.official_url = urls[0]
            call.documents = list(dict.fromkeys(urls))
            yield call


class DSTAdapter(MinistryAdapter):
    """e-PMS has calls the CMS feed omits; its failures are only warnings."""
    epms = Listing('https://onlinedst.gov.in/', 'table:-soup-contains("Programme or Scheme") tr',
                   'a[href*="Projectproposalformat"]', 'td:nth-of-type(2)')

    def calls(self):
        seen = set()
        for call in super().calls():
            seen.add(call.official_url)
            yield call
        try:
            portal = copy(self)
            portal.listings = (self.epms,)
            found = list(ListingAdapter.calls(portal))
        except (OSError, ValueError, SourceBlocked) as error:
            if self.job:
                observe(self.job, error, 'discovery', self.epms.url, warning=True)
            return
        yield from (call for call in found if call.official_url not in seen)


class IndiaHealthFundAdapter(ListingAdapter):
    """Titles are sibling headings of the links (some PDFs), so a Listing cannot name them."""

    def calls(self):
        soup, final = self.page('/request-for-proposals/')
        headings = soup.select('main .elementor-widget-heading:has(+ .elementor-widget-button)')
        if not headings:
            raise SourceError('selector_missing', f'No RFP headings found at {final}', final)
        seen = set()
        for heading in headings:
            name = heading.get_text(' ', strip=True)
            link = heading.find_next_sibling().select_one('a[href]')
            target = absolute(final, link['href']) if link else ''
            if name and target and target not in seen and '(closed)' not in name.lower() and not NOISE.search(name):
                seen.add(target)
                yield self.make_call(name, target, final)

    def to_text(self, body, content_type, url=''):
        text = super().to_text(body, content_type, url)
        if 'Nexa-Lighthouse-RFP' in url:
            # Keep the call and eligible-country/review appendices; omit funder
            # background and legal boilerplate, retaining original page numbers.
            pages = re.split(r'(?=--- Page \d+ ---)', text)
            text = ''.join(page for page in pages if not re.match(
                r'--- Page \d+ ---\s+(?:Table of Contents|Nexa: Funding Opportunity \| Appendix [AD]\b)', page))
        return text.strip()


class SerendipityAdapter(ListingAdapter):
    """Follow the newest public grant archive linked from the grants overview."""

    def calls(self):
        listing, = self.listings
        soup, final = self.page(listing.url)
        archives = []
        for link in soup.select('a[href*="/grant_type/"]'):
            target = absolute(final, link['href'])
            parts = urlsplit(target)
            match = re.fullmatch(r'/grant_type/(\d{4})/?', parts.path)
            if match and parts.netloc == urlsplit(final).netloc:
                archives.append((int(match[1]), target))
        if not archives:
            raise SourceError('selector_missing', f'No annual grant archives at {final}', final)
        archive = copy(self)
        archive.listings = (replace(listing, url=max(archives)[1]),)
        yield from ListingAdapter.calls(archive)


class DBTAdapter(ListingAdapter):
    """The call listing renders client-side from this JSON feed; reading it directly skips Chromium."""
    feed, listing = '/data-view?name=call-for-proposals', '/offerings/call-for-proposals'

    def calls(self):
        body, _, final = self.download(self.feed)
        try:
            items = json.loads(body)
        except ValueError:  # Eg. a challenge page or a browser-rendered fallback.
            items = None
        if not isinstance(items, list):
            raise SourceError('selector_missing', f'Unexpected DBT feed at {final}', final)
        listing, seen = absolute(self.base_url, self.listing), set()
        for item in items:
            title, url = (item.get('title') or '').strip(), (item.get('file_url') or '').strip()
            target = absolute(self.base_url, url) if url else ''
            if not title or not target or target in seen or NOISE.search(title):
                continue
            seen.add(target)
            call = self.make_call(title, target, listing)
            call.starts_at = dbt_date(item.get('start_date'))
            # Rolling calls list a display window, not a deadline; leave it to the documents.
            if not re.search(r'\brolling\b', title, re.I):
                call.ends_at = dbt_date(item.get('end_date'), end=True)
            yield call


def dbt_date(value, end=False):
    try:
        day = datetime.strptime((value or '').strip(), '%d-%m-%Y')
    except ValueError:
        return None
    return day.replace(hour=23, minute=59, second=59, tzinfo=IST) if end else day.replace(tzinfo=IST)


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    listings: tuple = ()
    programmes: tuple = ()
    schemes: tuple = ()
    kind: str = 'national_govt'
    country: str = 'IN'
    content: str = 'main, article, #content, .region-content'
    attachment_hosts: tuple = ()
    attachment_exclude: str = ''  # Appended to the adapter's own exclusions.
    attachment_include: str = ''  # Explicit exception to attachment exclusions.
    adapter: type = ListingAdapter
    rendered: bool = False
    browser_ready: tuple = ()
    empty_message: str = ''
    context_limit: int | None = None
    fields: tuple = ()
    field_rules: tuple = ()


SOURCES = {
    'dst': Source('Department of Science and Technology (DST)', 'https://www.dst.gov.in', fields=SCIENCE, field_rules=((r'heritage', ('history-and-archaeology', 'arts', 'materials-engineering', 'chemical-sciences')), (r'policy research', (S,)), (r'cognitive', ('psychology-and-cognitive-sciences', 'basic-medicine', 'computer-and-information-sciences'))), adapter=DSTAdapter, schemes=(
        'policy-research-cell-prc', 'cognitive-science-research-initiative-csri', 'wise-kiran', 'inspire-scheme',
        'inspire-manak', 'purse-promotion-of-university-research-and-scientific-excellence',
        'fund-for-improvement-of-st-infrastructure-in-universities-and-higher-educational-institutions-fist',
        'sathi-sophisticated-analytical-technical-help-institutes',
        'supreme-support-for-up-gradation-preventive-repair-maintenance-of-equipment',
        'science-for-equity-empowerment-and-development-seed', 'science-and-heritage-research-initiative-shri-cell',
        'international-st-cooperation-istc', 'st-entrepreneurship-development-sted', 'technology-development-and-transfer-tdt',
        'climate-change-missions-ccm', 'nano-advanced-materials-division-namd', 'state-science-technology-programme-sstp-2',
    ), content='main, article, .entry-content, .about-fellow, #colab, .wrap-style, section.container-fluid, #divprojectformat'),
    'indiaalliance': Source('DBT/Wellcome Trust India Alliance', 'https://www.indiaalliance.org', fields=('biological-sciences', M), kind='private_foundation', adapter=IndiaAllianceAdapter),
    'dbt': Source('Department of Biotechnology (DBT)', 'https://dbt.gov.in', fields=BIOTECH, adapter=DBTAdapter),
    'birac': Source('Biotechnology Industry Research Assistance Council (BIRAC)', 'https://birac.nic.in', fields=BIOTECH, listings=(
        Listing('/cfp.php', 'a[href^="cfp_view.php?"]', heading='h4.heading'),
    ), programmes=(
        Programme('BIRAC SITARE — Students Innovations for Translation and Advancement of Research Explorations', '/desc_new.php?id=581'),
    ), content='.container'),
    'icmr': Source('Indian Council of Medical Research (ICMR)', 'https://www.icmr.gov.in', context_limit=120_000, fields=(M,), listings=(
        Listing('/call-for-proposals', 'table tbody tr', 'a.descView__link', 'td:nth-child(2)',
                include=r'call.*(?:proposals|grants)|fellowship', exclude=r'intramural',
                next_page='a[rel="next"]', pages=10),
    ), programmes=(
        Programme('ICMR Extramural Research Grants', '/extramural-grants'),
        Programme('ICMR Centenary Post-Doctoral Fellowship', '/post-doctoral-research'),
        Programme('ICMR-DHR International Fellowship for Indian Biomedical Scientists', '/icmr-international-fellowship-programme-for-indian-biomedical-scientists'),
        Programme('ICMR Emeritus Scientist Scheme', '/icmr-emeritus-scientist'),
        Programme('ICMR Chairs for Senior Retired Medical and Biomedical Scientists', '/icmr-chairs'),
    ), content='#main-content'),
    'csir': Source('Council of Scientific and Industrial Research (CSIR)', 'https://csirhrdg.res.in', fields=SCIENCE, adapter=CSIRAdapter, programmes=(
        Programme('CSIR Research Associateship', '56'),
        Programme('CSIR Senior Research Associateship (Pool Scheme)', '54'),
        Programme('CSIR Nehru Science Postdoctoral Fellowship', '55'),
        Programme('CSIR Senior Research Fellowship — Direct', '57'),
        Programme('CSIR Emeritus Scientist Scheme', '61'),
        Programme('CSIR Research Schemes', '62'),
        Programme('CSIR Sponsored Research Schemes', '63'),
        Programme('CSIR Grant for Journals', '64'),
        Programme('Shanti Swarup Bhatnagar Prize', '65'),
        Programme('CSIR G N Ramachandran Gold Medal', '66'),
        Programme('CSIR Young Scientist Award', '67'),
        Programme('CSIR Bhatnagar Fellowship', '68'),
        Programme('CSIR Travel Grants', '69'),
        Programme('CSIR Symposium Grants', '70'),
        Programme('CSIR Partial Financial Assistance', '113'),
    ), content='#main-content-section'),
    'isro': Source('Indian Space Research Organisation (ISRO)', 'https://www.isro.gov.in', fields=('physical-sciences', 'earth-and-related-environmental-sciences', E), programmes=(
        Programme('ISRO RESPOND Research Grants', '/ResearchGrants.html',
                  ('/SubmissionofResearchProposal.html', '/ISRO_EN/SupportedAreasofResearch.html', '/ISRO_EN/ResearchFellowships.html')),
    ), content='main'),
    'brns': Source('Board of Research in Nuclear Sciences (BRNS)', 'https://brns.res.in', fields=SCIENCE, programmes=(
        Programme('BRNS Relevant Research Projects', '/brns_rp.php', key='rp'),
        Programme('DAE Young Scientist Research Award', '/brns_rp.php', key='ysra'),
        Programme('DAE Graduate Fellowship Scheme', '/brns_dgfs.php'),
        Programme('K. S. Krishnan Research Associateship', '/brns_fellowship.php'),
        Programme('BRNS Visiting Scientist Scheme', '/brns_vss.php'),
    ), listings=(Listing('/', 'a[href*="content_details.php"]', include=r'call.*research projects'),), content='body'),
    'drdo': Source('Defence Research and Development Organisation (DRDO)', 'https://drdo.gov.in', fields=(N, E), field_rules=((r'life sciences', ('biological-sciences', 'basic-medicine')), (r'naval', ('mechanical-engineering', 'electrical-electronic-and-information-engineering', 'materials-engineering', 'earth-and-related-environmental-sciences')), (r'aeronautic', ('mechanical-engineering', 'electrical-electronic-and-information-engineering', 'materials-engineering')), (r'armament', ('chemical-sciences', 'materials-engineering', 'mechanical-engineering', 'electrical-electronic-and-information-engineering'))), programmes=(
        # The official common application covers ERIPR and all four boards,
        # including their submission routes; the research portal resets connections.
        Programme('DRDO Extramural Research Grant — ERIPR', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='eripr'),
        Programme('DRDO Aeronautics Research and Development Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='ardb'),
        Programme('DRDO Armaments Research Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='armreb'),
        Programme('DRDO Naval Research Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='nrb'),
        Programme('DRDO Life Sciences Research Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='lsrb'),
    )),
    'moes': Source('Ministry of Earth Sciences (MoES)', 'https://www.moes.gov.in', fields=('earth-and-related-environmental-sciences',), adapter=MinistryAdapter, programmes=(
        Programme('MoES Extramural Research Support', '/static/uploads/2025/07/22b8458d7218db2b9657ea8b0cfe3a61.pdf'),
    )),
    'ayush': Source('Ministry of Ayush', 'https://ayush.gov.in', context_limit=100_000, fields=(M,), programmes=(
        Programme('AYURGYAN Research and Innovation', '/assets/pdf/schemes/ayurgyan/ResearchAndInv.pdf'),
    )),
    'iusstf': Source('Indo-U.S. Science and Technology Forum (IUSSTF)', 'https://iusstf.org', fields=SCIENCE, kind='intergovernmental', listings=(
        Listing('/visitations-fellowships', 'a[href]', include=r'WARI.*India to U.S.|Bhaskara|Bioenergy-Awards|Building Energy|Genome Engineering|American Physical Society|Women in STEMM|Bose Scholars|Viterbi|Khorana'),
    ), content='main, .container'),
    'igstc': Source('Indo-German Science and Technology Centre (IGSTC)', 'https://www.igstc.org', fields=(N, E, M), kind='intergovernmental', programmes=(
        Programme('IGSTC 2+2 Projects', '/home/projects_call_text'),
        Programme('IGSTC Bilateral Workshops', '/home/open_call'),
        Programme('IGSTC Small Immediate Need Grants (SING)', '/home/sing'),
        Programme('IGSTC-CONNECT Plus', '/home/connect_plus'),
    ), listings=(
        # The footer's programme menu links each year's WISER, PECFAR and Industrial Fellowship call page.
        Listing('/', '.footer-box:has(> h4:-soup-contains("Programmes")) a[href]', exclude=r'Phase 2'),
    ), content='.inn_lftr_text'),
    'cefipra': Source('Indo-French Centre for the Promotion of Advanced Research (CEFIPRA)', 'https://www.cefipra.org', fields=SCIENCE, kind='intergovernmental', programmes=(
        Programme('CEFIPRA Collaborative Scientific Research', '/PgmAA.aspx?p=CS'),
        Programme('CEFIPRA Industry-Academia Research and Development', '/PgmIA.aspx?p=IR'),
        Programme('Raman Charpak Fellowship', '/PgmMF.aspx?p=RC'),
    ), content='form'),
    'icar': Source('Indian Council of Agricultural Research (ICAR)', 'https://icar.org.in', fields=(A,), listings=(
        Listing('/en/national-agricultural-science-fund-nasf', 'article a[href]', include=r'call|invitation|proposal', exclude=r'ongoing|closed|glimpses'),
    ), empty_message='NASF programme page lists no current call links.'),
    'mnre': Source('Ministry of New and Renewable Energy (MNRE)', 'https://mnre.gov.in', context_limit=120_000, fields=('environmental-engineering', 'electrical-electronic-and-information-engineering'), adapter=MinistryAdapter),
    'meity': Source('Ministry of Electronics and Information Technology (MeitY)', 'https://www.meity.gov.in', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), adapter=MeitYAdapter),
    'dhr': Source('Department of Health Research (DHR)', 'https://www.dhr.gov.in', fields=(M,), adapter=MinistryAdapter, schemes=(
        'human-resource-development-for-health-research-hrd', 'grant-in-aid',
    )),
    'dsir': Source('Department of Scientific and Industrial Research (DSIR)', 'https://www.dsir.gov.in', fields=(E,), adapter=MinistryAdapter, schemes=(
        'promoting-innovations-in-individuals-start-ups-and-msmes-prism',
        'patent-acquisition-and-collaborative-research-and-technology-development-pace-2',
        'common-research-and-technology-development-hubs-crtdhs', 'knowledge-to-equity',
    )),
    'nmhs': Source('Ministry of Environment, Forest and Climate Change (MoEFCC) — NMHS', 'https://nmhs.org.in', fields=('earth-and-related-environmental-sciences', 'biological-sciences', 'agriculture-forestry-and-fisheries', 'environmental-engineering', S), listings=(
        Listing('/', 'a[href*="Advertisement/Project_Call/"]', include=r'call.*research|call.*project'),
    ), content='body', empty_message='No current NMHS research project call.'),
    'ugc': Source('University Grants Commission (UGC)', 'https://frg.ugc.ac.in', context_limit=100_000, listings=(
        Listing('/', 'a[href*="/download/Final_User_"]'),
    ), programmes=(
        Programme("UGC STRIDE — Scheme for Trans-disciplinary Research for India's Developing Economy", 'https://www.ugc.gov.in/pdfnews/2089255_STRIDE_FINAL_BOOK.pdf'),
    ), content='body'),
    'aicte': Source('All India Council for Technical Education (AICTE)', 'https://www.aicte.gov.in', fields=(E, 'computer-and-information-sciences', 'economics-and-business'), listings=(
        Listing('/', 'a[href$=".pdf"]', include=r'Post.Doctoral Fellowship|Scholarship.*Notification', exclude=r'extension'),
    ), programmes=(
        Programme('AICTE Research Promotion Scheme', '/sites/default/files/tlb/NEW_AICTE_RPS_Scheme_Document_with_Annexures.pdf'),
    )),
    'moe': Source('Ministry of Education (MoE)', 'https://stars.iisc.ac.in', fields=(N, E), programmes=(
        Programme('Scheme for Transformational and Advanced Research in Sciences (STARS)', '/scheme-details.html',
                  ('/eligibility.html', '/financing-of-the-scheme.html', '/important-dates.html')),
    ), content='body'),
    'kscst': Source('Karnataka State Council for Science and Technology (KSCST)', 'https://www.kscst.org.in', fields=SCIENCE, kind='subnational_govt', listings=(
        Listing('/spp.html', 'a[href$=".pdf"]', include=r'Guidelines.*(?:submission|Submission)'),
    ), content='body'),
    'kscste': Source('Kerala State Council for Science, Technology and Environment (KSCSTE)', 'https://kscste.kerala.gov.in', context_limit=100_000, fields=SCIENCE, kind='subnational_govt', programmes=(
        Programme('KSCSTE Science Research Scheme', '/science-research-scheme/'),
        Programme('KSCSTE Ecology and Environment Programme', '/ecology-and-environment-programme/'),
    ), content='.entry-content'),
    'tnscst': Source('Tamil Nadu State Council for Science and Technology (TNSCST)', 'https://www.tanscst.tn.gov.in', fields=(*SCIENCE, S), kind='subnational_govt', listings=(
        Listing('/', 'a[href$=".pdf"]', include=r'application.*grant'),
    ), programmes=(
        Programme('TNSCST Student Projects Scheme', '/student-projects-scheme/'),
        Programme('TNSCST Young Scientists Fellowship', '/young-scientists-fellowship-scheme/'),
        Programme('Tamil Nadu Scientists Award', '/tamilnadu-scientists-award-tansa/'),
        Programme('TNSCST Research Funding for Research Scholars', '/programme-for-bridging-the-gap-in-research-funding-for-research-scholars-in-colleges/'),
        Programme('TNSCST Science and Technology Infrastructure Grants', '/improvement-of-science-and-technology-infra-structure-facilities-at-government-colleges/'),
    ), content='.entry-content'),
    'gujcost': Source('Gujarat Council on Science and Technology (GUJCOST)', 'https://gujcost.gujarat.gov.in', fields=SCIENCE, kind='subnational_govt', listings=(
        Listing('/Home/STIPG', '.card a[href]', include=r'call.*proposals|guidelines|application form'),
    ), content='.card', empty_message='STI page lists policy and sanctioned projects, but no current call links.'),
    'tata': Source('Tata Trusts', 'https://www.tatatrusts.org', kind='private_foundation', programmes=(
        Programme('Tata Trusts Institutional Grants', '/join-us/opportunities-for-grantees'),
    ), content='body'),
    'ladytata': Source('Lady Tata Memorial Trust', 'https://ladytatatrust.tatatrusts.org', fields=(M, 'biological-sciences'), kind='private_foundation', programmes=(
        Programme('Lady Tata Memorial Trust Junior Research Scholarship', '/StaticPageIndia/Awards/7', ('/StaticPageIndia/Awards/3',)),
        Programme('Lady Tata Memorial Trust Young Researcher Award', '/StaticPageIndia/Awards/8', ('/StaticPageIndia/Awards/3',)),
        Programme('Lady Tata Memorial Trust Institutional Research Project Grant', '/StaticPageIndia/Awards/9', ('/StaticPageIndia/Awards/3',)),
        Programme('Lady Tata Memorial Trust International Awards for Leukaemia Research', '/StaticPage/Awards/0', ('/StaticPage/Awards/3',)),
    ), content='.tablepara'),
    'pratiksha': Source('Pratiksha Trust', 'https://cbr-iisc.ac.in', fields=('biological-sciences', M), kind='private_foundation', programmes=(
        Programme('Pratiksha Trust EMSTAR — Transformational Aging Brain Research', '/emstar/'),
    ), content='.entry-content'),
    'azimpremji': Source('Azim Premji University', 'https://azimpremjiuniversity.edu.in', fields=(S, H, 'earth-and-related-environmental-sciences'), kind='university', listings=(
        Listing('/funding', 'a[href*="/funding/"]'),
    )),
    'kotak': Source('Kotak Education Foundation', 'https://kotakeducationfoundation.org', kind='private_foundation', programmes=(
        Programme('Kotak Kanya Scholarship', '/kotak-kanya-scholarship'),
    ), content='main, .entry-content'),
    'mazumdarshaw': Source('Mazumdar Shaw Medical Foundation (MSMF)', 'https://tbi.ms-mf.org', fields=('medical-engineering', 'health-sciences', 'medical-biotechnology'), kind='private_foundation', programmes=(
        Programme('MSMF Technology Business Incubator', '/apply-now/', ('/facilities/', '/incite/')),
    ), content='main, .elementor'),
    'rashtriya': Source('Rashtriya Vigyan Puraskar (RVP)', 'https://www.awards.gov.in', fields=SCIENCE, programmes=(
        # The portal's expired-round detail link redirects to all awards. This official
        # circular retains the 2026 dates and complete guidelines.
        Programme('Rashtriya Vigyan Puraskar 2026', 'https://mines.gov.in/admin/download/69d8ea410eb091775823425.pdf'),
    )),
    'rohininilekani': Source('Rohini Nilekani Philanthropies', 'https://rohininilekaniphilanthropies.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', programmes=(
        Programme('Samvardhan Biodiversity and Conservation Fellowship', '/resources/press-release-launching-the-samvardhan-biodiversity-conservation-fellowship/'),
    ), content='main, article, .entry-content'),
    'wadhwani': Source('Wadhwani Foundation', 'https://wadhwanifoundation.org', fields=SCIENCE, kind='private_foundation', programmes=(
        Programme('Wadhwani Innovation Network', '/our-programs/win/'),
    )),
    'rainmatter': Source('Rainmatter Foundation', 'https://rainmatter.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences', 'agriculture-forestry-and-fisheries'), kind='private_foundation', listings=(
        Listing('/', 'a[href^="/awards/"]', include=r'^Awards$', name='Rainmatter Foundation Nature Awards'),
    )),
    'infosys': Source('Infosys Science Foundation (ISF)', 'https://www.infosysprize.org', fields=(E, 'computer-and-information-sciences', 'biological-sciences', 'mathematics', 'physical-sciences', 'chemical-sciences', S, H), kind='private_foundation', programmes=(
        Programme('Infosys Prize', '/about-the-prize.html', ('/faqs.html', '/about-the-prize/statutes.html')),
    ), content='main, .container'),
    'sunpharma': Source('Sun Pharma Science Foundation', 'https://sunpharmasciencefoundation.net', fields=(M, 'biological-sciences'), kind='private_foundation', programmes=(
        Programme('Sun Pharma Research Fellowships', '/research_awards'),
        Programme('Sun Pharma Scholar Fellowships', '/science_scholar_awards'),
        Programme('Sun Pharma Clinical Research Fellowship', '/crf_read_more'),
        Programme('Sun Pharma Postdoctoral Research Fellowship', '/post_doctoral_research_fellowship'),
        Programme('Sun Pharma Special Fellowship in Public Health', '/special_awards'),
    ), content='main, .container', attachment_hosts=('devsciencefoundation.sunkonnect.in',)),
    'insa': Source('Indian National Science Academy (INSA)', 'https://insaindia.res.in', fields=SCIENCE, field_rules=((r'history of science', ('history-and-archaeology',)),), kind='academy', listings=(
        Listing('/', 'a[href]', include=r'^Call for|INDIA SCIENCE AND RESEARCH FELLOWSHIP|Guidelines.*Young Associates|FAST.SF.*Program',
                exclude=r'INSPIRE|Summer Research|Paper|Lecture|2024-25'),
        Listing('/international-2/', '.entry-content a[href]', include=r'Bilateral Exchange'),
    ), programmes=(
        Programme('INSA Visiting Scientist Programme', '/science-promotion/', key='vsp'),
        Programme('INSA Partial Financial Assistance for Conferences and Seminars', '/science-promotion/', key='conferences'),
        Programme('INSA Senior Scientist Programme', '/science-promotion/', key='senior-scientist'),
        Programme('INSA Women Associate', '/insa-women-associate/'),
    ), content='.entry-content'),
    'iasc': Source('Indian Academy of Sciences (IASc)', 'https://webjapps.ias.ac.in', fields=SCIENCE, kind='academy', programmes=(
        Programme('Science Academies Summer Research Fellowship 2027', '/fellowship2027/',
                  ('/fellowship2027/application_instructions.jsp',)),
    ), content='body'),
    'nasi': Source('National Academy of Sciences, India (NASI)', 'https://nasi.ac.in', fields=SCIENCE, kind='academy', programmes=(
        Programme('NASI Senior Scientist', '/assets/images/pdf-doc/NASI_Chairs_Scientists_Schemes_Glance.pdf', key='senior-scientist'),
        Programme('NASI Distinguished Chair Professor', '/assets/images/pdf-doc/NASI_Chairs_Scientists_Schemes_Glance.pdf', key='chair-professor'),
    )),
    'qualcomm': Source('Qualcomm India', 'https://www.qualcomm.com', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), kind='corporate', rendered=True, listings=(
        Listing('/research/university-relations/innovation-fellowship', 'a[href*="innovation-fellowship/"][href$="-india"]', name='Qualcomm Innovation Fellowship — India'),
    )),
    'google': Source('Google Research', 'https://research.google', fields=('computer-and-information-sciences',), kind='corporate', programmes=(
        Programme('Google PhD Fellowship — India', '/programs-and-events/phd-fellowship/'),
    )),
    'microsoft': Source('Microsoft Research India', 'https://www.microsoft.com', fields=('computer-and-information-sciences', S), kind='corporate', programmes=(
        Programme('Microsoft Research AI & Society Fellows', '/en-us/research/academic-program/ai-society-fellows/overview/',
                  ('/en-us/research/academic-program/ai-society-fellows/program-details/',
                   '/en-us/research/academic-program/ai-society-fellows/how-to-apply/')),
        Programme('Microsoft Research India Research Fellows Program', '/en-us/research/academic-program/research-fellows-program-at-microsoft-research-india/'),
    )),
    'pmrf': Source("Prime Minister's Research Fellowship (PMRF)", 'https://pmrf.in/', fields=SCIENCE, programmes=(
        Programme("Prime Minister's Research Fellowship (PMRF)", '/guidelines.html', ('/fellowship.html',)),
    ), content='.w-col-9'),
    'ignite': Source('IGNITE Life Science Foundation', 'https://ignitelsf.in', fields=('biological-sciences', M, A), kind='private_foundation', listings=(
        Listing('/grants/', '.e-loop-item', 'a[href$=".pdf"]', 'h4'),
    ), programmes=(
        Programme('Eklavya Ignite Travel Grant', '/grants/', key='eklavya'),
        Programme('Sohan P Modak Ignite Travel Grant', '/grants/', key='sohan'),
    ), content='#Ekalavya, #Sohan'),
    'sparc': Source('Scheme for Promotion of Academic and Research Collaboration (SPARC)', 'https://sparc.iitkgp.ac.in', programmes=(
        Programme('SPARC — Scheme for Promotion of Academic and Research Collaboration', '/',
                  ('/contents/sparc-guidelines.pdf', '/contents/proposal-submission-form-4C.docx')),
    ), content='main'),
    'inae': Source('Indian National Academy of Engineering (INAE)', 'https://www.inae.in', fields=(E,), kind='academy', programmes=(
        Programme('INAE Travel Grant Scheme for Engineering Students', '/inae-travel-grant-scheme/'),
        Programme('AICTE-INAE Travel Grant Scheme for Engineering Students', '/aicte-inae-travel-grant-scheme/'),
        Programme('INAE Young Engineer Award', '/inae-young-engineer-award/'),
        Programme('INAE Young Innovator and Entrepreneur Award', '/inae-innovator-entrepreneur-award/'),
        Programme('INAE Woman Engineer of the Year Award', '/women-engineer-of-year-award/'),
        Programme('INAE Innovative Student Projects Award', '/innovative-student-projects-award/'),
    ), content='.post_content'),
    'isi': Source('Indian Statistical Institute (ISI)', 'https://www.isical.ac.in', kind='research_institute', programmes=(
        Programme('ISI Junior and Senior Research Fellowships', '/isical_web/static/academics/academic_programmes/research-fellowships.php',
                  ('/isical_web/static/academics/miscellaneous/fellowship.php',)),
        Programme('ISI Kolkata Visiting Scientist — Biological Sciences Division', '/division/index?division_name=BSD'),
    ), content='.academics-section, .bsd-section'),
    'jncasr': Source('Jawaharlal Nehru Centre for Advanced Scientific Research (JNCASR)', 'https://www.jncasr.ac.in', fields=(N, E), kind='research_institute', programmes=(
        Programme('JNCASR Summer Research Fellowship Programme (SRFP)', '/academic/fandeprogrammes/srfp'),
        Programme('JNCASR North-East Summer Research Fellowship (NE-SRF)', '/academics/fandeprogrammes/programme/nesrf'),
        Programme('JNCASR Project Oriented Chemistry Education (POCE)', '/academic/fandeprogrammes/poce'),
        Programme('JNCASR Project Oriented Biology Education (POBE)', '/academic/fandeprogrammes/pobe'),
    ), content='.node-content'),
    'usief': Source('United States-India Educational Foundation (USIEF) — Fulbright', 'https://usief.org.in', kind='intergovernmental', listings=(
        Listing('/fulbright-fellowships/fellowships-for-indian-citizen/', 'a[href*="/fellowships-for-indian-citizen/"]',
                include=r'Fulbright-Nehru.*(?:Research|Excellence)'),
    ), content='.right_page'),
    'ciie': Source('IIMA Ventures (CIIE)', 'https://iimaventures.com', fields=(E,), kind='university', listings=(
        Listing('/current-programs', 'a[href*="/programs/"]', include=r'ClimateTech|Aerospace|Defence'),
    ), content='.same_padding_between'),
    'inlaks': Source('Inlaks Shivdasani Foundation', 'https://inlaksfoundation.org', kind='private_foundation', programmes=(
        Programme('Inlaks-Ravi Sankaran Small Grant for Field Biology, Ecology and Conservation',
                  '/opportunities/grants/the-inlaks-ravi-sankaran-small-grant-for-conservation-the-environment/'),
        Programme('Inlaks Research and Travel Grant', '/opportunities/grants/inlaks-research-and-travel-grant/'),
        Programme("Inlaks-King's India Institute Studentship", '/opportunities/grants/inlaks-kings-india-institute-studentship/'),
        Programme('Inlaks Scholarship', '/opportunities/scholarship/'),
        Programme('Inlaks-Max Medical Fellowship', '/opportunities/fellowships/inlaks-max-medical-fellowship/'),
    ), content='main'),
    'icssr': Source('Indian Council of Social Science Research (ICSSR)', 'https://www.icssr.org', fields=(S,), programmes=(
        Programme('ICSSR National Fellowship', '/national-fellowship'),
        Programme('ICSSR Senior Fellowship', '/senior-fellowship'),
        Programme('ICSSR Post-Doctoral Fellowship', '/post-doctoral-fellowship'),
        Programme('ICSSR Doctoral Fellowship', '/doctoral-fellowship'),
        Programme('ICSSR Research Projects (Major and Minor)', '/research-projects-major-and-minor'),
    ), content='.node__content'),
    'ichr': Source('Indian Council of Historical Research (ICHR)', 'https://ichr.ac.in', fields=('history-and-archaeology',), listings=(
        # Current fellowship rounds are announced as notification PDFs on the homepage.
        Listing('/', 'a[href*="/upload-pdf/"]', include=r'^Notification', exclude=r'Extension'),
    ), programmes=(
        Programme('ICHR Junior Research Fellowship', '/junior-research-fellowship.php'),
        Programme('ICHR National Fellowship', '/national-fellowship.php'),
        Programme('ICHR Research Project Grant', '/research-project-grant.php'),
        Programme('ICHR Seminar, Workshop and Conference Grant', '/seminarworkshopconference-grant.php'),
        Programme('ICHR Foreign Travel Grant', '/foreign-travel-fellowship.php'),
        Programme('ICHR Contingency Study-cum-Travel Grant', '/contingency-study.php'),
    ), content='[role=main]'),
    'rbi': Source('Reserve Bank of India (RBI)', 'https://rbi.org.in', fields=('economics-and-business',), programmes=(
        # One page describes every external research scheme.
        Programme('RBI Financial Support for Publication of Research Journals', '/Scripts/ExternalResearchSchemes.aspx', key='journals'),
        Programme('RBI Financial Support for Conferences, Seminars and Workshops', '/Scripts/ExternalResearchSchemes.aspx', key='conferences'),
        Programme('RBI Scholarship Scheme for Faculty Members from Academic Institutions', '/Scripts/ExternalResearchSchemes.aspx', key='faculty'),
        Programme('RBI Programme Funding Scheme', '/Scripts/ExternalResearchSchemes.aspx', key='programme-funding'),
        Programme('RBI Visiting Fellow Scheme', '/Scripts/ExternalResearchSchemes.aspx',
                  ('/Scripts/BS_PressReleaseDisplay.aspx?prid=43345',), key='visiting-fellow'),
    ), content='[role=main]'),
    'jnmf': Source('Jawaharlal Nehru Memorial Fund (JNMF)', 'https://www.jnmf.in', kind='private_foundation', programmes=(
        Programme('Jawaharlal Nehru Fellowship', '/fabout.html', ('/fapply.html',)),
        Programme('Jawaharlal Nehru Scholarship for Doctoral Studies', '/sabout.html', ('/saform.html',)),
    ), content='body'),
    'sahapedia': Source('Sahapedia', 'https://www.sahapedia.org', fields=('history-and-archaeology', 'arts'), kind='private_foundation', programmes=(
        Programme('Sahapedia-UNESCO Fellowship', '/sahapedia-unesco-fellowship'),
    ), content='.node__content'),
    'ifa': Source('India Foundation for the Arts (IFA)', 'https://indiaifa.org', fields=('arts',), kind='private_foundation', programmes=(
        Programme('IFA Arts Research', '/programmes/arts-research.html'),
    ), content='#content', attachment_exclude=r'studies_reports'),
    'impart': Source('Impart (Art & Photography Foundation)', 'https://imp-art.org', fields=('arts', 'history-and-archaeology'), kind='private_foundation', programmes=(
        Programme('Impart & Nalli Fellowships', '/fellowship-grant/impart-x-nalli-fellowships/'),
    ), content='.tab-about-the-fellowship, .tab-faqs'),
    'nif': Source('New India Foundation (NIF)', 'https://www.newindiafoundation.org', fields=(S, H), kind='private_foundation', programmes=(
        Programme('NIF Book Fellowships', '/nif-fellowships'),
        Programme('NIF Translation Fellowships', '/nif-translation-fellowship'),
    )),
    'ssaf': Source('Sher-Gil Sundaram Arts Foundation (SSAF)', 'https://ssaf.in', fields=('arts', 'history-and-archaeology'), kind='private_foundation', listings=(
        # The grants page body is empty; each open grant is a menu entry.
        Listing('/grants/', 'nav a[href*="grant"], .menu a[href*="grant"]', exclude=r'^grants$'),
    ), content='.wrapper_inner'),
    'ccamp': Source('Centre for Cellular and Molecular Platforms (C-CAMP)', 'https://www.ccamp.res.in', fields=BIOTECH, kind='research_institute', programmes=(
        Programme('C-CAMP DIA Research Translation Accelerator', '/dia-academic-innovators'),
        Programme('C-CAMP National Bio Entrepreneurship Competition', '/brec-nbec'),
    ), content='#block-system-main'),
    'syngene': Source('Syngene International', 'https://www.syngeneintl.com', fields=('biological-sciences', M), kind='corporate', listings=(
        Listing('/about-us/corporate-social-responsibility/research-scholarships/',
                'a[href*="/syngene-early-career-research-awards-"]', include=r'early career'),
    ), content='[data-elementor-type="wp-page"]', attachment_hosts=('cdn.syngeneintl.com',)),
    'murty': Source('Murty Trust', 'https://www.murtytrust.org', fields=(N, E), kind='private_foundation', programmes=(
        Programme('Murty Science Fellowship', '/msf-brochure/'),
    ), content='section.hero, section.about, section.support, section.selection, section.eligibility'),
    'tnq': Source('TNQ Foundation', 'https://www.tnqinspiringscienceawards.org', fields=('biological-sciences',), kind='private_foundation', programmes=(
        Programme('TNQ Inspiring Science Awards', '/'),
    )),
    'ncbs': Source('National Centre for Biological Sciences (NCBS)', 'https://www.ncbs.res.in', fields=('biological-sciences', M, 'history-and-archaeology'), kind='research_institute', field_rules=(
        (r'Archiving', ('history-and-archaeology',)),
        (r'Brain and Mind', ('basic-medicine', 'psychology-and-cognitive-sciences')),
    ), programmes=(
        Programme('NCBS Program for the Archiving of Science and Technology (PAST)', 'https://archives.ncbs.res.in/past'),
        Programme('NCBS Centre for Brain and Mind Seed Grants', '/cbm/funding-opportunities'),
    ), content='article, .node__content, .node'),
    'fastindia': Source('Foundation for Advancing Science and Technology (FAST India)', 'https://www.fast-india.org', fields=('media-and-communications', N, E), kind='private_foundation', listings=(
        Listing('/', 'a[href]', include=r'^India Science Book Fellowship 20'),
    ), content='main', attachment_include=r'Terms_Conditions_FAST'),
    'nbhm': Source('National Board for Higher Mathematics (NBHM)', 'https://nbhm.dae.gov.in', fields=('mathematics',), programmes=(
        Programme('NBHM Research Project Grants', '/research.html'),
        Programme('NBHM Postdoctoral Fellowship', '/postdoct.html'),
        Programme('NBHM Travel Grants', '/travel.html'),
    ), content='body'),
    'icpr': Source('Indian Council of Philosophical Research (ICPR)', 'https://icpr.ac.in', fields=('philosophy-ethics-and-religion',), programmes=(
        Programme('ICPR Research Fellowships', '/fellowships/'),
        Programme('ICPR Research Project Grants', '/projects/'),
        Programme('ICPR Seminar, Conference and Workshop Grants', '/seminars-workshops/'),
    ), content='.entry-content', attachment_exclude=r'Expenditure|Arrangement-Format'),
    'iarcs': Source('Indian Association for Research in Computing Science (IARCS)', 'https://www.iarcs.org.in', fields=('computer-and-information-sciences',), kind='academy', programmes=(
        Programme('ACM India-IARCS Travel Grants', '/activities/grants.php'),
    ), content='#cont'),
    'wct': Source('Wildlife Conservation Trust', 'https://www.wildlifeconservationtrust.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences', S), kind='private_foundation', programmes=(
        Programme('WCT-BEES Research Grants', '/our-work/wct-bees-grants/'),
    ), content='.entry-content'),
    'habitatstrust': Source('The Habitats Trust', 'https://www.thehabitatstrust.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', programmes=(
        Programme('The Habitats Trust Research Grant', '/grants/research-grant'),
        Programme('The Habitats Trust Seed Grant', '/grants/seed-grant'),
        Programme('The Habitats Trust Action Grant', '/grants/action-grant'),
    ), content='main'),
    'rrcf': Source('Raptor Research and Conservation Foundation (RRCF)', 'https://raptors.org.in', fields=('biological-sciences',), kind='private_foundation', programmes=(
        Programme('RRCF Raptor Research Grants', '/grants.html'),
    ), content='.innerContent'),
    'ecosattva': Source('EcoSattva', 'https://www.ecosattva.in', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', programmes=(
        Programme('Prakriti Research Fellowship', '/fellowship'),
    ), content='body'),
    'coexistence': Source('Coexistence Consortium', 'https://www.coexistenceconsortium.com', fields=('biological-sciences', S), kind='private_foundation', programmes=(
        Programme('Coexistence Fellowship Programme', '/fellowship', ('/copy-of-faqs',)),
    ), content='main'),
    'wwfindia': Source('WWF-India', 'https://www.wwfindia.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', programmes=(
        Programme('WWF-India Small Grants (Conservation Catalyst Programme)', '/engage_with_us/get_involved/small_grants/'),
    ), content='#content'),
    'wti': Source('Wildlife Trust of India (WTI)', 'https://www.wti.org.in', fields=('biological-sciences',), kind='private_foundation', programmes=(
        Programme('WTI Rapid Action Projects', '/projects/rapid-action-projects/'),
    ), content='.greennature-portfolio-content', attachment_exclude=r'^(?!.*RAP_)'),  # Only RAP forms, not linked papers.
    'bsf': Source('Bengaluru Sustainability Forum (BSF)', 'https://www.bengalurusustainabilityforum.org', fields=('earth-and-related-environmental-sciences', 'biological-sciences', S), kind='private_foundation', programmes=(
        Programme('BSF Small Grants Programme', '/small-project-grants-programme/'),
    ), content='main#PAGES_CONTAINER'),
    'iiasshimla': Source('Indian Institute of Advanced Study, Shimla', 'https://iias.ac.in', fields=(H, S), kind='research_institute', programmes=(
        Programme('IIAS Shimla Research Fellowship', '/award-of-fellowship/', ('/how-to-apply/', '/general-terms-and-conditions-of-fellowship/')),
    ), content='.entry-content'),
    'culture': Source('Ministry of Culture', 'https://culture.gov.in', fields=(H,), listings=(
        # The scheme page links payment lists; only the application notice has call documents.
        Listing('https://ccrtindia.gov.in/', 'a[href*="/notice/"]', include=r'Advertisement.*Senior/Junior Fellowships'),
    ), programmes=(
        Programme('Tagore National Fellowship for Cultural Research', '/offering/schemes-services/tagore-national-fellowship-cultural-research'),
    ), content='.inner-pages, article', attachment_exclude=r'Advertisement_for_20_21'),
    'mssrf': Source('M. S. Swaminathan Research Foundation (MSSRF)', 'https://www.mssrf.org', fields=(A, 'biological-sciences', 'earth-and-related-environmental-sciences', S, 'health-sciences'), kind='research_institute', listings=(
        Listing('/careers', 'a[href]', include=r'M[.\s]*S[.\s]*Swaminathan Fellowship'),
    ), programmes=(
        # Closed rounds leave the careers index; retain the official announcement and discover new rounds above.
        Programme('M. S. Swaminathan Fellowship 2026', '/careers/ms-swaminathan-fellowship-2026'),
    ), content='#content'),
    'bfi': Source('Blockchain For Impact (BFI)', 'https://blockchainforimpact.in', fields=(M,), kind='private_foundation', listings=(
        # The heading keeps the selector matching when no card is Current.
        Listing('/open-call', 'main h1:-soup-contains("Open"), .post_content_block:has([fs-cmsfilter-field="availability"]:-soup-contains("Current"))', 'a[href]', '.post_content_heading'),
    ), attachment_hosts=('cdn.prod.website-files.com',), empty_message='No current BFI open calls.'),
    'indiahealthfund': Source('India Health Fund (IHF)', 'https://www.indiahealthfund.org', fields=(M, 'medical-engineering'), kind='private_foundation', adapter=IndiaHealthFundAdapter, content='main',
                              empty_message='No open India Health Fund RFPs.'),
    'hscsit': Source('Haryana State Council for Science, Innovation and Technology (HSCSIT)', 'https://dst.highereduhry.ac.in', fields=SCIENCE, kind='subnational_govt', listings=(
        Listing('/', 'a[href*="Docs/"]', include=r'fellowship|research|project', exclude=r'scholarship'),
    ), content='body'),
    'cbps': Source('Centre for Budget and Policy Studies (CBPS)', 'https://cbps.in', fields=(S,), kind='research_institute', programmes=(
        Programme('CBPS Research Fellowship', '/research-fellowship/'),
    ), content='main'),
    'daksh': Source('DAKSH', 'https://www.dakshindia.org', fields=('law', 'economics-and-business', 'political-science'), kind='research_institute', programmes=(
        Programme('DAKSH NIST Fellowship', '/nist-fellowship-programme/'),
    ), content=('section.elementor-top-section:has(h2:-soup-contains("About the"):-soup-contains("Cohort")) '
                '.elementor-widget:not(.c-popup *), #faqpopup')),
    'kshec': Source('Kerala State Higher Education Council (KSHEC)', 'https://www.kshec.kerala.gov.in', fields=(N, E, M, A, S, H), kind='subnational_govt', programmes=(
        Programme("Chief Minister's Nava Kerala Post-Doctoral Fellowship", '/index.php/programmes-initiatives/fellowships-scholarships/chief-minister-s-nava-kerala-post-doctoral-fellowship'),
    ), content='#sp-main-body', attachment_exclude=r'CMNPF%20FORMS|Form[-_% ]|Guidelines_2|CMNPF-202[12]|Status'),
    'serendipity': Source('Serendipity Arts Foundation', 'https://serendipityarts.org', fields=(H, S), kind='private_foundation', listings=(
        Listing('/grants/', 'main .gl-right:has(a[href*="/grant/food-matters"])', 'a[href*="/grant/food-matters"]', 'h2'),
    ), adapter=SerendipityAdapter, content='main'),
    'pmml': Source("Prime Ministers' Museum and Library (PMML)", 'https://pmml.gov.in', fields=('history-and-archaeology', S), kind='national_govt', listings=(
        # Full programme notices, rather than the short combined advert, results or Tagore duplicates.
        Listing('/ccs/fellowship', 'main a[href*="/fellowships/"]',
                include=r'^(PMML Fellowship Programme|Atal Bihari Vajpayee Fellowship|Scholar in Residence Programme)$'),
    ), content='main', rendered=True, browser_ready=((r'/ccs/fellowship', 'main a[href*="/fellowships/"]'),)),
    'ashokauniversity': Source('Ashoka University', 'https://www.ashoka.edu.in', fields=('computer-and-information-sciences', 'sociology', 'law'), kind='university', programmes=(
        Programme('Ashoka Tech+Society Emerging Practitioner Fellowship', '/techsociety-emerging-practitioner-fellowship/'),
    ), content='main'),
    'prs': Source('PRS Legislative Research', 'https://prsindia.org', fields=('political-science', 'law'), kind='research_institute', programmes=(
        Programme('Legislative Assistants to Members of Parliament (LAMP) Fellowship', '/lamp/how-to-apply',
                  ('/lamp/eligibility-and-selection-process', '/lamp/faq')),
    ), content='.main-container .col-lg-9'),
    'graam': Source('Grassroots Research and Advocacy Movement (GRAAM)', 'https://graam.org.in', fields=(S,), kind='research_institute', programmes=(
        Programme('Embark India Development Fellowship (GRAAM)', '/nationalfellowship/'),
    ), content='[data-elementor-type="wp-page"]', attachment_exclude=r'Application\.docx'),
}


def adapters(sources=SOURCES):
    """The same registry drives the scrape command and native Wagtail settings."""
    for key, source in sources.items():
        yield key, type(key.upper(), (source.adapter,), {
            '__module__': __name__, 'base_url': source.url,
            'organization': {'name': source.name, 'slug': key, 'type': source.kind, 'country': source.country, 'url': source.url},
            'listings': source.listings, 'programmes': source.programmes, 'schemes': source.schemes,
            'content': source.content, 'empty_message': source.empty_message, 'attachment_hosts': source.attachment_hosts, 'rendered': source.rendered,
            'fields': source.fields, 'field_rules': source.field_rules,
            'browser_ready': source.browser_ready,
            'context_limit': source.context_limit,
            'attachment_include': source.attachment_include,
            'attachment_exclude': '|'.join(filter(None, (source.adapter.attachment_exclude, source.attachment_exclude))),
        })
