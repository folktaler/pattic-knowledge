# Official sources

`indian.py` registers 94 Indian sources in addition to ANRF; `international.py` registers 358
foreign and multinational institutions open to researchers in India. Settings → Adapters
uses this registry; existing enabled selections are unchanged. Aggregators and
university discovery portals are excluded. University-hosted funding programmes
(STARS, EMSTAR, Azim Premji research grants) are included.

- `Adapter`: bounded downloads, per-host pacing, retries, caching, snapshots and extraction/publication.
- `ListingAdapter`: HTML selectors, pagination, stable URL identities, programme pages and linked PDF/DOC attachments. Qualcomm, Wellcome, Gates Grand Challenges, DAAD and Wildlife Acoustics always render HTML. All adapters can use the shared Chromium fallback.
- `DBTAdapter`: reads DBT's `data-view?name=call-for-proposals` JSON feed without Chromium, keeping stable URL slugs.
- `MinistryAdapter`: public WordPress feeds and linked central-document records (DST, DHR, DSIR, MoES, MNRE, MeitY), plus standing `schemes_and_services` records read as JSON because their public pages are empty JavaScript shells.
- `CSIRAdapter`: HRDG page URLs embed rotating content IDs, so programmes are resolved by stable menu ID.
- `DSTAdapter`: also reads the OnlineDST e-PMS call table, which lists calls the CMS feed omits. e-PMS failures are warnings, and calls already in the feed are skipped.
- `IndiaHealthFundAdapter`: RFP headings sit beside their links, some of them untitled PDFs, so each heading is paired with the next button; `(CLOSED)` headings are skipped. Nexa PDFs omit contents pages and background/legal appendices, retaining eligibility, review criteria and original page numbers.
- Biohub extracts call details and application links without the lengthy application questionnaire, privacy policies or linked impact reports. Both sources stay within the default input budget.
- `IndiaAllianceAdapter`: programme pages are stubs; each competition's guidelines come from the site's POST-only JSON API.
- `text.py`: PDF text extraction, per-page English/Hindi OCR fallback, isolated Word conversion. Rebuild Docker after updating dependencies.

Text preparation normalizes line endings, removes stray BOMs/zero-width spaces/soft
hyphens, collapses repeated spaces in prose and caps blank lines at one. Markdown
indentation/code and PDF column spacing are preserved. HTML extraction uses the
adapter's `content` selector (outermost matches only), falling back to the cleaned
page when nothing matches. JSON/JavaScript/XML source values are left intact.
PDF reading-order text is appended only when its word sequence differs from the
layout text. Identical document text is sent to the LLM once with every source URL;
all text snapshots remain available for evidence checks. Raw responses are revalidated
in the shared download layer, including discovery. Unchanged bytes reuse parsed text.
Parser version changes invalidate text/extraction caches while retaining raw responses
and HTTP validators so a 304 can still be reparsed locally.

Inspect discovery without LLM requests, jobs or database writes:

```sh
docker compose exec web python manage.py scrape birac icmr --discover
```

New sources are opt-in. Discovery is not proof that a call is currently open.
Programme pages can include old rounds; dates come from quoted source evidence.
The existing schema treats a missing deadline as rolling, so review undated
programme extractions before enabling unattended publication. A reused programme
URL updates the same scheme; distinct announcement URLs retain separate rounds.

## Suggested-institutions review, 14 December 2026

Used the suggested institutions/grants CSVs and proposed patch as discovery leads only.
Added 13 opt-in adapters; no CSV grant imports or changes to live adapter settings.
All 15 discovered programme calls and their selected attachments fetched and parsed.
Real Gemini extraction, classification, evidence checks and Wagtail publication were
then exercised in a separate temporary PostgreSQL database using `gemini-3.8-flash`:
13 calls published there, and Serendipity/Ashoka correctly became unpublished held
drafts because their pages explicitly say closed without a supported deadline.
Public API checks returned 200 for the 13 test publications and 404 for both holds.
Unchanged reruns made no API requests and created no schemes, extractions or revisions.
The 250 catalog/web tests passed. The validation database was removed; the live
catalogue's grants and enabled-adapter selections were unchanged.

