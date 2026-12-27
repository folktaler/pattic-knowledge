"""The test site's deploy files (pattic/deploy). The scripts run against stand-ins for ssh, docker and the rest."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, TestCase, override_settings

DEPLOY = Path(__file__).parent / 'deploy'
HOST = 'pattic.folktaler.com'
# Every stand-in writes its call down. ssh answers with thinkpad's memory or the box's record count.
STAND_IN = '''#!/bin/bash
name=$(basename "$0")
printf '%s %s\\n' "$name" "$*" >>"$CALLS"
case "$name $*" in
    ssh*thinkpad*) echo "Mem: 15000 0 0 0 0 $FREE" ;;
    ssh*"select count"*) echo "$RECORDS" ;;
    dig*) echo "$ADDRESS" ;;
    git*rev-parse*) echo abc1234 ;;
    git*archive*) tar -c -T /dev/null ;;
    docker*" build "*) exit "$BUILD_EXIT" ;;
    gh*) echo "$VISIBILITY" ;;
esac
'''


class ScriptTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / 'bin').mkdir()
        for name in ['ssh', 'scp', 'docker', 'dig', 'git', 'gh', 'curl', 'sleep']:
            path = self.folder / 'bin' / name
            path.write_text(STAND_IN)
            path.chmod(0o755)
        (self.folder / 'load.dump').write_text('dump')

    def script(self, name, *options, **answers):
        """Exit code, output and the commands that ran."""
        calls = self.folder / 'calls'
        calls.write_text('')
        env = {'FREE': '14000', 'RECORDS': '0', 'ADDRESS': '178.105.172.243', 'BUILD_EXIT': '0', 'VISIBILITY': 'private', **answers}
        done = subprocess.run(['bash', DEPLOY / name, *options], capture_output=True, text=True, timeout=60, env={
            **env, 'PATH': f'{self.folder / "bin"}:{os.environ["PATH"]}', 'HOME': str(self.folder), 'CALLS': str(calls),
            'PATTIC_DUMP': str(self.folder / 'load.dump')})
        return done.returncode, done.stdout + done.stderr, calls.read_text()

    def test_a_dry_run_contacts_nothing(self):
        for name in ['deploy.sh', 'load-data.sh']:
            code, output, calls = self.script(name, '--dry-run')
            self.assertEqual(code, 0, output)
            self.assertNotRegex(calls, '(?m)^(?!git .*rev-parse).', name)
        self.assertIn('drop schema public cascade', output)

    def test_an_unknown_option_is_refused(self):
        for name in ['deploy.sh', 'load-data.sh']:
            code, _, calls = self.script(name, '--dryrun')
            self.assertEqual((code, calls), (1, ''))

    def test_data_is_not_loaded_over_records(self):
        code, output, calls = self.script('load-data.sh', RECORDS='1498')
        self.assertEqual(code, 1)
        self.assertIn('already holds 1498 records', output)
        self.assertNotIn('scp', calls)
        self.assertNotIn('drop schema', calls)

    def test_data_is_not_loaded_when_the_count_is_unknown(self):
        for answer in ['', 'ERROR: relation does not exist']:
            for options in [[], ['--force']]:
                code, _, calls = self.script('load-data.sh', *options, RECORDS=answer)
                self.assertEqual(code, 1)
                self.assertNotIn('drop schema', calls)

    def test_a_load_makes_a_backup_first(self):
        for options, records in [([], '0'), (['--force'], '1498')]:
            _, output, calls = self.script('load-data.sh', *options, RECORDS=records)
            self.assertIn('drop schema', calls, output)
            self.assertLess(calls.index('pg_dump'), calls.index('drop schema'))

    def test_a_deploy_stops_at_the_first_failure(self):
        for answers, never in [({'ADDRESS': ''}, 'git'), ({'FREE': '8000'}, ' build '), ({'FREE': ''}, ' build '),
                               ({'BUILD_EXIT': '1'}, ' push '), ({'VISIBILITY': 'public'}, ' pull ')]:
            code, output, calls = self.script('deploy.sh', **answers)
            self.assertNotEqual(code, 0)
            self.assertIn('STOPPED', output)
            self.assertNotIn(never, calls, answers)
            self.assertNotIn('root@', calls, answers)

    def test_the_memory_a_build_needs_can_be_set_for_one_run(self):
        for free, setting, built in [('10300', {'PATTIC_BUILD_MB': '10300'}, True), ('10299', {'PATTIC_BUILD_MB': '10300'}, False),
                                     ('10300', {}, False), ('12000', {}, True)]:
            with self.subTest(free=free, setting=setting):
                # The build itself fails, so that nothing after it runs.
                self.assertEqual(' build ' in self.script('deploy.sh', FREE=free, BUILD_EXIT='1', **setting)[2], built)


class HostTests(TestCase):
    def test_settings_from_the_compose_file(self):
        compose = (DEPLOY / 'compose.yaml').read_text()
        self.assertNotRegex(compose, r'(?m)^\s+ports:|ANTHROPIC')
        site = compose.split('\n  pattic-knowledge:\n')[1]
        env = {key: value.strip("'") for key, value in re.findall(r'(?m)^      ([A-Z_]+): (.+)$', site)}
        names = ['DEBUG', 'ALLOWED_HOSTS', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE', 'SECURE_PROXY_SSL_HEADER', 'CSRF_TRUSTED_ORIGINS']
        code = f'import json; from pattic import settings; print(json.dumps([getattr(settings, name) for name in {names}]))'
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True, cwd=DEPLOY.parents[1], env={
            'PATH': os.environ['PATH'], 'DJANGO_SECRET_KEY': 'x', 'SECRETS_KEY': 'x', 'POSTGRES_PASSWORD': 'x', **env})
        self.assertEqual(json.loads(done.stdout), [
            False, [HOST, 'localhost'], True, True, ['HTTP_X_FORWARDED_PROTO', 'https'], [f'https://{HOST}']])

    @override_settings(ALLOWED_HOSTS=[HOST], SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'))
    def test_addresses_name_the_host_that_was_asked(self):
        headers = {'host': HOST, 'x-forwarded-proto': 'https'}
        self.assertContains(self.client.get('/browse/', headers=headers), f'<link rel="canonical" href="https://{HOST}/browse/">')
        sitemap = self.client.get('/sitemap.xml', headers=headers).content.decode()
        addresses = re.findall('<loc>(.*?)</loc>', sitemap)
        self.assertTrue(addresses)
        self.assertEqual([url for url in addresses if not url.startswith(f'https://{HOST}/')], [])
