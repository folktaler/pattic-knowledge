"""Official Indian funding sources. Shared parsing lives in listing.py and ministry.py."""
from dataclasses import dataclass

from .listing import Listing, ListingAdapter, Programme
from .ministry import MinistryAdapter


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    listings: tuple = ()
    programmes: tuple = ()
    kind: str = 'national_govt'
    content: str = 'main, article, #content, .region-content'
    attachment_hosts: tuple = ()
    adapter: type = ListingAdapter
    rendered: bool = False
    empty_message: str = ''


SOURCES = {
    'dst': Source('Department of Science and Technology', 'https://www.dst.gov.in/', adapter=MinistryAdapter, content='main, article, .entry-content, .about-fellow, .wrap-style, section.container-fluid'),
    'indiaalliance': Source('DBT/Wellcome Trust India Alliance', 'https://www.indiaalliance.org/', kind='private_foundation', rendered=True, programmes=(
        Programme('India Alliance Career Development Grants', '/team-science-grants'),
        Programme('India Alliance Catalytic Collaborative Grants', '/clinical-public-health-research-centres'),
        Programme('India Alliance Multi-Institutional Collaborative Grants', '/clinical-public-health-research-training-programme'),
        Programme('India Alliance Early Career Clinical and Public Health Fellowship', '/fellowships', key='cphe'),
        Programme('India Alliance Intermediate Clinical and Public Health Fellowship', '/fellowships', key='cphi'),
    ), content='app-root'),
    'dbt': Source('Department of Biotechnology', 'https://dbt.gov.in/', listings=(
        Listing('/offerings/call-for-proposals', 'table tbody tr', 'a[href*=".pdf"]', 'td:nth-child(2)'),)),
    'birac': Source('Biotechnology Industry Research Assistance Council', 'https://birac.nic.in/', listings=(
        Listing('/cfp.php', 'a[href^="cfp_view.php?"]'),), content='.container'),
    'icmr': Source('Indian Council of Medical Research', 'https://www.icmr.gov.in/', listings=(
        Listing('/call-for-proposals', 'table tbody tr', 'a.descView__link', 'td:nth-child(2)',
                include=r'call.*(?:proposals|grants)|fellowship', exclude=r'intramural',
                next_page='a[rel="next"]', pages=10),)),
    'csir': Source('Council of Scientific and Industrial Research', 'https://csirhrdg.res.in/', programmes=(
        Programme('CSIR Sponsored Research Schemes', '/Home/Index/1/Default/3283/63'),
        Programme('CSIR Research Schemes', '/Home/Index/1/Default/3317/62'),
        Programme('CSIR Travel Grants', '/Home/Index/1/Default/2677/69'),
        Programme('CSIR Symposium Grants', '/Home/Index/1/Default/2680/70'),
        Programme('CSIR Bhatnagar Fellowship', '/Home/Index/1/Default/3423/68'),
    ), content='#main-content-section'),
    'isro': Source('Indian Space Research Organisation', 'https://www.isro.gov.in/', programmes=(
        Programme('ISRO RESPOND Research Grants', '/ResearchGrants.html',
                  ('/SubmissionofResearchProposal.html',)),
    ), content='main, .container'),
    'brns': Source('Board of Research in Nuclear Sciences', 'https://brns.res.in/', programmes=(
        Programme('BRNS Relevant Research Projects', '/brns_rp.php', key='rp'),
        Programme('DAE Young Scientist Research Award', '/brns_rp.php', key='ysra'),
        Programme('DAE Graduate Fellowship Scheme', '/brns_dgfs.php'),
        Programme('K. S. Krishnan Research Associateship', '/brns_fellowship.php'),
        Programme('BRNS Visiting Scientist Scheme', '/brns_vss.php'),
    ), listings=(Listing('/', 'a[href*="content_details.php"]', include=r'call.*research projects'),), content='body'),
    'drdo': Source('Defence Research and Development Organisation', 'https://drdo.gov.in/', programmes=(
        # The official common application covers ERIPR and all four boards,
        # including their submission routes; the research portal resets connections.
        Programme('DRDO Extramural Research Grant — ERIPR', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='eripr'),
        Programme('DRDO Aeronautics Research and Development Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='ardb'),
        Programme('DRDO Armaments Research Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='armreb'),
        Programme('DRDO Naval Research Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='nrb'),
        Programme('DRDO Life Sciences Research Board Grant', '/drdo/sites/default/files/form_formats/ERRB-01_new.doc', key='lsrb'),
    )),
    'moes': Source('Ministry of Earth Sciences', 'https://www.moes.gov.in/', programmes=(
        Programme('MoES Extramural Research Support', '/static/uploads/2025/07/22b8458d7218db2b9657ea8b0cfe3a61.pdf'),
    )),
    'ayush': Source('Ministry of Ayush', 'https://ayush.gov.in/', programmes=(
        Programme('AYURGYAN Research and Innovation', '/assets/pdf/schemes/ayurgyan/ResearchAndInv.pdf'),
    )),
    'iusstf': Source('Indo-U.S. Science and Technology Forum', 'https://iusstf.org/', kind='intergovernmental', listings=(
        Listing('/visitations-fellowships', 'a[href]', include=r'WARI.*India to U.S.|Bhaskara|Bioenergy-Awards|Building Energy|Genome Engineering|American Physical Society|Women in STEMM|Bose Scholars|Viterbi|Khorana'),
    ), content='main, .container'),
    'igstc': Source('Indo-German Science and Technology Centre', 'https://www.igstc.org/', kind='intergovernmental', programmes=(
        Programme('IGSTC Bilateral Workshops', '/home/open_call'),
        Programme('IGSTC Industrial Fellowships', '/home/industrial_fellowships_guidelines_faq'),
    ), content='main, .container'),
    'cefipra': Source('Indo-French Centre for the Promotion of Advanced Research', 'https://www.cefipra.org/', kind='intergovernmental', programmes=(
        Programme('CEFIPRA Collaborative Scientific Research', '/PgmAA.aspx?p=CS'),
        Programme('CEFIPRA Industry-Academia Research and Development', '/PgmIA.aspx?p=IR'),
        Programme('Raman Charpak Fellowship', '/PgmMF.aspx?p=RC'),
    ), content='form'),
    'icar': Source('Indian Council of Agricultural Research', 'https://icar.org.in/', listings=(
        Listing('/en/national-agricultural-science-fund-nasf', 'article a[href]', include=r'call|invitation|proposal', exclude=r'ongoing|closed|glimpses'),
    ), empty_message='NASF programme page lists no current call links.'),
    'mnre': Source('Ministry of New and Renewable Energy', 'https://mnre.gov.in/', adapter=MinistryAdapter),
    'meity': Source('Ministry of Electronics and Information Technology', 'https://www.meity.gov.in/', adapter=MinistryAdapter),
    'nmhs': Source('Ministry of Environment, Forest and Climate Change — NMHS', 'https://nmhs.org.in/', listings=(
        Listing('/', 'a[href*="Advertisement/Project_Call/"]', include=r'call.*research|call.*project'),
    ), content='body'),
    'ugc': Source('University Grants Commission', 'https://frg.ugc.ac.in/', listings=(
        Listing('/', 'a[href*="/download/Final_User_"]'),
    ), content='body'),
    'aicte': Source('All India Council for Technical Education', 'https://www.aicte.gov.in/', listings=(
        Listing('/', 'a[href$=".pdf"]', include=r'Post.Doctoral Fellowship|Scholarship.*Notification', exclude=r'extension'),
    ), programmes=(
        Programme('AICTE Research Promotion Scheme', '/sites/default/files/tlb/NEW_AICTE_RPS_Scheme_Document_with_Annexures.pdf'),
    )),
    'moe': Source('Ministry of Education', 'https://stars.iisc.ac.in/', programmes=(
        Programme('Scheme for Transformational and Advanced Research in Sciences (STARS)', '/scheme-details.html',
                  ('/eligibility.html', '/financing-of-the-scheme.html', '/important-dates.html')),
    ), content='body'),
    'kscst': Source('Karnataka State Council for Science and Technology', 'https://www.kscst.org.in/', kind='subnational_govt', listings=(
        Listing('/spp.html', 'a[href$=".pdf"]', include=r'Guidelines.*(?:submission|Submission)'),
    ), content='body'),
    'kscste': Source('Kerala State Council for Science, Technology and Environment', 'https://kscste.kerala.gov.in/', kind='subnational_govt', programmes=(
        Programme('KSCSTE Science Research Scheme', '/science-research-scheme/'),
        Programme('KSCSTE Ecology and Environment Programme', '/ecology-and-environment-programme/'),
    ), content='.entry-content'),
    'tnscst': Source('Tamil Nadu State Council for Science and Technology', 'https://www.tanscst.tn.gov.in/', kind='subnational_govt', listings=(
        Listing('/', 'a[href$=".pdf"]', include=r'application.*grant'),
    ), programmes=(
        Programme('TNSCST Student Projects Scheme', '/student-projects-scheme/'),
        Programme('TNSCST Young Scientists Fellowship', '/young-scientists-fellowship-scheme/'),
        Programme('Tamil Nadu Scientists Award', '/tamilnadu-scientists-award-tansa/'),
        Programme('TNSCST Research Funding for Research Scholars', '/programme-for-bridging-the-gap-in-research-funding-for-research-scholars-in-colleges/'),
        Programme('TNSCST Science and Technology Infrastructure Grants', '/improvement-of-science-and-technology-infra-structure-facilities-at-government-colleges/'),
    ), content='.entry-content'),
    'gujcost': Source('Gujarat Council on Science and Technology', 'https://gujcost.gujarat.gov.in/', kind='subnational_govt', listings=(
        Listing('/Home/STIPG', '.card a[href]', include=r'call.*proposals|guidelines|application form'),
    ), content='.card', empty_message='STI page lists policy and sanctioned projects, but no current call links.'),
    'tata': Source('Tata Trusts', 'https://www.tatatrusts.org/', kind='private_foundation', programmes=(
        Programme('Tata Trusts Institutional Grants', '/join-us/opportunities-for-grantees'),
    ), content='body'),
    'pratiksha': Source('Pratiksha Trust', 'https://cbr-iisc.ac.in/', kind='private_foundation', programmes=(
        Programme('Pratiksha Trust EMSTAR — Transformational Aging Brain Research', '/emstar/'),
    ), content='.entry-content'),
    'azimpremji': Source('Azim Premji University', 'https://azimpremjiuniversity.edu.in/', kind='university', listings=(
        Listing('/funding', 'a[href*="/funding/"]'),
    )),
    'kotak': Source('Kotak Education Foundation', 'https://kotakeducationfoundation.org/', kind='private_foundation', programmes=(
        Programme('Kotak Kanya Scholarship', '/kotak-kanya-scholarship'),
    ), content='main, .entry-content'),
    'mazumdarshaw': Source('Mazumdar Shaw Medical Foundation', 'https://tbi.ms-mf.org/', kind='private_foundation', programmes=(
        Programme('MSMF Technology Business Incubator', '/apply-now/', ('/facilities/', '/incite/')),
    ), content='main, .elementor'),
    'rashtriya': Source('Rashtriya Vigyan Puraskar', 'https://www.awards.gov.in/', programmes=(
        # The portal's expired-round detail link redirects to all awards. This official
        # circular retains the 2026 dates and complete guidelines.
        Programme('Rashtriya Vigyan Puraskar 2026', 'https://mines.gov.in/admin/download/69d8ea410eb091775823425.pdf'),
    )),
    'rohininilekani': Source('Rohini Nilekani Philanthropies', 'https://rohininilekaniphilanthropies.org/', kind='private_foundation', programmes=(
        Programme('Samvardhan Biodiversity and Conservation Fellowship', '/resources/press-release-launching-the-samvardhan-biodiversity-conservation-fellowship/'),
    ), content='main, article, .entry-content'),
    'wadhwani': Source('Wadhwani Foundation', 'https://wadhwanifoundation.org/', kind='private_foundation', programmes=(
        Programme('Wadhwani Innovation Network', '/our-programs/win/'),
    )),
    'rainmatter': Source('Rainmatter Foundation', 'https://rainmatter.org/', kind='private_foundation', listings=(
        Listing('/', 'a[href^="/awards/"]', include=r'^Awards$', name='Rainmatter Foundation Nature Awards'),
    )),
    'infosys': Source('Infosys Science Foundation', 'https://www.infosysprize.org/', kind='private_foundation', programmes=(
        Programme('Infosys Prize', '/about-the-prize.html', ('/faqs.html', '/about-the-prize/statutes.html')),
    ), content='main, .container'),
    'sunpharma': Source('Sun Pharma Science Foundation', 'https://sunpharmasciencefoundation.net/', kind='private_foundation', programmes=(
        Programme('Sun Pharma Research Fellowships', '/research_awards'),
        Programme('Sun Pharma Scholar Fellowships', '/science_scholar_awards'),
        Programme('Sun Pharma Clinical Research Fellowship', '/crf_read_more'),
        Programme('Sun Pharma Postdoctoral Research Fellowship', '/post_doctoral_research_fellowship'),
        Programme('Sun Pharma Special Fellowship in Public Health', '/special_awards'),
    ), content='main, .container', attachment_hosts=('devsciencefoundation.sunkonnect.in',)),
    'insa': Source('Indian National Science Academy', 'https://insaindia.res.in/', kind='academy', listings=(
        Listing('/', 'a[href]', include=r'Call for Research Proposal on History|INDIA SCIENCE AND RESEARCH FELLOWSHIP|Guidelines.*Young Associates', exclude=r'INSPIRE|Summer Research|FAST.SF|2024-25'),
    ), content='.entry-content'),
    'iasc': Source('Indian Academy of Sciences', 'https://webjapps.ias.ac.in/', kind='academy', programmes=(
        Programme('Science Academies Summer Research Fellowship 2027', '/fellowship2027/',
                  ('/fellowship2027/application_instructions.jsp',)),
    ), content='body'),
    'nasi': Source('National Academy of Sciences, India', 'https://nasi.ac.in/', kind='academy', programmes=(
        Programme('NASI Senior Scientist', '/assets/images/pdf-doc/NASI_Chairs_Scientists_Schemes_Glance.pdf', key='senior-scientist'),
        Programme('NASI Distinguished Chair Professor', '/assets/images/pdf-doc/NASI_Chairs_Scientists_Schemes_Glance.pdf', key='chair-professor'),
    )),
    'qualcomm': Source('Qualcomm India', 'https://www.qualcomm.com/', kind='corporate', rendered=True, listings=(
        Listing('/research/university-relations/innovation-fellowship', 'a[href*="innovation-fellowship/"][href$="-india"]', name='Qualcomm Innovation Fellowship — India'),
    )),
    'google': Source('Google Research', 'https://research.google/', kind='corporate', programmes=(
        Programme('Google PhD Fellowship — India', '/programs-and-events/phd-fellowship/'),
    )),
    'microsoft': Source('Microsoft Research India', 'https://www.microsoft.com/', kind='corporate', programmes=(
        Programme('Microsoft Research AI & Society Fellows', '/en-us/research/academic-program/ai-society-fellows/overview/',
                  ('/en-us/research/academic-program/ai-society-fellows/program-details/',
                   '/en-us/research/academic-program/ai-society-fellows/how-to-apply/')),
    )),
}


def adapters():
    """The same registry drives the scrape command and native Wagtail settings."""
    for key, source in SOURCES.items():
        yield key, type(key.upper(), (source.adapter,), {
            '__module__': __name__, 'base_url': source.url,
            'organization': {'name': source.name, 'slug': key, 'type': source.kind, 'country': 'IN', 'url': source.url},
            'listings': source.listings, 'programmes': source.programmes,
            'content': source.content, 'empty_message': source.empty_message, 'attachment_hosts': source.attachment_hosts, 'rendered': source.rendered,
        })