| Sources | Coverage and verification |
| --- | --- |
| `cbps`, `daksh`, `kshec`, `ashokauniversity` | Social-policy research, justice-system research, Kerala postdoctoral research, and Tech+Society research. CBPS includes its linked call PDF; DAKSH selects the current cohort and its FAQ popup, excluding nested historical FAQs; KSHEC includes the main guidelines but excludes disbursement and reporting forms. |
| `prs`, `graam` | Funded legislative/policy research. PRS includes separate eligibility and stipend FAQs; GRAAM includes its cohort brochure and excludes the older application form. |
| `serendipity` | Food Matters research grant only. Follows the newest same-origin annual archive linked from `/grants/`, then reads headings beside otherwise untitled links. Missing archive links or Food Matters cards fail discovery explicitly. |
| `pmml` | General fellowships, Atal Bihari Vajpayee Fellowship and Scholar in Residence. Chromium waits for populated PDF links. Excludes results, the short duplicate advert and Tagore (already covered by `culture`). |
| `gatescambridge`, `clarendon`, `felix`, `rhodes` | Graduate scholarships with research-degree routes and India eligibility. Includes linked eligibility/application information; Gates Cambridge selects the international application timeline; Rhodes excludes its lengthy post-selection scholar handbook. |
| `mext` | Research Students via the Indian embassy. Correct case-sensitive `/Education/` URL and external Study in Japan guidelines; excludes blank forms. The guidelines require a 90,000-character context budget. |

Source availability is separate from application availability. Several pages describe
closed rounds; Ashoka explicitly says closed while retaining older rolling-intake
wording. Review dates and closure evidence before enabling publication, especially
undated programme pages. The real run exposed GRAAM's obsolete opening date in an
Elementor widget hidden on every device: `text-8` excludes such widgets while keeping
responsive content visible on at least one device. `evidence-14` preserves day-level
precision for normalized ordinal dates such as "5 th November 2026".

Not added: general service/administration placements, coding internships, journalism,
authorship, social-engagement and incubator programmes without a sufficiently clear
research-funding remit. CCS NextGen mixes research with fundraising, HR and outreach.
Taught-degree scholarship leads were not added in this batch. NIIED/GKS needs further
work: the supplied page is a single dated notice whose guidelines are in a ZIP behind
a JavaScript download link. The Common Fellowship Portal is a directory, not a grant.
The proposed Inlaks and Commonwealth Shared additions were not included.

Official logo/icon provenance is recorded in `logos/sources.json`; dark backgrounds
preserve the white GRAAM, Gates Cambridge and Felix wordmarks. Native Wagtail images
can be attached using `scripts/import_adapter_logos.py` as described below.

## Conservation small-grants review, 12 December 2026

Checked the Climate Narrative Hub "Conservation Fellowship: Existing Small Grants" list (73 rows)
against official pages. Added 16 opt-in sources, The Habitats Trust Action Grant and BES Pedagogical Research grants; all
programme pages and linked documents fetched and parsed locally. Logos are in `logos/sources.json`;
white single-colour marks (ASP, IBA, EcoSattva, Panthera, WTI) were recoloured for light backgrounds.

| Sources | Notes |
| --- | --- |
| `rrcf`, `ecosattva`, `coexistence`, `wwfindia`, `wti`, `bsf` | Indian. EcoSattva (formerly CARPE) runs the Prakriti Research Fellowship; Coexistence is Indian nationals only; BSF is Bengaluru projects with a registered collaborator; WWF-India prefers organisations; WTI RAP is rolling conservation action. |
| `hawkwatch`, `fsbi`, `bearbiology`, `asp`, `neaq`, `peregrinefund`, `waterbirds`, `panthera`, `ramsar`, `ief` | International. FSBI, IBA, ASP and BES are members-only (ASP membership is free for habitat-country applicants); NEAQ requires low/middle-income-country nationals. Ramsar and IEF pass Cloudflare challenges through the shared Chromium fallback. |

Omitted: already covered (Explorers Club, Rufford, CLP, SMM, OBC, SOSF, MBZ, National Geographic,
Inlaks, WCT); outreach, storytelling or education only (RES Student Outreach and EDI, BES Outreach,
FSBI Outreach, On the Edge, BOW mini-grants); NGO/community-only or incubators (GEF SGP, CWS,
Wipro, Green Hub, Disney, Fauna & Flora RRF, DierenPark Amersfoort, Balipara, GLF Restoration
Stewards); no current official page (ERA Innovation Grant, VNC, Duleep Matthai, Primate Action
Fund); emergency relief (ASP Emergency Response); retired members only (FSBI Wyn Wheeler);
India not an eligible country (Ramsar Nagao Wetland Fund).

