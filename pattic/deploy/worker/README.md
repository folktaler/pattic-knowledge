# The Worker for pattic.org

A Cloudflare Worker on the route `pattic.org/*`. It sends the addresses of this site to https://pattic.folktaler.com and leaves every other one with Ghost. The list, and why each address is on it, is under "What the Worker sends here" in `../README.md`. It is not deployed yet.

- `routes.mjs`: the list, and the function that decides.
- `worker.mjs`: sends the request on.
- `back-soon.mjs`: the page for when this site is down.
- `worker.test.mjs`: `node --test pattic/deploy/worker/worker.test.mjs`. It fails when the list and the table in `../README.md` differ.
- `wrangler.jsonc`: the settings. Nothing in it is secret.

`www.pattic.org` is not on the route. Cloudflare redirects it to the same address at `https://pattic.org`, and still does.

## The token

It does not exist yet. Make it in the Cloudflare account that holds the zone `pattic.org`:

| Scope | Permission | For |
| --- | --- | --- |
| Account | Workers Scripts: Edit | the Worker itself |
| Account | Account Settings: Read | wrangler reads the account |
| Zone, `pattic.org` only | Workers Routes: Edit | the route, on and off |
| Zone, `pattic.org` only | Zone: Read | finding the zone by its name |

It lives in `~/_work/cloudflare-pattic.json` on the mini, mode 600, with the keys `token`, `account_id` and `zone_id`. It is read at the moment of use, and never printed, exported or put in this repository.

Run the commands below in this folder. They use these two functions, so paste them into the shell first:

```sh
pattic_key() { jq -er ".$1" ~/_work/cloudflare-pattic.json; }
pattic_wrangler() { CLOUDFLARE_API_TOKEN=$(pattic_key token) CLOUDFLARE_ACCOUNT_ID=$(pattic_key account_id) npx wrangler@4.177.0 "$@"; }
```

## Preview

```sh
pattic_wrangler deploy --env preview
```

This makes a second Worker, `pattic-router-preview`, on a `workers.dev` address. It has no route, so pattic.org does not change. Our addresses show our pages, always with `noindex`. For any other address it says "Ghost answers this address." and does not ask Ghost. Remove it when you are done:

```sh
pattic_wrangler delete --env preview
```

To see Ghost's pages come through as well, run the Worker on this computer. It reads the live sites and changes nothing at Cloudflare. Open https://localhost:8787:

```sh
npx wrangler@4.177.0 dev --env="" --host pattic.org --local-protocol https
```

## Switch on

First do steps 1 to 3 under "Launch at pattic.org" in `../README.md`. Never start the Worker while `PATTIC_INDEXING` is off: search engines would be told to drop the home page.

```sh
node --test worker.test.mjs && pattic_wrangler deploy --env=""
```

Nothing else runs the tests, so run them before every deploy. The second command uploads the Worker and adds the route in one go. pattic.org changes at once.

On the Workers Free plan an account has 100,000 requests a day. Every request for pattic.org counts, Ghost's pages and pictures too. After that visitors get Cloudflare's error 1027, unless the route is set to "Fail open": then everything goes to Ghost until midnight UTC. wrangler has no setting for it. Set it on the route in the Cloudflare dashboard, and look at it again after each deploy.

## Switch off

Take the route away. Everything is Ghost's again within seconds, and the Worker stays, unused.

- In the Cloudflare dashboard: `pattic.org`, Workers Routes, the route `pattic.org/*`, Remove.
- Or with the token. The first request shows the id of the route:

```sh
pattic_routes() { curl -H @<(echo "Authorization: Bearer $(pattic_key token)") "https://api.cloudflare.com/client/v4/zones/$(pattic_key zone_id)/workers/routes$1" "${@:2}"; }
pattic_routes ''
pattic_routes /ID-OF-THE-ROUTE -X DELETE
```

The next `deploy --env=""` puts the route back. To go back for good, continue with step 2 of "The way back" in `../README.md`.

## When this site is down

The site is down when it cannot be reached, answers 502, 503 or 504, or has not begun to answer after 20 seconds. PDFs, `/api/`, `/mcp/` and methods other than `GET` and `HEAD` have no such limit. Cloudflare's own 520 to 530, for a server it cannot reach, count too. The Worker then answers `GET` and `HEAD` itself, with status 503. A person gets a short page, "PATTIC will be back shortly". The owner approved its words. `/api/`, `/mcp/`, `/static/`, `/knowledge-feed/` and `/knowledge-sitemap.xml` get plain text. For `/robots.txt` it sends Ghost's own, because an error there would stop search engines on all of pattic.org. Other methods get the failure as it is. The Worker logs each one.

A 404 or 500 is this site's own error page and is passed on. So is a 503 for an address that ends in `.pdf`: only the PDF service is down then. Ghost's failures are left alone.
