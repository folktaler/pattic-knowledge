# india-science-grants

A discovery platform for research grants, fellowships and awards open to researchers in India, across all academic disciplines. Built on Wagtail. Scrapers fetch calls from official funding sources, and an LLM extracts the details.

## Usage

```sh
cp .env.example .env   # set DJANGO_SECRET_KEY, SECRETS_KEY and POSTGRES_PASSWORD
docker compose up --build
docker compose exec web python manage.py createsuperuser
```

- Site: http://localhost:8000/. Admin: http://localhost:8000/admin/. API: `/api/`. MCP: `/mcp/`.
- Settings → System: enable adapters and set the LLM provider (OpenAI, Anthropic or Gemini), API key and model.
- Scrape: `python manage.py scrape` (all enabled adapters) or `python manage.py scrape <slug>`. Add `--discover` to list calls without LLM requests or database writes. Jobs are logged under Pipeline → Jobs.
- Compose runs a `scraper` worker (`scrape --queued --watch --concurrency 8`) and refreshes exchange rates (`update_exchange_rates`) every 12 hours.
- Tests: `docker compose exec web python manage.py test catalog web`.

## Production

Push a `v*` tag (e.g. `v0.1.0`) to build and publish
`git.samagata.org/mosaic/india-grants:<tag>`. Enable Gitea Actions and provide
repository secrets `REGISTRY_USER` and `REGISTRY_TOKEN` (`write:package`).
The repository runner uses the `indiagrants-build` label and provides Git, Node.js and Docker.
CI only builds and pushes; deployment is manual.

Nomad jobs live in `aws-infra/deployments/indiagrants/`. They run migrations before
starting Granian, persist Postgres and media, and refresh exchange rates every 12 hours.
Nomad schedules independent `full` (weekly) and `partial` (daily) queue checks.
`python manage.py scrape --mode full --prepare` queues enabled sources and checks
for ready work; `--mode partial --prepare` checks existing work only. Both exit 3
when nothing is ready, without scraping. A small infrastructure task on the web node
dispatches the large worker only when needed; the worker runs
`python manage.py scrape --mode partial --concurrency 8` and exits when the ready
queue is drained. Partial batches include manual jobs and due automatic retries.
Wagtail actions queue work; they do not start a worker. Scheduling belongs to Nomad;
the app does not provision machines.
