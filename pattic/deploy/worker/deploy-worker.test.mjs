// deploy-worker.sh with stand-ins for npx and curl. Nothing leaves this computer.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, test } from 'node:test';

const SCRIPT = new URL('deploy-worker.sh', import.meta.url).pathname;
const GOOD = { token: 'the-token', account_id: 'the-account', zone_id: 'the-zone' };
const OTHER = { id: 'other', pattern: 'pattic.org/x/*', script: 'other', request_limit_fail_open: false };
const held = (script, open = false) => ({ id: 'the-route', pattern: 'pattic.org/*', script, request_limit_fail_open: open });
const CODE = readFileSync(SCRIPT, 'utf8').match(/^CODE=\((.*?)\)/m)[1].split(' ');
const sha256 = (text) => createHash('sha256').update(text).digest('hex');
const HASH = sha256(CODE.map((file) => `${sha256(readFileSync(new URL(file, import.meta.url)))}  ${file}\n`).join(''));
let home;

beforeEach(() => {
	home = mkdtempSync(join(tmpdir(), 'deploy-worker-'));
	for (const folder of ['bin', '_work']) mkdirSync(join(home, folder));
	const standIn = (name, body, program = '/bin/sh') => {
		writeFileSync(join(home, 'bin', name), `#!${program}\n${body}\n`);
		chmodSync(join(home, 'bin', name), 0o755);
	};
	// wrangler: notes how it was called, and uploads what the file "upload" says. Its output file is read like the real one's.
	standIn('npx', `{ echo "npx $*"; ls -A "$HOME" | sed 's/^/in home: /'; echo "stdin: [$(cat)]"; env; } >> '${home}/calls'
		case "$*" in *deploy*) cat '${home}/upload' > "$WRANGLER_OUTPUT_FILE_PATH";; esac`);
	standIn('sleep', `echo "$1" >> '${home}/sleeps'; if [ -f '${home}/meanwhile' ]; then cp '${home}/meanwhile' '${home}/routes'; fi`);
	before(404, NOT_THERE);
	uploads('new');
	// Cloudflare: one file with the routes, which PUT changes.
	standIn('curl', `
		const fs = require('fs'), args = process.argv.slice(2), file = '${home}/routes';
		fs.appendFileSync('${home}/calls', 'curl ' + args.join(' ') + ' < ' + fs.readFileSync(0, 'utf8') + '\\n');
		if (args.at(-1).includes('/workers/workers/pattic-router/versions/')) { // A version with its tag. Without the file "version" it fails.
			if (!fs.existsSync('${home}/version')) process.exit(22);
			return console.log(fs.readFileSync('${home}/version', 'utf8'));
		}
		if (args.at(-1).includes('/workers/workers/')) { // The preview: "preview" has the answer to DELETE, then those to GET. The last one stays.
			const answers = JSON.parse(fs.readFileSync('${home}/preview', 'utf8'));
			const [status, body] = answers.length > 1 ? answers.shift() : answers[0];
			fs.writeFileSync('${home}/preview', JSON.stringify(answers));
			if (status === 'fails') process.exit(28);
			return process.stdout.write(body + '\\n' + status);
		}
		if (args.includes('-w')) return process.stdout.write(fs.readFileSync('${home}/before', 'utf8')); // The question before the upload.
		if (args.at(-1).endsWith('/deployments')) {
			const answers = JSON.parse(fs.readFileSync('${home}/deployments', 'utf8'));
			const answer = answers.length > 1 ? answers.shift() : answers[0];
			fs.writeFileSync('${home}/deployments', JSON.stringify(answers));
			if (answer === 'fails') process.exit(22);
			return console.log(JSON.stringify(answer));
		}
		const { result } = JSON.parse(fs.readFileSync(file, 'utf8'));
		if (args.includes('PUT')) {
			if (fs.existsSync('${home}/refuse')) process.exit(22);
			const id = args.at(-1).split('/').at(-1);
			const sent = JSON.parse(args[args.indexOf('--data') + 1]);
			fs.writeFileSync(file, JSON.stringify({ result: result.map((route) => route.id === id ? { id, ...sent } : route) }));
		}
		console.log(fs.readFileSync(file, 'utf8'));`, process.execPath);
	cloudflareHas(OTHER, held('pattic-org-forum'));
});
afterEach(() => rmSync(home, { recursive: true }));

