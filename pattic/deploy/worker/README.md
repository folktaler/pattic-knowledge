# The Worker for pattic.org

A Cloudflare Worker on the route `pattic.org/*`. It sends the addresses of this site to https://pattic.folktaler.com and leaves every other one with Ghost. The list, and why each address is on it, is under "What the Worker sends here" in `../README.md`. It is not deployed yet.

Today another Worker holds that route: `pattic-org-forum`, uploaded on 21 April 2025. It sends old forum addresses, such as `/t/…` and `/login`, to https://forum.pattic.org, and the rest to Ghost. A route has one Worker, so ours does the same redirects first, with the same list and the same rule. **Do not delete `pattic-org-forum`:** it is the way back.

- `routes.mjs`: the two lists, ours and the forum's, and the functions that decide.
- `worker.mjs`: sends the request on.
- `back-soon.mjs`: the page for when this site is down.
- `worker.test.mjs`: `node --test pattic/deploy/worker/worker.test.mjs`. It fails when the list and the table in `../README.md` differ.
- `legacy/pattic-org-forum.js`: a copy of the source of `pattic-org-forum`. The tests compare our redirects with it.
- `deploy-worker.sh`: status, the preview, upload, on and off. `deploy-worker.test.mjs` tests it with stand-ins for wrangler and curl.
- `wrangler.jsonc`: the settings. Nothing in it is secret.

`www.pattic.org` is not on the route. Cloudflare redirects it to the same address at `https://pattic.org`, and still does.

## The token

It is in `~/_work/cloudflare-pattic.json` on the mini, mode 600, with the keys `token`, `account_id` and `zone_id`. It needs these permissions, in the Cloudflare account that holds the zone `pattic.org`:

| Scope | Permission | For |
| --- | --- | --- |
| Account | Workers Scripts: Edit | the Worker itself |
| Account | Account Settings: Read | wrangler reads the account |
| Zone, `pattic.org` only | Workers Routes: Edit | who holds the route |

`deploy-worker.sh` reads the file each time it runs, and never prints the token. It stops before it does anything when the file, a key or a value is missing. It never uses a login that wrangler has saved on the computer: wrangler gets an empty home folder, no `.env` file, and only this token and account.

Run the commands below in this folder. This one shows which Worker holds the route, and changes nothing:

```sh
./deploy-worker.sh status
```

## Preview

```sh
./deploy-worker.sh preview
```

This makes a second Worker, `pattic-router-preview`, on a `workers.dev` address. It has no route, so pattic.org does not change. Our addresses show our pages, always with `noindex`. For any other address it says "Ghost answers this address." and does not ask Ghost. In the first 2 minutes it can answer 404 with "error code: 1042": Cloudflare is still putting the new address in place. Try again. Remove the preview when you are done:

```sh
./deploy-worker.sh preview-off
```

This asks Cloudflare afterwards whether the preview is gone, and fails if it is not.

To see Ghost's pages come through as well, run the Worker on this computer. It reads the live sites and changes nothing at Cloudflare. Open https://localhost:8787:

```sh
npx wrangler@4.177.0 dev --env="" --host pattic.org --local-protocol https
```

## Switch on

First do steps 1 to 3 under "Launch at pattic.org" in `../README.md`. Never start the Worker while `PATTIC_INDEXING` is off: search engines would be told to drop the home page.

```sh
./deploy-worker.sh on
```

This runs the tests of the Worker, uploads it, waits 2 minutes, and gives it the route that `pattic-org-forum` holds. pattic.org then changes at once. The wait gives Cloudflare time to bring the new Worker to all its data centres; pattic.org stays as it is meanwhile. It shows who holds the route before and after. It stops when a third Worker holds it, when Cloudflare divides the visits between two versions of ours, or when the settings of ours were changed in the dashboard. The route moves only after Cloudflare says that it runs the version uploaded in this run. Once the Worker is on, the same command uploads a new version, without the wait.

To have the Worker ready before the switch, upload it earlier:

```sh
./deploy-worker.sh upload
```

This does the same tests and checks, and leaves the route alone. Before the switch pattic.org does not change. Once the Worker is on, the new version is live at once. If the files are still the same when you run `on`, it uploads nothing and moves the route at once, or when the upload is 2 minutes old. It knows by a hash of the files, which each upload carries as its version tag.

On the Workers Free plan an account has 100,000 requests a day. Every request for pattic.org counts, Ghost's pages and pictures too. They already do, because `pattic-org-forum` has the same route. After that visitors get Cloudflare's error 1027, unless the route is set to "Fail open": then everything goes to Ghost until midnight UTC, the old forum addresses too. `status` shows the setting. It is changed in the Cloudflare dashboard, and `on` and `off` keep it as it is.

## Switch off

Give the route back to `pattic-org-forum`. pattic.org is as it was before within seconds, forum redirects included. Our Worker stays, unused.

```sh
./deploy-worker.sh off
```

Or in the Cloudflare dashboard: `pattic.org`, Workers Routes, edit the route `pattic.org/*` and choose the Worker `pattic-org-forum`. Do not remove the route: the old forum addresses would then lead to Ghost's "not found" page.

To go back for good, continue with step 2 of "The way back" in `../README.md`.

## When this site is down

The site is down when it cannot be reached, answers 502, 503 or 504, or has not begun to answer after 20 seconds. PDFs, `/api/`, `/mcp/` and methods other than `GET` and `HEAD` have no such limit. Cloudflare's own 520 to 530, for a server it cannot reach, count too. The Worker then answers `GET` and `HEAD` itself, with status 503. A person gets a short page, "PATTIC will be back shortly". The owner approved its words. `/api/`, `/mcp/`, `/static/`, `/browse/suggest/`, `/knowledge-feed/`, `/knowledge-sitemap.xml` and every address with `format=json` get plain text. Other methods get the failure as it is. The Worker logs each one.

A 404 or 500 is this site's own error page and is passed on. So is a 503 for an address that ends in `.pdf`: only the PDF service is down then. Ghost's failures are left alone.

`/robots.txt` is the exception: whenever ours is not a 200, the Worker sends Ghost's own. An error there could stop search engines on all of pattic.org.
