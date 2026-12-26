"""Foreign and multinational institutions whose schemes are open to researchers in India."""
import html
import json
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ..health import SourceError
from .indian import A, E, H, M, N, S, SCIENCE, Source
from .listing import Listing, ListingAdapter, Programme, absolute

WORD = r'\.docx?(?:$|[?#])'


class RUNX1Adapter(ListingAdapter):
    """The researchers page rotates unrelated awards through the same URL."""

    def calls(self):
        for call in super().calls():
            soup, final = self.page(call.official_url)
            if soup.select_one(self.content):
                yield call
                continue
            main = soup.select_one('main:has(section[data-section-id])')
            text = main.get_text(' ', strip=True) if main else ''
            if not re.search(r'RUNX1 researchers', text, re.I) or re.search(r'ALSF|Early Career Investigator', text, re.I):
                raise SourceError('selector_missing', 'Cannot identify the RUNX1 grant section.', final)


class FRIASAdapter(ListingAdapter):
    def page(self, url):
        soup, final = super().page(url)
        # Static exports append index.html. Keep the existing directory URLs and scheme slugs.
        for link in soup.select('main a[href*="call-for-applications-"]'):
            link['href'] = link['href'].removesuffix('index.html')
        return soup, final


class NationalMSAdapter(ListingAdapter):
    """Keep the handbook's shared policies and the two programmes we discover."""

    def to_text(self, body, content_type, url=''):
        text = super().to_text(body, content_type, url)
        if 'Policies and Procedures:' not in text[:300] or 'National Multiple Sclerosis Society' not in text[:500]:
            return text
        pages = re.findall(r'(--- Page \d+ ---\n)(.*?)(?=--- Page \d+ ---|\Z)', text, re.S)
        headings = {'INTRODUCTION', 'RESEARCH GRANTS', 'REQUESTS FOR APPLICATIONS (RFA)'}
        selected = [(marker, page) for marker, page in pages
                    if page.strip().split('\n', 1)[0].strip() in headings]
        # Fail open if a revised handbook no longer has the expected sections.
        if not all(any(page.strip().startswith(heading + '\n') for _, page in selected)
                   for heading in headings):
            return text
        return '\n'.join(marker + page for marker, page in pages[:1] + selected)


class NantesAdapter(ListingAdapter):
    """Repair the CMS's front-controller prefix on same-origin attachment URLs."""

    def page(self, url):
        soup, final = super().page(url)
        for link in soup.select('a[href]'):
            match = re.search(r'/index(?:\.|%2e)php/(https?)(?::|%3a)//(.+)', link['href'], re.I)
            if match:
                target = f'{match[1]}://{match[2]}'
                if urlsplit(target).hostname == urlsplit(self.base_url).hostname:
                    link['href'] = target
        return soup, final


class CEPIAdapter(ListingAdapter):
    """Open calls are serialized into the page's Astro island props; each call's CfP PDF is its stable URL."""

    def calls(self):
        def decode(value):  # Astro props are [type, value] pairs; 1 marks an array.
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], int):
                return [decode(v) for v in value[1]] if value[0] == 1 else decode(value[1]) if value[0] == 0 else value[1]
            return {k: decode(v) for k, v in value.items()} if isinstance(value, dict) else value

        def find(value, key):
            if isinstance(value, dict):
                if key in value:
                    return value[key]
                value = list(value.values())
            for item in value if isinstance(value, list) else ():
                if (found := find(item, key)) is not None:
                    return found

        body, _, final = self.download('/calls-for-proposals')
        open_calls = None
        for props in re.findall(r'<astro-island[^>]*\sprops="([^"]*)"', body.decode()):
            if 'openProposals' in props:
                open_calls = find(decode(json.loads(html.unescape(props))), 'openProposals')
        if open_calls is None:
            raise ValueError(f'No open calls block at {final}')
        for item in open_calls:
            call = item['props']
            if re.search(r'request for information', call['title'], re.I):
                continue
            pdfs = [absolute('https://static.cepi.net/downloads/', option['url'].lstrip('/'))
                    for doc in (call.get('application') or []) + (call.get('supportingDocuments') or [])
                    for option in doc['props'].get('options') or []
                    if re.search(r'\bcalls?\b', doc['props']['title'], re.I) and option['url'].lower().endswith('.pdf')]
            if pdfs:
                yield self.make_call(call['title'], pdfs[0], final, pdfs[1:])


class MichaelJFoxAdapter(ListingAdapter):
    """The funding directory loads its cards from a JSON endpoint."""

    def calls(self):
        body, _, _ = self.download('/ajax/funding-opportunities')
        markup = json.loads(body)['markup']
        if markup.startswith(r'\u003C'):
            markup = json.loads('"' + markup + '"')
        soup = BeautifulSoup(markup, 'html.parser')
        if not soup.select_one('.list-lists'):
            raise ValueError('MJFF funding feed has no programme list')
        seen = set()
        for card in soup.select('.wideCards-item'):
            link = card.select_one('.wideCard-subsection_cta a[href]')
            title = card.select_one('.wideCard-section_main .txt_bold')
            if link and title:
                url = absolute(self.base_url, link['href'])
                name = title.get_text(' ', strip=True)
                # This bridge programme specifically replaces disrupted US federal funding.
                if url and url not in seen and not re.search(r'Bridge Funding for Disrupted', name, re.I):
                    seen.add(url)
                    yield self.make_call(name, url, self.base_url + '/funding-opportunities')
        for call in super().calls():
            if call.official_url not in seen:
                yield call