const cloudflareHas = (...result) => writeFileSync(join(home, 'routes'), JSON.stringify({ result }));
const SESSION = JSON.stringify({ type: 'wrangler-session', version: 1 });
// What wrangler says it uploaded, and what Cloudflare says it runs. Cloudflare lists an older deployment too.
function uploads(version, running = [{ version_id: version, percentage: 100 }], worker) {
	const names = worker ? [worker] : ['pattic-router', 'pattic-router-preview'];
	const lines = version === undefined ? [] : names.map((worker_name) => JSON.stringify({ type: 'deploy', version: 1, worker_name, version_id: version }));
	writeFileSync(join(home, 'upload'), [SESSION, ...lines, ''].join('\n'));
	thenAnswers(deployed(running));
}
const OLD = { created_on: '2026-12-27T10:00:00Z', versions: [{ version_id: 'old', percentage: 100 }] };
const deployed = (versions) => ({ result: { deployments: [{ created_on: '2026-12-28T10:00:00.5Z', versions }, OLD] } });
// Cloudflare's answers about the deployments after the upload, in order. The last one stays.
const thenAnswers = (...answers) => writeFileSync(join(home, 'deployments'), JSON.stringify(answers));
// Its answer before the upload.
const NOT_THERE = { result: null, success: false, errors: [{ code: 10007, message: 'This Worker does not exist on your account.' }] };
const before = (status, body) => writeFileSync(join(home, 'before'), `${typeof body === 'string' ? body : JSON.stringify(body)}\n${status}`);
const routes = () => JSON.parse(readFileSync(join(home, 'routes'), 'utf8')).result;

function run(command, keys) {
	if (keys !== undefined) writeFileSync(join(home, '_work/cloudflare-pattic.json'), typeof keys === 'string' ? keys : JSON.stringify(keys));
	const { NODE_TEST_CONTEXT, ...env } = process.env;
	const done = spawnSync(SCRIPT, [command], { encoding: 'utf8', input: 'yes', env: { ...env, HOME: home, PATH: `${home}/bin:${env.PATH}`,
		CLOUDFLARE_API_TOKEN: 'elsewhere', CLOUDFLARE_API_KEY: 'elsewhere', CLOUDFLARE_EMAIL: 'elsewhere', CF_API_TOKEN: 'elsewhere', XDG_CONFIG_HOME: '/elsewhere' } });
	const calls = join(home, 'calls');
	return { ...done, calls: existsSync(calls) ? readFileSync(calls, 'utf8') : '' };
}

const BAD = { 'no file': undefined, 'an empty file': '', 'no JSON': 'the-token' };
for (const name of Object.keys(GOOD)) {
	const { [name]: _, ...rest } = GOOD;
	BAD[`no ${name}`] = rest;
	for (const value of ['', ' ', null, 5]) BAD[`${name}: ${JSON.stringify(value)}`] = { ...GOOD, [name]: value };
}
for (const [what, keys] of Object.entries(BAD)) {
	test(`stops before npx and curl with ${what}`, () => {
		for (const command of ['status', 'preview', 'preview-off', 'upload', 'on', 'off']) {
			const { status, stderr, stdout, calls } = run(command, keys);
			assert.equal(status, 1, command);
			assert.match(stderr, /^No (token|account_id|zone_id) in .*cloudflare-pattic\.json\. Nothing was done\.\n$/);
			assert.equal(stdout + calls, '');
		}
	});
}

test('wrangler gets the token and the account from the file, an empty home folder and nothing else', () => {
	for (const [command, line] of [['on', `deploy --strict --tag ${HASH} --env=`], ['upload', `deploy --strict --tag ${HASH} --env=`], ['preview', `deploy --strict --tag ${HASH} --env=preview`]]) {
		rmSync(join(home, 'calls'), { force: true });
		const { status, stdout, stderr, calls } = run(command, GOOD);
		assert.equal(status, 0, stderr);
		assert.ok(calls.includes(`npx --yes wrangler@4.177.0 ${line} --env-file /dev/null\n`), calls);
		assert.equal(calls.split('npx --yes').length, 2);
		assert.match(calls, /^CLOUDFLARE_API_TOKEN=the-token$/m);
		assert.match(calls, /^CLOUDFLARE_ACCOUNT_ID=the-account$/m);
		assert.doesNotMatch(calls, /elsewhere|in home:/);
		const theirs = calls.match(/^HOME=(.*)$/m)[1];
		assert.notEqual(theirs, home);
		assert.equal(existsSync(theirs), false, 'it is removed afterwards');
		assert.doesNotMatch(stdout + stderr, /the-token/);
	}
});

