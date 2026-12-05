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

## Production

Push a `v*` tag (e.g. `v0.1.0`) to build and publish
`git.samagata.org/mosaic/india-grants:<tag>`. Enable Gitea Actions and provide
repository secrets `REGISTRY_USER` and `REGISTRY_TOKEN` (`write:package`).
The repository runner uses the `indiagrants-build` label and provides Git, Node.js and Docker.
Tag pushes only build and publish. To deploy a published version, open Gitea
**Actions → Deploy live → Run workflow**, keep the workflow branch on **master**,
and enter the tag (for example `v0.1.1`). Select **Validate only** for a read-only
check; leave it unchecked to deploy. Deployment requires the repository secret
`NOMAD_DEPLOY_TOKEN`, provisioned by the infrastructure repository.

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


### Manual live deployment

`Deploy live` checks that the requested tag's latest build succeeded for its exact
commit, resolves the published registry image to an immutable digest, and updates
only application images in the existing `mosaic` Nomad jobs. It does not rebuild
images or fetch deployment templates from a second repository. Infrastructure
changes still belong in `aws-infra`; its release variable must be updated before
manually reapplying templates to avoid reverting the selected CI release.

The dedicated `indiagrants-build` runner has capacity one, so builds and deployments
run sequentially. Keep that constraint when changing runner configuration. Only
trusted maintainers should edit workflows or run releases: the runner has Docker
access and the deployment token can submit jobs throughout `mosaic`.

A deployment refuses active scraper/queue-check jobs and competing web deployments.
It pauses enabled schedules, rechecks for active work, deploys web and waits for
Nomad and public health, then updates the worker and both schedule definitions.
It preserves cron settings and restores the prior enabled/disabled states. The
worker definition is registered without dispatching a scrape or arming the AWS pool.
Do not manually dispatch scrapes or edit these jobs during a deployment.

The current single web allocation includes Postgres, so deployment briefly stops
both. Migrations run before web starts. On failure after web submission, schedules
not yet resumed remain paused; inspect Nomad before retrying. The schedule metadata
`ci_deploy_resume_enabled=true` remembers which schedules should resume after a
successful retry. Cancelling a run can also leave schedules paused. A previous image
is deployable through the same workflow, but database migrations are not rolled back.

Run the deployment safeguards locally without Docker or credentials:

```sh
python3 -m unittest discover -s tests/deployment -v
```

Production Postgres runs as a standalone Nomad job in the `infrastructure`
namespace, separate from web releases. The application uses its own `grants`
database and non-superuser login at node1's private `10.42.1.63:25432` endpoint.
The deploy workflow updates application images only; database infrastructure and
backups are managed in `samagata/aws-infra` under `deployments/postgres/`.
