// deploy-worker.sh with stand-ins for npx and curl. Nothing leaves this computer.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, test } from 'node:test';

const SCRIPT = new URL('deploy-worker.sh', import.meta.url).pathname;
const GOOD = { token: 'the-token', account_id: 'the-account', zone_id: 'the-zone' };
const ROUTES = [{ id: 'other', pattern: 'pattic.org/x/*', script: 'other' }, { id: 'ours', pattern: 'pattic.org/*', script: 'pattic-router' }];
let home;

beforeEach(() => {
	home = mkdtempSync(join(tmpdir(), 'deploy-worker-'));
	for (const folder of ['bin', '_work']) mkdirSync(join(home, folder));
	const standIn = (name, body) => {
		writeFileSync(join(home, 'bin', name), `#!/bin/sh\n${body}\n`);
		chmodSync(join(home, 'bin', name), 0o755);
	};
	standIn('npx', `{ echo "npx $*"; ls -A "$HOME" | sed 's/^/in home: /'; env; } >> '${home}/calls'`);
	standIn('curl', `echo "curl $* < $(cat)" >> '${home}/calls'; cat '${home}/routes'`);
	writeFileSync(join(home, 'routes'), JSON.stringify({ result: ROUTES }));
});
afterEach(() => rmSync(home, { recursive: true }));

function run(command, keys) {
	if (keys !== undefined) writeFileSync(join(home, '_work/cloudflare-pattic.json'), typeof keys === 'string' ? keys : JSON.stringify(keys));
	const { NODE_TEST_CONTEXT, ...env } = process.env;
	const done = spawnSync(SCRIPT, [command], { encoding: 'utf8', env: { ...env, HOME: home, PATH: `${home}/bin:${env.PATH}`,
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
		for (const command of ['preview', 'preview-off', 'on', 'off']) {
			const { status, stderr, stdout, calls } = run(command, keys);
			assert.equal(status, 1, command);
			assert.match(stderr, /^No (token|account_id|zone_id) in .*cloudflare-pattic\.json\. Nothing was done\.\n$/);
			assert.equal(stdout + calls, '');
		}
	});
}

test('wrangler gets the token and the account from the file, an empty home folder and nothing else', () => {
	for (const [command, line] of [['on', 'deploy --env='], ['preview', 'deploy --env preview'], ['preview-off', 'delete --env preview']]) {
		rmSync(join(home, 'calls'), { force: true });
		const { status, stdout, stderr, calls } = run(command, GOOD);
		assert.equal(status, 0, stderr);
		assert.ok(calls.startsWith(`npx --yes wrangler@4.177.0 ${line} --env-file /dev/null\n`), calls);
		assert.match(calls, /^CLOUDFLARE_API_TOKEN=the-token$/m);
		assert.match(calls, /^CLOUDFLARE_ACCOUNT_ID=the-account$/m);
		assert.doesNotMatch(calls, /elsewhere|in home:/);
		const theirs = calls.match(/^HOME=(.*)$/m)[1];
		assert.notEqual(theirs, home);
		assert.equal(existsSync(theirs), false, 'it is removed afterwards');
		assert.doesNotMatch(stdout + stderr, /the-token/);
	}
});

test('off removes our route and no other', () => {
	const { status, stdout, stderr, calls } = run('off', GOOD);
	assert.equal(status, 0, stderr);
	const [list, remove, ...more] = calls.trim().split('\n');
	assert.match(list, /-H @- https:\/\/api\.cloudflare\.com\/client\/v4\/zones\/the-zone\/workers\/routes < Authorization: Bearer the-token$/);
	assert.match(remove, /-X DELETE https:\/\/api\.cloudflare\.com\/client\/v4\/zones\/the-zone\/workers\/routes\/ours < Authorization: Bearer the-token$/);
	assert.deepEqual(more, []);
	assert.doesNotMatch(stdout + stderr, /the-token/);
});

test('off says so when there is no route of ours', () => {
	writeFileSync(join(home, 'routes'), JSON.stringify({ result: ROUTES.slice(0, 1) }));
	const { status, stderr, calls } = run('off', GOOD);
	assert.equal(status, 1);
	assert.match(stderr, /has no route/);
	assert.doesNotMatch(calls, /DELETE/);
});

test('an unknown command does nothing', () => {
	const { status, stderr, calls } = run('deploy', GOOD);
	assert.equal(status, 1);
	assert.match(stderr, /^usage:/);
	assert.equal(calls, '');
});