test('the hash covers every file that goes into the Worker', () => {
	const seen = new Set(['wrangler.jsonc']);
	const add = (file) => {
		seen.add(file);
		for (const [, next] of readFileSync(new URL(file, import.meta.url), 'utf8').matchAll(/from '\.\/(.+?)'/g)) if (!seen.has(next)) add(next);
	};
	add(JSON.parse(readFileSync(new URL('wrangler.jsonc', import.meta.url), 'utf8').replace(/^\s*\/\/.*$/gm, '')).main);
	assert.deepEqual([...seen].sort(), [...CODE].sort());
});

const line = (when, script, open = false) => `${when}: the route pattic.org/* is held by ${script} (fail open: ${open})`;
const PUT = /^curl -fsS --max-time 30 -H @- -X PUT -H Content-Type: application\/json --data (\{.*\}) https:\/\/api\.cloudflare\.com\/client\/v4\/zones\/the-zone\/workers\/routes\/the-route < Authorization: Bearer the-token$/m;

test('status shows who holds the route and changes nothing', () => {
	for (const script of ['pattic-org-forum', 'pattic-router', 'another']) {
		rmSync(join(home, 'calls'), { force: true });
		cloudflareHas(OTHER, held(script, true));
		const { status, stdout, calls } = run('status', GOOD);
		assert.equal(status, 0);
		assert.equal(stdout, `${line('Now', script, true)}\n`);
		assert.equal(calls, 'curl -fsS --max-time 30 -H @- https://api.cloudflare.com/client/v4/zones/the-zone/workers/routes < Authorization: Bearer the-token\n');
	}
});

test('on uploads first, then gives our Worker the route that is there', () => {
	cloudflareHas(OTHER, held('pattic-org-forum', true));
	const { status, stdout, stderr, calls } = run('on', GOOD);
	assert.equal(status, 0, stderr);
	assert.ok(stdout.startsWith(`${line('Before', 'pattic-org-forum', true)}\n`));
	assert.ok(stdout.endsWith(`${line('After', 'pattic-router', true)}\n`));
	assert.deepEqual(JSON.parse(calls.match(PUT)[1]), { pattern: 'pattic.org/*', script: 'pattic-router', request_limit_fail_open: true });
	assert.ok(calls.indexOf('npx --yes') < calls.search(PUT));
	assert.deepEqual(routes(), [OTHER, held('pattic-router', true)]);
	assert.doesNotMatch(calls, /DELETE|POST/);
	assert.doesNotMatch(stdout + stderr, /the-token/);
});

test('on uploads again and leaves the route when it is ours already', () => {
	cloudflareHas(held('pattic-router'));
	const { status, stdout, calls } = run('on', GOOD);
	assert.equal(status, 0);
	assert.ok(stdout.endsWith(`${line('After', 'pattic-router')}\n`));
	assert.match(calls, /npx --yes/);
	assert.doesNotMatch(calls, PUT);
});

test('on leaves the route when the upload fails', () => {
	writeFileSync(join(home, 'bin/npx'), '#!/bin/sh\nexit 1\n');
	const { status, calls } = run('on', GOOD);
	assert.equal(status, 1);
	assert.doesNotMatch(calls, PUT);
	assert.deepEqual(routes(), [OTHER, held('pattic-org-forum')]);
});

test('on and preview stop when wrangler ends well without an upload that Cloudflare runs', () => {
	const old = [{ version_id: 'old', percentage: 100 }];
	for (const [what, says] of [
		[[undefined, old], /uploaded no version/], [[null, old], /uploaded no version/], [['', old], /uploaded no version/],
		[['new', undefined, 'another-worker'], /uploaded no version/], [['new', old], /did not confirm/],
		[['new', [{ version_id: 'new', percentage: 10 }, { version_id: 'old', percentage: 90 }]], /did not confirm/],
	]) {
		for (const command of ['on', 'preview']) {
			uploads(...what);
			const { status, stdout, stderr, calls } = run(command, GOOD);
			assert.equal(status, 1, `${command} ${JSON.stringify(what)}`);
			assert.match(stderr, says);
			assert.doesNotMatch(calls, /-X PUT/);
			assert.doesNotMatch(stdout, /^After/m);
			assert.deepEqual(routes(), [OTHER, held('pattic-org-forum')]);
		}
	}
	writeFileSync(join(home, 'bin/npx'), '#!/bin/sh\nexit 0\n'); // Not even an output file.
	assert.equal(run('on', GOOD).status, 1);
	assert.deepEqual(routes(), [OTHER, held('pattic-org-forum')]);
});

