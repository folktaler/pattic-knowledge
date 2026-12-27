// What a reader sees when the knowledge site does not answer. The owner approved the words.
const PAGE = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>PATTIC will be back shortly</title>
<style>
body { max-width: 34rem; margin: 20vh auto 0; padding: 0 1.5rem; font: 1.125rem/1.6 system-ui, sans-serif; }
h1 { font-size: 1.75rem; line-height: 1.25; }
</style>
</head>
<body>
<h1>PATTIC will be back shortly</h1>
<p>We are fixing a problem. Please try again in a few minutes. The <a href="https://forum.pattic.org/">forum</a> and the <a href="https://library.pattic.org/">library</a> are open.</p>
</body>
</html>
`;

export function backSoon(method, { pathname, searchParams }) {
	// The page is for the addresses that a person opens.
	const plain = /^\/(api|mcp|static|knowledge-feed|browse\/suggest)(\/|$)|^\/knowledge-sitemap\.xml$/.test(pathname)
		|| searchParams.getAll('format').includes('json');
	const [type, body] = plain ? ['text/plain', '503 Service Unavailable\n'] : ['text/html', PAGE];
	return new Response(method === 'HEAD' ? null : body, {
		status: 503,
		headers: { 'Content-Type': `${type}; charset=utf-8`, 'Retry-After': '300', 'Cache-Control': 'no-store' },
	});
}
