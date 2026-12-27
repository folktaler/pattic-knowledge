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

Give it to wrangler as `CLOUDFLARE_API_TOKEN`, with `CLOUDFLARE_ACCOUNT_ID`. Keep both out of this repository.

Run the commands below in this folder.

## Preview

```sh
npx wrangler@4.177.0 deploy --env preview
```

This makes a second Worker, `pattic-router-preview`, on a `workers.dev` address. It has no route, so pattic.org does not change. Our addresses show our pages, always with `noindex`. For any other address it says "Ghost answers this address." and does not ask Ghost. Remove it when you are done:

```sh
npx wrangler@4.177.0 delete --env preview
```

To see Ghost's pages come through as well, run the Worker on this computer. It reads the live sites and changes nothing at Cloudflare. Open https://localhost:8787:

```sh
npx wrangler@4.177.0 dev --env="" --host pattic.org --local-protocol https
```

## Switch on

First do steps 1 to 3 under "Launch at pattic.org" in `../README.md`. Never start the Worker while `PATTIC_INDEXING` is off: search engines would be told to drop the home page.

```sh
node --test worker.test.mjs && npx wrangler@4.177.0 deploy --env=""
```

Nothing else runs the tests, so run them before every deploy. The second command uploads the Worker and adds the route in one go. pattic.org changes at once.

On the Workers Free plan an account has 100,000 requests a day. Every request for pattic.org counts, Ghost's pages and pictures too. After that visitors get Cloudflare's error 1027, unless the route is set to "Fail open": then everything goes to Ghost until midnight UTC. wrangler has no setting for it. Set it on the route in the Cloudflare dashboard, and look at it again after each deploy.

## Switch off

Take the route away. Everything is Ghost's again within seconds, and the Worker stays, unused.

- In the Cloudflare dashboard: `pattic.org`, Workers Routes, the route `pattic.org/*`, Remove.
- Or with the token. The first command shows the id of the zone, the second the id of the route:

```sh
curl -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" 'https://api.cloudflare.com/client/v4/zones?name=pattic.org'
curl -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" https://api.cloudflare.com/client/v4/zones/$ZONE_ID/workers/routes
curl -X DELETE -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" https://api.cloudflare.com/client/v4/zones/$ZONE_ID/workers/routes/$ROUTE_ID
```

The next `deploy --env=""` puts the route back. To go back for good, continue with step 2 of "The way back" in `../README.md`.

## When this site is down

The site is down when it does not answer, or answers 502, 503 or 504. Cloudflare's own 520 to 530, for a server it cannot reach, count too. The Worker then answers `GET` and `HEAD` itself, on every address of ours but two: a short page, "PATTIC will be back shortly", with status 503. The owner approved its words. For `/robots.txt` it sends Ghost's own, because an error there would stop search engines on all of pattic.org. `/knowledge-sitemap.xml` gets a plain 503. Other methods get the failure as it is. The Worker logs each one.

A 404 or 500 is this site's own error page and is passed on. So is a 503 for an address that ends in `.pdf`: only the PDF service is down then. Ghost's failures are left alone.