test('on and preview upload nothing during a rollout, or when Cloudflare does not say what it runs', () => {
	const split = [{ version_id: 'a', percentage: 10 }, { version_id: 'b', percentage: 90 }];
	for (const [status, body, says] of [
		[200, deployed(split), /between 2 versions/], [200, 'no JSON', /did not say/], [200, {}, /did not say/], [200, deployed(null), /did not say/], [404, 'no JSON', /did not say/],
		[404, { errors: [{ code: 7003 }] }, /did not say/], [403, NOT_THERE, /did not say/], [500, deployed(split), /did not say/], ['000', '', /did not say/],
	]) {
		for (const command of ['on', 'preview']) {
			rmSync(join(home, 'calls'), { force: true });
			before(status, body);
			const { status: code, stderr, calls } = run(command, GOOD);
			assert.equal(code, 1, `${command} ${status} ${JSON.stringify(body)}`);
			assert.match(stderr, says);
			assert.match(stderr, /Nothing was uploaded\.\n$/);
			assert.doesNotMatch(calls, /npx --yes|-X PUT/);
		}
	}
});

test('on and preview go on when the Worker is not there yet, has no deployment, or runs one version', () => {
	for (const [status, body] of [[404, NOT_THERE], [200, { result: { deployments: [] } }], [200, { result: { deployments: [OLD] } }],
		[200, { result: { deployments: [{ created_on: '2026-12-26T10:00:00Z', versions: [{}, {}] }, OLD] } }]]) {
		for (const command of ['on', 'preview']) {
			before(status, body);
			assert.equal(run(command, GOOD).status, 0, `${command} ${JSON.stringify(body)}`);
		}
	}
});

test('a failed or late answer after the upload is asked for again, 5 times in all', () => {
	const late = { result: { deployments: [OLD] } };
	const good = deployed([{ version_id: 'new', percentage: 100 }]);
	const asked = (calls) => calls.split('\n').filter((call) => call.startsWith('curl -fsS') && call.includes('/pattic-router/deployments <')).length;
	for (const answers of [['fails', good], [late, good], ['fails', late, 'fails', late, good]]) {
		rmSync(join(home, 'calls'), { force: true });
		cloudflareHas(held('pattic-org-forum'));
		thenAnswers(...answers);
		const { status, stdout, calls } = run('on', GOOD);
		assert.equal(status, 0);
		assert.equal(asked(calls), answers.length);
		assert.ok(stdout.endsWith(`${line('After', 'pattic-router')}\n`));
	}
	for (const answers of [['fails'], [late], ['fails', 'fails', 'fails', 'fails', 'fails', good]]) {
		rmSync(join(home, 'calls'), { force: true });
		cloudflareHas(held('pattic-org-forum'));
		thenAnswers(...answers);
		const { status, stderr, calls } = run('on', GOOD);
		assert.equal(status, 1);
		assert.equal(asked(calls), 5);
		assert.match(stderr, /The upload of pattic-router succeeded, version new, .* The route was not moved\./);
		assert.deepEqual(routes(), [held('pattic-org-forum')]);
	}
});

test('wrangler cannot ask anything during an upload, and the check asks Cloudflare about the right Worker', () => {
	for (const [command, name] of [['on', 'pattic-router'], ['preview', 'pattic-router-preview']]) {
		rmSync(join(home, 'calls'), { force: true });
		cloudflareHas(held('pattic-org-forum'));
		const { status, stdout, calls } = run(command, GOOD);
		assert.equal(status, 0);
		assert.match(calls, /^stdin: \[\]$/m);
		assert.ok(calls.includes(`https://api.cloudflare.com/client/v4/accounts/the-account/workers/scripts/${name}/deployments < Authorization`));
		assert.ok(stdout.includes(`Cloudflare runs version new of ${name}.\n`));
	}
});