## Directory review additions, 4 December 2026

Added 22 opt-in sources from the Aalok Thakkar and IndiaBioscience directory review.
All use `Source` / `ListingAdapter`; no source-specific transport or extraction classes.

| Sources | Live discovery and document parsing |
| --- | --- |
| `ccamp`, `syngene`, `murty`, `tnq`, `ncbs`, `fastindia`, `icpr`, `iarcs`, `wct`, `habitatstrust`, `iiasshimla`, `culture`, `mssrf` | Passed, including linked application documents. |
| `cwit`, `rowland`, `cshl`, `clay`, `mfo`, `britishacademy`, `schmidtsciences` | Passed, including linked application documents. |
| `nbhm` | All three programmes fetched and parsed after applying the shared certificate-error policy. |
| `nihr` | Global Advanced Fellowship URL discovered; AWS WAF presents an interactive CAPTCHA locally. Keep disabled until document fetching succeeds from the deployment environment. |

The local check discovered 37 calls and fetched/parsed documents for 36, across
21 sources. Discovery alone does not verify static programme URLs. No LLM
extraction, scheme publication, or adapter enabling was performed.

NCBS's Anubis and MSSRF's Sucuri challenges clear through the shared bounded
browser fallback. Challenge detection now recognizes these pages and lets an
HTML WAF challenge with HTTP 405 finish before checking the final status.
Retry limits, POST non-replay, and failure reporting are unchanged.

Culture discovers the CCRT Senior/Junior application notice rather than downloading
historical payment lists from the scheme overview. Tagore's programme page supplies
its official guidelines and current announcement. FAST India discovers dated rounds
from its navigation, including closed rounds. MSSRF retains its dated 2026 announcement
after removal from the careers index and also checks that index for new rounds.
Murty, Clay, Polymaths and AI2050 include nomination/invitation-based programmes;
the official documents must determine application eligibility. The British Academy
source covers humanities/social sciences, separate from the Royal Society science call.

Official logo provenance is recorded in `logos/sources.json`. To attach these assets
as native Wagtail images after deployment:

```sh
docker compose exec -T web python manage.py shell < scripts/import_adapter_logos.py
```

This idempotent import creates missing organization records, fills only missing
logo/icon fields, preserves existing images, and does not enable adapters or publish
schemes.

## Repair verification, 25 November 2026

Live discovery/document/extraction runs followed the initial 43-adapter sync. Source access
and publication are distinct: an adapter can fetch successfully while its extraction is
held as `needs_source` by the evidence checks. Jobs retain these reasons.

| Source | Repair / current behaviour |
| --- | --- |
| DST | ASEAN content selectors; explicitly discontinued schemes are logged and skipped. |
| DBT | Current `dbt.gov.in` call listing; Chromium transport for JavaScript and transport fallback. |
| BIRAC | Broken automatically discovered attachments are logged; required call documents still fail. |
| BIRAC, ICMR | Malformed structured LLM responses receive one bounded retry; extra JSON is never silently discarded. |
| ISRO | Current paths; malformed HTML head no longer causes the cleaner to discard the main content. |
| DRDO | Portal resets persist. The official common ER/RB-01 application explicitly covers all five configured programmes and their submission routes. |
| MoES | Official extramural guidelines PDF replaces the empty old web route. |
| IGSTC | Chromium downloads PDFs through its browser connection. |
| ICAR | Correct `icar.org.in` domain; current NASF page contains no call links. |
| MeitY | Innovation-grant discovery and exact-title resolution of internal links to central-document PDFs. |
| TNSCST | Result/beneficiary attachments excluded from programme documents. |
| GUJCOST | Valid STI page with no current call links is an explicit empty result, not a fabricated grant. |
| INSA | Dead 2024–25 ISRF link excluded; current calls remain discoverable. |
| IASc | Official 2027 announcement and instructions; this dated programme entry needs updating for the next round. |
| NASI | Official `nasi.ac.in` scientist/chair scheme document replaces the parked domain. |
| Rashtriya Vigyan Puraskar | Official 2026 circular with dates and guidelines replaces expired award-detail links that redirect to the whole directory. |

