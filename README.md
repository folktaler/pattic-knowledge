# india-science-grants

Wagtail + Granian CMS for a discovery platform of science research funding available to researchers in India.

## Development

```sh
cp .env.example .env   # set DJANGO_SECRET_KEY, SECRETS_KEY and POSTGRES_PASSWORD
docker compose up --build
docker compose exec web python manage.py createsuperuser
```

Admin: http://localhost:8000/admin/

## Exchange rates

Settings → Exchange rates shows the latest ECB reference rates, stored as INR per
currency unit. Compose runs `update_exchange_rates` on startup and every 12 hours.
Fetch failures retain the previous rates and are logged by the worker. Holidays
retain the ECB's last published date. No API key or additional dependency is needed.

For production, run `python manage.py migrate`, then schedule this command twice
daily (with the application's environment and working directory):

```cron
0 10,22 * * * /venv/bin/python /app/manage.py update_exchange_rates
```

Run `python manage.py update_exchange_rates` for an immediate refresh. Web and API
amount filters/sorting convert maximum awards to INR at query time; unknown currencies
are excluded from amount filters and sorted last. Scheme pages keep the original
amount and show an approximate INR equivalent.
Periods are preserved: monthly, annual and total awards are not annualised.
The funding selector sets the currency of the entered bounds (default INR), remembered
in local storage. Explicit URL parameters take precedence; existing amount URLs without
a currency remain INR. Web and API accept `currency=USD` (or another supported code)
alongside `min` and `max`, and match awards in any currency using equivalent values.

## Scraping

Enable adapters (`catalog/adapters/`) and set the LLM provider (OpenAI or Anthropic), API key and model in Settings → System, then run from cron:

```sh
python manage.py scrape          # all enabled adapters; each run is logged under Pipeline → Jobs
python manage.py scrape anrf     # one
```

### Retry and queue controls

Pipeline → Jobs has **Retry** for failed/partial jobs and **Cancel** for queued jobs.
A retry creates a new linked job, reruns the adapter with current settings, and reuses
successful unchanged extractions. The original job and its logs remain available.
Disabled adapters cannot be queued and are checked again before execution. Retries
can publish changes and incur LLM costs. Moderators and superusers have access;
the native group permission is “Can retry and cancel scraping jobs”. Run
`python manage.py migrate` and `python manage.py setup_catalog` when upgrading.

Compose includes a `scraper` service that processes the database queue. Production
must run the same image as a separate, supervised worker after `docker/init.sh`:

```sh
python manage.py scrape --queued --watch  # poll every five seconds
python manage.py scrape --queued          # alternatively, drain available jobs from cron
```

Cron/manual scrapes and the worker share a PostgreSQL execution lock: only one
adapter runs at a time, while its LLM extractions can still run concurrently. Duplicate
requests reuse the adapter's queued/running job. A busy manual/cron invocation leaves
its job queued for the worker. Queue state survives restarts. On the next worker pass,
unfinished jobs whose executor has exited are marked failed and become retryable;
there is no automatic endless retry loop. Cancel only affects jobs that have not started.
Use the management command/worker entry points for execution, not direct `Adapter.run()`
calls, so this locking and recovery applies. PostgreSQL session locks require a direct
connection or session pooling, not transaction pooling.

After evidence-check upgrades, replay held outputs against their saved source text:

```sh
python manage.py recheck_evidence                  # preview latest evidence-only failed jobs
python manage.py recheck_evidence --apply --enable # publish recovered calls and enable recovered adapters
```

This makes no source or LLM requests. It creates linked jobs for the held calls only,
preserves historical failures and original model provenance, and uses normal publication
and editorial protections. Jobs with non-evidence errors need a normal retry. Newer
applied extractions are never replaced by older held outputs. Countries are not
quote-validated; missing country evidence does not block publication. Extracted
country restrictions remain available for filtering, including explicit exclusions.

### Subject categories

Each source declares its remit as `fields` (Category slugs), with optional per-call
`field_rules` (call-name regex → slugs), in `catalog/adapters`. A single-category remit is
assigned without an LLM request. Otherwise a separate request (`catalog/categories.py`)
classifies the call within the broad fields of the remit, from the extracted summary and
source text, with OECD scope notes; a call naming no narrower subject gets the remit. A
source without `fields` may get any category, and a call open to every subject gets none.
A broad field means the call funds all of it, so subfield filters include it. Remit or
prompt changes reclassify cached extractions on the next run without re-extracting. To
reclassify stored schemes in place, without fetching sources:

```sh
python manage.py categorize [adapter ...]          # preview
python manage.py categorize [adapter ...] --apply  # publish changes (protected fields are skipped)
```

Source requests share per-host pacing across adapters in a worker, including explicit
browser navigations and the India Alliance API. Source and LLM retries honor
`Retry-After` (seconds or HTTP date), use backoff with jitter, and share host cooldowns
within the process. Cooldowns reset on process restart; browser subresources are not
individually paced. A cooldown longer than five minutes fails the request for later
manual retry instead of blocking the worker indefinitely or retrying early. Job log
lines are persisted as they happen, including before a process interruption.

### Editorial corrections

Publishing manual edits to a scheme automatically makes those fields protected.
Scraping preserves them, including prose that a later LLM extraction rewords. Other
fields continue updating. Ownership is stored in Wagtail revisions: draft changes
remain drafts, publishing activates them, and revision history records the changes.
Existing published corrections are protected by the migration.

The scheme's **Manual review** tab:

- **Source changes:** where the latest extraction disagrees with a protected field, pick
  Current or New per field and click **Accept changes** (publishes). Accepted fields stay
  protected. Source-text changes (or changed discovery facts) flag protected schemes for
  review; new LLM phrasing or prompt/model changes alone do not. Accepting clears the flag,
  which is also visible/filterable in the list.
- **Protected fields:** clear a selection and publish to resume automatic updates
  on the next scrape, including when the latest extraction is already cached.

Amounts, currency, period and application fee are protected and accepted together.
Imported slugs are fixed source identities, preventing edits from creating duplicates
on the next scrape. Whole-record locks, unpublished records and pending drafts still
block automated publication. Scraper proposals remain in Extraction records separately
from published editorial values. Pipeline code uses `save_revision(automated=True)`;
ordinary Wagtail revision saves automatically track editorial changes.

## Adding an adapter

Subclass `Adapter` in `catalog/adapters/`, implement `calls()`, and add the class to `ADAPTERS` in
`catalog/adapters/__init__.py`. It then appears in Settings → System → Adapters with an enable checkbox and optional LLM prompt.
Adapter prompts are appended to the default in the LLM tab. “Override default prompt?” uses only the
adapter prompt instead. Changes to the effective prompt re-extract that adapter's calls on the next run.

```python
from .base import Adapter, Call

class Institution(Adapter):
    base_url = 'https://example.org/'
    organization = {
        'name': 'Example Foundation', 'slug': 'example',
        'type': 'private_foundation', 'country': 'IN',
    }

    def calls(self):
        listing = self.fetch('opportunities')
        # Parse listing.text and yield one Call per funding round.
        yield Call(
            name='Research fellowship', slug='example-fellowship-2026',
            official_url=self.base_url + 'fellowship',
            documents=['fellowship'],
        )
```

`Call` holds authoritative listing facts and the URLs to extract. Use stable, source-prefixed slugs;
recurring rounds need distinct slugs. Optional `series` links a dated call to its previous round.
Dates must be timezone-aware. Eligibility and funding values are extracted from the documents,
not inherited from previous rounds.

`self.fetch(url)` resolves relative URLs, follows redirects, retries transient failures, uses conditional
requests, and fetches a shared document only once per run. It returns a `FetchedDocument` with `.text`.
Override `to_text(body, content_type, url)` for source-specific cleanup or a new document parser. The default
handles HTML and text (including JSON/JavaScript), preserves links resolved against the final page URL,
honors declared character encodings, and extracts PDF/Word documents with bounded OCR fallback.
Unsupported binary formats are rejected.

Normal jobs persist the latest successful raw response in **Pipeline → Source resources**.
Discovery and document fetching share this cache: GETs send saved ETag/Last-Modified
validators, and a 304 reuses the saved body. Without validators (or when the server
returns 200 anyway), identical body hashes skip HTML/PDF/OCR text extraction. Small
listing parsers still traverse the saved HTML/JSON to discover current calls and links.
Changed parser versions, adapter classes, content selectors, final URLs or content types
trigger parsing again; parser upgrades can reparse saved bytes after a 304 without
redownloading the body. Unchanged parsed text still reuses successful LLM extractions.

Every run checks the server; there is no time-based freshness window. Browser pages
are rendered again, and POST APIs are requested again, then compared by body hash.
Failed requests never silently fall back to stale cached content. Request identity
includes the URL, request body, explicit headers and rendering mode. Raw bodies stay
in PostgreSQL, one latest response per identity (existing 30 MB response limit);
parsed text snapshots remain the evidence history. `--discover` uses only in-memory
caching and does not read or write this persistent cache. Existing sources populate
it on the first normal scrape after migration.

The shared `Adapter.run()` fetches documents serially and runs LLM calls in a thread pool (six workers
by default; override `workers` on an adapter). Only LLM requests run in workers; database access,
logging and publication stay on the calling thread. Extraction overlaps subsequent document fetches,
and failures are isolated per call. It reuses unchanged extractions,
updates only changed source fields, and publishes through validated Wagtail revisions. Locked records,
drafts and unpublished records fail the call rather than being overwritten. Failed or partially failed
jobs make the command exit nonzero. New document inputs or prompt versions are recorded even when the
extracted fields are unchanged. All descriptions and instructions are stored and edited as Markdown.
Application instructions retain named requirements, limits and direct source links.

Evidence checks normalize formatting and amount units (including lakh/lac/crore/cr), check numeric
bounds, dates, currencies and selected eligibility/funding signals, and recover supporting passages
conservatively. Original extraction output and per-field decisions retain source/page provenance.
Approved inferences are labelled, including the first day of a stated week. Unsupported deadline
evidence is saved as `needs_source` and withholds publication; rejected replacement values
do not erase previously published fields. Other supported list items can survive a partial rejection.
These checks detect contradictions, not every semantic error. Bump `catalog/evidence.py:VERSION`
when checks change and `catalog/text.py:VERSION` when document parsing changes.

Run the regression suite with `docker compose exec web python manage.py test catalog`.

## Public API and MCP

`/api/` links to read-only grant and institution search/detail endpoints and `/api/filters/`.
Only published records are exposed. `/mcp/` provides five read-only tools over stateless Streamable HTTP.
`status=active` (open or upcoming) is the default for public listings, the API and MCP.
Repeated filters such as `status=open&status=upcoming` remain supported; `status=all` includes closed calls.
Public usage, query parameters and examples are documented in the editable Wagtail page at `/api-mcp/`.

The Markdown documentation is edited in Wagtail Pages. Its `InformationPage` table was provisioned
in the existing database directly; no schema or content migration is included for this page type.
On a fresh database, create its table with Django's schema editor before adding information pages.
Run `docker compose exec web python manage.py test web` to verify the public site, API and MCP.

## Production

Build the `production` stage of `docker/Dockerfile`. Run `docker/init.sh` once per release (waits for the
database, migrates, runs `setup_catalog`), then the image's default command (`docker/serve.sh`).
