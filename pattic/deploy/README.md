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

It refuses when the site already holds records, job listings, accounts or messages from readers. `--force` replaces everything the site holds, including edits, settings and accounts, after a backup. It still refuses when readers have sent suggestions or questions, and says how many. `--force --drop-reader-messages` replaces those too: their only copy is then that backup, `/opt/pattic-knowledge/backups/before-load-<date-time>.dump` on the box. The site is down from before the backup until the new data is in place, so nothing a reader sends falls between the two. The script says for how long. The new data is made ready in a second database first: if a step before "Verify" fails, the site starts again on the data it had.

The dump is copied to the box first. When that is cut off, nothing was changed: run the script again. The load counts what the site holds once more before it stops the site, and changes nothing when that is not what the first check saw. The load itself runs on the box, apart from the connection, and the script on the mini only follows its log. When the connection is lost, or after Ctrl-C, the load goes on and ends by itself. The log is `/opt/pattic-knowledge/backups/load-<date-time>.log`, and its last line is `LOAD: done` or `LOAD: failed`. One load runs at a time: a second `load-data.sh` refuses, and gives the command to follow the first. To see whether a load is running and the site is up:

```sh
ssh root@178.105.172.243 "flock -n /opt/pattic-knowledge/load.lock echo 'No load is running.' || echo 'A load is running.'; docker ps -a --filter name=pattic-knowledge"
```

If the box or Docker restarts during a load, the site stays down until you start it. Do that only when no load is running and `pattic-knowledge` is not up:

```sh
ssh root@178.105.172.243 'cd /opt/pattic-knowledge && docker compose up -d --no-build --wait'
```

`PATTIC_DUMP` names another dump file. The dump of 27 December 2026 uses no uploaded files, so the script copies none.

The dump holds no accounts, so nobody can sign in to `/admin/` until one is made. Make it after the load, which replaces accounts too:

```sh
ssh -t root@178.105.172.243 docker exec -it pattic-knowledge python manage.py createsuperuser
```

## Verify

`deploy.sh` ends with these checks: 200 for the home page (which must show PATTIC and the link to the source code), its styles and the sitemap; `X-Robots-Tag: noindex, nofollow` on each. Once `PATTIC_INDEXING` is on, then also `/robots.txt`, and no such header on what the Worker asks for. By hand, also open a record and use "Download PDF".

## Translated PDFs

The "Translated PDF" button on a record page offers its PDF in a language of `pattic/languages.py` once `translate_records` has a translation of every sentence of it that keeps the numbers, names, codes, fixed terms and every "not". `deploy.sh` puts the key for Bhashini in `.env` on every run, from `~/_work/bhashini-inference.json` on the mini. It translates nothing. After a deploy, and after records are added, edited or loaded, run:

```sh
ssh root@178.105.172.243 docker exec pattic-knowledge python manage.py translate_records all
```

`HELD` in `pattic/languages.py` lists the languages that are not offered for now, such as `mni` (Meetei): they have no link and no PDF, and `all` leaves them out. To offer one, take it off the list, deploy, and run the command.

The command takes one language after another; a code such as `hi` in place of `all` takes that one alone. It sends only sentences that have no translation yet, and says how many before it starts; `--dry-run` stops there. A sentence whose translation failed the checks is sent once more after `pattic/translation.py` or the language's part of `pattic/languages.py` has changed. The first run, of about 10,300 sentences, takes about 15 minutes for each language. What it has done is kept when it stops halfway: run it again for the rest. With `all`, a language that Bhashini fails on does not stop the others; the command then ends with an error that names it. It ends with the records that are not offered, and why. An edited record keeps its English PDF and loses the others until the command has run. The daily run below runs it too.

## The daily run

`python manage.py daily_run` reads Aikyam Jobs, the newsletters, the forum and the library, publishes the drafts that pass the checks of `publish_drafts`, translates what is new for the PDFs, and empties the page cache, so the home page shows new records at once. Items that have not changed cost nothing. Its summary has one line for each source: items read, new, changed and failed, and records drafted, published and waiting for an editor. It comes twice, before the translation and at the end, each time with the command that takes back what was published.

