# Official Indian sources

`indian.py` registers 42 sources in addition to ANRF. Settings → System → Adapters
uses this registry; existing enabled selections are unchanged. Aggregators and
university discovery portals are excluded. University-hosted funder programmes
(STARS, EMSTAR, Azim Premji research grants) are included.

- `Adapter`: bounded downloads, per-host pacing, retries, caching, snapshots and extraction/publication.
- `ListingAdapter`: HTML selectors, pagination, stable URL identities, programme pages and linked PDF/DOC attachments. India Alliance and Qualcomm always render HTML. All adapters can use the shared Chromium fallback.
- `MinistryAdapter`: public WordPress feeds and linked central-document records (DST, MNRE, MeitY).
- `text.py`: PDF text extraction, per-page English/Hindi OCR fallback, isolated Word conversion. Rebuild Docker after updating dependencies.

Inspect discovery without LLM requests, jobs or database writes:

```sh
docker compose exec web python manage.py scrape birac icmr --discover
```

New sources are opt-in. Discovery is not proof that a call is currently open.
Programme pages can include old rounds; dates come from quoted source evidence.
The existing schema treats a missing deadline as rolling, so review undated
programme extractions before enabling unattended publication. A reused programme
URL updates the same scheme; distinct announcement URLs retain separate rounds.

## Verification, 25 November 2026

25 regression tests cover publication, caching, settings, listing pagination,
stable identities, attachment scope, ministry document resolution and dates.
Live checks exercised discovery and programme-page selectors without invoking the
LLM or publishing grants. PDF, scanned-PDF OCR, DOCX and Chromium were exercised
separately. This is not an end-to-end extraction test of every call/attachment.

| Source | Observed limitation |
| --- | --- |
| DBT | DNS resolution failed from this environment; listing selector remains unverified live. |
| ICAR | Hostname certificate mismatch. |
| IGSTC | Certificate-chain validation failed. |
| DRDO | Research portal resets connections; board routes need a successful live check. |
| MeitY | Public JSON feed is reachable with Windows Chrome headers; call parsing still needs a full run. |
| MoES, Infosys | Windows Chrome headers resolve HTTP 403. MoES serves a JavaScript shell requiring rendering. |
| Wadhwani | Shared browser fallback reaches WIN content after a repeat visit. |
| Rashtriya Vigyan Puraskar | Awards portal redirects to its error page. |
| NASI | Published domain serves a FASTPANEL page. No usable call listing. |
| GUJCOST | Current STI page lists sanctioned projects; no matching call/guideline links. Zero calls. |
| IASc | Main site returns 403. Discovery uses co-organiser INSA's official link, currently the 2026 summer fellowship. |
| KSCSTE, Pratiksha | Previously intermittent 403s; tested pages and Pratiksha DOCX now work with Windows Chrome headers. |
| MoE | STARS supported. The old IMPRINT domain redirects to an unrelated site and is deliberately excluded. |
| Microsoft | Current AI & Society programme replaces the retired PhD programme. |
| Mazumdar-Shaw | Official incubation application and funding-access information; not evidence of a standalone open research-grant competition. |

TLS verification remains enabled. Failed selectors/error pages raise errors rather
than silently claiming successful discovery. Fixed programme configurations still
require a successful document fetch before extraction. Source failures are recorded
by the existing job runner; they do not enable an adapter or change other sources.

## Shared browser fallback

Normal requests send Windows Chrome headers. HTTP 403 or a detected challenge
(including HTTP 200 challenge pages) triggers Chromium, with at most two visits.
Cookies/storage persist in a private temporary profile for the adapter instance;
they are not transferred from the user's browser or retained between weekly jobs.
Browser fallback also handles explicit rendering for JavaScript sources. JSON and
downloads retain their bytes; rendered HTML drops origin cache validators.

Live verification: Wadhwani WIN succeeded through `Adapter.download` in 15.7s.
Azim Premji Foundation remained challenged and raised `SourceBlocked` after 25.1s.
A local windowed browser also looped on Azim Premji after initially loading it.
Its foundation homepage is a diagnostic target; the research-grant adapter uses
the separate university funding site.

An unresolved challenge fails the call, leaves stored grants unchanged, and
suppresses further browser attempts on that host for the current adapter run.
A later run starts fresh. There is no automatic checkbox solving or unbounded
retry loop. This is a useful fallback, not guaranteed access to every source.
