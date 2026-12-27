// node --test pattic/deploy/worker/worker.test.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, test } from 'node:test';

import { BELOW, FILES, FORUM, PAGES, isForums, isOurs } from './routes.mjs';
import worker from './worker.mjs';

const read = (name) => readFileSync(new URL(name, import.meta.url), 'utf8');
const ours = (path, method = 'GET') => isOurs(method, new URL(`https://pattic.org${path}`));
const TABLE = [...read('../README.md').split('### What the Worker sends here')[1].matchAll(/^\| `(\/.*?)` \| (.*?) \|$/gm)].map(([, path, match]) => ({ path, match }));

test('the lists are the table in the README, row by row', () => {
	const paths = (match) => TABLE.filter((row) => row.match === match).map((row) => row.path);
	assert.deepEqual(paths('and below'), BELOW.map((word) => `/${word}/`));
	assert.deepEqual(paths('exact, with and without the last `/`'), PAGES.map((word) => `/${word}/`));
	assert.deepEqual(paths('exact'), FILES);
	assert.deepEqual(paths('exact, only `GET` and `HEAD`, unless the query has `action` or `stripe`, or a `v` that starts with `modal-portal`'), ['/']);
	assert.deepEqual(paths('exact, and only `POST`: Ghost has a page there'), ['/newsletter/']);
	assert.equal(TABLE.length, BELOW.length + PAGES.length + FILES.length + 2, 'a row with a match this test does not know');
});