- **One at a time.** A second copy ends at once with an error. A run that stops halfway keeps what it has done, and the next one reads the rest.
- **The unit ends a run** after 100 minutes. What it published by then is in the first summary.
- **When a step fails** the run ends with an error that names it. One source that cannot be read does not hold up the others. Nothing is published when no source was read without an error, and nothing is translated when publishing failed. The error is short, because Windmill passes on only the end of it. The summary has a line that starts with "Failed:" for every item and step that failed.
- **The limit** is 150 LLM calls for all sources together (`MAX_CALLS` in `daily_run.py`). It guards the spending and nothing else. What was read before the limit is published and translated as on any other day, and nothing is held for a person because of it. Past the limit, the run still does what needs no LLM call, such as a new salary or closing date of a listed job. It then ends with an error that says how many items are left, and the next run reads those. The item that reaches the limit is finished, so a run can go past it by one FAQ page, about 150 calls. `--max-calls 500` lets one run go further.
- **The translation** has up to 40 minutes, and less after a long reading: it starts nothing new later than 80 minutes into the run. What is left is not an error, and the next run sends it. The summary says how many sentences that is.
- **Jobs** that are open go onto `/jobs/` by themselves, and later changes in the feed follow. To keep one away, unpublish or delete it in the admin: it does not come back.
- **It does not** write search titles (`write_search_fields` needs a file from Search Console) or copy the not-for-profit documents (`update_documents` changes a file in the repository).
- **Not during a deploy or a load.** Both stop the container, and the run with it.

It runs on the box as `pattic-daily.service`. Windmill starts it, as it does every job of the box, so there is no timer.

### Install it

On the mini, from this repository, after a `deploy.sh` with this command in it:

1. Put the keys on the box, in a file of their own that only root reads. The site does not get them, only this run.

   ```sh
   { jq -r 'del(._note) | to_entries[] | "\(.key)=\(.value)"' ~/_work/pattic-sources.json
     jq -r '"ANTHROPIC_API_KEY=\(.api_key)"' ~/_work/anthropic-pattic.json; } |
       ssh root@178.105.172.243 'umask 077 && cat >/opt/pattic-knowledge/daily.env'
   ```

2. Install the unit and allow Windmill to start it.

   ```sh
   scp pattic/deploy/pattic-daily.service root@178.105.172.243:/etc/systemd/system/
   ssh root@178.105.172.243 'systemctl daemon-reload
       grep -qxF pattic-daily.service /etc/windmill-units.allow || echo pattic-daily.service >>/etc/windmill-units.allow'
   ```

3. Run it once and read what it says.

   ```sh
   ssh root@178.105.172.243 'systemctl start pattic-daily; journalctl -u pattic-daily -n 40 --no-pager -o cat'
   ```

4. In Windmill, make the schedule `f/box/pattic-daily`: script `f/box/run_unit`, argument `unit` = `pattic-daily.service`, every day at 5:00 am (`0 0 5 * * *`), time zone Asia/Kolkata, no overlap. Copy `f/box/catoos-run` for the rest.

When a morning fails, Windmill marks the run as failed. Its hourly `f/ops/failure_sweep` then hands the failure to the assistant on the mini, as for every other job of the box.

### Turn it off

Switch the schedule `f/box/pattic-daily` off in Windmill. To stop a run that is going, restart the site, which takes a few seconds: `ssh root@178.105.172.243 docker restart pattic-knowledge`. Stopping only the unit leaves the run going in the container.

To remove it, also delete its line in `/etc/windmill-units.allow`, `/etc/systemd/system/pattic-daily.service` and `/opt/pattic-knowledge/daily.env`.

To take back what one run published, use the command that its summary names: `docker exec pattic-knowledge python manage.py publish_drafts --undo <run>`. Switch the schedule off first, or the next run publishes the same drafts again.

## Launch at pattic.org

pattic.org stays on Ghost, behind Cloudflare. A Cloudflare Worker sends the addresses below to this site and leaves every other one with Ghost. Three settings in `/opt/pattic-knowledge/.env` do the rest. Without them the site is the test site.

