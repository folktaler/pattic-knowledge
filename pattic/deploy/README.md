# The PATTIC test site

https://pattic.folktaler.com, behind a password and closed to search engines. It runs on the box (`root@178.105.172.243`) in `/opt/pattic-knowledge`. The code is the branch `pattic` of `folktaler/pattic-knowledge`.

## Deploy

Run on the mini. Push the branch to GitHub first: the script deploys what GitHub has, not what is in this folder.

```sh
pattic/deploy/deploy.sh --dry-run   # prints every step, contacts nothing
pattic/deploy/deploy.sh             # the real run; stops at the first failure
```

The first run needs the DNS record for `pattic.folktaler.com` (Terraform, `aikyamspace/infra`) to be live. It also creates the folder, the secrets (`/opt/pattic-knowledge/.env`) and the site login (`~/_work/pattic-test-site.json` on the mini).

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

`deploy.sh` ends with these checks: 401 without the password; with it 200, PATTIC on the home page, the styles and the sitemap; `X-Robots-Tag: noindex, nofollow` on each. By hand, also open a record and use "Download PDF".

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

- **Memory on thinkpad.** The build waits for 12,000 MB available, because no build of this image has been measured. `PATTIC_BUILD_MB=10300 pattic/deploy/deploy.sh` sets another figure for that run only; the owner allowed 10,300 MB for the first build (27 December 2026). The script prints the peak. Measured peak: none yet, write it here after the first build. If it is under 4 GB, change the 12000 in `deploy.sh` to 4000.
- **Caddy serves every site on the box.** An error in `pattic-knowledge.caddy`, or a missing `pattic-knowledge.users.inc` beside it, would stop all of them at Caddy's next start. The script checks the whole configuration and puts the earlier file back if Caddy refuses it. Remove both files together, the `.caddy` file first.
- **Do not delete `.env`.** The database keeps the first password it was given, and a new `.env` holds another one. A key saved in the admin also becomes unreadable without its `SECRETS_KEY`.
- **Service names.** The site shares the network `directus_default` with other projects. A service called `web` or `postgres` would answer for theirs.
- **Backups.** The nightly off-site backup of the box does not include this site.
- **No robots.txt.** `/robots.txt` answers 404. The password and the `X-Robots-Tag` header are what keep search engines out. Canonical addresses and the sitemap use the host that was asked for, so on this host they name this host.
- **`/data.zip` answers 503.** The India Grants cron job that makes the file does not run here.