const GONE = [404, JSON.stringify(NOT_THERE)];
const DELETED = [200, JSON.stringify({ result: null, success: true, errors: [] })];
const STILL = [200, JSON.stringify({ result: { name: 'pattic-router-preview' }, success: true, errors: [] })];
const previewAnswers = (...answers) => writeFileSync(join(home, 'preview'), JSON.stringify(answers));
const asks = (calls) => calls.trim().split('\n');

test('preview-off deletes the preview only, without wrangler, and checks that it is gone', () => {
	const url = 'https://api.cloudflare.com/client/v4/accounts/the-account/workers/workers/pattic-router-preview < Authorization: Bearer the-token';
	// Also when it was gone already, when the answer to the delete is lost, and when Cloudflare needs a moment.
	for (const answers of [[DELETED, GONE], [GONE, GONE], [['fails'], GONE], [DELETED, STILL, ['fails'], [500, 'no JSON'], STILL, GONE]]) {
		rmSync(join(home, 'calls'), { force: true });
		previewAnswers(...answers);
		const { status, stdout, stderr, calls } = run('preview-off', GOOD);
		assert.equal(status, 0, stderr);
		assert.equal(stdout, 'pattic-router-preview is gone.\n');
		const [first, ...rest] = asks(calls);
		assert.match(first, /^curl .* -X DELETE /);
		assert.ok(first.endsWith(url));
		assert.equal(rest.length, answers.length - 1);
		for (const call of rest) assert.ok(call.startsWith('curl ') && call.endsWith(url) && !call.includes('-X'), call);
		assert.deepEqual(routes(), [OTHER, held('pattic-org-forum')]);
	}
});

test('preview-off fails when Cloudflare does not say that the preview is gone', () => {
	const refused = [403, JSON.stringify({ errors: [{ code: 10000, message: 'Authentication error' }] })];
	for (const [answers, says] of [[[DELETED, STILL], /is gone\. Its answer to the delete: .*"success":true/], [[refused, refused], /Authentication error/], [[['fails']], /delete: none/],
		[[DELETED, [404, 'no JSON']], /did not confirm/], [[DELETED, [404, JSON.stringify({ errors: [{ code: 7003 }] })]], /did not confirm/], [[DELETED, [500, GONE[1]]], /did not confirm/]]) {
		rmSync(join(home, 'calls'), { force: true });
		previewAnswers(...answers);
		const { status, stdout, stderr, calls } = run('preview-off', GOOD);
		assert.equal(status, 1);
		assert.match(stderr, says);
		assert.equal(stdout, '');
		assert.equal(asks(calls).length, 6);
		assert.doesNotMatch(stderr, /the-token/);
	}
});

// Cloudflare runs version "ready", uploaded this many seconds ago with this tag.
function runs(seconds, tag, percentage = 100) {
	const created_on = new Date(Date.now() - seconds * 1000).toISOString();
	before(200, { result: { deployments: [OLD0, { created_on, versions: [{ version_id: 'ready', percentage }] }] } });
	writeFileSync(join(home, 'version'), JSON.stringify({ result: { id: 'ready', annotations: tag === undefined ? undefined : { 'workers/tag': tag } } }));
}
const OLD0 = { created_on: '2026-01-01T10:00:00Z', versions: [{ version_id: 'old', percentage: 100 }] };
const slept = () => existsSync(join(home, 'sleeps')) ? readFileSync(join(home, 'sleeps'), 'utf8').trim().split('\n').map(Number) : [];

test('upload uploads with the same checks as on and never asks for or moves the route', () => {
	const { status, stdout, stderr, calls } = run('upload', GOOD);
	assert.equal(status, 0, stderr);
	assert.ok(stdout.endsWith('Cloudflare runs version new of pattic-router.\n'));
	assert.doesNotMatch(calls, /workers\/routes|-X|preview/);
	assert.deepEqual(slept(), []);
	before(200, deployed([{ version_id: 'a', percentage: 10 }, { version_id: 'b', percentage: 90 }]));
	assert.match(run('upload', GOOD).stderr, /between 2 versions/);
	before(404, NOT_THERE);
	uploads('new', [{ version_id: 'old', percentage: 100 }]);
	assert.match(run('upload', GOOD).stderr, /did not confirm/);
	assert.deepEqual(routes(), [OTHER, held('pattic-org-forum')]);
});