| Setting | Value | What it does |
| --- | --- | --- |
| `PATTIC_PUBLIC_HOST` | `pattic.org` | Canonical links, `og:url`, the sitemap, the feed, structured data, the API and PDFs give `https://pattic.org` addresses, whichever address was asked for. Forms sent from pattic.org are accepted. "Subscribe" opens Ghost's sign-up on `/topic/newsletters/`, because the home page is no longer Ghost's. `/knowledge-sitemap.xml` answers. |
| `PATTIC_INDEXING` | `on` | The last step of `deploy.sh`, after all its checks, changes the Caddy file the first time: a request that carries `X-Pattic-Host: pattic.org`, which only the Worker sends, is answered without the `X-Robots-Tag` header. Without it, pattic.folktaler.com keeps `noindex, nofollow`. `/robots.txt` answers. It has no effect without `PATTIC_PUBLIC_HOST`, and `deploy.sh` refuses it while the Caddy file asks for a password. |
| `PATTIC_PLAUSIBLE_DOMAIN` | `pattic.org, pattic.universe` | Visits are counted, under the two names that Ghost's pages use. `pattic.org` alone leaves the second one out. |

In this order:

1. Add the three settings to `.env` on the box.
2. Run `deploy.sh`. It first checks the site with the header on every answer. Then step 14 lets search engines in, and checks `/robots.txt`, that the test address still has the header, and that what the Worker asks for has none. If that step fails or is interrupted, the script puts the header back on every answer. Its last lines say whether that worked.
3. If the newsletter box is to be on, run `pattic/deploy/newsletter-box.sh on`, which also switches the question form on. The Turnstile widget lists `pattic.org` too.
4. Start the Worker straight after, with `pattic/deploy/worker/deploy-worker.sh on`. Never start it while `PATTIC_INDEXING` is off: search engines would be told to drop the home page of pattic.org.
5. Open the home page, a record, its PDF and a Ghost post on pattic.org, and `https://pattic.org/robots.txt`. None of our pages there may have an `X-Robots-Tag` header. `/robots.txt` must hold the line `Sitemap: https://pattic.org/knowledge-sitemap.xml`: the Worker serves Ghost's file when ours does not answer 200. Then add `https://pattic.org/knowledge-sitemap.xml` in Search Console.

Later deploys leave search engines let in from start to end. Step 11 then installs the new Caddy file with the change already made, step 12 also checks what the Worker asks for, and step 14 has nothing to do. If step 12 fails or the run is interrupted before it has passed, the script puts back the Caddy file from the start of the run. Its last lines say whether that worked. If step 12 fails on a commit that changes the Caddy file and the image together, roll it back as a whole: also go back to the earlier image, with the steps in "Roll back".

One case needs you first. If a deploy on a launched site fails and the script says that Caddy did NOT take the earlier file back, do not run `deploy.sh` again yet: it would take the file that failed for the good one.

1. Copy the file that the message names back by hand. Use the Caddy commands in "Roll back", with that file in place of `earlier.caddy`.
2. Check the site.
3. Run `deploy.sh`.

The way back, in this order:

1. Run `pattic/deploy/worker/deploy-worker.sh off`. The route goes back to the earlier Worker, `pattic-org-forum`, and pattic.org is as it was before at once, its own `/robots.txt` included. Do not remove the route.
2. Remove the three settings from `.env`.
3. Run `deploy.sh`. The header is back on every answer, and the addresses name the host that was asked for. `setup_pattic`, which it runs, also gives the site in Wagtail's settings its earlier host and port back: `localhost` and 80.

### What the Worker sends here

One route, `pattic.org/*`, and the Worker compares the path. A route cannot do it alone: `pattic.org/` does not match an address with a query, such as `/?utm_source=x`, and `pattic.org/law*` would also take a Ghost post called `/lawyers/`. "And below" means the address with and without its last `/`, and everything after that `/`.

