// Which addresses of pattic.org this site answers. Every other one is Ghost's.
// The list is the table under "What the Worker sends here" in ../README.md; worker.test.mjs compares the two.

// The word with and without its last "/", and everything below that "/".
export const BELOW = ['answers', 'updates', 'deadlines', 'courses', 'concepts', 'law', 'contributors', 'browse', 'api', 'mcp', 'static'];
// The word with and without its last "/", and nothing below it.
export const PAGES = ['compliance-calendar', 'ask', 'contact', 'proudly-not-for-profit', 'saved', 'api-mcp', 'knowledge-feed'];
export const FILES = ['/knowledge-sitemap.xml', '/robots.txt'];

export function isOurs(method, { pathname, searchParams }) {
	// Ghost's unsubscribe, sign-in and payment links come back to the home page, and Ghost's script has to finish them.
	if (pathname === '/') return !searchParams.has('action') && !searchParams.has('stripe');
	if (pathname === '/newsletter/') return method === 'POST'; // Ghost has a page there.
	if (FILES.includes(pathname)) return true;
	const [, word, ...rest] = pathname.split('/');
	return BELOW.includes(word) || (PAGES.includes(word) && rest.join('/') === '');
}
