# AGENTS.md

Discovery platform for research funding (grants, fellowships, awards) open to researchers in India. All academic disciplines are in scope, not only the sciences. `catalog/adapters/README.md` describes the source adapters in more detail.

## Stack and layout

- Django + Wagtail, served by Granian, PostgreSQL. Run everything via `docker compose` (`web`, `scraper`, `postgres` services).
- `grants/`: Django project settings and URLs.
- `catalog/`: the data model and the scraping pipeline.
  - `models.py`: `Organization` (funder, with `logo`/`icon` Wagtail image FKs), `Scheme` (a funding call), `Category`, `Job`, `SourceResource`, `FetchedDocument`, `Extraction`, `PipelineSettings`.
  - `pipeline.py`, `jobs.py`, `llm.py`, `evidence.py`, `categories.py`, `text.py`, `http.py`: fetch → parse text → LLM extraction → evidence checks → category classification → publish via Wagtail revisions.
  - `management/commands/`: `scrape`, `categorize`, `recheck_evidence`, `setup_catalog`, `update_exchange_rates`.
- `web/`: public site (templates, views), read-only API (`api.py`) and MCP server (`mcp.py`).

## Adapters (`catalog/adapters/`)

- One adapter per funding source. The registry is `ADAPTERS` in `catalog/adapters/__init__.py`, keyed by source slug; Settings → System → Adapters and the `scrape` command both read it.
- Most sources are declarative `Source(...)` entries in the `SOURCES` dict in `indian.py` (Indian bodies) or `international.py` (foreign/multinational bodies open to Indian researchers). Prefer adding an entry there over writing a new class.
- Base classes: `base.Adapter` (fetching, caching, retries, extraction/publication), `listing.ListingAdapter` (HTML selectors, pagination, attachments), `ministry.MinistryAdapter` (WordPress feeds), `browser.py` (Chromium rendering fallback). Write a custom subclass only for sources those can't handle (see `CSIRAdapter`, `IndiaAllianceAdapter`, `anrf.py`).
- A custom adapter implements `calls()` and yields `Call` objects with stable, source-prefixed slugs and timezone-aware dates.
- Declare the subject remit with `fields` (Category slugs) and optional `field_rules`.
- Check discovery without LLM calls or DB writes: `docker compose exec web python manage.py scrape <slug> --discover`.
- New adapters are opt-in (disabled by default). Do not mass-enable or mass-publish.
- Bump `catalog/evidence.py:VERSION` when evidence checks change and `catalog/text.py:VERSION` when document parsing changes.

## Logos for new adapters/organizations

- Find the organization's official logo (SVG preferred, otherwise a high-resolution PNG) and its favicon/square mark.
- Trim surrounding whitespace, resize to a sensible size, and save as `logos/<slug>.<ext>` and `logos/<slug>-icon.<ext>`, following the existing files.
- Attach them to the `Organization` in the database as native Wagtail images, set in place on the existing record's `logo` and `icon` fields (e.g. a `manage.py shell` snippet that creates `wagtailimages.Image` objects and assigns them). Do not create migrations for this.

## Tests

- `docker compose exec web python manage.py test catalog` (pipeline/adapters) and `... test web` (public site, API, MCP).
- Test logic: parsing, extraction, evidence, publication, API/MCP behaviour. Don't write superfluous tests for UI/templating in the public site or the Wagtail admin.
