# PATTIC knowledge site

Answers, announcements, filing deadlines, courses and concepts on compliance for Indian non-profits, drafted from the PATTIC forum, library and newsletters.

It is a Django app on top of [India Grants](https://git.samagata.org/mosaic/india-grants) by [Mosaic](https://mosaichq.org). The code outside this folder is theirs, unchanged, apart from `.env.pattic.example`. The licence of the whole is AGPL-3.0: see `LICENSE` in the folder above.

## Usage

```sh
cp .env.example .env                 # set DJANGO_SECRET_KEY, SECRETS_KEY and POSTGRES_PASSWORD
cat .env.pattic.example >>.env       # and the values it names
docker compose up --build
docker compose exec web python manage.py setup_pattic
```

- Read a source: `python manage.py ingest_source forum --dry-run`. The others are `library`, `newsletter` and `jobs`. It drafts records and never publishes them. A library book keeps the full text of its pages, as `sources/fulltext.py` cleans it.
- Publish the complete drafts, the contributors and the open jobs: `python manage.py publish_drafts` prints the counts, `--apply` publishes, `--include book-5 book-19` also takes the records with these source IDs although they have a note or no summary, and `--undo RUN` puts back what that run published. A later reading of a published record waits as a draft until the next run.
- All of it, once a day: `python manage.py daily_run` reads every source, publishes and translates. See [deploy/README.md](deploy/README.md), "The daily run".
- Copy the registration details and documents of the Proudly Not For Profit page (`SHOWN` in `documents.py` names the categories it shows) from aikyamhq.com: `python manage.py update_documents`. Commit `pattic/documents.json` and deploy. If aikyamhq.com cannot be read, the file stays as it is.
- Tests: `docker compose exec web python manage.py test catalog web pattic`.
- The test site: [deploy/README.md](deploy/README.md).
