"""Foreign and multinational institutions whose schemes are open to researchers in India."""
from .indian import A, E, H, M, N, S, SCIENCE, Source
from .listing import Listing, Programme

SOURCES = {
    'hfsp': Source('Human Frontier Science Program (HFSP)', 'https://www.hfsp.org', fields=('biological-sciences',), kind='intergovernmental', country='', programmes=(
        Programme('HFSP Research Grants', '/funding/hfsp-funding/research-grants'),
        Programme('HFSP Postdoctoral Fellowships', '/funding/hfsp-funding/postdoctoral-fellowships'),
    ), content='.main-col'),
    'wellcome': Source('Wellcome', 'https://wellcome.org', kind='private_foundation', country='GB', rendered=True, listings=(
        Listing('/research-funding/schemes', 'main a[href*="/research-funding/schemes/"]',
                exclude=r'Accelerator|PhD Fellowships for Health|Springboard|Starter Grants'),
    ), content='#page-sections'),
    'gcgh': Source('Gates Foundation — Grand Challenges', 'https://gcgh.grandchallenges.org', fields=(M, A, 'biological-sciences'), kind='private_foundation', country='US', rendered=True, listings=(
        Listing('/grant-opportunities', 'main a[href*="/challenge/"], main a[href*="/grants/"]', exclude=r'^grants awarded$'),
    ), empty_message='No open Grand Challenges grant opportunities.'),
    'embo': Source('European Molecular Biology Organization (EMBO)', 'https://www.embo.org', fields=('biological-sciences',), kind='intergovernmental', country='', programmes=(
        Programme('EMBO Global Investigator Network', '/funding/fellowships-grants-and-career-support/global-investigator-network/'),
        Programme('EMBO Postdoctoral Fellowships', '/funding/fellowships-grants-and-career-support/postdoctoral-fellowships/'),
        Programme('EMBO Scientific Exchange Grants', '/funding/fellowships-grants-and-career-support/scientific-exchange-grants/'),
        Programme('EMBO Global Lecture Courses', '/funding/funding-for-conferences-and-training/global-lecture-courses/'),
    ), content='#content'),
    'icgeb': Source('International Centre for Genetic Engineering and Biotechnology (ICGEB)', 'https://www.icgeb.org', fields=('biological-sciences', 'medical-biotechnology', 'agricultural-biotechnology', 'industrial-biotechnology'), kind='intergovernmental', country='', listings=(
        Listing('/grants/', 'a[href*="/grants/icgeb-"]', include=r'^ICGEB Research Grants'),
        Listing('/fellowship/', 'a[href*="/fellowships/"]', include=r'^Arturo Falaschi|ICGEB-JNU'),
    )),
    'humboldt': Source('Alexander von Humboldt Foundation', 'https://www.humboldt-foundation.de', kind='private_foundation', country='DE', programmes=(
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
    'royalsociety': Source('The Royal Society', 'https://royalsociety.org', fields=(N, E), kind='academy', country='GB', programmes=(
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
    ), content='.z-content-page', attachment_exclude=r'Winner_Proposal'),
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
    'mq': Source('MQ Mental Health Research', 'https://www.mqmentalhealth.org', fields=('psychology-and-cognitive-sciences', 'clinical-medicine'), kind='private_foundation', country='GB', programmes=(
        Programme('MQ Schizophrenia Research Fellowship', '/schizophrenia-research-fellowship/'),
    )),
    'simons': Source('Simons Foundation', 'https://www.simonsfoundation.org', fields=('mathematics', 'physical-sciences', 'computer-and-information-sciences'), kind='private_foundation', country='US', programmes=(
        Programme('Simons Foundation Targeted Grants in MPS', '/funding/targeted-grants-in-mps/'),
    )),
    'sony': Source('Sony Group Corporation', 'https://www.sony.com', fields=(E, N), kind='corporate', country='JP', programmes=(
        Programme('Sony Research Award Program', '/en/SonyInfo/research-award-program/'),
    ), content='#tmpl_main', rendered=True, attachment_exclude=r'sat-score'),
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
        Listing('/get-involved/calls', 'a[href^="/call-"]', include=r'research|proposals|ideas'),
    )),
}