test('on waits 120 seconds after its own upload, and says so', () => {
	const { status, stdout, calls } = run('on', GOOD);
	assert.equal(status, 0);
	assert.equal(slept().length, 1);
	assert.ok(slept()[0] >= 118 && slept()[0] <= 120, slept());
	assert.match(stdout, /^Waiting 1\d\d seconds before the route moves/m);
	assert.match(calls, PUT);
});

test('on uploads nothing and moves the route at once when Cloudflare runs this code already', () => {
	runs(3600, HASH);
	const { status, stdout, stderr, calls } = run('on', GOOD);
	assert.equal(status, 0, stderr);
	assert.match(stdout, /^pattic-router runs this code already, version ready\. Nothing was uploaded\.$/m);
	assert.doesNotMatch(stdout, /Waiting/);
	assert.doesNotMatch(calls, /npx --yes/);
	assert.ok(calls.includes('/accounts/the-account/workers/workers/pattic-router/versions/ready < Authorization'));
	assert.match(calls, PUT);
	assert.deepEqual(slept(), []);
	assert.deepEqual(routes(), [OTHER, held('pattic-router')]);
});

test('on waits for the rest of the 120 seconds when this code was uploaded just before', () => {
	runs(50, HASH);
	const { status, calls } = run('on', GOOD);
	assert.equal(status, 0);
	assert.doesNotMatch(calls, /npx --yes/);
	assert.equal(slept().length, 1);
	assert.ok(slept()[0] > 40 && slept()[0] <= 70, slept());
});

test('on uploads and waits when the running code is another, or Cloudflare does not say which', () => {
	for (const prepare of [() => runs(3600, 'another'), () => runs(3600), () => runs(3600, HASH, 50), () => { runs(3600, HASH); rmSync(join(home, 'version')); }]) {
		for (const file of ['calls', 'sleeps']) rmSync(join(home, file), { force: true });
		cloudflareHas(held('pattic-org-forum'));
		prepare();
		const { status, stderr, calls } = run('on', GOOD);
		assert.equal(status, 0, stderr);
		assert.match(calls, /npx --yes/);
		assert.ok(slept()[0] >= 118, slept());
	}
});

test('on does not wait when our Worker holds the route already', () => {
	cloudflareHas(held('pattic-router'));
	assert.equal(run('on', GOOD).status, 0);
	assert.deepEqual(slept(), []);
});

test('on leaves the route when another Worker got it during the wait', () => {
	writeFileSync(join(home, 'meanwhile'), JSON.stringify({ result: [held('another')] }));
	const { status, stderr, calls } = run('on', GOOD);
	assert.equal(status, 1);
	assert.match(stderr, /neither/);
	assert.doesNotMatch(calls, /-X PUT/);
});

test('off gives the same route back and removes nothing', () => {
	cloudflareHas(OTHER, held('pattic-router', true));
	const { status, stdout, stderr, calls } = run('off', GOOD);
	assert.equal(status, 0, stderr);
	assert.equal(stdout, `${line('Before', 'pattic-router', true)}\n${line('After', 'pattic-org-forum', true)}\n`);
	assert.deepEqual(routes(), [OTHER, held('pattic-org-forum', true)]);
	assert.doesNotMatch(calls, /DELETE|POST|npx/);
});

test('on and off stop when another Worker or none holds the route, or there is no route', () => {
	for (const [result, says] of [[held('another'), /neither/], [{ ...held(), script: undefined }, /neither/], [OTHER, /has no route/]]) {
		for (const command of ['on', 'off']) {
			rmSync(join(home, 'calls'), { force: true });
			cloudflareHas(result);
			const { status, stderr, calls } = run(command, GOOD);
			assert.equal(status, 1);
			assert.match(stderr, says);
			assert.doesNotMatch(calls, /-X PUT|npx/);
		}
	}
});

test('a refused change fails loudly', () => {
	writeFileSync(join(home, 'refuse'), '');
	const { status, stdout } = run('on', GOOD);
	assert.notEqual(status, 0);
	assert.doesNotMatch(stdout, /^After/m);
});

test('an unknown command does nothing', () => {
	const { status, stderr, calls } = run('deploy', GOOD);
	assert.equal(status, 1);
	assert.match(stderr, /^usage:/);
	assert.equal(calls, '');
});
