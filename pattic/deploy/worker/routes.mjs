// Which addresses of pattic.org this site answers. Every other one is Ghost's.
// The list is the table under "What the Worker sends here" in ../README.md; worker.test.mjs compares the two.

// The word with and without its last "/", and everything below that "/".
export const BELOW = ['answers', 'updates', 'deadlines', 'courses', 'concepts', 'law', 'contributors', 'browse', 'api', 'mcp', 'static'];
// The word with and without its last "/", and nothing below it.
export const PAGES = ['compliance-calendar', 'ask', 'contact', 'proudly-not-for-profit', 'jobs', 'saved', 'api-mcp', 'knowledge-feed'];
export const FILES = ['/knowledge-sitemap.xml', '/robots.txt'];

// The old addresses of the forum. The list and the rule are the ones of the Worker that held the route before: legacy/pattic-org-forum.js.
export const FORUM = ['/t/', '/c/', '/u/', '/g/', '/tags/', '/login', '/signup', '/search', '/latest/', '/top/', '/badges/', '/admin/'];
export const isForums = ({ pathname }) => FORUM.some((start) => pathname.startsWith(start));

export function isOurs(method, { pathname, searchParams }) {
	if (pathname === '/') {
		// Ghost's unsubscribe, sign-in and payment links come back to the home page, and Ghost's script has to finish them.
		// Ghost's admin makes its previews from the home page: with POST, or with ?v=modal-portal-….
		return ['GET', 'HEAD'].includes(method) && !searchParams.has('action') && !searchParams.has('stripe')
			&& !searchParams.get('v')?.startsWith('modal-portal');
	}
	if (pathname === '/newsletter/') return method === 'POST'; // Ghost has a page there.
	if (FILES.includes(pathname)) return true;
	const [, word, ...rest] = pathname.split('/');
	return BELOW.includes(word) || (PAGES.includes(word) && rest.join('/') === '');
}
