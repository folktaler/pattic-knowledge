# The PATTIC test site

https://pattic.folktaler.com, open to anyone who has the address and closed to search engines. It runs on the box (`root@178.105.172.243`) in `/opt/pattic-knowledge`. The code is the branch `pattic` of `folktaler/pattic-knowledge`.

## Deploy

Run on the mini. Push the branch to GitHub first: the script deploys what GitHub has, not what is in this folder.

```sh
pattic/deploy/deploy.sh --dry-run   # prints every step, contacts nothing
pattic/deploy/deploy.sh             # the real run; stops at the first failure
```

The first run needs the DNS record for `pattic.folktaler.com` (Terraform, `aikyamspace/infra`) to be live. Every run needs https://github.com/folktaler/pattic-knowledge to be public, because the site must link to its source code (AGPL-3.0). The script looks for that link before the new image answers visitors. It also creates the folder and the secrets (`/opt/pattic-knowledge/.env`).

Do not pipe the script into `tail`: that hides its exit code. Send the output to a file instead.

## Load the data

Once, after the first deploy:

```sh
pattic/deploy/load-data.sh --dry-run
pattic/deploy/load-data.sh
```

It refuses when the site already holds records, job listings or accounts. `--force` replaces everything the site holds, including edits, settings and accounts, after a backup. The new data is made ready in a second database first: if a step before "Verify" fails, the site keeps the data it had. `PATTIC_DUMP` names another dump file. The dump of 27 December 2026 uses no uploaded files, so the script copies none.

The dump holds no accounts, so nobody can sign in to `/admin/` until one is made. Make it after the load, which replaces accounts too:

```sh
ssh -t root@178.105.172.243 docker exec -it pattic-knowledge python manage.py createsuperuser
```

## Verify

`deploy.sh` ends with these checks: 200 for the home page (which must show PATTIC and the link to the source code), its styles and the sitemap; `X-Robots-Tag: noindex, nofollow` on each. By hand, also open a record and use "Download PDF".

## Put the password back

The owner removed it on 27 December 2026, "for now". To put it back:

1. In `pattic-knowledge.caddy`, add this below the `header` line:

   ```
   basic_auth {
   	import /srv/scribe/caddy.d/pattic-knowledge.users.inc
   }
   ```

2. In `pattic/test_deploy.py`, change `test_the_site_is_open_and_closed_to_search_engines`, which expects no password.
3. Push and run `deploy.sh`. The scripts see the password in the Caddy file and sign in for their checks, and `deploy.sh` checks that the site answers 401 without it.

The user name and password are the ones from before. They are in `~/_work/pattic-test-site.json` on the mini, and their hash is in `/opt/scribe/caddy.d/pattic-knowledge.users.inc` on the box. Keep both files. Caddy does not read an `.inc` file by itself, so that one does nothing now.

## Log

`ssh root@178.105.172.243 docker logs --tail 100 pattic-knowledge`. Errors appear there with their traceback. The database's log is `docker logs pattic-knowledge-db`.

## Roll back

On the box. The end of each deploy names its rollback tag; `docker images pattic-knowledge` lists them all.

```sh
docker tag pattic-knowledge:rollback-<date-time> pattic-knowledge:live
cd /opt/pattic-knowledge && docker compose up -d --no-build --wait
```

A deploy that stops before its last step leaves `live` on the image of the last deploy that passed, and may leave the new one running. The second command alone then goes back.

This restores the code only. Before every deploy and load the database is saved in `/opt/pattic-knowledge/backups/`. To put one back, copy it to the mini and run `PATTIC_DUMP=<file> pattic/deploy/load-data.sh --force`.

## Traps

- **Memory on thinkpad.** The build waits for 4,000 MB available, the figure for a build whose peak is under 4 GB. Measured peak: about 377 MB, on 27 December 2026, for a full build with nothing from the cache, sampled every 5 seconds. `PATTIC_BUILD_MB=12000 pattic/deploy/deploy.sh` sets another figure for that run only. The script prints the peak of each build; a figure near 0 is not a measurement.
- **Caddy serves every site on the box.** An error in `pattic-knowledge.caddy` would stop all of them at Caddy's next start. The script checks the whole configuration and puts the earlier file back if Caddy refuses it. Do not delete `pattic-knowledge.users.inc` before the first deploy without a password has passed: until then the file in use imports it.
- **The newsletter box.** The home page links to pattic.org's own sign-up until `PATTIC_TURNSTILE_SITE_KEY` and `PATTIC_TURNSTILE_SECRET_KEY` are in `/opt/pattic-knowledge/.env`. They belong to a Cloudflare Turnstile widget that lists the site's host. The next deploy reads them.
- **Do not delete `.env`.** The database keeps the first password it was given, and a new `.env` holds another one. A key saved in the admin also becomes unreadable without its `SECRETS_KEY`.
- **Service names.** The site shares the network `directus_default` with other projects. A service called `web` or `postgres` would answer for theirs.
- **Backups.** The nightly off-site backup of the box does not include this site.
- **No robots.txt.** `/robots.txt` answers 404. The `X-Robots-Tag` header is what keeps search engines from listing the site. Canonical addresses and the sitemap use the host that was asked for, so on this host they name this host.
- **`/data.zip` answers 503.** The India Grants cron job that makes the file does not run here.