| Path | Match |
| --- | --- |
| `/` | exact, only `GET` and `HEAD`, unless the query has `action` or `stripe`, or a `v` that starts with `modal-portal` |
| `/answers/` | and below |
| `/updates/` | and below |
| `/deadlines/` | and below |
| `/courses/` | and below |
| `/concepts/` | and below |
| `/law/` | and below |
| `/contributors/` | and below |
| `/browse/` | and below |
| `/api/` | and below |
| `/mcp/` | and below |
| `/static/` | and below |
| `/compliance-calendar/` | exact, with and without the last `/` |
| `/ask/` | exact, with and without the last `/` |
| `/contact/` | exact, with and without the last `/` |
| `/proudly-not-for-profit/` | exact, with and without the last `/` |
| `/jobs/` | exact, with and without the last `/` |
| `/saved/` | exact, with and without the last `/` |
| `/api-mcp/` | exact, with and without the last `/` |
| `/knowledge-feed/` | exact, with and without the last `/` |
| `/newsletter/` | exact, and only `POST`: Ghost has a page there |
| `/knowledge-sitemap.xml` | exact |
| `/robots.txt` | exact |

- **The home page with `?action=`** is Ghost's. Its unsubscribe links lead to `/?action=unsubscribe`, and its sign-in and sign-up links come back to the home page the same way. Ghost's script has to be there to finish them.
- **The previews in Ghost's admin** are made from the home page, with `POST` or with `?v=modal-portal-…`. Those stay Ghost's.
- **Links to Ghost's own windows**, such as `/#/portal/account`, `/#/search` and `/#/feedback/…`, open the home page, because no server sees what follows the `#`. The home page sends them on to `/topic/newsletters/`, where Ghost opens them.
- **`/feed/`** stays Ghost's, which redirects it to `/rss/`.
- **The Worker** fetches `https://pattic.folktaler.com` with the same path, query, method, headers and body, adds the header `X-Pattic-Host: pattic.org`, and passes redirects on instead of following them (`redirect: 'manual'`).
- **PDFs** are below `/answers/` and the other record paths.
- **`/media/` and `/documents/`** serve uploaded files. The site has none now. Add both, "and below", with the first upload.
- **The admin** stays at `https://pattic.folktaler.com/admin/`. The Worker sends `pattic.org/admin/` to the forum, as the Worker before it did.
- **Ghost** can no longer show a page or post whose address is one of these words. Its page `/compliance-calendar/` is the only one today, and the owner decided that this site's calendar replaces it.

## Switch the newsletter box and the question form on

The same two keys switch both. With them, `/ask/` shows the form that is kept in Wagtail, and without them PATTIC's Tally form. `setup_pattic`, which `deploy.sh` runs, makes the form once; after that editors change it in the admin, under Pages, "Ask a question". What people send is in the admin under Knowledge, Questions, with its status, for Editors and Moderators. "Write the answer" there starts a Q&A for a question. It shows what the reader sent, and copies none of it into the record. Forms, "Ask a question", has the same questions with a button to download them, for everyone who may edit that page. No email is sent about a new question. Questions sent to Tally stay in Tally.

An image from before migration 0015 keeps questions in a table that the admin no longer shows. `setup_pattic` copies each of them once to Questions. `deploy.sh` runs it before the new image starts, and again in step 10 once only the new image answers. If that second run fails, the site is up on the new image and the script says so: run `deploy.sh` again. Deleting a question in the admin also deletes the original that it was copied from. Deleting the original under Forms, while the earlier image runs, leaves the copy: delete that one too, under Questions, once the newer image is back.

The newsletter box is off until `.env` on the box has `PATTIC_TURNSTILE_SITE_KEY` and `PATTIC_TURNSTILE_SECRET_KEY`. Until then the top of the home page has a link to Ghost's own sign-up. The keys belong to the Cloudflare Turnstile widget "pattic.org forms" and are in `~/_work/pattic-turnstile.json` on the mini. After a `deploy.sh`, run this on the mini:

```sh
pattic/deploy/newsletter-box.sh on    # or off
```

It changes nothing when the site that runs does not hold the consent line, or is not the live image because the last deploy did not pass: finish that deploy or roll it back first. It says that the box is on only once the home page shows both the box and that line. If a check fails or the run is interrupted, it takes the keys out again, and its last lines say whether that worked. Later deploys keep the box as it is.

