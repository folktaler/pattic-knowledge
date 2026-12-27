// Sends the addresses of the knowledge site to it, and leaves every other address of pattic.org with Ghost. See README.md.
import { backSoon } from './back-soon.mjs';
import { isForums, isOurs } from './routes.mjs';

const PUBLIC_HOST = 'pattic.org';
const ORIGIN = 'https://pattic.folktaler.com';
const TIME_LIMIT = 20_000; // Milliseconds until the answer starts.

// The site is down. Cloudflare answers with 520 to 530 itself when it cannot reach a server. A 404 or 500 is the site's own page.
const isDown = (status) => [502, 503, 504].includes(status) || (status >= 520 && status <= 530);

export default {
	async fetch(request) {
		const url = new URL(request.url);
		if (isForums(url)) return Response.redirect(`https://forum.pattic.org${url.pathname}`, 301); // Without the query, as before.

		// Only a preview has another host: the route is pattic.org/*.
		const preview = url.hostname !== PUBLIC_HOST;
		const askGhost = () => preview ? new Response('Ghost answers this address.\n', { headers: { 'X-Robots-Tag': 'noindex, nofollow' } }) : fetch(request);
		if (!isOurs(request.method, url)) return askGhost();

		const asked = new Request(new URL(url.pathname + url.search, ORIGIN), request);
		asked.headers.set('X-Pattic-Host', PUBLIC_HOST); // Without it the site answers with noindex.
		const reads = ['GET', 'HEAD'].includes(request.method);
		const robots = reads && url.pathname === '/robots.txt';
		const init = { redirect: 'manual' };
		let answer, problem, timer;
		// PDFs, the API and MCP may take longer.
		if (reads && !/^\/(api|mcp)(\/|$)|\.pdf$/.test(url.pathname)) {
			const limit = new AbortController();
			init.signal = limit.signal;
			timer = setTimeout(() => limit.abort(new Error('It did not answer in time')), TIME_LIMIT);
		}
		try {
			answer = await fetch(asked, init);
			// A 503 for a PDF is the site's own page: only the PDF service is down.
			if (robots ? answer.status !== 200 : isDown(answer.status) && !(answer.status === 503 && url.pathname.endsWith('.pdf'))) problem = `status ${answer.status}`;
		} catch (error) {
			answer = new Response('502 Bad Gateway\n', { status: 502, headers: { 'Cache-Control': 'no-store' } });
			problem = String(error);
		} finally {
			clearTimeout(timer); // The signal would also cut off a page that is still on its way to a slow reader.
		}
		if (problem) {
			console.error(JSON.stringify({ message: 'The knowledge site failed', path: url.pathname, problem }));
			if (reads) {
				// An error here would stop search engines on all of pattic.org, and Ghost has a robots.txt of its own.
				if (robots) return askGhost();
				answer = backSoon(request.method, url);
			}
		}

		const location = answer.headers.get('Location');
		const named = location?.startsWith(`${ORIGIN}/`);
		if (!named && !preview) return answer;
		answer = new Response(answer.body, answer); // The headers of the first one cannot be changed.
		if (named) answer.headers.set('Location', url.origin + location.slice(ORIGIN.length));
		if (preview) answer.headers.set('X-Robots-Tag', 'noindex, nofollow');
		return answer;
	},
};
