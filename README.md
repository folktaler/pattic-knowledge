# india-science-grants

A discovery platform for research grants, fellowships and awards open to researchers in India, across all academic disciplines. Built on Wagtail. Scrapers fetch calls from official funding sources, and an LLM extracts the details.

## Usage

```sh
cp .env.example .env   # set DJANGO_SECRET_KEY, SECRETS_KEY and POSTGRES_PASSWORD
docker compose up --build
docker compose exec web python manage.py createsuperuser
```

- Site: http://localhost:8000/. Admin: http://localhost:8000/admin/. API: `/api/`. MCP: `/mcp/`.
- Settings → Adapters: enable adapters and run maintenance. Settings → Portal: set the LLM provider (OpenAI, Anthropic or Gemini), API key and model.
- Scrape: `python manage.py scrape` (all enabled adapters) or `python manage.py scrape <slug>`. Add `--discover` to list calls without LLM requests or database writes. Jobs are logged under Pipeline → Jobs.
- Compose runs a `scraper` worker (`scrape --queued --watch --concurrency 8`) and refreshes exchange rates (`update_exchange_rates`) every 12 hours.
- Tests: `docker compose exec web python manage.py test catalog web`.