A sign-up is a real one, on the test address too: Ghost emails the person a link to confirm it.

The same two keys show "Suggest correction" on every record, so `on` and `off` switch it too. What readers send is in the admin under Suggestions. Settings > Portal has the addresses that get an email about each one; it needs the `EMAIL_` settings of `.env`. The two Turnstile keys in Settings > Portal are for the India Grants pages only.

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

A deploy that stops before step 13 leaves `live` on the image of the last deploy that passed, and may leave the new one running. The second command alone then goes back.

If step 14 fails, `live` is already the new image. The output names the rollback tag.

While an image from before migration 0015 runs, questions that readers send do not show under Questions. The next `deploy.sh` copies them. If you return to the newer image without it, run `docker exec pattic-knowledge python manage.py setup_pattic` on the box.

To put back the Caddy file from before the last deploy too, use the commands below. If that deploy put the password back, they take it off again: the site is then open to anyone who has the address.

```sh
cd /opt/scribe/caddy.d && [ -s /opt/pattic-knowledge/earlier.caddy ] &&
    cp pattic-knowledge.caddy /opt/pattic-knowledge/current.caddy &&
    if cp /opt/pattic-knowledge/earlier.caddy pattic-knowledge.caddy &&
            docker exec directus-caddy-1 caddy validate --config /etc/caddy/Caddyfile &&
            docker exec directus-caddy-1 caddy reload --config /etc/caddy/Caddyfile; then
        echo 'Caddy has the earlier file.'
        if grep -q '^[[:space:]]*basic_auth' pattic-knowledge.caddy; then echo 'It asks for a password.'; else echo 'It asks for NO password.'; fi
        if grep -q '^[[:space:]]*header X-Robots-Tag' pattic-knowledge.caddy; then echo 'It sends noindex on every answer.'
        elif grep -q '^[[:space:]]*header @elsewhere X-Robots-Tag' pattic-knowledge.caddy; then echo 'It sends noindex, except on what the Worker asks for.'
        else echo 'It sends NO noindex.'; fi
    else
        cp /opt/pattic-knowledge/current.caddy pattic-knowledge.caddy && echo 'FAILED. The current file is back.' && false
    fi || echo 'FAILED. Caddy does not have the earlier file.'
```

After a launch, run `deploy-worker.sh off` before you go back to an image from before it. Run `newsletter-box.sh off` before you go back to an image from before commit `6ba3dfa`: those have the newsletter box without its consent line.

This restores the code only. Before every deploy and load the database is saved in `/opt/pattic-knowledge/backups/`. To put one back, copy it to the mini and run `PATTIC_DUMP=<file> pattic/deploy/load-data.sh --force`. If readers have sent messages, it says so and stops: see "Load the data".

## Traps

- **Memory on thinkpad.** The build waits for 4,000 MB available, the figure for a build whose peak is under 4 GB. Measured peak: about 377 MB, on 27 December 2026, for a full build with nothing from the cache, sampled every 5 seconds. `PATTIC_BUILD_MB=12000 pattic/deploy/deploy.sh` sets another figure for that run only. The script prints the peak of each build; a figure near 0 is not a measurement.
- **Caddy serves every site on the box.** An error in `pattic-knowledge.caddy` would stop all of them at Caddy's next start. The script checks the whole configuration and puts the earlier file back if Caddy refuses it. Do not delete `pattic-knowledge.users.inc` before the first deploy without a password has passed: until then the file in use imports it.
- **Do not delete `.env`.** The database keeps the first password it was given, and a new `.env` holds another one. A key saved in the admin also becomes unreadable without its `SECRETS_KEY`.
- **Service names.** The site shares the network `directus_default` with other projects. A service called `web` or `postgres` would answer for theirs.
- **Backups.** The nightly off-site backup of the box does not include this site.
- **No robots.txt on the test site.** `/robots.txt` answers 404 until `PATTIC_INDEXING` is on. The `X-Robots-Tag` header is what keeps search engines from listing the site. Canonical addresses and the sitemap use the host that was asked for, so on this host they name this host.
- **`/data.zip` answers 503.** The India Grants cron job that makes the file does not run here.