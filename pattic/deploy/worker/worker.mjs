// Sends the addresses of the knowledge site to it, and leaves every other address of pattic.org with Ghost. See README.md.
import { isOurs } from './routes.mjs';

const PUBLIC_HOST = 'pattic.org';
const ORIGIN = 'https://pattic.folktaler.com';

export default {
	async fetch(request) {
		const url = new URL(request.url);
		// Only a preview has another host: the route is pattic.org/*.
		const preview = url.hostname !== PUBLIC_HOST;
		if (!isOurs(request.method, url)) {
			return preview ? new Response('Ghost answers this address.\n', { headers: { 'X-Robots-Tag': 'noindex, nofollow' } }) : fetch(request);
		}

		const asked = new Request(new URL(url.pathname + url.search, ORIGIN), request);
		asked.headers.set('X-Pattic-Host', PUBLIC_HOST); // Without it the site answers with noindex.
		let answer;
		try {
			answer = await fetch(asked, { redirect: 'manual' });
		} catch (error) {
			console.error(JSON.stringify({ message: 'The knowledge site did not answer', path: url.pathname, error: String(error) }));
			return new Response('502 Bad Gateway\n', { status: 502, headers: { 'Cache-Control': 'no-store' } });
		}

		const location = answer.headers.get('Location');
		const named = location?.startsWith(`${ORIGIN}/`);
		if (!named && !preview) return answer;
		answer = new Response(answer.body, answer); // The headers of the first one cannot be changed.
		if (named) answer.headers.set('Location', `https://${PUBLIC_HOST}${location.slice(ORIGIN.length)}`);
		if (preview) answer.headers.set('X-Robots-Tag', 'noindex, nofollow');
		return answer;
	},
};