test('every word in the README is in urls.py or added to its list there', () => {
	const code = read('../../urls.py');
	const kinds = [...read('../../choices.py').match(/KIND_PATHS = \{(.*?)\}/s)[1].matchAll(/: '(.*?)'/g)].map(([, word]) => word);
	const words = new Set([...code.matchAll(/ path\('(.*?)'/g)].map(([, path]) => path.split('/')[0]));
	const added = code.match(/^OURS = .* - \{(.*?)\} \| \{(.*?)\}$/m);
	const names = (text) => [...text.matchAll(/'(.*?)'/g)].map(([, name]) => name);
	for (const word of [...kinds, ...names(added[2])]) words.add(word);
	for (const word of names(added[1])) words.delete(word);
	assert.deepEqual([...words].sort(), ['', ...BELOW, ...PAGES, ...FILES.map((file) => file.slice(1))].sort());
});

for (const { path, match } of TABLE) {
	test(`${path} (${match})`, () => {
		const method = path === '/newsletter/' ? 'POST' : 'GET';
		assert.equal(ours(path, method), true);
		assert.equal(ours(`${path}?utm_source=x&q=action`, method), true);
		if (path === '/' || path === '/newsletter/' || !path.endsWith('/')) return;
		const bare = path.slice(0, -1);
		assert.equal(ours(bare), true);
		assert.equal(ours(`${bare}?x=1`), true);
		const below = match === 'and below';
		for (const more of ['a', 'a/', 'a.pdf', 'a/b/']) assert.equal(ours(path + more), below, path + more);
		for (const like of [`${bare}s-post/`, `${bare}-something`, `${bare}.html`, `/topic${path}`, `/${path}`]) assert.equal(ours(like), false, like);
	});
}

test('look-alikes and the rest stay with Ghost', () => {
	for (const path of ['/feedback/', '/feed/', '/feed', '/lawyers/', '/lawyers-post', '/courses-something/', '/answers-to-questions/', '/contact-us/',
		'/asking/', '/statics/', '/stats/', '/apis/', '/newsletter', '/newsletter/x/', '/newsletters/', '/topic/newsletters/', '/topic/compliance-calendar/',
		'/december-2026-compliance-calendar-for-non-profits/', '/sitemap.xml', '/sitemap-posts.xml', '/rss/', '/ghost/', '/ghost/api/admin/site/',
		'/members/', '/members/api/member/', '/assets/built/index.css', '/content/images/a.png', '/public/cards.min.js', '/admin/', '/page/2/', '/p/x/',
		'/robots.txt/', '/knowledge-sitemap.xml/', '/knowledge-sitemap', '/Law/', '/%6Caw/', '//', '/law/../ghost/']) {
		assert.equal(ours(path), false, path);
		assert.equal(ours(path, 'POST'), false, `POST ${path}`);
	}
});

test('the home page is Ghost\'s only with action or stripe in the query', () => {
	for (const query of ['?action=unsubscribe&uuid=x', '?uuid=x&key=y&action=unsubscribe', '?action=signin&success=true', '?stripe=success', '?action', '?stripe=']) {
		assert.equal(ours(`/${query}`), false, query);
		assert.equal(ours(`/browse/${query}`), true, query);
	}
	for (const query of ['', '?', '?utm_source=x', '?ref=action', '?actions=1', '?transaction=1', '?q=stripe']) assert.equal(ours(`/${query}`), true, query);
});

test('the previews of Ghost\'s admin get Ghost\'s home page', () => {
	for (const method of ['POST', 'PUT', 'OPTIONS']) assert.equal(ours('/', method), false, method);
	assert.equal(ours('/', 'HEAD'), true);
	for (const query of ['?v=modal-portal-settings', '?v=modal-portal-offer&x=1', '?x=1&v=modal-portal-settings']) assert.equal(ours(`/${query}`), false, query);
	for (const query of ['?v=1', '?v=', '?v=x-modal-portal', '?w=modal-portal-settings']) assert.equal(ours(`/${query}`), true, query);
});

test('/newsletter/ is ours only for POST', () => {
	for (const method of ['GET', 'HEAD', 'OPTIONS', 'PUT']) assert.equal(ours('/newsletter/', method), false, method);
	assert.equal(ours('/newsletter/', 'POST'), true);
});

test('corrections to a record are ours', () => {
	for (const word of ['answers', 'updates', 'deadlines', 'courses', 'concepts']) assert.equal(ours(`/${word}/x/corrections/`, 'POST'), true, word);
});

test('the forum list is the one of the Worker before, and none of our addresses begins with one of them', () => {
	const list = read('legacy/pattic-org-forum.js').match(/discoursePaths = \[(.*?)\]/s)[1];
	assert.deepEqual(FORUM, [...list.matchAll(/'(.*?)'/g)].map(([, start]) => start));
	for (const path of ['/', '/newsletter/', ...FILES, ...[...BELOW, ...PAGES].flatMap((word) => [`/${word}`, `/${word}/`, `/${word}/t/x/`])]) {
		assert.equal(isForums({ pathname: path }), false, path);
		for (const start of FORUM) assert.equal(start.startsWith(path) && path !== '/', false, `${start} is below ${path}`);
	}
});

// The Worker itself, with fetch replaced.
const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

function answering(answer) {
	const calls = [];
	globalThis.fetch = async (request, init) => {
		calls.push({ request, init });
		return answer();
	};
	return calls;
}

for (const start of FORUM) {
	test(`${start} goes to the forum as before`, async () => {
		const calls = answering(() => new Response('x'));
		// The Worker before, run as it is, says what is right.
		let handler;
		new Function('addEventListener', read('legacy/pattic-org-forum.js'))((_, listener) => { handler = listener; });
		const before = (request) => new Promise((resolve) => handler({ request, respondWith: resolve }));
		for (const path of [start, `${start}x/12?page=2&q=a`, `${start}%20a//b`]) {
			for (const method of ['GET', 'HEAD', 'POST']) {
				const ask = () => new Request(`https://pattic.org${path}`, { method });
				const [got, old] = [await worker.fetch(ask()), await before(ask())];
				assert.equal(got.status, 301);
				assert.equal(got.headers.get('Location'), `https://forum.pattic.org${path.split('?')[0]}`);
				assert.deepEqual([got.status, [...got.headers]], [old.status, [...old.headers]]);
			}
		}
		assert.equal(calls.length, 0);
		for (const path of [`/x${start}`, start.slice(0, -1)]) {
			await worker.fetch(new Request(`https://pattic.org${path}`));
			assert.equal(calls.at(-1).request.url, `https://pattic.org${path}`, 'Ghost is asked');
		}
	});
}

test('a request for Ghost goes on as the same object, and its answer comes back as the same object', async () => {
	const request = new Request('https://pattic.org/lawyers/?a=1');
	const answer = new Response('Ghost');
	const calls = answering(() => answer);
	assert.equal(await worker.fetch(request), answer);
	assert.equal(calls.length, 1);
	assert.equal(calls[0].request, request);
	assert.equal(calls[0].init, undefined);
});

test('our request keeps method, path, query, headers, cookies and body, and carries the header', async () => {
	const answer = new Response('ours');
	const calls = answering(() => answer);
	const request = new Request('https://pattic.org/newsletter/?a=1&b=%20c+d', {
		method: 'POST', body: 'email=x%40example.org', headers: { Cookie: 'csrftoken=1; other=2', Origin: 'https://pattic.org', 'Content-Type': 'application/x-www-form-urlencoded', 'X-Pattic-Host': 'elsewhere.example' },
	});
	assert.equal(await worker.fetch(request), answer);
	const [{ request: sent, init }] = calls;
	assert.equal(sent.url, 'https://pattic.folktaler.com/newsletter/?a=1&b=%20c+d');
	assert.equal(sent.method, 'POST');
	assert.equal(sent.headers.get('X-Pattic-Host'), 'pattic.org');
	assert.equal(sent.headers.get('Cookie'), 'csrftoken=1; other=2');
	assert.equal(sent.headers.get('Origin'), 'https://pattic.org');
	assert.equal(sent.headers.get('Content-Type'), 'application/x-www-form-urlencoded');
	assert.equal(await sent.text(), 'email=x%40example.org');
	assert.deepEqual(init, { redirect: 'manual' });
});

test('a redirect is passed on, and names pattic.org', async () => {
	for (const [from, to] of [['/answers/', '/answers/'], ['https://pattic.folktaler.com/law/?a=1', 'https://pattic.org/law/?a=1'],
		['https://forum.pattic.org/t/1', 'https://forum.pattic.org/t/1'], ['https://pattic.folktaler.com.example/', 'https://pattic.folktaler.com.example/']]) {
		const headers = new Headers({ Location: from });
		headers.append('Set-Cookie', 'a=1; Path=/');
		headers.append('Set-Cookie', 'b=2; Path=/');
		answering(() => new Response(null, { status: 301, headers }));
		const got = await worker.fetch(new Request('https://pattic.org/answers'));
		assert.equal(got.status, 301);
		assert.equal(got.headers.get('Location'), to);
		assert.deepEqual(got.headers.getSetCookie(), ['a=1; Path=/', 'b=2; Path=/']);
	}
});

test('the site gives its cookies no domain, so none has to be rewritten', () => {
	for (const name of ['../../settings.py', '../../../grants/settings.py']) assert.doesNotMatch(read(name), /COOKIE_DOMAIN/);
});

const WORDS = 'We are fixing a problem. Please try again in a few minutes. The forum and the library are open.';

async function isBackSoon(got, method) {
	assert.equal(got.status, 503);
	assert.equal(got.headers.get('Retry-After'), '300');
	assert.equal(got.headers.get('Cache-Control'), 'no-store');
	assert.match(got.headers.get('Content-Type'), /^text\/html/);
	assert.equal(got.headers.has('X-Robots-Tag'), false);
	const page = await got.text();
	if (method === 'HEAD') return assert.equal(page, '');
	assert.match(page, /<html lang="en">/);
	assert.match(page, /<meta name="viewport"/);
	assert.equal(page.match(/<title>(.*?)<\/title>/)[1], 'PATTIC will be back shortly');
	assert.equal(page.match(/<h1>(.*?)<\/h1>/)[1], 'PATTIC will be back shortly');
	assert.equal(page.match(/<p>(.*?)<\/p>/)[1].replace(/<.*?>/g, ''), WORDS);
	assert.match(page, /<a href="https:\/\/forum\.pattic\.org\/">forum<\/a>/);
	assert.match(page, /<a href="https:\/\/library\.pattic\.org\/">library<\/a>/);
	assert.doesNotMatch(page, /<script|<link|<img|src=|url\(|@import/);
}

for (const method of ['GET', 'HEAD']) {
	test(`${method} gets the page that says we will be back when our site is down`, async (t) => {
		t.mock.method(console, 'error', () => {});
		const ask = (path) => worker.fetch(new Request(`https://pattic.org${path}`, { method }));
		for (const status of [502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 530]) {
			const calls = answering(() => new Response('down', { status, headers: { 'X-Robots-Tag': 'noindex, nofollow' } }));
			for (const path of ['/', '/browse/?q=json&format=', '/api-mcp/']) await isBackSoon(await ask(path), method);
			assert.equal(calls.length, 3, 'Ghost is not asked');
		}
		answering(() => { throw new TypeError('no connection'); });
		await isBackSoon(await ask('/'), method);
		assert.equal(console.error.mock.callCount(), 11 * 3 + 1);
	});
}

for (const method of ['GET', 'HEAD']) {
	test(`${method} gets Ghost's robots.txt, and a plain 503 for what no person opens, when our site is down`, async (t) => {
		t.mock.method(console, 'error', () => {});
		const down = [502, 503, 504, 522].map((status) => () => new Response('down', { status }));
		for (const fail of [...down, () => { throw new TypeError('no connection'); }]) {
			const ghosts = new Response('User-agent: *');
			const asked = [];
			globalThis.fetch = async (sent) => {
				asked.push(sent);
				return sent.url.startsWith('https://pattic.org/') ? ghosts : fail();
			};
			const request = new Request('https://pattic.org/robots.txt', { method });
			assert.equal(await worker.fetch(request), ghosts);
			assert.equal(asked.length, 2);
			assert.equal(asked[1], request);

			for (const path of ['/knowledge-sitemap.xml', '/api', '/api/', '/api/knowledge/x/', '/mcp/', '/static/web/site.css', '/knowledge-feed/', '/knowledge-feed',
				'/browse/suggest/?q=fcra', '/browse/suggest', '/answers/?format=json', '/browse/?q=x&format=json']) {
				asked.length = 0;
				const got = await worker.fetch(new Request(`https://pattic.org${path}`, { method }));
				assert.equal(asked.length, 1, 'Ghost is not asked');
				assert.equal(got.status, 503);
				assert.equal(got.headers.get('Retry-After'), '300');
				assert.equal(got.headers.get('Cache-Control'), 'no-store');
				assert.match(got.headers.get('Content-Type'), /^text\/plain/);
				assert.equal(await got.text(), method === 'HEAD' ? '' : '503 Service Unavailable\n');
			}
		}
	});
}

// A site that takes the request and never answers. The clock is the test's own.
function hanging(t) {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	t.mock.method(console, 'error', () => {});
	const calls = [];
	globalThis.fetch = (request, init) => {
		calls.push(init);
		return request.url.startsWith('https://pattic.org/') ? Promise.resolve(new Response('Ghost'))
			: new Promise((_, reject) => init.signal?.addEventListener('abort', () => reject(init.signal.reason)));
	};
	return calls;
}

test('a page that does not answer in 20 seconds becomes the back-soon page', async (t) => {
	hanging(t);
	for (const [path, method] of [['/', 'GET'], ['/', 'HEAD'], ['/law/fcra/', 'GET'], ['/api-mcp/', 'GET']]) {
		let got;
		const asking = worker.fetch(new Request(`https://pattic.org${path}`, { method })).then((answer) => { got = answer; });
		t.mock.timers.tick(19_999);
		await new Promise(setImmediate);
		assert.equal(got, undefined);
		t.mock.timers.tick(1);
		await asking;
		await isBackSoon(got, method);
	}
	const robots = worker.fetch(new Request('https://pattic.org/robots.txt'));
	t.mock.timers.tick(20_000);
	assert.equal(await (await robots).text(), 'Ghost');
});

test('PDFs, the API, MCP and other methods have no time limit', (t) => {
	const calls = hanging(t);
	for (const path of ['/answers/x.pdf', '/api', '/api/knowledge/', '/mcp/']) void worker.fetch(new Request(`https://pattic.org${path}`));
	for (const path of ['/newsletter/', '/ask/']) void worker.fetch(new Request(`https://pattic.org${path}`, { method: 'POST', body: 'a=1' }));
	assert.deepEqual(calls, Array(6).fill({ redirect: 'manual' }));
});

test('the time limit ends when the answer starts', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const calls = answering(() => new Response('ours'));
	await worker.fetch(new Request('https://pattic.org/'));
	t.mock.timers.tick(60_000);
	assert.equal(calls[0].init.signal.aborted, false);
});

for (const method of ['GET', 'HEAD']) {
	test(`${method} gets Ghost's robots.txt whenever ours is not a 200`, async (t) => {
		t.mock.method(console, 'error', () => {});
		for (const status of [204, 301, 400, 403, 404, 429, 500, 501, 503]) {
			const ghosts = new Response('User-agent: *');
			globalThis.fetch = async (sent) => sent.url.startsWith('https://pattic.org/') ? ghosts : new Response(null, { status });
			assert.equal(await worker.fetch(new Request('https://pattic.org/robots.txt?x=1', { method })), ghosts, status);
		}
	});
}

test('our robots.txt is used while our site is up', async () => {
	const own = new Response('ours');
	const calls = answering(() => own);
	assert.equal(await worker.fetch(new Request('https://pattic.org/robots.txt')), own);
	assert.equal(calls.length, 1);
});

test('our own error pages are passed on', async () => {
	for (const status of [400, 403, 404, 405, 500, 501]) {
		const own = new Response('our own page', { status });
		answering(() => own);
		assert.equal(await worker.fetch(new Request('https://pattic.org/law/x/')), own);
	}
});

test('a 503 for a PDF is our own page and is passed on, and any other failure is not', async (t) => {
	t.mock.method(console, 'error', () => {});
	const ask = (path) => worker.fetch(new Request(`https://pattic.org${path}`));
	const own = new Response('PDF not available', { status: 503 });
	answering(() => own);
	assert.equal(await ask('/answers/x.pdf?a=1'), own);
	assert.equal(console.error.mock.callCount(), 0);
	await isBackSoon(await ask('/answers/x/?a=.pdf'), 'GET');
	for (const status of [502, 504, 522]) {
		answering(() => new Response('down', { status }));
		await isBackSoon(await ask('/answers/x.pdf'), 'GET');
	}
});

test('other methods get the failure as it is, and a 502 when there is no answer', async (t) => {
	t.mock.method(console, 'error', () => {});
	const post = () => worker.fetch(new Request('https://pattic.org/newsletter/', { method: 'POST', body: 'a=1' }));
	for (const status of [500, 502, 503, 504, 522]) {
		const failed = new Response('down', { status });
		answering(() => failed);
		assert.equal(await post(), failed);
	}
	answering(() => { throw new TypeError('no connection'); });
	assert.equal((await post()).status, 502);
});

test('a failure of Ghost is left alone', async () => {
	const failed = new Response('Ghost is down', { status: 503 });
	answering(() => failed);
	assert.equal(await worker.fetch(new Request('https://pattic.org/lawyers/')), failed);
});

test('a preview shows our pages with noindex, and never asks Ghost', async (t) => {
	const calls = answering(() => new Response('ours'));
	const page = await worker.fetch(new Request('http://localhost:8787/law/'));
	assert.equal(page.headers.get('X-Robots-Tag'), 'noindex, nofollow');
	assert.equal(calls[0].request.url, 'https://pattic.folktaler.com/law/');
	const ghosts = await worker.fetch(new Request('https://pattic-router-preview.example.workers.dev/lawyers/'));
	assert.equal(await ghosts.text(), 'Ghost answers this address.\n');
	assert.equal(calls.length, 1);
	t.mock.method(console, 'error', () => {});
	const down = answering(() => new Response('down', { status: 502 }));
	assert.equal(await (await worker.fetch(new Request('http://localhost:8787/robots.txt'))).text(), 'Ghost answers this address.\n');
	assert.equal(down.length, 1);
	answering(() => new Response(null, { status: 302, headers: { Location: 'https://pattic.folktaler.com/law/' } }));
	assert.equal((await worker.fetch(new Request('http://localhost:8787/x/../law'))).headers.get('Location'), 'http://localhost:8787/law/');
});
