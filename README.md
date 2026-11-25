# india-science-grants

Wagtail + Granian CMS for a discovery platform of science research funding available to researchers in India.

## Development

```sh
cp .env.example .env   # set DJANGO_SECRET_KEY, SECRETS_KEY and POSTGRES_PASSWORD
docker compose up --build
docker compose exec web python manage.py createsuperuser
```

Admin: http://localhost:8000/admin/

## Scraping

Enable adapters (`catalog/adapters/`) and set the LLM provider (OpenAI or Anthropic), API key and model in Settings → System, then run from cron:

```sh
python manage.py scrape          # all enabled adapters; each run is logged under Pipeline → Jobs
python manage.py scrape anrf     # one
```

## Adding an adapter

Subclass `Adapter` in `catalog/adapters/`, implement `calls()`, and add the class to `ADAPTERS` in
`catalog/adapters/__init__.py`. It then appears in Settings → System → Adapters with an enable checkbox and optional LLM prompt.
Adapter prompts are appended to the default in the LLM tab. “Override default prompt?” uses only the
adapter prompt instead. Changes to the effective prompt re-extract that adapter's calls on the next run.

```python
from .base import Adapter, Call

class Funder(Adapter):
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
Unsupported binary formats are rejected. Parsed snapshots carry a parser version so changes invalidate
stale HTTP validators.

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
Approved inferences are labelled, including the first day of a stated week. Unsupported deadline or
country evidence is saved as `needs_source` and withholds publication; rejected replacement values
do not erase previously published fields. Other supported list items can survive a partial rejection.
These checks detect contradictions, not every semantic error. Bump `catalog/evidence.py:VERSION`
when checks change and `catalog/text.py:VERSION` when document parsing changes.

Run the regression suite with `docker compose exec web python manage.py test catalog`.

## Production

Build the `production` stage of `docker/Dockerfile`. Run `docker/init.sh` once per release (waits for the
database, migrates, runs `setup_catalog`), then the image's default command (`docker/serve.sh`).
