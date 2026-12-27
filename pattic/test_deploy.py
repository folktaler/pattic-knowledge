"""The test site's deploy files (pattic/deploy). The scripts run against stand-ins for ssh, docker and the rest."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, TestCase, override_settings

DEPLOY = Path(__file__).parent / 'deploy'
HOST = 'pattic.folktaler.com'
# Every stand-in writes its call down. ssh answers with thinkpad's memory or with what the site holds: records, job listings
# and accounts.
STAND_IN = '''#!/bin/bash
name=$(basename "$0")
printf '%s %s\\n' "$name" "$*" >>"$CALLS"
case "$name $*" in ssh*root@*) cat >/dev/null ;; curl*--config*) cat >>"$CALLS" ;; esac
case "$name $*" in
    ssh*thinkpad*) echo "Mem: 15000 0 0 0 0 $FREE" ;;
    ssh*"select count"*) echo "$RECORDS" ;;
    ssh*PATTIC_INDEXING*) echo "$SAYS" ;;
    dig*) echo "$ADDRESS" ;;
    git*rev-parse*) echo abc1234 ;;
    git*archive*) tar -c -T /dev/null ;;
    docker*" build "*) exit "$BUILD_EXIT" ;;
    gh*) echo "$VISIBILITY" ;;
    curl*)
        page=/dev/null headers=/dev/null args=$*
        while [ $# -gt 0 ]; do
            case $1 in -o) page=$2 ;; -D) headers=$2 ;; https:*) url=$1 ;; esac
            shift
        done
        case $url in *"$BAD_PATH") code=$CODE robots=$ROBOTS text=$PAGE ;; *) code=200 robots='x-robots-tag: noindex, nofollow' text= ;; esac
        case "$args" in *'-H X-Pattic-Host: pattic.org '*) robots=$WORKER_ROBOTS ;; esac
        # As after a second try: curl keeps the headers of both answers.
        printf 'HTTP/2 502\\r\\nx-robots-tag: noindex, nofollow\\r\\n\\r\\nHTTP/2 %s\\r\\n%s\\r\\n\\r\\n' "$code" "$robots" >"$headers"
        echo "${text:-PATTIC <link href=\\"/static/a.css\\"> <loc>https://pattic.folktaler.com/</loc> <a href=\\"https://github.com/folktaler/pattic-knowledge\\">}" >"$page"
        case "$args" in *--config*) ;; *" https://pattic.folktaler.com/") code=$NO_LOGIN ;; esac
        printf %s "$code"
        ;;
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
        (self.folder / '_work').mkdir()
        (self.folder / '_work/typst_pattic.json').write_text('{"key": "x"}')

    def script(self, name, *options, folder=DEPLOY, **answers):
        """Exit code, output and the commands that ran."""
        calls = self.folder / 'calls'
        calls.write_text('')
        env = {'FREE': '14000', 'RECORDS': '0 0 0', 'ADDRESS': '178.105.172.243', 'BUILD_EXIT': '0', 'VISIBILITY': 'private',
               'BAD_PATH': 'none', 'NO_LOGIN': '401', 'CODE': '200', 'ROBOTS': 'x-robots-tag: noindex, nofollow', 'PAGE': '', 'SAYS': '- False', 'WORKER_ROBOTS': '', **answers}
        done = subprocess.run(['bash', folder / name, *options], capture_output=True, text=True, timeout=60, env={
            **env, 'PATH': f'{self.folder / "bin"}:{os.environ["PATH"]}', 'HOME': str(self.folder), 'CALLS': str(calls),
            'PATTIC_DUMP': str(self.folder / 'load.dump')})
        return done.returncode, done.stdout + done.stderr, calls.read_text()

    def test_a_dry_run_contacts_nothing(self):
        for name in ['deploy.sh', 'load-data.sh']:
            code, output, calls = self.script(name, '--dry-run')
            self.assertEqual(code, 0, output)
            self.assertNotRegex(calls, '(?m)^(?!git .*rev-parse).', name)
        self.assertIn('create database pattic_new', output)

    def test_an_unknown_option_is_refused(self):
        for name in ['deploy.sh', 'load-data.sh']:
            code, _, calls = self.script(name, '--dryrun')
            self.assertEqual((code, calls), (1, ''))

    def test_data_is_not_loaded_over_what_the_site_holds(self):
        for held, said in [('1498 314 0', '1498 records'), ('0 0 1', '1 accounts'), ('0 3 0', '3 job listings')]:
            code, output, calls = self.script('load-data.sh', RECORDS=held)
            self.assertEqual(code, 1, held)
            self.assertIn(said, output)
            self.assertNotIn('scp', calls)
            self.assertNotIn('create database', calls)

    def test_data_is_not_loaded_when_the_count_is_unknown(self):
        for answer in ['', '0', 'ERROR: relation does not exist']:
            for options in [[], ['--force']]:
                code, _, calls = self.script('load-data.sh', *options, RECORDS=answer)
                self.assertEqual(code, 1)
                self.assertNotIn('create database', calls)

    def test_a_load_makes_a_backup_first(self):
        for options, records in [([], '0 0 0'), (['--force'], '1498 314 2')]:
            _, output, calls = self.script('load-data.sh', *options, RECORDS=records)
            self.assertIn('create database', calls, output)
            self.assertLess(calls.index('pg_dump'), calls.index('create database'))

    def test_the_loaded_data_is_ready_before_it_replaces_what_the_site_holds(self):
        _, output, _ = self.script('load-data.sh', '--dry-run')
        self.assertNotIn('drop schema', output)
        self.assertLess(output.index('setup_pattic'), output.index('compose stop'))

    def test_a_failed_deploy_does_not_become_the_live_image(self):
        live = 'docker tag .*pattic-knowledge:live'
        code, output, calls = self.script('deploy.sh')
        self.assertEqual(code, 0, output)
        self.assertRegex(calls, live)
        self.assertNotIn('user = ', calls)
        self.assertEqual([call for call in calls.splitlines() if call.startswith('curl ') and '--max-time 60 ' not in call], [])
        without_link = {'PAGE': 'PATTIC <link href="/static/a.css">'}
        self.assertIn('no link to the source code', self.script('deploy.sh', BAD_PATH='.com/', **without_link)[1])
        for path in ['.com/', '/static/a.css', '/sitemap.xml']:
            for wrong in [{'CODE': '401'}, {'CODE': '302'}, {'CODE': '500'}, {'ROBOTS': ''}, *([{'PAGE': 'x'}] if '/a' not in path else [])]:
                with self.subTest(path=path, wrong=wrong):
                    code, output, calls = self.script('deploy.sh', BAD_PATH=path, **wrong)
                    self.assertIn('STOPPED (exit 1) at: 12. Verify', output)
                    self.assertIn('setup_pattic', calls)
                    self.assertNotRegex(calls, live)

    def after_failed_checks(self, new, earlier, refuses=False):
        """What the box says and which file Caddy then has, once a deploy has failed its checks. It runs what the box was sent."""
        calls = self.script('deploy.sh', BAD_PATH='/sitemap.xml', CODE='500')[2]
        box = Path(tempfile.mkdtemp(dir=self.folder))
        script = calls.split('set -euo pipefail\n')[-1].replace('/opt/scribe/caddy.d', str(box)).replace('/opt/pattic-knowledge', str(box))
        live = box / 'pattic-knowledge.caddy'
        live.write_text(new)
        if earlier:
            (box / 'earlier.caddy').write_text(earlier)
        (box / 'docker').write_text(f'#!/bin/bash\necho "$*" >>{box}/calls\ncase "$*" in *validate*) exit {int(refuses)} ;; esac\n')
        (box / 'docker').chmod(0o755)
        done = subprocess.run(['bash', '-c', f'set -euo pipefail\n{script}'], capture_output=True, text=True, check=True, env={
            'PATH': f'{box}:{os.environ["PATH"]}'})
        asked = (box / 'calls').read_text() if (box / 'calls').exists() else ''
        return done.stdout.strip(), live.read_text(), [word for word in ('validate', 'reload') if word in asked]

    def test_failed_checks_take_back_only_a_file_that_let_search_engines_in(self):
        closed = (DEPLOY / 'pattic-knowledge.caddy').read_text()
        let_in = closed.replace('\theader X-Robots-Tag', '\theader @elsewhere X-Robots-Tag')
        password = '\tbasic_auth {\n\t\timport users.inc\n\t}\n'
        everywhere, but_the_worker = 'The site sends noindex on every answer.', 'The site sends noindex on every answer, except to the Worker for pattic.org.'
        for name, new, earlier, refuses, said, left, asked in [
                ('let in', let_in, closed, False, f'Caddy has the file from before this run again. {everywhere}', closed, ['validate', 'reload']),
                ('refused', let_in, closed, True, f'Caddy refused the file from before this run and keeps the file of this run. {but_the_worker}', let_in, ['validate']),
                ('password', closed + password, closed, False, f'Caddy keeps the file of this run. {everywhere}', closed + password, []),
                ('password and let in', let_in + password, closed, False, f'Caddy keeps the file of this run. {but_the_worker}', let_in + password, []),
                ('no change', closed, closed, False, f'Caddy keeps the file of this run. {everywhere}', closed, []),
                ('let in before', let_in, let_in, False, f'Caddy keeps the file of this run. {but_the_worker}', let_in, []),
                ('taken back', closed, let_in, False, f'Caddy keeps the file of this run. {everywhere}', closed, []),
                ('first deploy', let_in, None, False, f'Caddy keeps the file of this run. {but_the_worker}', let_in, [])]:
            with self.subTest(name):
                self.assertEqual(self.after_failed_checks(new, earlier, refuses), (said, left, asked))

    def test_a_deploy_touches_the_caddy_file_again_only_after_failed_checks(self):
        code, output, calls = self.script('deploy.sh', BAD_PATH='/sitemap.xml', CODE='500')
        self.assertIn('STOPPED (exit 1) at: 12. Verify', output)
        self.assertGreater(calls.index('current.caddy'), calls.index('/sitemap.xml'))
        for answers in [{}, {'SAYS': ''}]:  # All is well, or the file was not in place yet.
            self.assertNotIn('current.caddy', self.script('deploy.sh', **answers)[2])

    def test_the_way_back_in_the_readme_never_leaves_a_refused_file(self):
        script = next(part for part in re.findall(r'(?s)```sh\n(.*?)```', (DEPLOY / 'README.md').read_text()) if 'earlier.caddy' in part)
        for refuses, left, said in [(0, 'header X-Robots-Tag "earlier"', 'Caddy has the earlier file.'),
                                    (1, 'header @elsewhere X-Robots-Tag "current"', 'Caddy refused the earlier file. The current one is back.')]:
            box = Path(tempfile.mkdtemp(dir=self.folder))
            (box / 'pattic-knowledge.caddy').write_text('header @elsewhere X-Robots-Tag "current"')
            (box / 'earlier.caddy').write_text('header X-Robots-Tag "earlier"')
            (box / 'docker').write_text(f'#!/bin/bash\nexit {refuses}\n')
            (box / 'docker').chmod(0o755)
            there = script.replace('/opt/scribe/caddy.d', str(box)).replace('/opt/pattic-knowledge', str(box))
            done = subprocess.run(['bash', '-c', there], capture_output=True, text=True, check=True, env={'PATH': f'{box}:{os.environ["PATH"]}'})
            self.assertEqual(done.stdout.splitlines(), [said, left])

    def test_the_noindex_header_goes_only_for_the_official_host_and_once_the_site_says_so(self):
        live, takes_out = 'docker tag .*pattic-knowledge:live', re.compile(r"(?m)^sed -i ('.*?X-Robots-Tag.*?') ")
        page = 'PATTIC <link href="/static/a.css"> <a href="https://github.com/folktaler/pattic-knowledge">\n<loc>https://pattic.org/</loc>\n'
        on = {'SAYS': 'pattic.org True', 'BAD_PATH': '', 'PAGE': f'{page}Sitemap: https://pattic.org/knowledge-sitemap.xml'}
        code, output, calls = self.script('deploy.sh', **on)
        self.assertEqual(code, 0, output)
        self.assertRegex(calls, live)
        self.assertIn('/robots.txt', calls)
        done = subprocess.run(['sed', takes_out.search(calls)[1].strip("'"), DEPLOY / 'pattic-knowledge.caddy'], capture_output=True, text=True, check=True)
        self.assertEqual([line.strip() for line in done.stdout.splitlines() if 'X-Robots-Tag' in line and '#' not in line],
                         ['header @elsewhere X-Robots-Tag "noindex, nofollow"', 'header_down -X-Robots-Tag'])
        self.assertIn('\n\t@elsewhere not header X-Pattic-Host pattic.org\n', done.stdout)
        # The test address without the header, or the official host with it.
        for wrong in [{'ROBOTS': ''}, {'WORKER_ROBOTS': 'X-Robots-Tag: noindex, nofollow'}, {'PAGE': page}, {'SAYS': 'pattic.example True'}, {'SAYS': ''}, {'SAYS': 'pattic.org'}]:
            with self.subTest(wrong=wrong):
                code, _, calls = self.script('deploy.sh', **{**on, **wrong})
                self.assertEqual(code, 1)
                self.assertNotRegex(calls, live)
        # The official host alone: the header stays, and so does its check.
        for robots, code in [('x-robots-tag: noindex, nofollow', 0), ('', 1)]:
            done, output, calls = self.script('deploy.sh', **{**on, 'SAYS': 'pattic.org False', 'ROBOTS': robots})
            self.assertEqual((done, takes_out.search(calls)), (code, None), output)
        self.assertNotRegex(self.script('deploy.sh')[2], takes_out)

    def test_the_site_opens_only_with_a_public_link_to_its_source_code(self):
        output = self.script('deploy.sh', '--dry-run')[1]
        self.assertLess(output.index('no link to the source code'), output.index('compose up -d --no-build'))
        self.assertIn('PATTIC_SOURCE_URL: https://github.com/folktaler/pattic-knowledge\n', (DEPLOY / 'compose.yaml').read_text())
        # The test site counts no visits: .env does not set it there.
        self.assertIn('PATTIC_PLAUSIBLE_DOMAIN: ${PATTIC_PLAUSIBLE_DOMAIN:-}\n', (DEPLOY / 'compose.yaml').read_text())

    def test_the_checks_sign_in_once_the_caddy_file_asks_for_a_password(self):
        folder = self.folder / 'deploy'
        shutil.copytree(DEPLOY, folder)
        (folder / 'pattic-knowledge.caddy').write_text('basic_auth {')
        (self.folder / '_work/pattic-test-site.json').write_text('{"user": "pattic", "password": "secret"}')
        for name in ['deploy.sh', 'load-data.sh']:
            self.assertIn('user = "pattic:secret"', self.script(name, folder=folder)[2], name)
        self.assertEqual(self.script('deploy.sh', folder=folder)[0], 0)
        code, output, _ = self.script('deploy.sh', folder=folder, NO_LOGIN='200')
        self.assertEqual(code, 1)
        self.assertIn('Without the password the site answered 200, not 401', output)

    def test_a_deploy_stops_at_the_first_failure(self):
        for answers, never in [({'ADDRESS': ''}, 'git'), ({'BAD_PATH': '/pattic-knowledge', 'CODE': '404'}, ' build '), ({'FREE': '3999'}, ' build '), ({'FREE': ''}, ' build '),
                               ({'BUILD_EXIT': '1'}, ' push '), ({'VISIBILITY': 'public'}, ' pull ')]:
            code, output, calls = self.script('deploy.sh', **answers)
            self.assertNotEqual(code, 0)
            self.assertIn('STOPPED', output)
            self.assertNotIn(never, calls, answers)
            self.assertNotIn('root@', calls, answers)

    def test_the_memory_a_build_needs_can_be_set_for_one_run(self):
        for free, setting, built in [('10300', {'PATTIC_BUILD_MB': '10300'}, True), ('10299', {'PATTIC_BUILD_MB': '10300'}, False),
                                     ('3999', {}, False), ('4000', {}, True)]:
            with self.subTest(free=free, setting=setting):
                # The build itself fails, so that nothing after it runs.
                self.assertEqual(' build ' in self.script('deploy.sh', FREE=free, BUILD_EXIT='1', **setting)[2], built)


class HostTests(TestCase):
    def test_the_site_is_open_and_closed_to_search_engines(self):
        caddy = (DEPLOY / 'pattic-knowledge.caddy').read_text()
        self.assertNotRegex(caddy, 'basic_auth|import')
        self.assertRegex(caddy, r'(?m)^\theader X-Robots-Tag "noindex, nofollow"$')

    def settings(self, names, env):
        code = f'import json; from pattic import settings; print(json.dumps([getattr(settings, name) for name in {names}]))'
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True, cwd=DEPLOY.parents[1], env={
            'PATH': os.environ['PATH'], 'DJANGO_SECRET_KEY': 'x', 'SECRETS_KEY': 'x', 'POSTGRES_PASSWORD': 'x', **env})
        return json.loads(done.stdout)

    def test_search_engines_are_let_in_only_at_the_official_host(self):
        for host, indexing, expected in [('', '', False), ('', 'on', False), ('pattic.org', '', False), ('pattic.org', 'off', False), ('pattic.org', 'on', True)]:
            with self.subTest(host=host, indexing=indexing):
                hosts, origins, let_in = self.settings(['ALLOWED_HOSTS', 'CSRF_TRUSTED_ORIGINS', 'PATTIC_INDEXING'], {
                    'PATTIC_PUBLIC_HOST': host, 'PATTIC_INDEXING': indexing, 'DJANGO_ALLOWED_HOSTS': HOST, 'CSRF_TRUSTED_ORIGINS': f'https://{HOST}'})
                self.assertEqual((hosts, origins), ([HOST, *filter(None, [host])], [f'https://{name}' for name in (HOST, host) if name]))
                self.assertIs(let_in, expected)

    def test_settings_from_the_compose_file(self):
        compose = (DEPLOY / 'compose.yaml').read_text()
        self.assertNotRegex(compose, r'(?m)^\s+ports:|ANTHROPIC')
        site = compose.split('\n  pattic-knowledge:\n')[1]
        env = {key: value.strip("'") for key, value in re.findall(r'(?m)^      ([A-Z_]+): (.+)$', site)}
        names = ['DEBUG', 'ALLOWED_HOSTS', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE', 'SECURE_PROXY_SSL_HEADER', 'CSRF_TRUSTED_ORIGINS']
        self.assertEqual(self.settings(names, env), [
            False, [HOST, 'localhost'], True, True, ['HTTP_X_FORWARDED_PROTO', 'https'], [f'https://{HOST}']])

    @override_settings(ALLOWED_HOSTS=[HOST], SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'))
    def test_addresses_name_the_host_that_was_asked(self):
        headers = {'host': HOST, 'x-forwarded-proto': 'https'}
        self.assertContains(self.client.get('/browse/', headers=headers), f'<link rel="canonical" href="https://{HOST}/browse/">')
        sitemap = self.client.get('/sitemap.xml', headers=headers).content.decode()
        addresses = re.findall('<loc>(.*?)</loc>', sitemap)
        self.assertTrue(addresses)
        self.assertEqual([url for url in addresses if not url.startswith(f'https://{HOST}/')], [])