Empty results are allowed only for explicitly configured sources whose page selectors
still succeed. Missing selectors, error pages, required-document failures and unresolved
access challenges remain errors. All adapter HTTP and Chromium requests ignore TLS certificate errors, including
expired certificates, untrusted chains, and hostname mismatches. This policy applies
only to source fetching; HTTPS no longer authenticates the source server.

## Shared browser fallback

Normal requests send Windows Chrome headers. HTTP 403 or a detected challenge
(including HTTP 200 challenge pages) triggers a bounded Chromium attempt. Chromium is launched directly and Playwright
attaches over a nonzero local debugging port. A detected Cloudflare challenge may
receive one click on its visible checkbox; the final response and document are
checked before any content is accepted.
Cookies/storage persist in a private temporary profile for the adapter instance;
they are not transferred from the user's browser or retained between weekly jobs.
Browser fallback also handles explicit rendering for JavaScript sources. JSON and
downloads retain their bytes; rendered HTML drops origin cache validators.

Live verification covered Cloudflare checkbox clearance (including Kluge), corrected
404 URLs, JavaScript listings, and PDF downloads through browser TLS.
GET transport failures fall back after the normal retries; POSTs are never replayed.
Each browser process has a 120-second deadline, including CDP evaluation and cleanup.

The source review added 52 disabled international adapters and resolved every row
and exclusion in the former pending list. Discontinued programmes, duplicate sources,
and programmes without a verified India eligibility route were omitted.
Persistent access challenges on ARI and Bloomberg remain source-side fetch
failures, not successful empty results.

An unresolved challenge fails the call, leaves stored grants unchanged, and
suppresses further browser attempts on that host for the current adapter run.
A later run starts fresh. Ordinary HTTP errors (including 404) do not suppress other URLs on the host.
There is no unbounded retry loop. This is a useful fallback, not guaranteed access to every source.

Adapter options: `browser_ready` waits for a CSS selector on asynchronous pages;
`attachment_include` overrides attachment exclusions; `context_limit` raises the
default 60,000-character document budget, up to 180,000.

## Adapter health

Pipeline → Adapters groups enabled adapters into Unhealthy and Healthy. Jobs record
structured failure stages/reasons, discovery counts, document/text
counts and parser versions. LLM-only jobs never refresh live-source health.
Repeated issues on checks at least 12 hours apart need attention; one-off issues
remain Watching. Completed live checks older than 10 days are Overdue (a weekly
schedule plus three days' grace). Never-run sources are Unverified. Older jobs
remain usable, but have no structured reason; repeated old failures still need review.

A drop below 30% of the last five healthy runs' median is flagged after at least
three samples (minimum baseline: five calls or 1,000 text characters). This is a
review signal, not proof of breakage. Unchanged grants and explicitly empty sources
are valid. Listing page limits and missing optional documents are warnings.

Only transient source failures receive automatic recovery: at most two queued
retries, after 12 and 24 hours plus up to 30 minutes of jitter. Existing response and
extraction caches avoid repeating unchanged work. Deterministic, editorial,
evidence and LLM failures do not automatically retry. Manual retries start a new
recovery budget. The queue worker honours `available_at`; a queued retry does not
hide the preceding failure. No notifications or incident records are created.
History cleanup retains the five latest instrumented live jobs per adapter/status
so the health baseline survives cleanup. No health is inferred from absence of new
grants, and no source is disabled or scheme unpublished by these health checks.

Adapter health concerns discovery, fetching and parsing only. Extraction/provider,
evidence and editorial outcomes remain in job logs but do not make a working
source unhealthy. Held-call counts are separate from source failures.

Schemes → Pending review includes held evidence, protected-field source changes
and unpublished drafts. New held calls become unpublished Scheme drafts; existing
schemes are never overwritten by a hold. The Manual review tab shows rejected
values/reasons and source documents. A published revision acknowledges holds that
predate that revision; saving a draft does not. A newer successful extraction also
supersedes old holds. Historical evidence stays intact, and cleanup preserves
unresolved holds. Historical diagnostics recovered from logs are labelled and
excluded from anomaly baselines.
