// A copy, not used by anything here. The Worker "pattic-org-forum", which held the route pattic.org/* before pattic-router. Its source as
// Cloudflare had it on 27 December 2026: uploaded on 21 April 2025, service-worker syntax, compatibility date 2025-04-21, no bindings.
// Everything below this comment is unchanged. "deploy-worker.sh off" gives the route back to the one at Cloudflare.

/**
 * Welcome to Cloudflare Workers! This is your first worker.
 *
 * - Run "npm run dev" in your terminal to start a development server
 * - Open a browser tab at http://localhost:8787/ to see your worker in action
 * - Run "npm run deploy" to publish your worker
 *
 * Learn more at https://developers.cloudflare.com/workers/
 */


addEventListener('fetch', event => {
  event.respondWith(handleRequest(event.request));
});

async function handleRequest(request) {
  const url = new URL(request.url);
  const { pathname } = url;

  // List of Discourse paths to redirect
  const discoursePaths = [
    '/t/', '/c/', '/u/', '/g/', '/tags/',
    '/login', '/signup', '/search',
    '/latest/', '/top/', '/badges/', '/admin/'
  ];

  const shouldRedirect = discoursePaths.some(path => pathname.startsWith(path));

  if (shouldRedirect) {
    return Response.redirect(`https://forum.pattic.org${pathname}`, 301);
  }

  // If not a Discourse path, proceed to Ghost
  return fetch(request);
}