SOURCES = {
    'cwit': Source('Charles Wallace India Trust', 'https://www.charleswallaceindiatrust.com', fields=(H,), kind='private_foundation', country='GB', programmes=(
        Programme('Charles Wallace India Trust Research Grants', '/research'),
        Programme('Charles Wallace India Trust Visiting Fellowships', '/visiting-fellowships'),
    ), attachment_hosts=('www.britishcouncil.in',)),
    'rowland': Source('Rowland Institute at Harvard', 'https://www.rowland.harvard.edu', fields=(N, E), kind='research_institute', country='US', programmes=(
        Programme('Rowland Fellowship', '/fellowships'),
    ), content='article'),
    'cshl': Source('Cold Spring Harbor Laboratory', 'https://www.cshl.edu', fields=('history-and-archaeology', 'biological-sciences'), kind='research_institute', country='US', programmes=(
        Programme('Sydney Brenner Research Fellowship', '/education/center-for-humanities/grants-fellowships/sydney-brenner-research-fellowship/'),
    ), content='.entry-content'),
    'clay': Source('Clay Mathematics Institute', 'https://www.claymath.org', fields=('mathematics',), kind='private_foundation', country='US', programmes=(
        Programme('Clay Research Fellowship', '/fellowship-nominations/'),
    ), content='article'),
    'mfo': Source('Mathematisches Forschungsinstitut Oberwolfach (MFO)', 'https://www.mfo.de', fields=('mathematics',), kind='research_institute', country='DE', programmes=(
        Programme('Oberwolfach Research Fellows', '/scientific-program/longer-term/oberwolfach-research-fellows'),
        Programme('Oberwolfach Leibniz Fellows', '/scientific-program/longer-term/oberwolfach-leibniz-fellows'),
    ), content='article', attachment_exclude=r'poster-'),
    'nihr': Source('National Institute for Health and Care Research (NIHR)', 'https://www.nihr.ac.uk', fields=(M,), kind='national_govt', country='GB', programmes=(
        Programme('NIHR Global Advanced Fellowship', '/career-development/research-career-funding-programmes/postdoctoral/global-advanced-fellowship'),
    ), content='main'),
    'britishacademy': Source('The British Academy', 'https://www.thebritishacademy.ac.uk', fields=(H, S), kind='academy', country='GB', programmes=(
        # Humanities/social sciences; the Royal Society adapter owns the science scheme.
        Programme('British Academy International Fellowships', '/funding/schemes/international-fellowships/'),
    ), content='main'),
    'schmidtsciences': Source('Schmidt Sciences', 'https://www.schmidtsciences.org', fields=(N, E), kind='private_foundation', country='US', field_rules=(
        (r'AI2050', ('computer-and-information-sciences',)),
        (r'Carbon Cycle', ('earth-and-related-environmental-sciences',)),
    ), programmes=(
        Programme('Schmidt Science Polymaths', '/schmidt-science-polymaths/'),
        Programme('Schmidt Sciences AI2050 Fellowships', 'https://ai2050.schmidtsciences.org/about/'),
        Programme('Schmidt Sciences Virtual Institute for the Carbon Cycle', '/vicc/'),
    ), content='main'),

    'fogarty': Source('Fogarty International Center, NIH', 'https://www.fic.nih.gov', fields=(M, 'biological-sciences'), kind='national_govt', country='US', programmes=(
        Programme('Global Brain Disorders Research', '/Programs/Pages/brain-disorders.aspx'),
    ), content='main'),
    'maxweber': Source('Max Weber Foundation', 'https://www.maxweberstiftung.de', fields=(H, S), kind='research_institute', country='DE', listings=(
        # The linked application portal has full eligibility; internal notices are duplicates.
        Listing('/en/careers/scholarship-job-portal.html', '.news-list-view .article', link='a.more[href*="karriere.maxweberstiftung.de/jobposting/"]', title='h4', include=r'Scholarship.*South Asia.*MWF Delhi'),
    ), content='main, .__bjp-cnt', empty_message='No matching MWF Delhi South Asia scholarships.'),
    'damonrunyon': Source('Damon Runyon Cancer Research Foundation', 'https://www.damonrunyon.org', context_limit=100_000, fields=(M, 'biological-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('Damon Runyon Fellowship Award', '/for-scientists/application-guidelines/fellowship'),
    ), content='#content'),
    'ari': Source('Asia Research Institute, National University of Singapore', 'https://ari.nus.edu.sg', fields=(H, S), kind='university', country='SG', programmes=(
        Programme('ARI-Luce Southeast Asian Studies Collaboratory', '/ari-luce-application/'),
    ), content='body'),
    'icms': Source('International Centre for Mathematical Sciences (ICMS)', 'https://icms.ac.uk', fields=('mathematics',), kind='research_institute', country='GB', programmes=(
        Programme('ICMS Research-in-Groups', '/fundings/research-in-groups-rigs/'),
    ), content='main'),
    'swgc': Source('Wenner-Gren Foundations (Sweden)', 'https://www.swgc.org', kind='private_foundation', country='SE', programmes=(
        Programme('Wenner-Gren Postdoctoral Fellowships for Training in Sweden', '/postdoktorsstipendier-sverige'),
    ), content='body'),
    'volkswagen': Source('Volkswagen Foundation', 'https://www.volkswagenstiftung.de', context_limit=100_000, kind='private_foundation', country='DE', programmes=(
        Programme('Volkswagen Foundation Change! Fellowships', '/en/funding/funding-offer/change-fellowships'),
    ), content='main'),
    'nms': Source('National Multiple Sclerosis Society', 'https://www.nationalmssociety.org', adapter=NationalMSAdapter, context_limit=120_000, fields=(M, 'biological-sciences'), kind='private_foundation', country='US', rendered=True, programmes=(
        Programme('National MS Society Research Grants', '/for-professionals/for-researchers/research-funding-opportunities/grants', ('https://ntlms.org/policies-procedures-research',)),
        Programme('National MS Society Targeted Research Calls', '/for-professionals/for-researchers/research-funding-opportunities/request-for-applications', ('https://ntlms.org/policies-procedures-research',)),
    ), content='main'),
    'primate': Source('Primate Conservation, Inc.', 'https://www.primate.org', fields=('biological-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('Primate Conservation Research Grants', '/grant_in.htm'),
    ), content='body'),
    'novo': Source('Novo Nordisk Foundation', 'https://novonordiskfonden.dk', fields=(M, 'biological-sciences', E, A), kind='private_foundation', country='DK', rendered=True, listings=(
        Listing('/grant/', 'a[href*="/grant/recruit-"]', heading='h1'),
    ), content='main'),
    'brainpool': Source('National Research Foundation of Korea — Brain Pool', 'https://eng.nrf.re.kr', fields=(N, E, M, A), kind='national_govt', country='KR', programmes=(
        Programme('Brain Pool Fellowships', '/page/5301bb32-ad33-4031-8de1-a8b3275956a2?bizNo=5'),
    ), content='.biz_display_254 .info-box'),
    'maeci': Source('Italian Ministry of Foreign Affairs and International Cooperation (MAECI)', 'https://ambnewdelhi.esteri.it', kind='national_govt', country='IT', listings=(
        Listing('/en/italia-e-india/diplomazia-culturale/studiare-in-italia/scholarships/',
                'a[href]', include=r'^Scholarships 20\d\d-20\d\d$', name='MAECI Research and Doctoral Scholarships for Indian Applicants'),
    ), content='main'),
    'asm': Source('American Society for Microbiology', 'https://asm.org', fields=('biological-sciences', M), kind='society', country='US', programmes=(
        Programme('ASM Student and Postdoctoral Travel Awards', '/events/asm-microbe/present/travel-awards'),
    ), content='main'),
    'aks': Source('Academy of Korean Studies', 'https://intl.aks.ac.kr', fields=(H, S), kind='national_govt', country='KR', listings=(
        Listing('/english/usr/wap/list.do?app=10006&ctgryCode=Notice&lang=eng&listAll=Y', 'a[href*="detail.do"]', include=r'Call for Applications.*AKS Fellowship|Korean Studies Grant'),
    ), content='body'),
    'doaks': Source('Dumbarton Oaks', 'https://www.doaks.org', fields=(H,), kind='research_institute', country='US', programmes=(
        Programme('Dumbarton Oaks Research Fellowships', '/fellowships-awards/research-fellowships', ('/fellowships-awards/application-guide',)),
    ), content='main'),
    'unesco': Source('UNESCO — Man and the Biosphere Programme', 'https://www.unesco.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='intergovernmental', country='', programmes=(
        Programme('MAB Young Scientist Awards', '/en/mab/young-scientists'),
    ), content='main'),
    'padi': Source('PADI Foundation', 'https://www.padi.com', fields=('biological-sciences', 'earth-and-related-environmental-sciences', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        # The sponsor's grant notice is maintained while the foundation domain has a broken certificate.
        Programme('PADI Foundation Research Grants', '/gb/en/pros-blog/padi-foundation-grant-applications'),
    ), content='main, article'),
    'sah': Source('Society of Architectural Historians', 'https://sah.org', fields=('arts', 'history-and-archaeology'), kind='society', country='US', programmes=(
        Programme('SAH Annual Conference Fellowships', '/jobs-opportunities/sah-fellowships-and-grants/annual-conference-fellowships/'),
    ), content='main'),
    'ieeecis': Source('IEEE Computational Intelligence Society', 'https://cis.ieee.org', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), kind='society', country='', programmes=(
        Programme('IEEE CIS Conference Participation and Travel Grants', '/activities/membership-activities/travel-grants'),
    ), content='body'),
    'rsf': Source('Russell Sage Foundation', 'https://www.russellsage.org', fields=(S,), kind='private_foundation', country='US', programmes=(
        # International applicants are eligible; research must address US social conditions.
        Programme('Russell Sage Core Research Grants', '/apply/application-deadlines', ('/apply/info/eligibility',), key='core-research'),
    ), content='main'),
    'samsung': Source('Samsung — Global Research Outreach', 'https://semiconductor.samsung.com', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), kind='company', country='KR', programmes=(
        Programme('Samsung Global Research Outreach — AI System Architecture', '/about-us/global-network/us-rnd-labs/memory-labs/university-collaboration/'),
    ), content='body'),
    'fwo': Source('Research Foundation – Flanders (FWO)', 'https://www.fwo.be', kind='national_govt', country='BE', programmes=(
        Programme('FWO Junior Postdoctoral Fellowship', '/en/support-programmes/all-calls/postdoctoral-researchers/junior-postdoctoral-fellowship/'),
    ), content='main'),
    'royal1851': Source('Royal Commission for the Exhibition of 1851', 'https://royalcommission1851.org', fields=(N, E), kind='private_foundation', country='GB', programmes=(
        Programme('1851 Research Fellowships', '/fellowships/research-fellowships', ('/research-fellowships-eligibility-and-benefits',)),
    ), content='body'),
    'iwm': Source('Institute for Human Sciences (IWM)', 'https://www.iwm.at', fields=(H, S, 'computer-and-information-sciences'), kind='research_institute', country='AT', programmes=(
        Programme('IWM Digital Humanism Fellowship', '/calls/digital-humanism-fellowship'),
    ), content='main'),
    'sainsbury': Source('Sainsbury Institute for the Study of Japanese Arts and Cultures', 'https://www.sainsbury-institute.org', fields=(H,), kind='research_institute', country='GB', programmes=(
        Programme('Robert and Lisa Sainsbury Fellowships', '/how-to-apply/'),
    ), content='main'),
    'esi': Source('Erwin Schrödinger International Institute for Mathematics and Physics', 'https://www.esi.ac.at', fields=('mathematics', 'physical-sciences'), kind='research_institute', country='AT', programmes=(
        Programme('ESI Junior Research Fellowships', '/events/jrf'),
    ), content='body'),
    'otf': Source('Open Technology Fund', 'https://www.opentech.fund', fields=('computer-and-information-sciences', S), kind='private_foundation', country='US', programmes=(
        Programme('Information Controls Research Program', '/research-2/icrp/'),
    ), content='article'),
    'maitri': Source('Centre for Australia-India Relations', 'https://www.australiaindiacentre.org.au', fields=(S,), context_limit=100_000, kind='national_govt', country='AU', programmes=(
        # The Australian host applies for an incoming Indian policy researcher.
        Programme('Maitri Fellowships', '/our-programs/maitri-fellowships'),
    ), content='main'),
    'ethzurich': Source('ETH Zurich', 'https://grantsoffice.ethz.ch', fields=(N, E, S), kind='university', country='CH', programmes=(
        Programme('ETH Zurich Postdoctoral Fellowships', '/funding-opportunities/internal/eth-fellowships.html'),
    ), content='#content'),
    'jesh': Source('Austrian Academy of Sciences — JESH', 'https://stipendien.oeaw.ac.at', kind='academy', country='AT', programmes=(
        Programme('Joint Excellence in Science and Humanities (JESH Incoming)', '/en/stipendien/jesh/jesh-information-conditions'),
    ), content='body'),
    'aias': Source('Aarhus Institute of Advanced Studies (AIAS)', 'https://aias.au.dk', kind='university', country='DK', programmes=(
        Programme('AIAS-AUFF Fellowships', '/opportunities-at-aias/aias-auff-fellowships'),
    ), content='body'),
    'bes': Source('British Ecological Society', 'https://www.britishecologicalsociety.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='society', country='GB', programmes=(
        Programme('BES Small Research Grants', '/content/small-research-grants/'),
        Programme('BES Long-term Research Grants', '/content/long-term-research-grants/'),
        Programme('BES Pedagogical Research and Development Grants', '/content/pedagogical-research-and-development-grants/'),
    ), content='main'),
    'parkinsons': Source('Parkinson’s Foundation', 'https://www.parkinson.org', fields=(M, 'biological-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('Parkinson’s Foundation Impact Awards', '/advancing-research/for-researchers/awards-independent-investigators', ('/advancing-research/for-researchers/faq',), key='impact'),
        Programme('Parkinson’s Foundation Postdoctoral Fellowships', '/advancing-research/for-researchers/fellowships-early-career-awards', ('/advancing-research/for-researchers/faq',), key='postdoctoral'),
        Programme('Parkinson’s Foundation Visiting Scholars Award', '/advancing-research/for-researchers/fellowships-early-career-awards', ('/advancing-research/for-researchers/faq',), key='visiting-scholars'),
    ), content='main'),
    'geneticssoc': Source('The Genetics Society', 'https://genetics.org.uk', fields=('biological-sciences',), kind='society', country='GB', programmes=(
        Programme('Genetics Society Heredity Fieldwork Grant', '/grants/heredity-fieldwork-grant/', ('/grants/eligibility/',)),
        Programme('Genetics Society Training Grant', '/grants/training-grant/', ('/grants/eligibility/',)),
        Programme('Genetics Society Junior Scientist Conference Grants', '/grants/junior-scientist-conference-grants/', ('/grants/eligibility/',)),
    ), content='body'),
    'physoc': Source('The Physiological Society', 'https://www.physoc.org', fields=('basic-medicine', 'biological-sciences'), kind='society', country='GB', programmes=(
        Programme('Physiological Society International Development Support Fund', '/our-events/meeting-workshop-support/international-development-support-fund/'),
    ), content='body'),
    'siam': Source('Society for Industrial and Applied Mathematics (SIAM)', 'https://www.siam.org', fields=('mathematics', 'computer-and-information-sciences'), kind='society', country='US', programmes=(
        # Student awards are international; the separate early-career awards are US-based.
        Programme('SIAM Student Travel Awards', '/conferences-events/conference-support/travel-and-registration-support/'),
    ), content='main'),
    'kavliprize': Source('The Kavli Prize', 'https://www.kavliprize.org', fields=('physical-sciences', 'nanotechnology', 'basic-medicine'), kind='private_foundation', country='NO', programmes=(
        Programme('The Kavli Prize', '/about'),
    ), content='main'),
    'rsc': Source('Royal Society of Chemistry (RSC)', 'https://www.rsc.org', fields=('chemical-sciences',), context_limit=100_000, kind='society', country='GB', programmes=(
        Programme('RSC Research Fund', '/funding-and-support/funding/research-fund'),
        Programme('RSC Researcher Collaborations Grants', '/funding-and-support/funding/researcher-collaborations-grants'),
        Programme('RSC Researcher Development and Travel Grant', '/funding-and-support/funding/researcher-development-and-travel-grant'),
    ), content='main'),
    'leverhulme': Source('The Leverhulme Trust', 'https://www.leverhulme.ac.uk', kind='private_foundation', country='GB', programmes=(
        Programme('Leverhulme Visiting Professorships', '/visiting-professorships'),
    ), content='article.grant-scheme'),
    'michaeljfox': Source('The Michael J. Fox Foundation for Parkinson’s Research', 'https://www.michaeljfox.org', context_limit=160_000, fields=(M, 'biological-sciences'), kind='private_foundation', country='US', adapter=MichaelJFoxAdapter, programmes=(
        Programme('Edmond J. Safra Fellowship in Movement Disorders', '/grant/edmond-j-safra-fellowship-movement-disorders'),
    ), content='main'),
    'isth': Source('International Society on Thrombosis and Haemostasis (ISTH)', 'https://www.isth.org', fields=(M,), kind='society', country='', programmes=(
        Programme('ISTH Reach-the-World Fellowships', '/page/RTWFellowships'),
        Programme('ISTH Training Fellowships', '/page/TrainingFellowships'),
        Programme('ISTH SSC Research Grants', '/page/SSCGrants'),
    ), content='#SpContent_Container'),
    'als': Source('The ALS Association', 'https://www.als.org', fields=(M, 'biological-sciences'), kind='private_foundation', country='US', listings=(
        Listing('/research/researchers/research-funding-opportunities', 'main a[href]', include=r'Assistive Technology Grants|Seed Grant|Starter Grant|Research Grant', exclude=r'Applicants|Awardees|How We Fund'),
    ), content='main', empty_message='No matching ALS research calls are currently listed.'),
    'agu': Source('American Geophysical Union (AGU)', 'https://www.agu.org', fields=('earth-and-related-environmental-sciences',), kind='society', country='US', listings=(
        Listing('/honors/research-grants', '.searchResultItem a.heading'),
        Listing('/honors/scholarships', '.searchResultItem a.heading'),
        Listing('/honors/travel-grants', '.searchResultItem a.heading'),
    ), content='main', rendered=True, browser_ready=(
        (r'/honors/research-grants$', 'input[data-index="award_type"][value="Research Grant"]:checked'),
        (r'/honors/scholarships$', 'input[data-index="award_type"][value="Scholarship"]:checked'),
        (r'/honors/travel-grants$', 'input[data-index="award_type"][value="Travel Grant"]:checked'),
    )),
    'iasprinceton': Source('Institute for Advanced Study, Princeton', 'https://www.ias.edu', fields=(H, S), kind='research_institute', country='US', programmes=(
        Programme('IAS School of Historical Studies Membership', '/hs/mem_announcement'),
    ), content='main'),
    'kluge': Source('John W. Kluge Center, Library of Congress', 'https://www.loc.gov', fields=(H, S), kind='national_govt', country='US', programmes=(
        Programme('Kluge Fellowships', '/programs/john-w-kluge-center/chairs-fellowships/fellowships/kluge-fellowships/'),
        Programme('Kluge Fellowships in Digital Studies', '/programs/john-w-kluge-center/chairs-fellowships/fellowships/kluge-fellowships-in-digital-studies/'),
        Programme('Philip Lee Phillips Society Fellowship', '/programs/john-w-kluge-center/chairs-fellowships/fellowships/philip-lee-phillips/'),
    ), content='main'),
    'casva': Source('National Gallery of Art — Center for Advanced Study in the Visual Arts', 'https://www.nga.gov', fields=('arts', 'history-and-archaeology'), kind='national_govt', country='US', programmes=(
        Programme('CASVA Senior Fellowships', '/research/center/fellowships/senior-fellowships'),
        Programme('CASVA Visiting Senior Fellowships', '/research/center/fellowships/visiting-senior-fellowships'),
        Programme('CASVA Postdoctoral Fellowships', '/research/center/fellowships/postdoctoral-fellowships'),
    ), content='main'),
    'paulmellon': Source('Paul Mellon Centre for Studies in British Art', 'https://www.paul-mellon-centre.ac.uk', fields=('arts', 'history-and-archaeology'), kind='research_institute', country='GB', programmes=(
        Programme('Paul Mellon Individual Research Grants', '/grants-and-fellowships/individual-research-grants'),
        Programme('Paul Mellon Author Grants', '/grants-and-fellowships/author-grants'),
        Programme('Andrew Wyld Research Support Grants', '/grants-and-fellowships/andrew-wyld-grant'),
        Programme('Paul Mellon Rome Fellowship', '/grants-and-fellowships/rome-fellowship-bsr'),
    ), content='body'),
    'warburg': Source('The Warburg Institute', 'https://warburg.sas.ac.uk', fields=(H,), kind='university', country='GB', listings=(
        Listing('/research-fellowships/fellowships/funded-research-fellowships',
                'main .c-wysiwyg a[title][href*="/funded-research-fellowships/"]:not([href*="/externally-funded-"]):not([href*="/universitat-hamburg-"])', heading='h1'),
    ), content='main'),
    'casi': Source('Center for the Advanced Study of India, University of Pennsylvania', 'https://casi.sas.upenn.edu', fields=(S, H), kind='university', country='US', programmes=(
        Programme('CASI Visiting Scholar/Fellow In-Residence', '/visiting-scholar-fellow-in-residence'),
    ), content='.region-content'),
    'inet': Source('Institute for New Economic Thinking (INET)', 'https://www.ineteconomics.org', fields=('economics-and-business',), kind='private_foundation', country='US', programmes=(
        Programme('INET Research Grants', '/research/grants', ('/research/grants/grants-faq',)),
    ), content='main'),
    'bloomberg': Source('Bloomberg', 'https://www.bloomberg.com', fields=('computer-and-information-sciences', 'mathematics'), kind='company', country='US', programmes=(
        Programme('Bloomberg Data Science Ph.D. Fellowship', '/company/values/tech-at-bloomberg/data-science/academic-engagement-programs/data-science-ph-d-fellowship/'),
    ), content='main, article'),
    'spie': Source('SPIE — The International Society for Optics and Photonics', 'https://spie.org', fields=('physical-sciences', 'electrical-electronic-and-information-engineering'), kind='society', country='', programmes=(
        Programme('SPIE Optics and Photonics Education Scholarships', '/membership/student-hub/scholarships/optics-and-photonics-education-scholarships'),
    ), content='body'),
    'hfsp': Source('Human Frontier Science Program (HFSP)', 'https://www.hfsp.org', fields=('biological-sciences',), context_limit=160_000, kind='intergovernmental', country='', programmes=(
        Programme('HFSP Research Grants', '/funding/hfsp-funding/research-grants'),
        Programme('HFSP Postdoctoral Fellowships', '/funding/hfsp-funding/postdoctoral-fellowships'),
    ), content='.main-col'),
    'wellcome': Source('Wellcome', 'https://wellcome.org', context_limit=120_000, kind='private_foundation', country='GB', rendered=True, listings=(
        Listing('/research-funding/schemes', 'main a[href*="/research-funding/schemes/"]',
                exclude=r'Accelerator|PhD Fellowships for Health|Springboard|Starter Grants'),
    ), content='#page-sections'),
    'gcgh': Source('Gates Foundation — Grand Challenges', 'https://gcgh.grandchallenges.org', fields=(M, A, 'biological-sciences'), kind='private_foundation', country='US', rendered=True, listings=(
        Listing('/grant-opportunities', 'main a[href*="/challenge/"], main a[href*="/grants/"]', exclude=r'^grants awarded$'),
    ), empty_message='No open Grand Challenges grant opportunities.'),
    'embo': Source('European Molecular Biology Organization (EMBO)', 'https://www.embo.org', fields=('biological-sciences',), context_limit=180_000, kind='intergovernmental', country='', programmes=(
        Programme('EMBO Global Investigator Network', '/funding/fellowships-grants-and-career-support/global-investigator-network/'),
        Programme('EMBO Postdoctoral Fellowships', '/funding/fellowships-grants-and-career-support/postdoctoral-fellowships/'),
        Programme('EMBO Scientific Exchange Grants', '/funding/fellowships-grants-and-career-support/scientific-exchange-grants/'),
        Programme('EMBO Global Lecture Courses', '/funding/funding-for-conferences-and-training/global-lecture-courses/'),
    ), content='#content'),
    'icgeb': Source('International Centre for Genetic Engineering and Biotechnology (ICGEB)', 'https://www.icgeb.org', context_limit=100_000, fields=('biological-sciences', 'medical-biotechnology', 'agricultural-biotechnology', 'industrial-biotechnology'), kind='intergovernmental', country='', listings=(
        Listing('/grants/', 'a[href*="/grants/icgeb-"]', include=r'^ICGEB Research Grants'),
        Listing('/fellowship/', 'a[href*="/fellowships/"]', include=r'^Arturo Falaschi|ICGEB-JNU'),
    )),
    'humboldt': Source('Alexander von Humboldt Foundation', 'https://www.humboldt-foundation.de', context_limit=120_000, kind='private_foundation', country='DE', programmes=(
        Programme('Humboldt Research Fellowship', '/en/apply/sponsorship-programmes/humboldt-research-fellowship'),
        Programme('German Chancellor Fellowship', '/en/apply/sponsorship-programmes/german-chancellor-fellowship'),
    ), content='main'),
    'msca': Source('Marie Skłodowska-Curie Actions (MSCA)', 'https://marie-sklodowska-curie-actions.ec.europa.eu', kind='intergovernmental', country='', programmes=(
        Programme('MSCA Postdoctoral Fellowships', '/actions/postdoctoral-fellowships'),
        Programme('MSCA Staff Exchanges', '/actions/staff-exchanges'),
    ), content='main'),
    'erc': Source('European Research Council (ERC)', 'https://erc.europa.eu', kind='intergovernmental', country='', programmes=(
        Programme('ERC Starting Grant', '/apply-grant/starting-grant'),
        Programme('ERC Consolidator Grant', '/apply-grant/consolidator-grant'),
        Programme('ERC Advanced Grant', '/apply-grant/advanced-grant'),
        Programme('ERC Synergy Grant', '/apply-grant/synergy-grant'),
    ), content='article.basic-page'),
    'jsps': Source('Japan Society for the Promotion of Science (JSPS)', 'https://www.jsps.go.jp', country='JP', programmes=(
        Programme('JSPS Postdoctoral Fellowships for Research in Japan (Standard)', '/english/e-fellow/e-ippan/index.html',
                  ('/english/e-fellow/e-ippan/appliguidelines.html',)),
        Programme('JSPS Invitational Fellowships for Research in Japan', '/english/e-inv/'),
    )),
    'daad': Source('German Academic Exchange Service (DAAD)', 'https://www2.daad.de', country='DE', rendered=True, listings=(
        # origin=4 is India; daad=1 limits results to DAAD's own programmes.
        Listing('/deutschland/stipendium/datenbank/en/21148-scholarship-database/?origin=4&status=&subjectGrps=&daad=1&intention=&q=&page=1&back=1',
                'a[href*="detail="]', include=r'Research|Doctoral|Academics|Re-invitation|GROW|Fellowship', exclude=r'Artists'),
    ), content='.stipdb-detail'),
    'cscuk': Source('Commonwealth Scholarship Commission in the UK (CSC)', 'https://cscuk.fcdo.gov.uk', country='GB', programmes=(
        Programme('Commonwealth Startup Fellowships', '/scholarships/commonwealth-startup-fellowship-information-for-candidates/'),
    )),
    'royalsociety': Source('The Royal Society', 'https://royalsociety.org', context_limit=180_000, fields=(N, E), kind='academy', country='GB', programmes=(
        Programme('Royal Society International Exchanges', '/grants/international-exchanges/'),
        Programme('Royal Society Newton International Fellowships', '/grants/newton-international/'),
        Programme('Royal Society Wolfson Fellowship', '/grants/royal-society-wolfson-fellowship/'),
    ), content='main'),
    'templeton': Source('John Templeton Foundation', 'https://www.templeton.org', fields=(N, 'philosophy-ethics-and-religion', S), kind='private_foundation', country='US', programmes=(
        Programme('John Templeton Foundation Grants', '/grants/grant-calendar', ('/grants/apply-for-grant',)),
    )),
    'snsf': Source('Swiss National Science Foundation (SNSF)', 'https://www.snf.ch', kind='national_govt', country='CH', programmes=(
        Programme('Indo-Swiss Joint Research Programme', '/en/UKQxILyeulyH9qfi/funding/programmes/bilateral-programmes-indo'),
    ), content='main'),
    'ibro': Source('International Brain Research Organization (IBRO)', 'https://ibro.org', fields=('basic-medicine', 'biological-sciences'), kind='academy', country='', listings=(
        Listing('/grants/', 'main a[href*="/grant/"]', exclude=r'FENS|PERC|Brain Awareness|Undergraduate|supported Training'),
    ), content='main'),
    'cifar': Source('CIFAR', 'https://cifar.ca', kind='research_institute', country='CA', programmes=(
        Programme('CIFAR Azrieli Global Scholars', '/next-generation/global-scholars/'),
    ), content='.entry-content'),
    'brancoweiss': Source('Branco Weiss Fellowship – Society in Science', 'https://brancoweissfellowship.org', kind='private_foundation', country='CH', programmes=(
        Programme('Branco Weiss Fellowship', '/who-should-apply/eligibility-duration-and-funding/',
                  documents=('/who-should-apply/timelines/', '/who-should-apply/application/')),
    ), content='main'),
    'wiko': Source('Wissenschaftskolleg zu Berlin (Wiko)', 'https://www.wiko-berlin.de', fields=('biological-sciences', M), kind='research_institute', country='DE', programmes=(
        Programme('Wiko College for Life Sciences Fellowship', '/en/becoming-a-fellow/wiko-early-career-calls/early-career-call-life-and-natural-sciences',
                  documents=('/en/becoming-a-fellow/wiko-early-career-calls/early-career-call-life-and-natural-sciences/application',)),
    ), content='main'),
    'biologists': Source('The Company of Biologists', 'https://www.biologists.com', fields=('biological-sciences', M), kind='private_foundation', country='GB', programmes=(
        Programme('Company of Biologists Travelling Fellowships', '/grants/travelling-fellowships/'),
        Programme('DMM Conference Travel Grants', '/grants/dmm-conference-travel-grants/'),
    ), content='.entry-content'),
    'wildlifeacoustics': Source('Wildlife Acoustics', 'https://www.wildlifeacoustics.com', fields=('biological-sciences',), kind='corporate', country='US', programmes=(
        Programme('Wildlife Acoustics Grant Program', '/grant-program'),
    ), content='.grant-program-content', rendered=True),
    'clp': Source('Conservation Leadership Programme (CLP)', 'https://www.conservationleadershipprogramme.org', fields=('biological-sciences',), kind='private_foundation', country='GB', programmes=(
        Programme('CLP Future Conservationist Award', '/awards-opportunities/team-awards/future-conservationist-award/'),
        Programme('CLP Conservation Follow-Up Award', '/awards-opportunities/team-awards/conservation-follow-up-award/'),
        Programme('CLP Conservation Leadership Award', '/awards-opportunities/team-awards/conservation-leadership-award/'),
        Programme('Kate Stokes Memorial Award', '/awards-opportunities/kate-stokes-memorial-award/'),
    ), content='article > :not(h2, h2 ~ *)'),
    'cfh': Source('Conservation, Food & Health Foundation', 'https://cfhfoundation.grantsmanagement08.com', fields=('biological-sciences', 'earth-and-related-environmental-sciences', A, 'health-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('CFH Foundation Grants', '/', documents=('/?page_id=6',)),
    ), content='#content'),
    'leakey': Source('The Leakey Foundation', 'https://leakeyfoundation.org', fields=('biological-sciences', 'history-and-archaeology', 'sociology'), kind='private_foundation', country='US', programmes=(
        Programme('Leakey Foundation Research Grants', '/grant/research/'),
    ), content='.entry-content'),
    'idiv': Source('German Centre for Integrative Biodiversity Research (iDiv)', 'https://www.idiv.de', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='research_institute', country='DE', programmes=(
        Programme('sDiv Synthesis Centre Calls', '/research/synthesis-centre/calls/'),
    ), content='main'),
    'nokia': Source('Nokia Foundation', 'https://www.nokiafoundation.com', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), kind='private_foundation', country='FI', programmes=(
        Programme('Nokia Visiting Professor Grant', '/visiting-professor'),
    ), content='main'),
    'nyas': Source('New York Academy of Sciences (NYAS)', 'https://www.nyas.org', fields=(A, M, E), kind='academy', country='US', programmes=(
        Programme('Tata Transformation Prize', '/shaping-science/awards/tata-transformation-prize/'),
    ), content='main'),
    'quad': Source('Quad Fellowship', 'https://www.quadfellowship.org', fields=(N, E), kind='intergovernmental', country='', programmes=(
        Programme('Quad Fellowship', '/apply'),
    ), content='main'),
    'hanse': Source('Hanse-Wissenschaftskolleg (HWK)', 'https://hanse-ias.de', kind='research_institute', country='DE', programmes=(
        Programme('Hanse-Wissenschaftskolleg Fellowships', '/en/fellowships/application', documents=('/en/fellowships/fellowship-program',)),
    ), content='#content'),
    'mif': Source('Matsumae International Foundation (MIF)', 'https://www.mif-japan.org', fields=SCIENCE, kind='private_foundation', country='JP', programmes=(
        Programme('MIF Research Fellowship', '/en/fellowship/announcement/'),
    ), content='.post_content'),
    'asemduo': Source('ASEM-DUO Fellowship Programme', 'http://www.asemduo.org', kind='intergovernmental', country='', programmes=(
        Programme('ASEM-DUO Sweden Fellowship', '/02_programs/programs_04.php'),
        Programme('ASEM-DUO Belgium/Wallonia-Brussels Fellowship', '/02_programs/programs_06.php'),
        Programme('ASEM-DUO CIMEA/Italy Fellowship', '/02_programs/programs_11.php'),
    ), content='.subcon_wrap'),
    'tempus': Source('Tempus Public Foundation', 'https://en.tka.hu', kind='national_govt', country='HU', programmes=(
        Programme('Hungarian Bilateral State Scholarships', '/bilateral_state_scholarships'),
    ), content='main'),
    'iapt': Source('International Association for Plant Taxonomy (IAPT)', 'https://www.iaptglobal.org', fields=('biological-sciences',), kind='academy', country='', programmes=(
        Programme('IAPT Research Grants', '/research-grant-conditions'),
    ), content='main'),
    'bsa': Source('Botanical Society of America (BSA)', 'https://botany.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('BSA Graduate Student Research Awards', '/home/awards/awards-for-students/bsagraduatestudentresearchawards.html'),
    ), content='.z-content-page table:has(h3)', attachment_exclude=r'Winner_Proposal'),
    'aos': Source('American Ornithological Society (AOS)', 'https://americanornithology.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('AOS Student and Postdoctoral Research Grants', '/awards-grants/research-grants/student-research-grants/'),
    ), content='main'),
    'sse': Source('Society for the Study of Evolution (SSE)', 'https://www.evolutionsociety.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('SSE Graduate Research Excellence Grants', '/content/society-awards-and-prizes/graduate-research-excellence-grants.html'),
    ), content='.z-content-page', attachment_exclude=r'Sample%20Proposals'),
    'ssb': Source('Society of Systematic Biologists (SSB)', 'https://www.systbio.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('SSB Graduate Student Research Awards', '/graduate-student-research-awards.html'),
    ), content='#wsite-content', attachment_exclude=r'/uploads/'),
    'sicb': Source('Society for Integrative and Comparative Biology (SICB)', 'https://sicb.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('SICB Grants-in-Aid of Research (GIAR)', '/grants-in-aid-of-research-program-giar/'),
    ), content='.entry-content'),
    'scb': Source('Society for Conservation Biology (SCB)', 'https://conbio.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('SCB Graduate Student Research Fellowship Awards', '/mini-sites/scb-awards/student-awards/'),
    ), content='#content'),
    'asn': Source('American Society of Naturalists (ASN)', 'https://www.amnat.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('ASN Student Research Awards', '/announcements/apply-student-research-award.html'),
    ), content='#content', attachment_exclude=r'_SRA_annotated'),
    'heliconia': Source('Heliconia Society International (HSI)', 'https://www.heliconia.org', fields=('biological-sciences', 'agriculture-forestry-and-fisheries'), kind='academy', country='US', programmes=(
        Programme('HSI Research Grants for Zingiberales', '/research'),
    ), content='main'),
    'nticva': Source('Nehru Trust for the Indian Collections at the Victoria and Albert Museum', 'https://nticva.org', fields=('arts', 'history-and-archaeology'), kind='private_foundation', country='GB', programmes=(
        Programme('NTICVA Small Study and Research Grant (India)', '/small-study-and-research-grant-india/'),
        Programme('NTICVA UK Travel Awards', '/uk-travel-awards/'),
        Programme('NTICVA UK Visiting Fellowship', '/uk-visiting-fellowship/'),
    ), content='.page-content'),
    'wennergren': Source('Wenner-Gren Foundation', 'https://wennergren.org', fields=('sociology', 'history-and-archaeology'), kind='private_foundation', country='US', programmes=(
        Programme('Wenner-Gren Dissertation Fieldwork Grant', '/program/dissertation-fieldwork-grant/'),
        Programme('Wenner-Gren Post-PhD Research Grant', '/program/post-phd-research-grant/'),
        Programme('Wenner-Gren Hunt Postdoctoral Fellowship', '/program/hunt-fellowship/'),
        Programme('Wenner-Gren Engaged Research Grant', '/program/engaged-research-grant/'),
        Programme('Wenner-Gren Global Initiatives Grant', '/program/global-initiatives-grant/'),
        Programme('Wenner-Gren Fejos Postdoctoral Fellowship in Ethnographic Film', '/program/fejos-fellowship/'),
        Programme('Wadsworth International Fellowship', '/program/wadsworth-international-fellowships/'),
        Programme('Wenner-Gren Conference and Workshop Grant', '/program/conference-and-workshop-grant/'),
    ), content='main'),
    'gerdahenkel': Source('Gerda Henkel Foundation', 'https://www.gerda-henkel-stiftung.de', fields=(H,), field_rules=((r'democracy', (H, 'political-science')),), kind='private_foundation', country='DE', programmes=(
        Programme('Gerda Henkel Research Scholarships', '/en/researchscholarships'),
        Programme('Gerda Henkel PhD Scholarships', '/en/phd-scholarships'),
        Programme('Gerda Henkel Research Projects', '/en/grants_projects'),
        Programme('Gerda Henkel Special Programme Democracy', '/en/special_programme_democracy'),
    ), content='main', attachment_exclude=r'logo|habilitation|druckkosten'),
    'hfg': Source('Harry Frank Guggenheim Foundation (HFG)', 'https://www.hfg.org', kind='private_foundation', country='US', programmes=(
        Programme('HFG Distinguished Scholar Awards', '/distinguished-scholars/'),
        Programme('HFG Emerging Scholar Awards', '/emerging-scholars/'),
    ), content='.entry-content', attachment_exclude=r'Testing-PDF'),
    'eui': Source('European University Institute (EUI)', 'https://www.eui.eu', fields=('economics-and-business', 'history-and-archaeology', 'law', 'political-science', 'sociology'), kind='intergovernmental', country='', programmes=(
        Programme('EUI Fernand Braudel Senior Fellowships', '/apply?id=fernand-braudel-senior-fellowships',
                  ('/apply?id=fernand-braudel-senior-fellowships&subpage=informationForApplicants',
                   '/apply?id=fernand-braudel-senior-fellowships&subpage=selectionCriteriaAndEligibility')),
        Programme('EUI Jean Monnet Fellowships', '/apply?id=jean-monnet-fellowships',
                  ('/apply?id=jean-monnet-fellowships&subpage=informationForApplicants',
                   '/apply?id=jean-monnet-fellowships&subpage=selectionCriteriaAndEligibility')),
        Programme('EUI Max Weber Fellowships', '/apply?id=max-weber-fellowships',
                  ('/apply?id=max-weber-fellowships&subpage=informationForApplicants',
                   '/apply?id=max-weber-fellowships&subpage=selectionCriteriaAndEligibility')),
    ), content='main'),
    'aparc': Source('Walter H. Shorenstein Asia-Pacific Research Center (APARC), Stanford University', 'https://aparc.fsi.stanford.edu', fields=(S, H), kind='university', country='US', programmes=(
        Programme('Lee Kong Chian NUS-Stanford Fellowship on Contemporary Southeast Asia',
                  '/education/fellowship-and-training-opportunities/nus-stanford-fellowship-southeast-asia'),
    ), content='main'),
    'hcas': Source('Helsinki Collegium for Advanced Studies (HCAS)', 'https://www.helsinki.fi', fields=(H, S), kind='university', country='FI', programmes=(
        Programme('Helsinki Collegium for Advanced Studies Fellowships', '/en/helsinki-collegium-advanced-studies/fellowships/fellowship-programs'),
    ), content='[role=main]'),
    'hosei': Source('Hosei University', 'https://www.global.hosei.ac.jp', kind='university', country='JP', programmes=(
        Programme('Hosei International Fund (HIF) International Scholars Fellowship', '/en/researchers/hif/'),
    ), content='main', attachment_exclude=r'WORD|Check.Sheet'),
    'ijurr': Source('IJURR Foundation', 'https://www.ijurr.org', fields=('social-and-economic-geography', 'sociology', 'political-science'), kind='private_foundation', country='GB', programmes=(
        Programme('IJURR Foundation Writing-up Grants', '/ijurr-foundation/grants/'),
    ), content='.entry-content'),
    'esf': Source('Esperantic Studies Foundation (ESF)', 'https://www.esperantic.org', fields=('languages-and-literature',), kind='private_foundation', country='US', programmes=(
        Programme('ESF Marjorie Boulton Fellowships', '/en/marjorie-boulton-fellowships/'),
        Programme('ESF Small Grants', '/en/grants/available/'),
    ), content='.entry-content'),
    'ibsa': Source('IBSA Foundation for Scientific Research', 'https://www.ibsafoundation.org', fields=(M,), kind='private_foundation', country='CH', listings=(
        Listing('/en/fellowships', 'a[href*="/en/fellowship/call-"]', name='IBSA Foundation Fellowships'),
    )),
    'acbs': Source('Association for Contextual Behavioral Science (ACBS)', 'https://contextualscience.org', fields=('psychology-and-cognitive-sciences',), kind='academy', country='US', programmes=(
        Programme('ACBS Research Development Grant', '/acbs_research_development_grant_scheme'),
        Programme('ACBS Research Development Grant for LAMIC Researchers', '/acbs_research_development_grant_lamic_researchers'),
        Programme('ACBS Inclusive Science Grant', '/acbs_inclusive_science_grant'),
    )),
    'aiaf': Source('AI Alignment Foundation', 'https://www.aialignmentfoundation.org', fields=('computer-and-information-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('AI Alignment Foundation Fellowship', '/fellowship', ('/fellowship/apply',)),
    )),
    'swissai': Source('Swiss AI Initiative', 'https://www.swiss-ai.org', fields=('computer-and-information-sciences',), kind='research_institute', country='CH', programmes=(
        Programme('Swiss AI Initiative Compute Grants', '/compute-grants'),
    )),
    'explorers': Source('The Explorers Club', 'https://www.explorers.org', kind='private_foundation', country='US', listings=(
        Listing('/grants/', '.grants-listing__item', 'a[href*="/grants/"]', 'h3.title',
                exclude=r'teacher|rising explorer|young explorers', next_page='a.next[href*="/grants/page/"]', pages=3),
    ), content='.news-details__main'),
    'mapfre': Source('Fundación MAPFRE', 'https://www.fundacionmapfre.org', fields=(M, 'economics-and-business'), kind='private_foundation', country='ES', programmes=(
        Programme('Ignacio H. de Larramendi Research Grants', '/en/awards-aids/ignacio-larramendi-research-grants/'),
    )),
    'asco': Source('American Society of Clinical Oncology (ASCO) / Conquer Cancer', 'https://www.asco.org', fields=('clinical-medicine',), kind='academy', country='US', programmes=(
        Programme('Conquer Cancer International Innovation Grant', '/career-development/grants-awards/funding-opportunities/international-innovation-grant'),
    ), content='body', rendered=True),
    'ltff': Source('EA Funds — Long-Term Future Fund', 'https://funds.effectivealtruism.org', kind='private_foundation', country='US', programmes=(
        Programme('Long-Term Future Fund Grants', '/funds/far-future'),
    ), content='#__next'),
    'mq': Source('MQ Mental Health Research', 'https://www.mqmentalhealth.org', context_limit=180_000, fields=('psychology-and-cognitive-sciences', 'clinical-medicine'), kind='private_foundation', country='GB', programmes=(
        Programme('MQ Schizophrenia Research Fellowship', '/schizophrenia-research-fellowship/'),
    )),
    'simons': Source('Simons Foundation', 'https://www.simonsfoundation.org', fields=('mathematics', 'physical-sciences', 'computer-and-information-sciences'), field_rules=((r'SFARI', ('biological-sciences', 'basic-medicine', 'clinical-medicine', 'psychology-and-cognitive-sciences')),), kind='private_foundation', country='US', programmes=(
        Programme('Simons Foundation Targeted Grants in MPS', '/funding/targeted-grants-in-mps/'),
        Programme('SFARI New Ideas Award', '/funding/new-ideas-request-for-applications/'),
    )),
    'sony': Source('Sony Group Corporation', 'https://www.sony.com', fields=(E, N), kind='corporate', country='JP', programmes=(
        Programme('Sony Research Award Program', '/en/SonyInfo/research-award-program/'),
    ), content='#anchor1, #anchor2-1-1-2, #tabpanel2-1-2, #tabpanel2-1-3, #tabpanel2-1-4, #tabpanel2-1-5', rendered=True, attachment_exclude=r'sat-score'),
    'spencer': Source('Spencer Foundation', 'https://www.spencer.org', fields=('education',), kind='private_foundation', country='US', programmes=(
        Programme('Spencer Vision Grants', '/grant_types/vision-grants'),
        Programme('Spencer Small Research Grants on Education', '/grant_types/small-research-grant'),
        Programme('Spencer Large Research Grants on Education', '/grant_types/large-research-grant'),
    ), content='#main .shadow-sm'),
    'horowitz': Source('Horowitz Foundation for Social Policy', 'https://www.horowitz-foundation.org', fields=(S,), kind='private_foundation', country='US', programmes=(
        Programme('Horowitz Foundation Grants', '/grants', ('/apply',)),
    )),
    'biocodex': Source('Biocodex Microbiota Foundation', 'https://www.biocodexmicrobiotafoundation.com', fields=('basic-medicine', 'clinical-medicine', 'biological-sciences'), kind='private_foundation', country='FR', programmes=(
        Programme('Biocodex Microbiota Foundation International Research Grant', '/international-research-grant'),
        Programme("Biocodex Microbiota & Women's Health International Grant", '/microbiota-womens-health-international-grant'),
        Programme('Henri Boulard Award', '/henri-boulard-award'),
    ), content='#block-bmf-content'),
    'tinybluedot': Source('Tiny Blue Dot Foundation', 'https://www.tinybluedotfoundation.org', fields=('psychology-and-cognitive-sciences', 'philosophy-ethics-and-religion'), kind='private_foundation', country='US', programmes=(
        Programme('Tiny Blue Dot Foundation Research RFP', '/research/rfp/'),
    )),
    'cieif': Source('Climate Intervention Environmental Impact Fund (CIEIF)', 'https://cieif.org', fields=('earth-and-related-environmental-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('CIEIF Environmental Impact Assessment Grants', '/current-grants/', ('/guidelines-for-grant-applicants/',)),
    )),
    'hinrich': Source('Hinrich Foundation', 'https://www.hinrichfoundation.com', fields=('economics-and-business', 'political-science'), kind='private_foundation', country='SG', programmes=(
        Programme('Hinrich Foundation Global Trade Research Grants', '/about/partnerships/research-proposal'),
    ), content='[builder-model="page"]'),
    'gdn': Source('Global Development Network (GDN)', 'https://www.gdn.int', fields=(S,), kind='intergovernmental', country='', listings=(
        Listing('/calls-and-grants', 'main div:has(> a.mobile-h6[href^="/calls-and-grants/"])',
                link=':scope:not(:-soup-contains("Applications Closed")) > a.mobile-h6[href^="/calls-and-grants/call-"]',
                include=r'research|proposals|ideas',
                exclude=r'^Call for (?:Papers|Blogs)'),
    ), empty_message='No matching GDN research calls.'),
    'amazon': Source('Amazon', 'https://www.amazon.science', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), kind='corporate', country='US', listings=(
        Listing('/research-awards/call-for-proposals', 'main > .ListA:first-child .PromoA-title a', heading='h1'),
    ), programmes=(
        Programme('AWS Cloud Credit for Research', 'https://aws.amazon.com/government-education/research-and-technical-computing/cloud-credit-for-research/'),
    ), content='article.ArticlePage-mainContent, main'),
    'nvidia': Source('NVIDIA', 'https://www.nvidia.com', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), kind='corporate', country='US', programmes=(
        Programme('NVIDIA Academic Grant Program', '/en-us/industries/higher-education-research/academic-grant-program/'),
        Programme('NVIDIA Graduate Fellowship', 'https://research.nvidia.com/graduate-fellowships'),
    ), content='main, [role=main]'),
    'adobe': Source('Adobe Research', 'https://research.adobe.com', fields=('computer-and-information-sciences',), kind='corporate', country='US', programmes=(
        Programme('Adobe India AI Research Fellowship', '/india-ai-research-fellowship/'),
    ), content='main'),
    'cisco': Source('Cisco Research', 'https://research.cisco.com', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering'), kind='corporate', country='US', listings=(
        Listing('/open-rfps', 'a[href*="open-rfps/"]', exclude=r'Conference'),
    ), content='[class^="IndividualResearchGrantPage_Page"]'),
    'ethereum': Source('Ethereum Foundation', 'https://esp.ethereum.foundation', fields=('computer-and-information-sciences', 'mathematics', 'economics-and-business'), kind='private_foundation', country='CH', programmes=(
        Programme('Ethereum Foundation Academic Grants Round', '/academic-grants'),
    ), content='main'),
    'cooperativeai': Source('Cooperative AI Foundation', 'https://www.cooperativeai.com', fields=('computer-and-information-sciences',), kind='private_foundation', country='GB', programmes=(
        Programme('Cooperative AI Research Grants', '/grants/2025'),
        Programme('Scaling AI Safety for a Multi-Agent World', '/grants/multi-agent-safety'),
    ), content='body'),
    'wikimedia': Source('Wikimedia Foundation', 'https://meta.wikimedia.org', fields=('computer-and-information-sciences', 'media-and-communications', S, H), kind='private_foundation', country='US', programmes=(
        Programme('Wikimedia Research Fund', '/wiki/Grants:Programs/Wikimedia_Research_%26_Technology_Fund/Wikimedia_Research_Fund'),
    ), content='#mw-content-text'),
    'isocfoundation': Source('Internet Society Foundation', 'https://www.isocfoundation.org', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering', S), kind='private_foundation', country='US', programmes=(
        Programme('Internet Society Foundation Research Grant Programme', '/grant-programme/research-grant-programme/'),
    ), content='#fl-main-content'),
    'isifasia': Source('APNIC Foundation', 'https://apnic.foundation', fields=('computer-and-information-sciences', 'electrical-electronic-and-information-engineering', S), kind='private_foundation', country='AU', programmes=(
        Programme('ISIF Asia Grants', '/grants/isif-asia/'),
    ), content='main'),
    'pfizer': Source('Pfizer', 'https://www.pfizer.com', fields=(M,), kind='corporate', country='US', listings=(
        Listing('/about/programs-policies/grants/competitive-grants', '.proposal-table tr', 'a.clinical-link',
                'td.views-field-title:has(~ td.views-field-field-country:-soup-contains("India")) .compound-name'),
    ), empty_message='No active Pfizer competitive grant RFPs open to India.'),
    'openai': Source('OpenAI', 'https://openai.com', fields=('computer-and-information-sciences',), kind='corporate', country='US', programmes=(
        Programme('OpenAI Researcher Access Program', '/form/researcher-access-program/'),
    ), content='main'),
    'anthropic': Source('Anthropic', 'https://www.anthropic.com', fields=('computer-and-information-sciences', 'biological-sciences'), kind='corporate', country='US', programmes=(
        Programme('Anthropic AI for Science Program', '/news/ai-for-science-program', ('/ai-for-science-program-rules',)),
    ), content='article'),
    'cohere': Source('Cohere Labs', 'https://cohere.com', fields=('computer-and-information-sciences',), kind='corporate', country='CA', programmes=(
        Programme('Cohere Labs Catalyst Grants', '/research/grants'),
    ), content='main', rendered=True),
    'lacuna': Source('Lacuna Fund', 'https://lacunafund.org', fields=('computer-and-information-sciences', A, M, 'languages-and-literature', 'earth-and-related-environmental-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('Lacuna Fund Requests for Proposals', '/apply/'),
    ), content='main', attachment_exclude=r'/reports/'),
    'merckkgaa': Source('Merck KGaA, Darmstadt, Germany', 'https://www.emdgroup.com', fields=(N, M, E), kind='corporate', country='DE', programmes=(
        Programme('Merck KGaA Research Grants', '/en/research/open-innovation/research-grants.html'),
    ), content='.default-container-width', attachment_exclude=r'Privacy'),
    'mozilla': Source('Mozilla Foundation', 'https://www.mozillafoundation.org', fields=('computer-and-information-sciences', S), kind='private_foundation', country='US', programmes=(
        Programme('Mozilla Foundation Fellowships', '/en/what-we-do/grantmaking/fellowship/'),
    ), content='.general-page__body'),
    'mpg': Source('Max Planck Society (MPG)', 'https://www.mpg.de', kind='national_govt', country='DE', programmes=(
        Programme('Max Planck Partner Groups in India', '/274644/partner-groups-in-india'),
        Programme('Max Planck India Mobility Grant', '/23831346/information-sheet-max-planck-india-mobility-grant-2025.pdf'),
    ), content='main'),
    'cern': Source('CERN', 'https://careers.cern', fields=('physical-sciences', E, 'computer-and-information-sciences'), kind='intergovernmental', country='', programmes=(
        Programme('CERN Research Fellowship', '/programmes/research-fellowship/', ('/eligibility-criteria/',)),
        Programme('CERN Doctoral Student Programme', '/programmes/doctoral-studentship/', ('/eligibility-criteria/',)),
    ), content='.entry-content'),
    'embl': Source('European Molecular Biology Laboratory (EMBL)', 'https://www.embl.org', fields=('biological-sciences',), kind='intergovernmental', country='', programmes=(
        Programme('EMBL EIPOD-LinC Postdoctoral Fellowships', '/about/info/postdoctoral-programme/eipod-linc-exploring-life-in-context/',
                  ('/about/info/postdoctoral-programme/eipod-linc-exploring-life-in-context/eipod-linc-application/',)),
    ), content='.vf-tabs__section:not(#vf-tabs__section-embl-hosts), main', attachment_exclude=r'Privacy|Reference_Letter'),
    'ictp': Source('Abdus Salam International Centre for Theoretical Physics (ICTP)', 'https://www.ictp.it', fields=('physical-sciences', 'mathematics', 'earth-and-related-environmental-sciences'), kind='intergovernmental', country='', programmes=(
        Programme('ICTP Junior Associates', '/opportunity/junior-associates'),
        Programme('ICTP Regular Associates', '/opportunity/regular-associates'),
        Programme('ICTP Senior Associates', '/opportunity/senior-associates'),
        Programme('ICTP-Simons Associates', '/opportunity/ictp-simons-associates'),
        Programme('ICTP-Simons Sabbaticals', '/opportunity/ictp-simons-sabbaticals'),
        Programme('ICTP-IMU Ramanujan Prize', '/opportunity/call-nominations-ictp-imu-ramanujan-prize'),
        Programme('ICTP Training and Research in Italian Laboratories (TRIL)', '/opportunity/training-and-research-italian-laboratories-tril'),
    ), content='.region-content'),
    'twas': Source('The World Academy of Sciences (TWAS)', 'https://twas.org', fields=SCIENCE, kind='intergovernmental', country='', programmes=(
        Programme('TWAS Awards', '/opportunity/twas-awards'),
    ), listings=(
        # Other schemes are for LDC/lagging-country nationals, or bring foreigners to India.
        Listing('/opportunities/deadlines', 'main .views-field-title a[href*="/opportunity/"]', exclude=r'LDC|Visiting Expert|DBT|CSIR|SN Bose|Exile'),
    ), content='.region-content'),
    'oead': Source("OeAD – Austria's Agency for Education and Internationalisation", 'https://oead.at', context_limit=120_000, kind='national_govt', country='AT', programmes=(
        Programme('Ernst Mach Grant – worldwide', '/en/study-research-teaching/overview-grants-and-scholarships/ernst-mach-grant',
                  ('/en/study-research-teaching/overview-grants-and-scholarships/ernst-mach-grant/faq-ernst-mach-grant-worldwide',)),
    ), content='main'),
    'nawa': Source('Polish National Agency for Academic Exchange (NAWA)', 'https://nawa.gov.pl', kind='national_govt', country='PL', programmes=(
        Programme('Ulam NAWA Programme', '/en/scientists/the-ulam-programme',
                  ('/en/scientists/the-ulam-programme/announcement', '/en/scientists/the-ulam-programme/information-for-applicants')),
    ), content='main'),
    'weizmann': Source('Weizmann Institute of Science', 'https://www.weizmann.ac.il', fields=SCIENCE, kind='university', country='IL', programmes=(
        Programme('Weizmann Institute Postdoctoral Fellowship Program', '/wsos/admissions/about-program', ('/wsos/fellowship-aid/postdoctoral-fellows',)),
    ), content='.region-content'),
    'fyssen': Source('Fyssen Foundation', 'https://www.fondationfyssen.fr', fields=('psychology-and-cognitive-sciences', 'biological-sciences', 'basic-medicine', 'history-and-archaeology', 'philosophy-ethics-and-religion'), kind='private_foundation', country='FR', programmes=(
        Programme('Fyssen Foundation Post-doctoral Study Grants', '/en/our-actions/study-grants/'),
    ), content='.entry-content'),
    'parisias': Source('Paris Institute for Advanced Study (Paris IAS)', 'https://www.paris-iea.fr', fields=(H, S), kind='research_institute', country='FR', programmes=(
        Programme('Paris IAS Fellowship Programs', '/en/apply/fellowship-programs', ('/en/apply/selection-conditions-and-criteria',)),
    ), listings=(
        Listing('/en/apply/calls-for-applications', 'main a[href*="/calls-for-applications/"]', exclude=r'clos|fermé'),
    ), content='main'),
    'bifonds': Source('Boehringer Ingelheim Fonds (BIF)', 'https://www.bifonds.de', fields=('biological-sciences', 'basic-medicine'), kind='private_foundation', country='DE', programmes=(
        Programme('Boehringer Ingelheim Fonds PhD Fellowships', '/fellowships-grants/phd-fellowships.html',
                  ('/fellowships-grants/phd-fellowships/who-can-apply-phd-fellowships.html', '/fellowships-grants/phd-fellowships/how-to-apply-phd-fellowships.html')),
        Programme('Boehringer Ingelheim Fonds Travel Grants', '/fellowships-grants/travel-grants.html',
                  ('/fellowships-grants/travel-grants/who-can-apply-travel-grants.html',)),
    ), content='#content'),
    'hlf': Source('Heidelberg Laureate Forum Foundation (HLFF)', 'https://www.heidelberg-laureate-forum.org', fields=('mathematics', 'computer-and-information-sciences'), kind='private_foundation', country='DE', programmes=(
        Programme('Heidelberg Laureate Forum Young Researchers', '/young-researchers/', ('/young-researchers/faq/',)),
    ), content='main'),
    'mpiwg': Source('Max Planck Institute for the History of Science (MPIWG)', 'https://www.mpiwg-berlin.mpg.de', fields=('history-and-archaeology', 'philosophy-ethics-and-religion', 'sociology'), kind='research_institute', country='DE', programmes=(
        Programme('MPIWG Fellowship Program', '/news-events/career/fellowship-program', ('/news-events/career/application-start-page',)),
        Programme('MPIWG First Research Article Fellowship', '/research/projects/first-research-article-fellowship', ('/news-events/career/opportunities',)),
    ), content='article'),
    'frias': Source('Freiburg Institute for Advanced Studies (FRIAS)', 'https://uni-freiburg.de', kind='university', country='DE', listings=(
        Listing('/frias/funding/frias-fellowship-programmes/', 'main a[href*="/call-for-applications-"]:not([href*="africa"])', heading='h1'),
    ), adapter=FRIASAdapter, content='main'),
    'raeng': Source('Royal Academy of Engineering', 'https://raeng.org.uk', fields=(E,), kind='academy', country='GB', programmes=(
        Programme('Royal Academy of Engineering Frontiers Symposia and Seed Funding', '/programmes-and-prizes/programmes/international-programmes/frontiers/about-the-symposia/upcoming-symposia/',
                  ('/programmes-and-prizes/programmes/international-programmes/frontiers/funding/', '/programmes-and-prizes/programmes/international-programmes/frontiers/faq/')),
        Programme('Engineering X Transforming Systems through Partnership', 'https://engineeringx.raeng.org.uk/programmes/transforming-systems-through-partnership/grants-and-programmes/'),
    ), content='.content'),
    'nias': Source('Netherlands Institute for Advanced Study (NIAS-KNAW)', 'https://nias.knaw.nl', fields=(H, S), kind='research_institute', country='NL', programmes=(
        Programme('NIAS Fellowship', '/fellowships/nias-individual-fellowship/', ('/our-fellowships/apply-for-fellowship/',)),
        Programme('NIAS Gonda Fellowship', '/fellowships/gonda-fellowship/'),
    ), content='main'),
    'iiasleiden': Source('International Institute for Asian Studies (IIAS), Leiden', 'https://www.iias.asia', fields=(H, S), kind='research_institute', country='NL', programmes=(
        Programme('IIAS Asia in the World Fellowship', '/fellowships/asia-in-the-world'),
    ), content='main'),
    'kaw': Source('Knut and Alice Wallenberg Foundation', 'https://kaw.wallenberg.org', fields=('mathematics',), kind='private_foundation', country='SE', programmes=(
        Programme('Wallenberg Postdoctoral Scholarship Program in Mathematics for Researchers from Outside Sweden', '/en/postdoctoral-scholarship-program-mathematics-researchers-outside-sweden'),
    ), content='article'),
    'scas': Source('Swedish Collegium for Advanced Study (SCAS)', 'https://www.swedishcollegium.se', fields=(H, S), field_rules=((r'Health', ('health-sciences', S)),), context_limit=100_000, kind='research_institute', country='SE', programmes=(
        Programme('SCAS General Fellowship Programme', '/fellowships/general-fellowship-programme'),
        Programme('SCAS Barbro Klein Fellowship Programme', '/fellowships/barbro-klein-fellowship-programme'),
        Programme('SCAS Human Past Fellowship Programme', '/fellowships/human-past-fellowship-programme'),
        Programme('NNF-IAS Fellowship Programme on Health and Sustainability', '/fellowships/nnf-ias-fellowship-programme-on-health-and-sustainability'),
        Programme('SCAS Short-term Research Stays', '/fellowships/short-term-research-stays'),
    ), content='main'),
    'sges': Source('Swiss Government Excellence Scholarships (SERI/FCS)', 'https://www.sbfi.admin.ch', kind='national_govt', country='CH', programmes=(
        Programme('Swiss Government Excellence Scholarships – Research Scholarships', '/en/swiss-government-excellence-scholarships-at-a-glance',
                  ('/en/swiss-government-excellence-scholarships',)),
    ), content='main', attachment_exclude=r'Africa|Oceania|Europe_List|North_and_Central|Latin_America|A_Z_List|survey|befragung|User.Guide'),
    'fias': Source('French Institutes for Advanced Study (FIAS) Fellowship Programme', 'https://fias-fp.eu', fields=(S, H), kind='research_institute', country='FR', listings=(
        Listing('/fellowships', 'a[href*="/fellowships/call-applications"]', name='FIAS Fellowship Programme'),
    ), content='.page-content', attachment_hosts=('api.fias-fp.eu',)),
    'ieanantes': Source("Institut d'études avancées de Nantes", 'https://www.iea-nantes.fr', fields=(S, H), kind='research_institute', country='FR', adapter=NantesAdapter, listings=(
        Listing('/en/residences/calls-applications', 'main a[href*="/calls-applications/call"], main a[href*="/appels-candidature/call"]', exclude=r'FIAS'),
    ), content='main'),
    'mpil': Source('Max Planck Institute for Comparative Public Law and International Law (MPIL)', 'https://www.mpil.de', fields=('law',), kind='research_institute', country='DE', programmes=(
        Programme('MPIL Institute Grants for International Researchers', '/en/pub/research-interaction/visiting-scholars/institute-grants-for-internati.cfm'),
    ), content='.article'),
    'mpipriv': Source('Max Planck Institute for Comparative and International Private Law', 'https://www.mpipriv.de', fields=('law',), kind='research_institute', country='DE', programmes=(
        Programme('Max Planck Institute for Private Law Scholarships for International Researchers', '/institute-scholarship-program',
                  ('/1050505/das-sollten-bewerber-innen-wissen', '/1050659/faq')),
    ), content='article'),
    'iasceu': Source('Institute for Advanced Study, Central European University (IAS CEU)', 'https://ias.ceu.edu', fields=(S, H), kind='university', country='HU', programmes=(
        Programme('IAS CEU Residential Core Fellowships (Global Invisible University)', '/residential-core-fellowship', ('/terms-fellowships',)),
        Programme('IAS CEU Fellowship for Threatened Scholars', '/fellowship-threatened-scholars-0'),
        Programme('Budapest Open Society Fellowship', '/budapest-open-society-fellowship-modalities-resilience-and-resistance'),
    ), content='#content'),
    'iiashuji': Source('Israel Institute for Advanced Studies (IIAS), Hebrew University of Jerusalem', 'https://iias.huji.ac.il', kind='university', country='IL', programmes=(
        Programme('IIAS Individual Fellowships', '/open-call/fellowships', ('/IndividualFellowshipsApplication',)),
        Programme('IIAS Research Groups', '/open-call/research-groups'),
    ), content='#main-content'),
    'nhc': Source('National Humanities Center', 'https://nationalhumanitiescenter.org', fields=(H,), kind='research_institute', country='US', programmes=(
        Programme('National Humanities Center Residential Fellowships', '/residential-fellowships/', ('/residential-fellowships-faqs/',)),
    ), content='.entry-content'),
    'getty': Source('Getty', 'https://www.getty.edu', fields=('arts', 'history-and-archaeology'), kind='private_foundation', country='US', programmes=(
        Programme('Getty Scholars Program', '/projects/getty-scholars-program/', ('/funding/residential-grants/faqs/',)),
        Programme('Getty Scholars Program at the Villa', '/projects/villa-scholars-program/'),
        Programme('Getty Pre- and Postdoctoral Fellowships', '/projects/pre-and-postdoctoral-fellowships'),
        Programme('Getty Conservation Guest Scholars', '/projects/conservation-guest-scholars'),
        Programme('Getty Postdoctoral Fellowship in Conservation Science', '/projects/postdoctoral-fellowship-conservation-science/'),
        Programme('Library Research Grants at Getty', '/projects/library-research-grants/'),
    ), content='main'),
    'folger': Source('Folger Shakespeare Library', 'https://www.folger.edu', fields=('languages-and-literature', 'history-and-archaeology'), kind='research_institute', country='US', programmes=(
        Programme('Folger Long-term Fellowships', '/research/the-folger-institute/fellowships/apply-for-a-fellowship/long-term-fellowships/',
                  ('/research/the-folger-institute/fellowships/fellowships-faqs/',)),
        Programme('Folger Long-term Public Humanities Fellowships', '/research/the-folger-institute/fellowships/apply-for-a-fellowship/long-term-public-humanities-fellowships/'),
        Programme('Folger Short-term Fellowships', '/research/the-folger-institute/fellowships/apply-for-a-fellowship/short-term-fellowships/'),
    ), content='main'),
    'clarkart': Source('Clark Art Institute', 'https://www.clarkart.edu', fields=('arts', 'history-and-archaeology'), kind='research_institute', country='US', programmes=(
        Programme('Clark Fellowships', '/research-academic/fellowship-program/about-clark-fellowships',
                  ('/research-academic/fellowship-program/guidelines-for-clark-fellowship-application',)),
    ), content='main'),
    'bibsoc': Source('The Bibliographical Society', 'https://bibsoc.org.uk', fields=('history-and-archaeology', 'languages-and-literature'), kind='academy', country='GB', programmes=(
        Programme('Bibliographical Society Major Grants', '/fellowships/major-grants/', ('/fellowships/application-procedure/',)),
        Programme('Bibliographical Society Minor Grants', '/fellowships/minor-grants/', ('/fellowships/application-procedure/',)),
        Programme('Katharine F. Pantzer Jr Research Fellowship', '/fellowships/katharine-f-pantzer-jr-research-awards/'),
    ), content='#content'),
    'solitude': Source('Akademie Schloss Solitude', 'https://www.akademie-solitude.de', fields=('arts', H, S), kind='private_foundation', country='DE', programmes=(
        Programme('Solitude Fellowship', '/en/fellowship/solitude-fellowship/'),
    ), content='main'),
    'stias': Source('Stellenbosch Institute for Advanced Study (STIAS)', 'https://www.stias.ac.za', kind='university', country='ZA', programmes=(
        Programme('STIAS Individual and Team Fellowships', '/fellowships/apply/', ('/fellowships/faqs/',)),
    ), content='main'),
    'radcliffe': Source('Harvard Radcliffe Institute', 'https://radcliffe.secure-platform.com', kind='university', country='US', programmes=(
        Programme('Harvard Radcliffe Fellowship', '/site/page/frequently-asked-questions/fellowship-application-faq/eligibility',
                  ('/site/page/frequently-asked-questions/fellowship-application-faq/application-materials',
                   '/site/page/frequently-asked-questions/fellowship-application-faq/fellowship-program-details')),
    ), content='.content-right'),
    'casbs': Source('Center for Advanced Study in the Behavioral Sciences (CASBS), Stanford University', 'https://casbs.stanford.edu', fields=(S, H), kind='university', country='US', programmes=(
        Programme('CASBS Residential Fellowship', '/apply-casbs-fellowship',
                  ('/apply-casbs-fellowship/fellowship-application-guidelines-and-selection-process',
                   '/apply-casbs-fellowship/frequently-asked-questions-about-casbs-fellowships')),
    ), content='#page-content'),
    'wilsoncenter': Source('Wilson Center', 'https://www.wilsoncenter.org', fields=('political-science', 'history-and-archaeology', 'economics-and-business'), kind='national_govt', country='US', programmes=(
        Programme('Wilson Center Research Fellowship', '/fellowship-application-guidelines', ('/research-fellowship-competition-faqs',)),
    ), content='main'),
    'huntington': Source('The Huntington Library, Art Museum, and Botanical Gardens', 'https://www.huntington.org', fields=(H,), kind='research_institute', country='US', programmes=(
        Programme('Huntington Research Fellowships', '/research-and-fellowships/available-fellowships',
                  ('/research-and-fellowships/fellowship-faqs',)),
    ), content='main', rendered=True),
    'grahamfound': Source('Graham Foundation for Advanced Studies in the Fine Arts', 'https://grahamfoundation.org', fields=('arts', 'civil-engineering'), kind='private_foundation', country='US', programmes=(
        Programme('Graham Foundation Grants to Individuals', '/grant_programs/?mode=individual'),
    ), content='[id^="main_individual"]'),
    'barakat': Source('The Barakat Trust', 'https://barakat.org', fields=('arts', 'history-and-archaeology'), kind='private_foundation', country='GB', programmes=(
        Programme('Barakat Trust Grants', '/grants/'),
    ), content='.grants-category-cont, .grants-who-cont, .grants-how-cont'),
    'gulbenkian': Source('Calouste Gulbenkian Foundation', 'https://gulbenkian.pt', fields=(S, H), kind='private_foundation', country='PT', programmes=(
        Programme('Gulbenkian Short Term Grant for Armenian Studies', '/en/bolsas-lista/short-term-grant-for-armenian-studies/'),
        Programme('Calouste Gulbenkian Armenian Studies Scholarships', '/en/bolsas-lista/calouste-gulbenkian-armenian-studies-scholarship/'),
    ), content='main'),
    'smuts': Source('Smuts Memorial Fund, University of Cambridge', 'https://www.smuts.admin.cam.ac.uk', fields=(S, H), kind='university', country='GB', programmes=(
        Programme('Smuts Visiting Research Fellowship in Commonwealth Studies', '/visiting-research-fellowship',
                  ('/visiting-research-fellowship/visiting-research-fellowship-further-information',)),
    ), content='article'),
    'aclsbuddhist': Source('American Council of Learned Societies (ACLS) — Robert H. N. Ho Family Foundation Program in Buddhist Studies', 'https://www.acls.org', fields=('philosophy-ethics-and-religion',), kind='academy', country='US', programmes=(
        Programme('Robert H. N. Ho Family Foundation Dissertation Fellowships in Buddhist Studies', '/competitions/the-robert-h-n-ho-family-foundation-dissertation-fellowships-in-buddhist-studies/'),
        Programme('Robert H. N. Ho Family Foundation Early Career Research Fellowships in Buddhist Studies', '/competitions/robert-h-n-ho-early-career/'),
        Programme('Robert H. N. Ho Family Foundation Public Impact Grants in Buddhist Studies', '/competitions/the-robert-h-n-ho-family-foundation-public-impact-grants-in-buddhist-studies/'),
        Programme('Robert H. N. Ho Family Foundation New Professorships in Buddhist Studies', '/competitions/the-robert-h-n-ho-family-foundation-new-professorships-in-buddhist-studies/'),
    ), content='main', attachment_exclude=r'Sample.Application'),
    'aacr': Source('American Association for Cancer Research (AACR)', 'https://www.aacr.org', fields=('clinical-medicine', 'basic-medicine'), kind='academy', country='US', listings=(
        Listing('/professionals/research-funding/current-funding-opportunities/', '.award-item h3 a[href*="/grants/"]', heading='h1'),
    ), content='.content.container'),
    'mra': Source('Melanoma Research Alliance (MRA)', 'https://www.curemelanoma.org', fields=('clinical-medicine', 'basic-medicine'), context_limit=120_000, kind='private_foundation', country='US', programmes=(
        Programme('MRA Request for Proposals (Young Investigator, Pilot, Established Investigator and Team Science Awards)', '/research/request-for-proposals/mra-general-rfp'),
        Programme('MRA Next Steps Program', '/research/request-for-proposals/next-steps-program'),
    ), content='.left-width-70pct', attachment_hosts=('cdn.prod.website-files.com',)),
    'bbrf': Source('Brain & Behavior Research Foundation (BBRF)', 'https://bbrfoundation.org', fields=('clinical-medicine', 'basic-medicine', 'psychology-and-cognitive-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('BBRF Young Investigator Grants', '/grants-prizes/bbrf-young-investigator-grants', ('/grants-prizes/grant-faqs',)),
        Programme('BBRF Independent Investigator Grants', '/grants-prizes/narsad-independent-investigator-grants', ('/grants-prizes/grant-faqs',)),
        Programme('BBRF Distinguished Investigator Grants', '/grants-prizes/narsad-distinguished-investigator-grants', ('/grants-prizes/grant-faqs',)),
    ), attachment_exclude=r'Booklet|2017-narsad'),
    'schmidtfellows': Source('Schmidt Science Fellows', 'https://schmidtsciencefellows.org', fields=(N, E), kind='private_foundation', country='US', programmes=(
        Programme('Schmidt Science Fellows Postdoctoral Fellowship', '/selection/who-can-apply/',
                  ('/selection/how-to-apply/', '/nominating-partner-list/')),
    )),
    'schmidtocean': Source('Schmidt Ocean Institute', 'https://schmidtocean.org', fields=('earth-and-related-environmental-sciences', 'biological-sciences'), field_rules=((r'Artist', ('arts',)),), kind='private_foundation', country='US', programmes=(
        Programme('R/V Falkor (too) Expedition Ship Time (Expressions of Interest)', '/apply/'),
        Programme('R/V Falkor (too) Research on Transits', '/apply/research-on-transits/'),
        Programme('Schmidt Ocean Institute Artist-at-Sea Program', '/apply/artist-residency-program/'),
    ), attachment_exclude=r'SciArt'),
    'sff': Source('Survival and Flourishing Fund (SFF)', 'https://survivalandflourishing.fund', kind='private_foundation', country='US', listings=(
        Listing('/apply', 'a[href$="/application"], a[href="/rolling-application"]',
                include=r'Round', exclude=r'closed', name='SFF S-Process Grant Round'),
    ), programmes=(
        Programme('SFF Speculation Grants', '/speculation-grants', ('/faq',)),
    ), content='body'),
    'foresight': Source('Foresight Institute', 'https://foresight.org', fields=('computer-and-information-sciences', 'nanotechnology', 'biological-sciences', 'medical-biotechnology'), kind='private_foundation', country='US', listings=(
        Listing('/engage/grants/', 'div.block-tile[data-type="grant"]', 'a[href*="/grants/"]', '[data-element="title"]'),
    ), programmes=(
        Programme('Foresight Fellowship', '/engage/fellowship/'),
    )),
    'mindlife': Source('Mind & Life Institute', 'https://www.mindandlife.org', fields=('psychology-and-cognitive-sciences', 'philosophy-ethics-and-religion', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('Mind & Life Research Grants (Varela, Hanser, BESS and Dill awards)', '/grants/research-grants-rfp/', ('/grants/grant-policies-faq/',)),
    )),
    'wellcomeleap': Source('Wellcome Leap', 'https://wellcomeleap.org', fields=(M, 'biological-sciences'), kind='private_foundation', country='US', listings=(
        Listing('/', '#menu-navigation-menu a[href*="/program"]', heading='h1'),
    ), content='#content'),
    'breakthroughprize': Source('Breakthrough Prize Foundation', 'https://breakthroughprize.org', fields=('physical-sciences', 'biological-sciences', 'basic-medicine', 'mathematics'),
            field_rules=((r'Physics', ('physical-sciences',)), (r'Life Sciences', ('biological-sciences', 'basic-medicine')), (r'Mathematics', ('mathematics',))), kind='private_foundation', country='US', programmes=(
        Programme('Breakthrough Prize in Fundamental Physics (incl. New Horizons and Vera Rubin New Frontiers Prizes)', '/Rules/1'),
        Programme('Breakthrough Prize in Life Sciences', '/Rules/2'),
        Programme('Breakthrough Prize in Mathematics (incl. New Horizons and Maryam Mirzakhani New Frontiers Prizes)', '/Rules/3'),
    ), content='#main'),
    'peoips': Source('P.E.O. International', 'https://www.peointernational.org', kind='private_foundation', country='US', programmes=(
        Programme('P.E.O. International Peace Scholarship (IPS)', '/educational-support/international-peace-scholarship-fund/',
                  ('/educational-support/international-peace-scholarship-fund/eligibility-and-application-process/',)),
    ), attachment_hosts=('storage.googleapis.com',), attachment_exclude=r'Named-Scholarship'),
    'trudeau': Source('Pierre Elliott Trudeau Foundation', 'https://www.trudeaufoundation.ca', fields=(S, H), kind='private_foundation', country='CA', programmes=(
        Programme('Pierre Elliott Trudeau Foundation PhD Scholarship', '/become-a-scholar/', ('/scholarship/',)),
    ), content='.content_inner'),
    'lupusresearch': Source('Lupus Research Alliance (LRA)', 'https://www.lupusresearch.org', fields=('clinical-medicine', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('Lupus Insight Prize', '/for-researchers/funding-opportunities/insight-prize/'),
    ), attachment_exclude=r'Press Release|Reviewers'),
    'ctf': Source("Children's Tumor Foundation (CTF)", 'https://www.ctf.org', fields=('clinical-medicine', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('CTF Young Investigator Award', '/funding-opportunities/', key='yia'),
        Programme('CTF Drug Discovery Initiative', '/funding-opportunities/', key='ddi'),
        Programme('CTF Clinical Research Award', '/funding-opportunities/', key='cra'),
    ), content='.container-wrap', attachment_exclude=r'Awardees|No-Cost-Extension|IP-policy'),
    'pcf': Source('Prostate Cancer Foundation (PCF)', 'https://www.pcf.org', fields=('clinical-medicine', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('PCF Young Investigator Awards', '/our-impact/the-work-we-fund/young-investigator-awards/', ('/our-impact/science-rfas-rfps/',)),
        Programme('PCF Challenge Awards', '/our-impact/the-work-we-fund/challenge-awards/', ('/our-impact/science-rfas-rfps/',)),
        Programme('PCF TACTICAL Awards', '/our-impact/the-work-we-fund/tactical-awards/', ('/our-impact/science-rfas-rfps/',)),
    )),
    'cureepilepsy': Source('CURE Epilepsy', 'https://www.cureepilepsy.org', context_limit=100_000, fields=('clinical-medicine', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('CURE Epilepsy Taking Flight Award', '/for-researchers/grants-program/', key='takingflight'),
        Programme('CURE Epilepsy Catalyst Award', '/for-researchers/grants-program/', key='catalyst'),
    ), content='section.p10-block', attachment_exclude=r'Sample'),
    'sigmaxi': Source('Sigma Xi, The Scientific Research Honor Society', 'https://www.sigmaxi.org', fields=SCIENCE, kind='academy', country='US', programmes=(
        Programme('Sigma Xi Grants in Aid of Research (GIAR)', '/programs/grants-in-aid-of-research',
                  ('/programs/grants-in-aid-of-research/apply', 'https://sigmaxi.secure-platform.com/a/page/guidelines')),
    ), content='main'),
    'aps': Source('American Physical Society (APS)', 'https://www.aps.org', fields=('physical-sciences',), kind='academy', country='US', programmes=(
        Programme('APS International Research Travel Award Program (IRTAP)', '/funding-recognition/grant/international-research-travel-award'),
    ), content='main'),
    'egu': Source('European Geosciences Union (EGU)', 'https://www.egu.eu', fields=('earth-and-related-environmental-sciences',), kind='academy', country='DE', programmes=(
        # The General Assembly site is renamed each year (egu27 -> egu28).
        Programme('EGU Roland Schlich Travel Support', 'https://www.egu27.eu/attendance/financial_support_and_waivers.html'),
        Programme('EGU Public Engagement Grants', '/outreach/peg/'),
    ), content='main'),
    'geolsoc': Source('Geological Society of London', 'https://www.geolsoc.org.uk', fields=('earth-and-related-environmental-sciences',), kind='academy', country='GB', programmes=(
        Programme('Geological Society Research Grants', '/careers-and-training/funding-opportunities/research-grants/'),
    ), content='main', attachment_exclude=r'report_temp|applicationform|supportingstatement'),
    'linnean': Source('Linnean Society of London', 'https://www.linnean.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='academy', country='GB', programmes=(
        Programme('Percy Sladen Memorial Fund Grants', '/the-society/medals-awards-prizes-grants/percy-sladen-memorial-fund-grants'),
        Programme('LinnéSys: Systematics Research Fund', '/the-society/medals-awards-prizes-grants/linnesys-fund'),
        Programme('Linnean Society Appleyard Fund', '/the-society/medals-awards-prizes-grants/the-appleyard-fund'),
        Programme('Dennis Stanfield Memorial Fund', '/the-society/medals-awards-prizes-grants/the-dennis-stanfield-memorial-fund'),
    ), content='.main-content', attachment_hosts=('ca1-tls.edcdn.com',)),
    'bou': Source("British Ornithologists' Union (BOU)", 'https://bou.org.uk', fields=('biological-sciences',), kind='academy', country='GB', programmes=(
        Programme('BOU Small Research Grants', '/funding/small-research-grants/'),
        Programme('BOU Career Development Bursaries', '/funding/career-development-bursary/'),
        Programme('BOU Member Conference Attendance Grants', '/funding/member-conference-attendance-grants/'),
    ), content='.post-content', attachment_exclude=r'\.docx'),
    'batcon': Source('Bat Conservation International (BCI)', 'https://www.batcon.org', fields=('biological-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('BCI Student Research Scholars', '/our-work/research-and-scalable-solutions/student-scholars/'),
    ), content='main'),
    'kncf': Source('Keidanren Nature Conservation Fund (KNCF)', 'https://www.keidanren.net', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', country='JP', programmes=(
        Programme('KNCF Grant Program', '/kncf/en/fund/program/'),
    ), content='#page > section', attachment_exclude=r'/word/|Anti-Social|Written_pledge|Documents_List'),
    'appliedmicro': Source('Applied Microbiology International (AMI)', 'https://appliedmicrobiology.org', fields=('biological-sciences', 'industrial-biotechnology', 'environmental-biotechnology'), kind='academy', country='GB', programmes=(
        Programme('AMI New Professional Research Grant', '/funding/new-professional-research-grant.html'),
        Programme('AMI Sustainable Microbiology Novel Research Grant', '/funding/sustainable-microbiology-novel-research-grant.html'),
        Programme('AMI Scientific Event Travel Grant', '/funding/scientific-event-travel-grant.html'),
        Programme('AMI Professional Development Support Grant', '/funding/professional-development-support-grant.html'),
        Programme('AMI Summer Studentship Grant', '/funding/summer-studentship-grant.html'),
        Programme('AMI Community Outreach Grant', '/funding/community-outreach-grant.html'),
    ), content='.main-content'),
    'royensoc': Source('Royal Entomological Society (RES)', 'https://www.royensoc.co.uk', fields=('biological-sciences', 'agriculture-forestry-and-fisheries'), kind='academy', country='GB', programmes=(
        Programme('RES Small Project Grants', '/small-project-grants/'),
        Programme('RES Goodman Fund', '/membership-and-community/awards-and-grants/res-goodman-award/'),
        Programme('RES Conference Participation Grants', '/conference-participation-grants/'),
        Programme('RES Early Career Entomologist Award', '/membership-and-community/awards-and-grants/res-award-for-early-career-entomologist/'),
    ), content='main'),
    'seb': Source('Society for Experimental Biology (SEB)', 'https://www.sebiology.org', fields=('biological-sciences',), kind='academy', country='GB', listings=(
        Listing('/grants/apply-for-funding.html', 'h4.article-title a[href*="/submissions-grant/"]',
                exclude=r'Hardship|Company of Biologists|Diversity|Sponsorship'),  # Members-only pages (HTTP 401).
    ), content='.main-content'),
    'rai': Source('Royal Anthropological Institute (RAI)', 'https://therai.org.uk', fields=('sociology', 'history-and-archaeology', 'biological-sciences'), kind='academy', country='GB', programmes=(
        Programme('RAI Emslie Horniman Anthropological Scholarship Fund', '/awards/research-grants/emslie-horniman-anthropological-scholarship-fund/'),
        Programme('Radcliffe-Brown and Firth Trust Funds for Social Anthropological Research', '/awards/research-grants/radcliffe-brown-and-firth-trust-funds-for-social-anthropological-research/'),
        Programme('RAI Biological Anthropology Small Grant Scheme', '/awards/research-grants/rai-biological-anthropology-small-grant-scheme/'),
        Programme('RAI Fellowship in Urgent Anthropology', '/awards/fellowships/urgent-anthropology-fellowship/'),
    ), content='.elementor-widget-theme-post-content'),
    'psgb': Source('Primate Society of Great Britain (PSGB)', 'https://www.psgb.org', fields=('biological-sciences',), kind='academy', country='GB', programmes=(
        Programme('PSGB Conservation Grants', '/pages/37-conservation-grants', ('/pages/grants',)),
        Programme('PSGB Research Grants', '/pages/38-research-grants', ('/pages/grants',)),
        Programme('PSGB Captive Care Grants', '/pages/39-captive-care-grants', ('/pages/grants',)),
    ), content='#main'),
    'tcf': Source('Turtle Conservation Fund (TCF)', 'https://turtleconservationfund.org', fields=('biological-sciences',), kind='private_foundation', country='', programmes=(
        Programme('Turtle Conservation Fund Grants', '/grants/', ('/grant-application-guidelines/',)),
    ), content='#content'),
    'optica': Source('Optica Foundation', 'https://www.optica.org', fields=('physical-sciences', 'electrical-electronic-and-information-engineering'), kind='private_foundation', country='US', programmes=(
        Programme('Optica Foundation Bernard J. Couillaud Prize', '/foundation/opportunities/competitions_prizes/the_bernard_j_couillaud_prize/'),
        Programme('Optica Foundation Gapontsev Prize', '/foundation/opportunities/competitions_prizes/gapontsevprize/'),
        Programme('Optica Foundation Theodor W. Hänsch Prize', '/foundation/opportunities/competitions_prizes/theodor_hansch_prize/'),
        Programme('Optica Foundation Ivan P. Kaminow Outstanding Early Career Professional Prize', '/foundation/opportunities/competitions_prizes/ivan_p_kaminow_outstanding_early_career_profession/'),
        Programme('Milton and Rosalind Chang Pivoting Fellowship', '/foundation/opportunities/fellowships/milton_and_rosalind_chang_pivoting_fellowship/'),
        Programme('Optica Women Scholars', '/foundation/opportunities/scholarships/optica_women_scholars/'),
        Programme('CLEO Incubic Milton Chang Travel Grant', '/foundation/opportunities/scholarships/incubic_milton_travel_grant_cleo/'),
        Programme('FiO + LS Incubic Milton Chang Travel Grant', '/foundation/opportunities/scholarships/incubic_milton_travel_grant_fio/'),
        Programme('Jean Bennett Memorial Student Travel Grant', '/foundation/opportunities/scholarships/jean_bennett_memorial_student_travel_grant/'),
        Programme('Robert S. Hilbert Memorial Student Travel Grant', '/foundation/opportunities/scholarships/robert_s_hilbert_memorial_student_travel_grant/'),
        Programme('Boris P. Stoicheff Memorial Scholarship', '/foundation/opportunities/scholarships/boris_p_stoicheff_memorial_scholarship/'),
    ), content='main'),
    'sharkcf': Source('Shark Conservation Fund (SCF)', 'https://www.sharkconservationfund.org', fields=('biological-sciences',), kind='private_foundation', country='', programmes=(
        Programme('Shark Conservation Fund Small Grants', '/small-grants/', ('/small-grantee-guidance/',)),
    ), content='main', rendered=True),
    'isneurochem': Source('International Society for Neurochemistry (ISN)', 'https://www.neurochemistry.org', fields=('basic-medicine', 'biological-sciences'), kind='academy', country='', programmes=(
        Programme('ISN Career Support Grants', '/grants-awards/career-support-grant'),
        Programme('ISN Laboratory Exchange Grant', '/grants-awards/laboratory-exchange-grant'),
        Programme('ISN Conference Support Grants', '/grants-awards/conference-support-grants'),
        Programme('ISN Schools Support Grant', '/grants-awards/schools-support-grant'),
    ), content='section.section'),
    'isscr': Source('International Society for Stem Cell Research (ISSCR)', 'https://www.isscr.org', fields=('biological-sciences', 'medical-biotechnology'), kind='academy', country='US', programmes=(
        # Award terms live on the yearly annual-meeting site.
        Programme('ISSCR Annual Meeting Travel Awards', '/travel-awards', ('https://www.isscr2027.org/awards',)),
    )),
    'uicc': Source('Union for International Cancer Control (UICC)', 'https://www.uicc.org', fields=('clinical-medicine', 'health-sciences'), kind='academy', country='CH', programmes=(
        Programme('UICC Technical Fellowships', '/what-we-do/member-benefits/learning-and-development/fellowships/technical-fellowships'),
        Programme('UICC Virtual Fellowships', '/what-we-do/member-benefits/learning-and-development/fellowships/virtual-fellowships'),
        Programme('Yamagiwa-Yoshida Memorial International Cancer Study Grants', '/what-we-do/member-benefits/learning-and-development/fellowships/yamagiwa-yoshida-memorial'),
    ), content='main', attachment_exclude=r'awardee|List%20of|overview|2018|virtuels|virtuales|formulairo'),
    'eacr': Source('European Association for Cancer Research (EACR)', 'https://www.eacr.org', fields=('basic-medicine', 'clinical-medicine'), kind='academy', country='GB', programmes=(
        Programme('EACR Travel Fellowships', '/travel-fellowships'),
        Programme('EACR Conference Travel Grants', '/travel-grant'),
        Programme('EACR-Worldwide Cancer Research Collaboration Fellowships', '/collaboration-fellowships'),
    ), content='.content-padding, .content-padding-col2'),
    'biochemsoc': Source('Biochemical Society', 'https://www.biochemistry.org', fields=('biological-sciences', 'chemical-sciences'), kind='academy', country='GB', programmes=(
        Programme('Biochemical Society General Travel Grants', '/grants-and-awards/grants-and-bursaries/general-travel-grants/'),
        Programme('Biochemical Society Lab Visit Grants', '/grants-and-awards/grants-and-bursaries/lab-visit-grants/'),
        Programme('Biochemical Society Online Attendance Grants', '/grants-and-awards/grants-and-bursaries/online-attendance-grants/'),
        Programme('Biochemical Society Events Sponsorship Grants', '/grants-and-awards/grants-and-bursaries/events-sponsorship/'),
    )),
    'zsledge': Source('Zoological Society of London (ZSL) – EDGE of Existence', 'https://www.edgeofexistence.org', fields=('biological-sciences',), kind='academy', country='GB', listings=(
        Listing('/', 'a[href*="-edge-fellowship/"]', include=r'EDGE Fellowship'),
    )),
    'isbe': Source('International Society for Behavioral Ecology (ISBE)', 'https://www.behavecol.com', fields=('biological-sciences',), kind='academy', country='', programmes=(
        Programme('ISBE Congress Travel Awards', '/travel-awards'),
    )),
    'animalbehaviorsoc': Source('Animal Behavior Society (ABS)', 'https://www.animalbehaviorsociety.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('ABS Developing Nations Research Grants', '/web/awards-developing.php'),
    ), content='.blog-body'),
    'primatesociety': Source('International Primatological Society (IPS)', 'https://internationalprimatologicalsociety.org', fields=('biological-sciences',), kind='academy', country='', programmes=(
        Programme('IPS Research Grants', '/awards/research/'),
        Programme('IPS Conservation Grants', '/awards/conservation/'),
        Programme('IPS Captive Care Grants', '/awards/captive-care-grants/'),
        Programme('IPS Lawrence Jacobsen Education Development Grant', '/awards/jacobsen-grant/'),
    ), attachment_exclude=r'uploads/2021/|Template-for|Frequemment|Preguntas|Perguntas'),
    'marinemammal': Source('Society for Marine Mammalogy (SMM)', 'https://marinemammalscience.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('Eric A. Ramos Small Grants-in-Aid of Research (SGIAR)', '/awards-funding/awards-and-scholarships/grants-in-aid-of-research-information/',
                  ('/awards-funding/low-income-countries-regions/',)),
        Programme('SMM Conservation Grants', '/awards-funding/smm-conservation-fund/call-for-smm-conservation-grant-proposals/'),
        Programme('Louis M. Herman Research Scholarship', '/awards-funding/awards-and-scholarships/louis-m-herman-research-scholarship/'),
    )),
    'rufford': Source('Rufford Foundation', 'https://apply.ruffordsmallgrants.org', fields=('biological-sciences',), kind='private_foundation', country='GB', programmes=(
        Programme('Rufford Small Grants for Nature Conservation', '/help/criteria', ('/help/eligibility',)),
    ), content='section.main'),
    'whitley': Source('Whitley Fund for Nature (WFN)', 'https://whitleyaward.org', fields=('biological-sciences',), kind='private_foundation', country='GB', programmes=(
        Programme('Whitley Awards', '/apply-for-conservation-funding/apply-for-a-whitley-award/', ('/apply-for-conservation-funding/eligibility/',)),
    ), content='.sf-content'),
    'orientalbirdclub': Source('Oriental Bird Club (OBC)', 'https://www.orientalbirdclub.org', fields=('biological-sciences',), kind='academy', country='GB', programmes=(
        Programme('OBC Conservation Fund Small Grants', '/applications'),
    )),
    'futurefornature': Source('Future For Nature Foundation', 'https://futurefornature.org', fields=('biological-sciences',), kind='private_foundation', country='NL', programmes=(
        Programme('Future For Nature Award', '/future-for-nature/apply-for-future-for-nature/',
                  ('/future-for-nature/apply-for-future-for-nature/application-criteria/',)),
    )),
    'saveourseas': Source('Save Our Seas Foundation (SOSF)', 'https://saveourseas.com', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', country='CH', programmes=(
        Programme('SOSF Small Grants', '/grants/funding-applications/small-grants/', ('/grants/funding-guidelines/',)),
        Programme('SOSF Keystone Grants', '/grants/funding-applications/keystone-grants/', ('/grants/funding-guidelines/',)),
    ), content='.the-content'),
    'hawkwatch': Source('HawkWatch International', 'https://hawkwatch.org', fields=('biological-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('Global Raptor Research and Conservation Grant', '/investing-in-others/grrcg/'),
    ), content='main'),
    'fsbi': Source('Fisheries Society of the British Isles (FSBI)', 'https://fsbi.org.uk', fields=('biological-sciences', 'agriculture-forestry-and-fisheries'), kind='academy', country='GB', programmes=(
        Programme('FSBI Small Research Grants', '/small-research-grants/'),
    ), content='#tve_editor', attachment_exclude=r'report|Summary'),
    'bearbiology': Source('International Association for Bear Research and Management (IBA)', 'https://www.bearbiology.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('IBA Research and Conservation Grants', '/grants/research-and-conservation-grants/'),
    ), content='[data-elementor-type="wp-page"]'),
    'asp': Source('American Society of Primatologists (ASP)', 'https://asp.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('ASP Small Research Grant', '/grants-and-awards/research-grants/'),
        Programme('ASP Conservation Small Grant', '/grants-and-awards/conservation-grants/'),
        Programme('ASP Melinda Novak Primate Welfare Grant', '/grants-and-awards/novak-primate-welfare-grant/'),
    ), content='main', attachment_exclude=r'bulletin'),
    'neaq': Source('New England Aquarium', 'https://www.neaq.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('Marine Conservation Action Fund (MCAF)', '/conservation-and-research/marine-conservation-action-fund/'),
    ), content='main'),
    'peregrinefund': Source('The Peregrine Fund', 'https://peregrinefund.org', fields=('biological-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('William A. Burnham Memorial Fund', '/burnham-fund'),
    ), content='#content'),
    'waterbirds': Source('The Waterbird Society', 'https://waterbirds.org', fields=('biological-sciences',), kind='academy', country='US', programmes=(
        Programme('Waterbird Society Research Award', '/research-grants/waterbird-society-research-grant-winners/'),
        Programme('Nisbet Research Award', '/research-grants/nisbet-research-award/'),
        Programme('Kushlan Research Award', '/research-grants/kushlan-research-award/'),
    ), content='.post-content'),
    'panthera': Source('Panthera', 'https://panthera.org', fields=('biological-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('Small Cat Action Fund', '/small-cat-action-fund'),
    ), content='.node__content'),
    'ramsar': Source('Convention on Wetlands (Ramsar) Secretariat', 'https://www.ramsar.org', fields=('earth-and-related-environmental-sciences', 'biological-sciences'), kind='intergovernmental', country='CH', programmes=(
        Programme('Action for Wetlands Fund', '/our-work/resource-mobilization-grants/grant-programmes/action-wetlands-fund'),
    ), content='main'),
    'ief': Source('International Elephant Foundation (IEF)', 'https://elephantconservation.org', fields=('biological-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('IEF Elephant Conservation and Research Funding Support', '/initiatives/grant-programs/'),
    ), content='.post-content'),
    'ptes': Source("People's Trust for Endangered Species (PTES)", 'https://ptes.org', fields=('biological-sciences',), kind='private_foundation', country='GB', programmes=(
        Programme('PTES Worldwide Conservation Insight Grants', '/grants/apply-grant/worldwide-grant-criteria/'),
    ), content='.main-page-content', attachment_exclude=r'REPORT|Feedback'),
    'sfn': Source('Society for Neuroscience (SfN)', 'https://www.sfn.org', fields=('basic-medicine', 'biological-sciences'), kind='academy', country='US', programmes=(
        Programme('SfN Trainee Professional Development Award', '/meetings/meeting-awards/trainee-professional-development-award'),
        Programme('IBRO Member Awards to SfN Annual Meeting', '/meetings/meeting-awards/ibro-member-awards-to-sfn-annual-meeting'),
        Programme('Peter and Patricia Gruber International Research Award', '/careers/awards/early-career/peter-and-patricia-gruber-international-research-award'),
    ), content='.page-content'),
    'esmo': Source('European Society for Medical Oncology (ESMO)', 'https://www.esmo.org', fields=('clinical-medicine',), kind='academy', country='CH', rendered=True,
        browser_ready=((r'/esmo-fellowship-programme/', '.esmo-main-content-container p'),), programmes=(
        # The overview removes links from closed cards; the official sitemap retains these programme pages.
        Programme('ESMO Clinical Unit Visits', '/career-development/oncology-fellowships/esmo-fellowship-programme/clinical-unit-visits',
                  ('https://apply.internationalcancerfoundation.org/fellowship/cuv-2027-2028/',)),
        Programme('ESMO Artificial Intelligence Fellowship', '/career-development/oncology-fellowships/esmo-fellowship-programme/esmo-artificial-intelligence-ai-fellowship'),
        Programme('ESMO Digital and Computational Pathology Fellowship', '/career-development/oncology-fellowships/esmo-fellowship-programme/esmo-digital-and-computational-pathology-fellowship'),
        Programme('ESMO Leadership and Career Development Award', '/career-development/oncology-fellowships/esmo-fellowship-programme/esmo-leadership-and-career-development-award'),
        Programme('ESMO José Baselga Fellowship for Clinician-Scientists', '/career-development/oncology-fellowships/esmo-fellowship-programme/jose-baselga-fellowship-for-clinician-scientists'),
        Programme('ESMO Palliative Care Fellowship', '/career-development/oncology-fellowships/esmo-fellowship-programme/palliative-care'),
        Programme('ESMO Translational Unit Visits', '/career-development/oncology-fellowships/esmo-fellowship-programme/translational-unit-visits'),
    ), content='.esmo-main-content-container', attachment_hosts=('dam.esmo.org',), attachment_include=r'application.instructions'),
    'microbiologysoc': Source('Microbiology Society', 'https://microbiologysociety.org', fields=('biological-sciences', 'basic-medicine'), kind='academy', country='GB', programmes=(
        Programme('Microbiology Society Research Visit Grant', '/grants-prizes/all-grants/research-visit-grant.html'),
        Programme('Microbiology Society External Event Grant', '/grants-prizes/all-grants/external-event-grant.html'),
        Programme('Microbiology Society Events Grant', '/grants-prizes/all-grants/society-events-grant.html'),
        Programme('Microbiology Society Outreach and Engagement Grant', '/grants-prizes/all-grants/outreach-and-engagement-grant.html'),
        Programme('Microbiology Society-Supported Conference Grants', '/grants-prizes/all-grants/society-supported-conference-grants.html'),
    ), content='#contents'),
    'sigchi': Source('ACM SIGCHI', 'https://sigchi.org', fields=('computer-and-information-sciences',), kind='academy', country='US', programmes=(
        Programme('SIGCHI Gary Marsden Travel Awards', '/resources/gary-marsden-travel-awards/'),
        Programme('SIGCHI Development Fund', '/resources/sigchi-development-fund/'),
    )),
    'fwf': Source('Austrian Science Fund (FWF)', 'https://www.fwf.ac.at', context_limit=120_000, kind='national_govt', country='AT', programmes=(
        Programme('FWF ESPRIT Programme', '/en/funding/portfolio/careers/esprit'),
    ), content='main', attachment_exclude=r'phasing_out|career_break|scientific_disciplines|pr_summaries|project_number_limit|unterstuetzungserklaerung|mentoringhandbuch|dmp_guidelines|fwf_regulations|pi_publication'),
    'ihes': Source('Institut des Hautes Études Scientifiques (IHES)', 'https://www.ihes.fr', fields=('mathematics', 'physical-sciences'), kind='research_institute', country='FR', programmes=(
        Programme('IHES Invited Researchers Programme', '/en/applications/invited-researchers-2/', ('/en/applications/',)),
        Programme('IHES Postdoctoral Positions', '/en/applications/post-docs/', ('/en/applications/',)),
    ), content='article.Article'),
    'fmsh': Source('Fondation Maison des Sciences de l’Homme (FMSH)', 'https://www.fmsh.fr', fields=(S, H), kind='private_foundation', country='FR', programmes=(
        Programme('FMSH DEA Programme (Associate Research Directors)', '/en/programmes/dea-programme-associate-research-directors'),
    ), listings=(
        Listing('/en/programmes/atlas-programme', 'article.node--view-mode--search-item', 'a.full-link', '.subtitle',
                include=r'from Southern countries', name='FMSH Atlas Postdoctoral Fellowship: Southern Countries to France'),
    ), content='article.node'),
    'bbva': Source('BBVA Foundation', 'https://www.frontiersofknowledgeawards-fbbva.es', kind='private_foundation', country='ES', programmes=(
        Programme('BBVA Foundation Frontiers of Knowledge Awards', '/conditions/'),
    ), content='.main-content', attachment_hosts=('www.premiosfronterasdelconocimiento.es',)),
    'thyssen': Source('Fritz Thyssen Stiftung', 'https://www.fritz-thyssen-stiftung.de', fields=(H, S, M, 'biological-sciences'), kind='private_foundation', country='DE', programmes=(
        Programme('Fritz Thyssen Foundation Project Grants', '/en/funding/types-of-support/support-of-projects/', ('/en/funding/types-of-support/general-information/',)),
        Programme('Fritz Thyssen Foundation Conference Grants', '/en/funding/types-of-support/conferences/', ('/en/funding/types-of-support/general-information/',)),
    ), content='main', attachment_exclude=r'Statement|Auslandszuschlaege|Employer'),
    'dfg': Source('German Research Foundation (DFG)', 'https://www.dfg.de', kind='national_govt', country='DE', programmes=(
        Programme('DFG Cooperation with Developing Countries', '/en/research-funding/funding-opportunities/programmes/international-cooperation/developing-countries'),
        Programme('DFG Initiation of International Collaboration', '/en/research-funding/funding-opportunities/programmes/international-cooperation/initiation-international-collaboration'),
    ), listings=(
        Listing('/en/news/news-topics/announcements-proposals/international-context', 'main a[href*="/announcements-proposals/20"]', include=r'India|Indo-'),
    ), content='main'),
    'mpim': Source('Max Planck Institute for Mathematics (MPIM)', 'https://www.mpim-bonn.mpg.de', fields=('mathematics',), kind='research_institute', country='DE', programmes=(
        Programme('MPIM Guest Program and Postdoctoral Positions', '/node/76/index.html', ('/application/index.html',)),
    ), content='.node .content'),
    'lms': Source('London Mathematical Society (LMS)', 'https://www.lms.ac.uk', fields=('mathematics',), kind='academy', country='GB', programmes=(
        Programme('LMS Collaborations with Developing Countries (Scheme 5)', '/grants/collaborations'),
    ), content='.region-content article'),
    'ukri': Source('UK Research and Innovation (UKRI)', 'https://www.ukri.org', kind='national_govt', country='GB', listings=(
        Listing('/opportunity/?keywords=india', 'a.ukri-funding-opp__link', include=r'\bIndia|Indo-|South Asia',
                next_page='a.next.page-numbers', pages=3),
    ), empty_message='No open UKRI opportunity is specific to India.'),
    'newtoninst': Source('Isaac Newton Institute for Mathematical Sciences (INI)', 'https://www.newton.ac.uk', fields=('mathematics',), kind='research_institute', country='GB', programmes=(
        Programme('INI Ramanujan Fellowships', '/information/fellowships/simons-ramanujan-fellowships/'),
        Programme('INI Support for Participants from Low and Middle Income Countries', '/information/support-services/participants-working-in-lmic/'),
    ), content='.content-article'),
    'nwo': Source('Dutch Research Council (NWO)', 'https://www.nwo.nl', kind='national_govt', country='NL', listings=(
        Listing('/en/researchprogrammes/international-programmes/global-programmes/india', 'a[href^="/en/calls"], a[href^="https://www.nwo.nl/en/calls/"]', exclude=r'^all calls$'),
    ), empty_message='The NWO India programme page lists no current calls.'),
    'swedishvr': Source('Swedish Research Council (VR)', 'https://www.vr.se', kind='national_govt', country='SE', rendered=True, listings=(
        Listing('/english/applying-for-funding/calls-and-decisions.html', 'main a[href*="/applying-for-funding/calls/"]', include=r'outside Europe|international visiting|Tage Erlander|India'),
    ), empty_message='No open VR call for recruiting researchers from abroad.', content='main'),
    'jacobs': Source('Jacobs Foundation', 'https://jacobsfoundation.org', fields=('education', 'psychology-and-cognitive-sciences', 'basic-medicine'), kind='private_foundation', country='CH', listings=(
        Listing('/news/', 'main a[href]', include=r'Jacobs CIFAR Research Fellowship', name='Jacobs CIFAR Research Fellowship'),
    ), empty_message='No current Jacobs CIFAR Research Fellowship call announcement.', content='.conetnt_section'),
    'eso': Source('European Southern Observatory (ESO)', 'https://www.eso.org', fields=('physical-sciences',), kind='intergovernmental', country='', programmes=(
        Programme('ESO Fellowship Programme', '/sci/activities/fellowships-and-studentships/FeSt-overview/fellowship_programme.html',
                  ('/sci/activities/fellowships-and-studentships/FeSt-overview/fellowship_programme/application_guidelines.html',)),
        Programme('ESO Studentship Programme', '/sci/activities/fellowships-and-studentships/FeSt-overview/ESOstudentship.html'),
    ), content='#col3_content'),
    'rcn': Source('Research Council of Norway (RCN)', 'https://www.forskningsradet.no', kind='national_govt', country='NO', listings=(
        Listing('/en/call-for-proposals/', 'main a[href*="/call-for-proposals/20"]', include=r'India|INDNOR|INTPART', heading='h1'),
    ), empty_message='No open RCN call targets India.', content='main'),
    'easia': Source('e-ASIA Joint Research Program (e-ASIA JRP)', 'https://www.the-easia.org', fields=(A, 'earth-and-related-environmental-sciences', M), kind='intergovernmental', country='', listings=(
        # Each row is one call. Use the already published form URL as its identity when present.
        Listing('/jrp/index.html', 'tr:has(a[href*="pdf/cfp"])',
                link='a[href*="common-application-form"], :scope:not(:has(a[href*="common-application-form"])) a[href*="pdf/cfp"]',
                name='e-ASIA JRP Call for Proposals'),
    ), context_limit=170_000),
    'oist': Source('Okinawa Institute of Science and Technology (OIST)', 'https://www.oist.jp', fields=(N,), kind='university', country='JP', programmes=(
        Programme('OIST Visiting Program', '/visiting-program'),
    ), content='main'),
    'toyotafound': Source('The Toyota Foundation', 'https://www.toyotafound.or.jp', fields=(S, H), kind='private_foundation', country='JP', programmes=(
        Programme('Toyota Foundation International Grant Program', '/english/grant/international/'),
    ), content='main', attachment_exclude=r'evaluation|/data/20\d\d/|PastQAs'),
    'sumitomofound': Source('The Sumitomo Foundation', 'https://www.sumitomo.or.jp', fields=(S, H), kind='private_foundation', country='JP', programmes=(
        Programme('Sumitomo Foundation Grant for Japan-Related Research Projects', '/e/Jare/japanrela.html'),
    ), content='body', attachment_exclude=r'Selection|jarelie'),
    'jpf': Source('The Japan Foundation', 'https://www.jpf.go.jp', fields=(H, S), kind='national_govt', country='JP', listings=(
        Listing('/e/program/intel.html', 'a[href*="/pdf/pg_RJS-FW"]', name='Japan Foundation Japanese Studies Fellowship Program'),
        Listing('/e/program/intel.html', 'a[href*="/pdf/pg_RJS-KP"]', name='Japan Foundation Grant Program for Japanese Studies Projects'),
    )),
    'nichibunken': Source('International Research Center for Japanese Studies (Nichibunken)', 'https://www.nichibun.ac.jp', fields=(H, S), kind='research_institute', country='JP', programmes=(
        Programme('JF-Nichibunken Fellowship Program', '/en/research/employment/acceptance/'),
        Programme('Nichibunken Visiting Research Scholar (Team Research Organizer)', '/en/research/employment/team/'),
    ), content='.mainContent_box'),
    'cseaskyoto': Source('Center for Southeast Asian Studies (CSEAS), Kyoto University', 'https://kyoto.cseas.kyoto-u.ac.jp', fields=(S, H), kind='university', country='JP', programmes=(
        Programme('CSEAS Fellowship for Visiting Research Scholars', '/en/education-2/visiting-research-and-guest-scholars/'),
    ), content='main'),
    'koreafound': Source('The Korea Foundation (KF)', 'https://www.kf.or.kr', fields=(H, S), kind='national_govt', country='KR', programmes=(
        Programme('Korea Foundation Fellowship Program', '/kfEng/cm/cntnts/cntntsView.do?mi=15556&cntntsId=2182'),
    ), content='#cntntsView'),
    'nclccs': Source('Center for Chinese Studies, National Central Library', 'https://taiwanfellowship.ncl.edu.tw', fields=(H, S), kind='national_govt', country='TW', programmes=(
        Programme('MOFA Taiwan Fellowship', '/eng/about_02.aspx', ('/eng/apply.aspx',)),
        Programme('Research Grant for Foreign Scholars in Chinese Studies', 'https://ccsgrant.ncl.edu.tw/english/regulation.aspx'),
    ), content='section.box-style, div.content'),
    'cckf': Source('Chiang Ching-kuo Foundation for International Scholarly Exchange', 'https://application.cckf.org.tw', fields=(H, S), kind='private_foundation', country='TW', programmes=(
        Programme('Chiang Ching-kuo Foundation Research Grants', '/e-smallRG.htm'),
        Programme('Chiang Ching-kuo Foundation Lecture Series Grants', '/e-smallLS.htm'),
    ), content='body'),
    'nsfc': Source('National Natural Science Foundation of China (NSFC)', 'https://www.nsfc.gov.cn', fields=SCIENCE, kind='national_govt', country='CN', listings=(
        Listing('/english/site_1/international/D5/index.html', 'a[href*="/international/D5/"]', include=r'^Call Guidelines'),
    ), content='#views'),
    'hkusocsc': Source('Faculty of Social Sciences, University of Hong Kong', 'https://web.socsc.hku.hk', fields=(S,), kind='university', country='HK', programmes=(
        Programme('HKU Social Sciences Global South Fellowship Scheme', '/global-south-fellowship/'),
    ), content='[data-elementor-type="wp-page"]', attachment_exclude=r'Serviced|Faculty-Associates'),
    'apn': Source('Asia-Pacific Network for Global Change Research (APN)', 'https://www.apn-gcr.org', fields=('earth-and-related-environmental-sciences', S), kind='intergovernmental', country='', listings=(
        Listing('/opportunities/calls-for-proposals/', 'a.c-card[href*="/news/"]', title='.c-card__title-text', include=r'Call for Proposals', exclude=r'CLOSED'),
    ), content='main.c-single', empty_message='No open APN calls for proposals.'),
    'rscf': Source('Russian Science Foundation (RSF)', 'https://rscf.ru', kind='national_govt', country='RU', listings=(
        # Calls have no pages of their own; each row links its announcement PDF.
        Listing('/en/contests/?status=acceptance', '.classification-table-row', 'a.contest-link', '.contest-name', include=r'India|Department of Science and Technology'),
    ), empty_message='No open Russian Science Foundation calls with India.'),
    'mbzfund': Source('The Mohamed bin Zayed Species Conservation Fund', 'https://www.speciesconservation.org', fields=('biological-sciences',), kind='private_foundation', country='AE', programmes=(
        Programme('Mohamed bin Zayed Species Conservation Fund Grants', '/biodiversity-nature-people/conservation-philanthropy/grants/',
                  ('/biodiversity-nature-people/conservation-philanthropy/grants/application-criteria/',)),
    ), content='main'),
    'yidan': Source('Yidan Prize Foundation', 'https://www.yidanprize.org', fields=('education',), kind='private_foundation', country='HK', programmes=(
        Programme('Yidan Prize', '/the-prize-and-nominations/nominations'),
    ), content='body'),
    'jst': Source('Japan Science and Technology Agency (JST)', 'https://www.jst.go.jp', fields=SCIENCE, kind='national_govt', country='JP', programmes=(
        Programme('SATREPS Invitation for Research Proposals', '/global/english/koubo/index.html'),
        Programme('LOTUS Programme (India-Japan Circulation of Talented Youths in Science)', '/program/india/en/call/'),
    ), content='main, .subMain', attachment_exclude=r'/20(1\d|2[0-5])/|online_session|koubo20\d\d_e|yo(u)?shiki'),
    'riken': Source('RIKEN', 'https://www.riken.jp', fields=(N,), kind='research_institute', country='JP', programmes=(
        Programme('RIKEN International Program Associate (IPA)', '/en/careers/programs/ipa/index.html'),
    ), content='main'),
    'takedasci': Source('Takeda Science Foundation', 'https://www.takeda-sci.or.jp', fields=(M, 'biological-sciences'), kind='private_foundation', country='JP', programmes=(
        Programme('Takeda Science Foundation Fellowship Grant (II) for Overseas Medical Doctors and Researchers', '/en/fellowship/abroad.php'),
    ), content='main'),
    'sinica': Source('Academia Sinica', 'https://asms.sinica.edu.tw', kind='academy', country='TW', listings=(
        Listing('/en/News/Nlist', 'a[href*="/en/News/Detail"]', title='strong.title', include=r'Postdoctoral Scholar Program.*Accepting'),
    ), content='.page-article'),
    'apctp': Source('Asia Pacific Center for Theoretical Physics (APCTP)', 'https://www.apctp.org', fields=('physical-sciences',), kind='intergovernmental', country='', programmes=(
        Programme('APCTP Call for Programs', '/theme/d/html/activities/04.php'),
    ), content='.new__article'),
    'anso': Source('Alliance of National and International Science Organizations for the Belt and Road Regions (ANSO)', 'https://www.anso.org.cn', fields=SCIENCE, kind='intergovernmental', country='', programmes=(
        Programme('CAS-ANSO Scholarship', '/programmes/talent/scholarship/'),
        Programme('CAS-ANSO Fellowship', '/programmes/Fellowship/'),
    ), content='.PG-left'),
    'iseas': Source('ISEAS – Yusof Ishak Institute', 'https://www.iseas.edu.sg', fields=(S, H), kind='research_institute', country='SG', programmes=(
        Programme('ISEAS Wang Gungwu Visiting Fellows Programme', '/about-us/opportunities/fellowships/wang-gungwu-visiting-fellows-programme'),
    ), content='.entry-content', attachment_exclude=r'Info-Kit|Interview'),
    'kfprize': Source('King Faisal Prize', 'https://kingfaisalprize.org', fields=(M, N, 'philosophy-ethics-and-religion', 'languages-and-literature'), kind='private_foundation', country='SA', programmes=(
        Programme('King Faisal Prize', '/nominations/'),
    ), content='article'),
    'cri': Source('Cancer Research Institute (CRI)', 'https://www.cancerresearch.org', fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('CRI Irvington Postdoctoral Fellowship', '/cri-irvington-postdoctoral-fellowship'),
        Programme('CRI Immuno-Informatics Postdoctoral Fellowship', '/immuno-informatics-postdoctoral-fellowship'),
        Programme('CRI IGNITE Award', '/ignite'),
        Programme('CRI Lloyd J. Old STAR Program', '/lloyd-j-old-star-program'),
        Programme('CRI Clinic and Laboratory Integration Program (CLIP)', '/clip'),
        Programme('CRI Technology Impact Award', '/technology-impact-award'),
        Programme('CRI Clinical Innovator', '/clinical-innovator'),
        Programme('CRI Impact Grant', '/cri-impact-grant'),
    ), content='main', attachment_exclude=r'Invention|Revenue-Sharing'),
    'alzassoc': Source("Alzheimer's Association", 'https://www.alz.org', fields=('basic-medicine', 'clinical-medicine', 'health-sciences'), kind='private_foundation', country='US', listings=(
        # SPARK is Kentucky-only and BFDN targets disrupted US federal funding.
        Listing('/research/for_researchers/grants/types-of-grants',
                'main a[href*="/grants/types-of-grants/"]:not([href*="kentucky"]):not([href$="/bfdn"]):not([href*="istaart"]):not([href*="past-grant"])',
                exclude=r'^View more'),
    ), content='.section__main'),
    'thrasher': Source('Thrasher Research Fund', 'https://www.thrasherresearch.org', fields=('clinical-medicine', 'health-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('E.W. "Al" Thrasher Award', '/al-thrasher-award?lang=eng'),
        Programme('Thrasher Early Career Award', '/early-career-award?lang=eng'),
    ), content='[class*="Article_content"]', attachment_exclude=r'Review%20Form|Video'),
    'hdfoundation': Source('Hereditary Disease Foundation (HDF)', 'https://hdfoundation.org', fields=('basic-medicine', 'biological-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('HDF Research Grants', '/grant-and-postdoctoral-fellowship-application/'),
        Programme('HDF Postdoctoral Fellowships', '/grant-and-postdoctoral-fellowship-application/', key='postdoctoral'),
        Programme("HDF Huntington's Disease Career Advancement Grant (HD-CAG)", '/hdcag-application/'),
        Programme('HDF Transformative Research Awards', '/tra-application/'),
    ), content='.entry-content'),
    'brightfocus': Source('BrightFocus Foundation', 'https://www.brightfocus.org', context_limit=180_000, fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='US', programmes=(
        Programme("BrightFocus Alzheimer's Disease Research Grants", '/about/for-scientists/apply-for-a-research-grant/alzheimers-disease-research-request-for-proposals/'),
        Programme('BrightFocus Macular Degeneration Research Grants', '/about/for-scientists/apply-for-a-research-grant/macular-degeneration-research-request-for-proposals/'),
        Programme('BrightFocus National Glaucoma Research Grants', '/about/for-scientists/apply-for-a-research-grant/glaucoma-apply-for-grant/'),
    ), content='main'),
    'addf': Source("Alzheimer's Drug Discovery Foundation (ADDF)", 'https://www.alzdiscovery.org', fields=('basic-medicine', 'clinical-medicine', 'medical-biotechnology'), kind='private_foundation', country='US', listings=(
        # The Harrington Scholar Program is limited to the US, Canada and the UK.
        Listing('/research-and-grants/funding-opportunities', '#main-content-body a[href*="/research-and-grants/funding-opportunities/"]', exclude=r'Harrington'),
    ), content='#main-content-body'),
    'breakthrought1d': Source('Breakthrough T1D', 'https://www.breakthrought1d.org', fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='US', listings=(
        Listing('/explore-research/funding-opportunities/', '.wp-block-jdrf-accordion-item', 'a[href$=".pdf"]', '.wp-block-jdrf-accordion-item__title'),
    ), content='main'),
    'jccfund': Source('Jane Coffin Childs Memorial Fund for Medical Research', 'https://www.jccfund.org', fields=('biological-sciences', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('Jane Coffin Childs Postdoctoral Fellowship', '/eligibilty-criteria/', ('/eligibilty-criteria/important-dates-and-documents/',)),
    ), content='article'),
    'hhwf': Source('Helen Hay Whitney Foundation', 'https://hhwf.org', fields=('biological-sciences', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('Helen Hay Whitney Foundation Postdoctoral Fellowship', '/research-fellowship/', ('/important-dates/',)),
    ), content='.inner-content, .inner-section'),
    'lsrf': Source('Life Sciences Research Foundation (LSRF)', 'https://lsrf.org', fields=('biological-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('LSRF Postdoctoral Fellowship', '/apply/'),
    ), content='.entry-content'),
    'czi': Source('Chan Zuckerberg Initiative (CZI)', 'https://chanzuckerberg.com', fields=('biological-sciences', 'basic-medicine', 'computer-and-information-sciences'), kind='private_foundation', country='US', listings=(
        # CZI now redirects to Biohub. Its separate adapter owns Biohub RFAs.
        Listing('/science/science-funding/', '.rfa-card:not([data-status="closed"]), .current-grant-filters, '
                'main h2:-soup-contains("Open funding opportunities")', 'a.card__link', '.card__title'),
    ), content='main', attachment_exclude=r'CLOSED', empty_message='No open CZI science RFAs.'),
    'bellagio': Source('The Rockefeller Foundation — Bellagio Center', 'https://www.rockefellerfoundation.org', kind='private_foundation', country='US', programmes=(
        Programme('Bellagio Center Residency Program', '/fellowships-convenings/bellagio-center/residency-program/'),
    ), content='main'),
    'coefficient': Source('Coefficient Giving (formerly Open Philanthropy)', 'https://coefficientgiving.org', kind='private_foundation', country='US', listings=(
        Listing('/apply-for-funding/', '.wysiwyg a.content-button[href*="/funds/"]:not([href*="incubation"]):not([href*="programs-and-events"]):not([href*="career-development"]):not([href*="our-funding-criteria"])',
                heading='h1'),
    ), content='main'),
    'emergentventures': Source('Mercatus Center — Emergent Ventures', 'https://www.mercatus.org', kind='research_institute', country='US', programmes=(
        Programme('Emergent Ventures', '/emergent-ventures'),
    ), content='article'),
    'natgeo': Source('National Geographic Society', 'https://www.nationalgeographic.org', kind='private_foundation', country='US', programmes=(
        # RFP detail pages sit behind the funding portal login; this page lists each open RFP with its deadline.
        Programme('National Geographic Society Grants', '/explore/grants-investments'),
    ), content='main'),
    'ideawild': Source('IDEA WILD', 'https://ideawild.org', fields=('biological-sciences', 'earth-and-related-environmental-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('IDEA WILD Equipment Grants', '/apply/', ('/faqs/',)),
    ), content='#wp-main-content'),
    'idrc': Source('International Development Research Centre (IDRC)', 'https://idrc-crdi.ca', kind='national_govt', country='CA', listings=(
        # The heading keeps the selector matching when there are no open calls; the John G. Bene Fellowship is for Canadians.
        Listing('/en/funding', '.paragraph--type--text-block:has(h2:-soup-contains("Open calls")) ~ .paragraph--type--embed-views .views-field-title a, '
                'h2:-soup-contains("Open calls")', exclude=r'John G\. Bene'),
    ), content='main', empty_message='No open IDRC calls.'),
    'grandchallengesca': Source('Grand Challenges Canada', 'https://www.grandchallenges.ca', context_limit=100_000, fields=('health-sciences', 'clinical-medicine'), kind='national_govt', country='CA', listings=(
        Listing('/apply-for-funding/', 'h2:-soup-contains("Current Opportunities") ~ .wp-block-group:not(h2:-soup-contains("Past Opportunities") ~ *), '
                'h2:-soup-contains("Current Opportunities")', 'a.wp-block-button__link', 'h3'),
    ), content='main', attachment_exclude=r'/FR[-_]|candidat', empty_message='No current Grand Challenges Canada funding opportunities.'),
    'shastri': Source('Shastri Indo-Canadian Institute (SICI)', 'https://www.shastriinstitute.org', kind='intergovernmental', country='', listings=(
        Listing('/grants-awards-and-opportunities-for-indian-canadian-scholars',
                'article .field--name-body .featured a, article .field--name-body li:has(> .status.open) > a:first-child',
                exclude=r'Membership Development'),
    ), content='article .field--name-body'),
    'fapesp': Source('São Paulo Research Foundation (FAPESP)', 'https://fapesp.br', context_limit=120_000, kind='subnational_govt', country='BR', listings=(
        Listing('/calls', 'main a[href^="https://fapesp.br/1"]', include=r'International Researchers|Developing Countr'),
    ), content='main', rendered=True),
    'imucdc': Source('International Mathematical Union — Commission for Developing Countries (IMU CDC)', 'https://www.mathunion.org', fields=('mathematics',), kind='academy', country='', programmes=(
        Programme('IMU-Simons Research Fellowship Program for Developing Countries', '/cdc/grants/SRF'),
        Programme('Abel Visiting Scholar Program for Graduate Students', '/cdc/grants/AVSPGS'),
        Programme('IMU CDC Conference Support Program', '/cdc/grants/CSP'),
        Programme('Graduate Research Assistantships in Developing Countries (GRAID)', '/cdc/grants/GRAID'),
        Programme('IMU Breakout Graduate Fellowship Program', '/cdc/grants/BGF'),
    ), content='main', attachment_exclude=r'Sample_|Daily'),
    'tdr': Source('Special Programme for Research and Training in Tropical Diseases (WHO TDR)', 'https://tdr.who.int', fields=('health-sciences', 'clinical-medicine'), kind='intergovernmental', country='', programmes=(
        Programme('TDR Impact Grants for Regional Priorities', '/home/our-work/global-engagement/tdr-small-research-grants-scheme'),
        Programme('TDR Clinical Research Leadership Fellowship', '/home/our-work/strengthening-research-capacity/clinical-research-and-development-fellowship'),
    ), content='.content', attachment_exclude=r'synthesis'),
    'erasmusplus': Source('European Commission — Erasmus+', 'https://erasmus-plus.ec.europa.eu', kind='intergovernmental', country='', field_rules=(
        (r'Jean Monnet', ('political-science', 'law', 'economics-and-business', 'history-and-archaeology')),
    ), programmes=(
        Programme('Jean Monnet Modules, Chairs and Centres of Excellence', '/programme-guide/part-b/jean-monnet-actions/higher-education-projects'),
        Programme('Erasmus+ Capacity Building in Higher Education (CBHE)', '/programme-guide/part-b/key-action-2/capacity-building-higher-education'),
    ), content='main'),
    'iau': Source('International Astronomical Union (IAU)', 'https://www.iau.org', fields=('physical-sciences',), kind='academy', country='', programmes=(
        Programme('Gruber Foundation Fellowship in Astrophysics', '/Iau/Science/Grants-and-Prizes/Gruber-Fellowship.aspx'),
        Programme('IAU-Shaw PhD Prize', '/Iau/Science/Grants-and-Prizes/PhD-Prize.aspx'),
    ), content='main'),
    'iubmb': Source('International Union of Biochemistry and Molecular Biology (IUBMB)', 'https://iubmb.org', fields=('biological-sciences', 'chemical-sciences'), kind='academy', country='', programmes=(
        Programme('IUBMB Early-Career Research Fellowships', '/activities/fellowship-programs/iubmb-early-career-research-fellowships/',
                  ('/about/standing-orders-and-statutes/standing-orders/iubmb-early-career-research-fellowships/',)),
        Programme('IUBMB Research Fellowships', '/activities/fellowship-programs/iubmb-wood-whelan-research-fellowships/',
                  ('/about/standing-orders-and-statutes/standing-orders/wood-whelan-research-fellowships/',)),
        Programme('IUBMB Education Fellowships', '/activities/fellowship-programs/iubmb-education-fellowships/',
                  ('/about/standing-orders-and-statutes/standing-orders/guidelines-for-iubmb-education-fellowships/',)),
        Programme('IUBMB Travel Fellowships', '/activities/fellowship-programs/iubmb-travel-fellowships/',
                  ('/about/standing-orders-and-statutes/standing-orders/iubmb-travel-fellowships/',)),
    ), content='.entry-content', attachment_exclude=r'rubric'),
    'iupac': Source('International Union of Pure and Applied Chemistry (IUPAC)', 'https://iupac.org', fields=('chemical-sciences', 'chemical-engineering'), kind='academy', country='', programmes=(
        Programme('IUPAC-Solvay International Award for Young Chemists', '/what-we-do/awards/iupac-solvay-international-award-for-young-chemists/'),
        Programme('IUPAC-Soong Prize for Sustainable Chemistry', '/what-we-do/awards/iupac-soong-prize/'),
        Programme('IUPAC Distinguished Women in Chemistry or Chemical Engineering', '/what-we-do/awards/iupac-distinguished-women/'),
        Programme('IUPAC CHEMRAWN VII Prize for Green Chemistry', '/what-we-do/awards/chemrawn-vii-prize/'),
        Programme('IUPAC-Richter Prize in Medicinal Chemistry', '/what-we-do/awards/iupac-richter-prize-medicinal-chemistry/'),
        Programme('IUPAC Chemistry Education Awards', '/what-we-do/awards/chemistry-education-awards/'),
    ), content='article', attachment_exclude=r'Recipients|/2023/'),
    'unuwider': Source('United Nations University World Institute for Development Economics Research (UNU-WIDER)', 'https://www.wider.unu.edu', fields=('economics-and-business', S), kind='intergovernmental', country='', programmes=(
        Programme('UNU-WIDER Visiting PhD Fellowship', '/learning/visiting-phd-fellowship-opportunity-further-your-thesis-international-research-institute'),
        Programme('UNU-WIDER Visiting Scholars Programme', '/visiting-scholars'),
    ), content='main', attachment_exclude=r'work-programme'),
    'isid': Source('International Society for Infectious Diseases (ISID)', 'https://isid.org', fields=('health-sciences', 'clinical-medicine', 'basic-medicine'), kind='academy', country='US', programmes=(
        Programme('ISID Research Capacity Building Grants', '/research/isid-research-capacity-building-grants/'),
        Programme('ISID/ESCMID Fellowships', '/research/isid-escmid-fellowships/'),
    ), content='.entry-content'),
    'rstmh': Source('Royal Society of Tropical Medicine and Hygiene (RSTMH)', 'https://www.rstmh.org', fields=('health-sciences', 'clinical-medicine'), kind='academy', country='GB', programmes=(
        Programme('RSTMH Early Career Grants Programme', '/grants'),
    ), content='article'),
    'igc': Source('International Growth Centre (IGC)', 'https://www.theigc.org', fields=('economics-and-business', 'political-science'), kind='university', country='GB', programmes=(
        Programme('IGC Call for Proposals', '/funding/call-for-proposals', ('/funding/call-for-proposals/frequently-asked-questions',)),
        Programme('India Sustainable Growth Hub (ISGH) Call for Proposals', '/india/india-sustainable-growth-hub/call-proposals'),
    ), listings=(
        Listing('/researchers/funding', 'main article a[href]', include=r'call for (?:proposals|research)|research ideas|evidence fund',
                exclude=r'call for papers|closed|share your|^call for proposals$'),
    ), content='main', attachment_exclude=r'white-paper|webinar'),
    'jpalsa': Source('J-PAL South Asia', 'https://www.povertyactionlab.org', fields=('economics-and-business', 'political-science', 'health-sciences'), kind='research_institute', country='IN', programmes=(
        Programme("J-PAL South Asia Indian Scholars Program", '/page/j-pal-south-asias-indian-scholars-program'),
    ), content='main'),
    'cimpa': Source('Centre International de Mathématiques Pures et Appliquées (CIMPA)', 'https://www.cimpa.info', fields=('mathematics',), kind='research_institute', country='FR', programmes=(
        Programme('CIMPA Research Schools (call for projects)', '/en/node/60'),
        Programme('CIMPA Fellowships', '/en/node/64'),
        Programme('CIMPA-ICTP Research in Pairs', '/en/node/65'),
    ), content='main'),
    'iupap': Source('International Union of Pure and Applied Physics (IUPAP)', 'https://iupap.org', fields=('physical-sciences',), kind='academy', country='', programmes=(
        Programme('IUPAP Early Career Scientist Prizes', '/awards/young-scientist-prizes/', ('/awards/calls-for-nominations/',)),
        Programme('IUPAP Interdisciplinary Early Career Scientist Prize', '/awards/interdisciplinary-early-career-scientist-award/'),
    ), content='main'),
    'iufro': Source('International Union of Forest Research Organizations (IUFRO)', 'https://www.iufro.org', fields=('agriculture-forestry-and-fisheries', 'biological-sciences'), kind='academy', country='AT', programmes=(
        Programme('IUFRO-SPDC Scientist Assistance Programme', '/programmes/spdc/scientist-assistance-programme'),
    ), content='main', attachment_exclude=r'Stories'),
    'sandee': Source('South Asian Network for Development and Environmental Economics (SANDEE)', 'https://www.icimod.org', fields=('economics-and-business', 'earth-and-related-environmental-sciences'), kind='intergovernmental', country='NP', programmes=(
        Programme('SANDEE Research Grants', '/sandee/research-grants',
                  ('/sandee/research-grants/regular-research-grants', '/sandee/research-grants/guidelines',
                   '/wp-content/uploads/2022/12/5-Research-Concept-Note-Pre-Proposal-Guidelines.pdf')),
        Programme('SANDEE Study Grants and Micro Grants', '/sandee/research-grants/study-grants-and-micro-grants'),
    ), content='section.childpage-banner, section.no-img-banner, #call-for-research, section.protect-hkh, #regularrg1'),
    'acu': Source('Association of Commonwealth Universities (ACU)', 'https://www.acu.ac.uk', kind='academy', country='GB', listings=(
        Listing('/funding-opportunities/funding-opportunities-calendar/', '#main-content a[href*="/funding-opportunities/for-university-staff/"]',
                exclude=r'Electives|Writing for the Media|HR in HE|Gender Grants|Global Grants|^For university staff'),
    ), content='#main-content'),
    'cepi': Source('Coalition for Epidemic Preparedness Innovations (CEPI)', 'https://cepi.net', fields=('medical-biotechnology', 'basic-medicine', 'health-sciences'), kind='private_foundation', country='NO',
                   adapter=CEPIAdapter, empty_message='No open CEPI calls for proposals.'),
    'istm': Source('International Society of Travel Medicine (ISTM)', 'https://www.istm.org', fields=('health-sciences', 'clinical-medicine'), kind='academy', country='US', programmes=(
        Programme('ISTM Travel Medicine Research Awards', '/about/society-awards/research-awards/'),
    ), content='.entry-content'),
    'iasociety': Source('International AIDS Society (IAS)', 'https://www.iasociety.org', fields=('clinical-medicine', 'health-sciences'), kind='academy', country='CH', listings=(
        Listing('/grants', 'main a[href*="/grants/cipher"]', heading='h1'),
    ), programmes=(
        Programme('IAS Mark Wainberg Fellowship Programme', '/ias-programme/mark-wainberg-fellowship-programme'),
    ), content='.page-content', attachment_exclude=r'French|_FR\b|report'),
    'lacaixa': Source('"la Caixa" Foundation', 'https://lacaixafoundation.org', kind='private_foundation', country='ES', programmes=(
        Programme('"la Caixa" Postdoctoral Junior Leader Fellowships – Incoming', '/en/postdoctoral-junior-leader-fellowships-incoming-call',
                  ('/en/postdoctoral-junior-leader-fellowships-faqs',)),
        Programme('"la Caixa" Doctoral INPhINIT Fellowships – Incoming', '/en/doctoral-inphinit-fellowships-incoming-call',
                  ('/en/doctoral-inphinit-fellowships-faqs',)),
    ), content='main'),
    'aauw': Source('American Association of University Women (AAUW)', 'https://www.aauw.org', kind='private_foundation', country='US', programmes=(
        Programme('AAUW International Fellowships', '/resources/programs/fellowships-grants/aauw-international-fellowships/'),
    ), content='main'),
    'iucr': Source('International Union of Crystallography (IUCr)', 'https://www.iucr.org', fields=('physical-sciences', 'chemical-sciences', 'biological-sciences'), kind='academy', country='', programmes=(
        Programme('IUCr Outreach and Education Fund', '/what-we-do/outreach/outreach-and-education-fund'),
    ), content='main'),
    'itatti': Source('Villa I Tatti, The Harvard University Center for Italian Renaissance Studies', 'https://itatti.harvard.edu', fields=('history-and-archaeology', 'arts', 'languages-and-literature'), kind='university', country='IT', programmes=(
        Programme('I Tatti Year Fellowships', '/i-tatti-fellowship'),
        Programme('I Tatti Term Fellowships', '/term-fellowships'),
    ), content='[role=main]'),
    'biohub': Source('Biohub', 'https://biohub.org', fields=('biological-sciences', 'basic-medicine'), kind='research_institute', country='US', listings=(
        # Open RFAs only; czi covers the CZI RFAs listed here.
        Listing('/funding/', 'main div:has(> h2:-soup-contains("Open funding opportunities")) :is(h2, a[href*="/funding/rfa-"])', heading='h1'),
    ), content=('.single-template-header, .single-opportunity-sidebar, '
                '.single-opportunity-content > :not(.wp-block-accordion), '
                '.wp-block-accordion-item:not(:has(#detailed-application-instructions, #policies, '
                '#confidentiality, #personal-data))'),
       attachment_exclude=r'impact.report', empty_message='No open Biohub RFAs.'),
    'biswas': Source('Biswas Family Foundation', 'https://www.biswasfamilyfoundation.org', fields=(M, 'computer-and-information-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('Biswas Family Foundation Fast Grants (AI & Health)', '/science/fast-grants'),
    ), content='main'),
    'rconsortium': Source('R Consortium', 'https://r-consortium.org', fields=('computer-and-information-sciences', 'mathematics'), kind='private_foundation', country='US', programmes=(
        Programme('R Consortium Infrastructure Steering Committee (ISC) Grants', '/all-projects/callforproposals.html'),
    ), content='main'),
    'os4science': Source('Open Source for Science Fund', 'https://os4science.org', fields=('computer-and-information-sciences', 'biological-sciences'), kind='private_foundation', country='US', listings=(
        # The heading keeps the selector matching when every card is Closed.
        Listing('/apply-for-funding/', 'main h1:-soup-contains("Apply for Funding"), main a[href*="/funding_opportunity/"]:not(:-soup-contains("Closed"))', heading='h1'),
    ), content='main', empty_message='No open Open Source for Science Fund opportunities.'),
    'swcatalyst': Source('Research Software Catalyst Fund (The Hack Foundation)', 'https://researchsoftwarecatalyst.fund', fields=('computer-and-information-sciences',), kind='private_foundation', country='US', programmes=(
        Programme('Research Software Catalyst Fund', '/', ('/apply/', '/what-we-fund/')),
    ), content='main'),
    'gatescambridge': Source('Gates Cambridge Trust', 'https://www.gatescambridge.org', fields=(N, E, M, A, S, H), kind='private_foundation', country='GB', programmes=(
        Programme('Gates Cambridge Scholarship', '/programme/the-scholarship/',
                  ('/apply/eligibility/', '/apply/timeline/', '/apply/how-to-apply/')),
    ), content='main:not(:has(#all-other-eligible-applicants)), #all-other-eligible-applicants'),
    'clarendon': Source('University of Oxford (Clarendon Fund)', 'https://www.ox.ac.uk', fields=(N, E, M, A, S, H), kind='university', country='GB', programmes=(
        Programme('Clarendon Fund Scholarships', '/admissions/graduate/fees-and-funding/funding/clarendon/applicants'),
    ), content='main'),
    'felix': Source('The Felix Trust', 'https://www.felixscholarship.org', fields=(N, E, M, A, S, H), kind='private_foundation', country='GB', programmes=(
        Programme('Felix Scholarships', '/', ('/how-to-apply/', '/faqs/')),
    ), content='main'),
    'rhodes': Source('Rhodes Trust', 'https://www.rhodeshouse.ox.ac.uk', fields=(N, E, M, A, S, H), kind='private_foundation', country='GB', programmes=(
        Programme('Rhodes Scholarship for India', '/scholarships/apply/india',
                  ('/scholarships/the-rhodes-scholarship/', '/files/conditions-of-tenure/')),
    ), attachment_exclude=r'scholars-guide'),
    'mext': Source('Government of Japan (MEXT), via Embassy of Japan in India', 'https://www.in.emb-japan.go.jp', fields=(N, E, M, A, S, H), kind='national_govt', country='JP', programmes=(
        Programme('MEXT Research Student Scholarship (Japan)', '/Education/Research_Student.html'),
    ), content='body', context_limit=90_000, attachment_hosts=('www.studyinjapan.go.jp',),
       attachment_exclude=r'APPLICATION(?:%20|_| )FORM|Recommendation|CERTIFICATE|Placement|Provisional|Field%20of%20Study'),
    'gacd': Source('Global Alliance for Chronic Diseases (GACD)', 'https://www.gacd.org', fields=('health-sciences', 'clinical-medicine'), kind='intergovernmental', country='', listings=(
        Listing('/funding/current-funding-calls',
                'main a[href*="/funding/current-funding-calls/"]:not([href*="multisectors"]):not([href*="multiple-long-term-conditions"])',
                heading='h1'),
    ), content='main', attachment_exclude=WORD + r'|webinar|slides'),
    'curepsp': Source('CurePSP', 'https://www.psp.org', fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('CurePSP Biomarker Accelerator Program', '/biomarker-accelerator-application'),
        Programme('CurePSP New Investigator Award', '/for-researchers'),
    ), content='main'),
    'runx1': Source("RUNX1 Research Program & Alex's Lemonade Stand Foundation", 'https://www.runx1-fpd.org', fields=('clinical-medicine', 'basic-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('RRP–ALSF RUNX1 Early Career Investigator Grant', '/runx1-researchers'),
    ), adapter=RUNX1Adapter, content='section[data-section-id]:has(a[href*="RRP-ALSF" i])',
       empty_message='No RRP–ALSF Early Career Investigator Grant currently listed.'),
    'rainwater': Source('Rainwater Charitable Foundation', 'https://rainwatercharitablefoundation.org', fields=('basic-medicine', 'clinical-medicine', 'medical-biotechnology'), kind='private_foundation', country='US', programmes=(
        Programme('Rainwater Sprint-to-Lead Drug Discovery Grant', '/medical-research-program/s2l/'),
    ), content='main'),
    'ffb': Source('Foundation Fighting Blindness (FFB)', 'https://www.fightingblindness.org', context_limit=100_000, fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='US', programmes=(
        Programme('FFB Career Development Award', '/career-development-program-cda'),
        Programme('FFB Brint Family Translational Research Award', '/translational-research'),
        Programme('FFB Individual Investigator Research Award', '/individual-investigator-research-award'),
    ), content='[role=main]', attachment_exclude=WORD + r'|Proposer|Navigating|Inst-Agreement|TARGET.*PRODUCT.*PROFILE'),
    'curealz': Source("Cure Alzheimer's Fund", 'https://curealz.org', fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='US', programmes=(
        Programme("Cure Alzheimer's Fund Research Grants", '/the-research/grant-process/'),
    ), content='article'),
    'markfoundation': Source('The Mark Foundation for Cancer Research', 'https://themarkfoundation.org', fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='US', listings=(
        Listing('/aspire/', 'main h1:-soup-contains("ASPIRE Award"), main a[href*="request-for-proposals"]', heading='h1'),
    ), programmes=(
        Programme('Mark Foundation Endeavor Award', '/endeavor/'),
        Programme('Mark Foundation Emerging Leader Award', '/emerging-leader-award-2/'),
        Programme('Mark Foundation ASPIRE Award', '/aspire/'),
    ), content='main'),
    'ocra': Source('Ovarian Cancer Research Alliance (OCRA)', 'https://ocrahope.org', context_limit=120_000, fields=('clinical-medicine', 'basic-medicine', 'health-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('OCRA Research Grants (CRDG, ECIG, Health Equity & Rivkin Pilot)', '/research/information-for-researchers/apply-for-a-grant/'),
    ), content='main', attachment_exclude=r'AI-Accelerator|Mentored|Terms-and-Conditions'),
    'wcr': Source('Worldwide Cancer Research', 'https://www.worldwidecancerresearch.org', context_limit=180_000, fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='GB', programmes=(
        Programme('Worldwide Cancer Research Project Grants', '/for-researchers/'),
    ), content='main', attachment_exclude=r'exemplar'),
    'wcrf': Source('World Cancer Research Fund International (WCRF)', 'https://www.wcrf.org', fields=('clinical-medicine', 'health-sciences'), kind='private_foundation', country='GB', programmes=(
        Programme('WCRF Regular Grant Programme (Investigator Initiated & Pilot Grants)', '/research-policy/our-grant-programmes/regular-grant-programme/',
                  ('/research-policy/our-grant-programmes/faqs-for-research-grant-applicants/',)),
        Programme('WCRF INSPIRE Research Challenge', '/research-policy/our-grant-programmes/inspire-research-challenge/',
                  ('/research-policy/our-grant-programmes/faqs-for-research-grant-applicants/',)),
    ), content='main'),
    'cancergrandchallenges': Source('Cancer Grand Challenges', 'https://www.cancergrandchallenges.org', fields=('basic-medicine', 'clinical-medicine'), kind='private_foundation', country='GB', programmes=(
        Programme('Cancer Grand Challenges', '/apply-for-a-challenge'),
    ), content='main'),
    'ash': Source('American Society of Hematology (ASH)', 'https://www.hematology.org', fields=('clinical-medicine', 'basic-medicine'), kind='academy', country='US', programmes=(
        Programme('ASH Global Research Award', '/career-advancement/awards-and-training-programs/career-enhancement-and-training/global-research-award',
                  ('/Career-Advancement/Awards-and-Training-Programs/Career-Enhancement-and-Training/Global-Research-Award/Apply',)),
    ), content='main'),
    'isneph': Source('International Society of Nephrology (ISN)', 'https://www.theisn.org', context_limit=100_000, fields=('clinical-medicine', 'health-sciences'), kind='academy', country='BE', programmes=(
        Programme('ISN Clinical Research Program', '/in-action/grants/isn-clinical-research/'),
    ), content='#content', attachment_exclude=WORD + r'|Regional-Coordinators'),
    'leducq': Source('Leducq Foundation', 'https://www.fondationleducq.org', fields=('clinical-medicine', 'basic-medicine'), kind='private_foundation', country='FR', programmes=(
        Programme('Leducq International Networks of Excellence Program', '/international-networks-of-excellence-how-to-apply/how-to-apply/',
                  ('/international-networks-of-excellence-how-to-apply/how-to-apply/application-timetable/',)),
    ), content='#content'),
    'asf': Source('Autism Science Foundation (ASF)', 'https://autismsciencefoundation.org', fields=('basic-medicine', 'clinical-medicine', 'psychology-and-cognitive-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('ASF Profound Autism Pilot Grants', '/apply-for-a-profound-autism-pilot-grant/'),
        Programme('ASF Research Accelerator Grants', '/apply-for-a-research-accelerator-grant/'),
    ), content='main', attachment_exclude=r'StrategicPlan'),
    'escmid': Source('European Society of Clinical Microbiology and Infectious Diseases (ESCMID)', 'https://www.escmid.org', fields=('clinical-medicine', 'basic-medicine', 'health-sciences'), kind='academy', country='CH', programmes=(
        Programme('ESCMID Research Grants', '/science-research/grants-awards/research-grants/'),
    ), content='section', attachment_exclude=WORD),
    'gfi': Source('The Good Food Institute (GFI)', 'https://gfi.org', fields=('industrial-biotechnology', 'agricultural-biotechnology', 'biological-sciences', 'other-agricultural-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('GFI Competitive Research Grant Program', '/researchgrants/'),
    ), content='main'),
    'impetus': Source('Impetus Grants', 'https://norn.group', fields=('biological-sciences', 'basic-medicine', 'computer-and-information-sciences'), kind='private_foundation', country='US', listings=(
        Listing('/impetus-grants', 'main a[href^="/impetus-grants/round-"]', heading='h1'),
    ), content='main'),
}
