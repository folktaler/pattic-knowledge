"""The test site's deploy files (pattic/deploy). The scripts run against stand-ins for ssh, docker and the rest."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from django.test import SimpleTestCase, TestCase, override_settings

DEPLOY = Path(__file__).parent / 'deploy'
HOST = 'pattic.folktaler.com'
# Every stand-in writes its call down. ssh answers with thinkpad's memory or with what the site holds: records, job listings,
# accounts, suggestions and form submissions.
STAND_IN = '''#!/bin/bash
name=$(basename "$0")
printf '%s %s\\n' "$name" "$*" >>"$CALLS"
case "$name $*" in ssh*load.lock*|ssh*.part*|ssh*PATTIC_BHASHINI_KEY*) ;; ssh*root@*) cat >/dev/null ;; curl*--config*) cat >>"$CALLS" ;; esac
# LOST is part of what the box is asked to do when the connection is lost.
if [ "$LOST" ] && [[ "$name $*" = ssh*"$LOST"* ]]; then exit 255; fi
# What the box is asked to do with files is done, in a folder of the test.
case "$name $*" in
    ssh*launch.caddy*|ssh*caddy.d*|ssh*'PATTIC_INDEXING *='*|ssh*PATTIC_BHASHINI_KEY*)
        script=${*: -1}
        script=${script//\\/opt\\/scribe\\/caddy.d/$TEST_BOX/live}
        bash -c "${script//\\/opt\\/pattic-knowledge/$TEST_BOX/kept}"
        exit ;;
    ssh*load.lock*|ssh*.part*|ssh*--pid=*)
        # INTERRUPT: the connection is closed, or a signal comes, while the load is followed. Or the dump is cut off on its way.
        case "$INTERRUPT $*" in 'cut '*'cat >load.dump.'*) exec < <(head -c 2) ;; 'closed '*--pid=*) exit 255 ;; [A-Z]*--pid=*) kill -s "$INTERRUPT" 0; /bin/sleep 5 ;; esac
        # FULL: the box's disk is full while the dump is copied. OTHER: another load runs from start to end in that time.
        if [[ "$*" = *'cat >load.dump.'* ]]; then
            if [ "$FULL" ]; then cat() { head -c 2; return 1; }; export -f cat; fi
            if [ "$OTHER" ]; then OTHER='' bash "$OTHER" </dev/null >"$TEST_BOX/other" 2>&1; fi
        fi
        [[ "$*" != *'mv load.dump.'* ]] || stat -c 'copied: mode %a' "$TEST_BOX"/kept/load.dump.*.part >>"$CALLS"
        [ ! "$GONE" ] || [[ "$*" != *'mv load.dump.'* ]] || rm "$TEST_BOX"/kept/load.dump.*
        script=${*: -1}
        # The path stays as it is in what the script says.
        script=${script//find \\/opt\\/pattic-knowledge/find $TEST_BOX/kept}
        bash -c "${script//cd \\/opt\\/pattic-knowledge/cd $TEST_BOX/kept}"
        code=$?
        case "$INTERRUPT $*" in 'cut '*'cat >load.dump.'*) exit 255 ;; esac
        exit $code ;;
    docker*caddy*)
        if grep -q '^[[:space:]]*header @elsewhere X-' "$TEST_BOX/live/pattic-knowledge.caddy"; then echo 'Caddy file: open'; else echo 'Caddy file: closed'; fi >>"$CALLS"
        case "$REFUSED $*" in "validate "*validate*|"reload "*reload*) ! grep -qE '@elsewhere X-|^earlier' "$TEST_BOX/live/pattic-knowledge.caddy" ;; esac
        exit ;;
esac
# BREAKS is part of a docker command that fails, the first time only.
if [ "$BREAKS" ] && [[ "$name $*" = docker*"$BREAKS"* ]] && [ ! -e "$TEST_BOX/broken" ]; then touch "$TEST_BOX/broken"; [ ! "$KILLS" ] || kill -9 "$PPID"; exit 7; fi
# WAITS is part of a docker command that goes on once the test makes the file "go".
if [ "$WAITS" ] && [[ "$name $*" = docker*"$WAITS"* ]]; then for _ in {1..600}; do [ ! -e "$TEST_BOX/go" ] || break; /bin/sleep .05; done; fi
case "$name $*" in
    docker*" pg_dump "*) echo 'what the site holds' ;;
    ssh*thinkpad*) echo "Mem: 15000 0 0 0 0 $FREE" ;;
    docker*'rename to pattic_old'*) touch "$TEST_BOX/loaded" ;;
    docker*"select count"*) if [ -e "$TEST_BOX/loaded" ]; then echo "${LOADED:-$RECORDS}"; else echo "$RECORDS"; fi ;;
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
        # Ctrl-C or a lost session, while the launch file is being checked.
        case "$INTERRUPT $args" in ?*X-Pattic-Host*/robots.txt) kill -s "$INTERRUPT" 0; /bin/sleep 5 ;; esac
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
        (self.folder / '_work/typst_pattic.json').write_text('{"key": "typst-key"}')
        (self.folder / '_work/bhashini-inference.json').write_text('{"inferenceApiKey": "bhashini-key"}')

    def box(self, live='before', earlier=None, dotenv=None):
        """The files on the box that the scripts work with. scp is a stand-in, so what it would have copied is there."""
        box = self.folder / 'box'
        shutil.rmtree(box, ignore_errors=True)
        for name, text in [('live/pattic-knowledge.caddy', live), ('kept/earlier.caddy', earlier), ('kept/.env', dotenv), ('kept/backups/x', None),
                           ('kept/pattic-knowledge.caddy', (DEPLOY / 'pattic-knowledge.caddy').read_text())]:
            (box / name).parent.mkdir(parents=True, exist_ok=True)
            if text is not None:
                (box / name).write_text(text)
        return box

    def script(self, name, *options, folder=DEPLOY, dotenv=None, live='before', **answers):
        """Exit code, output and the commands that ran. live: the Caddy file in use at the start, or None for what the run before left."""
        calls = self.folder / 'calls'
        calls.write_text('')
        env = {'FREE': '14000', 'RECORDS': '0 0 0 0 0', 'ADDRESS': '178.105.172.243', 'BUILD_EXIT': '0', 'VISIBILITY': 'private',
               'BAD_PATH': 'none', 'NO_LOGIN': '401', 'CODE': '200', 'ROBOTS': 'x-robots-tag: noindex, nofollow', 'PAGE': '', 'SAYS': '- False', 'WORKER_ROBOTS': '', 'REFUSED': '', 'INTERRUPT': '', 'BREAKS': '', 'WAITS': '', 'KILLS': '', 'GONE': '', 'FULL': '', 'OTHER': '', 'LOADED': '', 'LOST': '',
               'TEST_BOX': str(self.box(live=live, dotenv=dotenv) if live else self.folder / 'box'), **answers}
        done = subprocess.run(['bash', folder / name, *options], capture_output=True, text=True, timeout=60, start_new_session=True, env={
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
        for held, said in [('1498 314 0 0 0', '1498 records'), ('0 0 1 0 0', '1 accounts'), ('0 3 0 0 0', '3 job listings')]:
            code, output, calls = self.script('load-data.sh', RECORDS=held)
            self.assertEqual(code, 1, held)
            self.assertIn(said, output)
            self.assertNotIn('load.dump', calls)
            self.assertNotIn('create database', calls)

    def test_data_is_not_loaded_when_the_count_is_unknown(self):
        for answer in ['', '0', '0 0 0', 'ERROR: relation does not exist']:
            for options in [[], ['--force'], ['--force', '--drop-reader-messages']]:
                code, _, calls = self.script('load-data.sh', *options, RECORDS=answer)
                self.assertEqual(code, 1)
                self.assertNotIn('create database', calls)

    def load(self, *options, **answers):
        """Exit code, output and the docker commands of the load, which follow the text of the script that is sent to the box."""
        code, output, calls = self.script('load-data.sh', *options, **answers)
        return code, output, calls.split("echo 'LOAD: done'\n")[1]

    def in_order(self, calls, *parts):
        self.assertRegex(calls, '(?s)' + '.*'.join(map(re.escape, parts)))

    STOP, START, SWAP = 'compose stop pattic-knowledge', 'compose up -d', 'rename to pattic_old'

    def test_a_load_stops_the_site_then_makes_a_backup_and_starts_it_after_the_swap(self):
        for options, records in [([], '0 0 0 0 0'), (['--force'], '1498 314 2 0 0'), (['--force', '--drop-reader-messages'], '1498 314 2 4 7')]:
            _, output, calls = self.load(*options, RECORDS=records)
            self.in_order(calls, self.STOP, 'pg_dump', 'create database pattic_new', 'setup_pattic', self.SWAP, self.START, 'drop database pattic_old')
            self.assertEqual((calls.count(self.STOP), calls.count(self.START)), (1, 1))
            self.assertIn('copied: mode 600\n', calls)
            self.assertIn('The site is down from now until the load is done.', output)
            self.assertRegex(output, r'The site is up again, on the new data\. It was down for \d+ seconds\.')
            backup, log = sorted((self.folder / 'box/kept/backups').iterdir())
            self.assertEqual((backup.read_text(), backup.stat().st_mode & 0o777, log.stat().st_mode & 0o777), ('what the site holds\n', 0o600, 0o600))
            self.assertIn(log.read_text(), output)
            self.assertTrue(log.read_text().endswith('\nLOAD: done\n'))
            self.assertEqual(list((self.folder / 'box/kept').glob('load.dump*')), [])

    def test_a_load_that_fails_starts_the_site_on_its_own_data(self):
        for breaks in [self.STOP, 'pg_dump', 'create database pattic_new', '-1 -f /tmp/load.sql', 'setup_pattic', self.SWAP]:
            with self.subTest(breaks=breaks):
                code, output, calls = self.load('--force', RECORDS='1498 314 2 0 0', BREAKS=breaks)
                self.assertEqual(code, 1)
                self.in_order(calls, breaks, self.START)
                self.assertNotIn('rename to pattic_new', calls)
                self.assertNotIn('-c drop database pattic_old\n', calls)
                self.assertRegex(output, r'It failed\. The site keeps .*\nThe site is up again\. It was down for \d+ seconds\.\nLOAD: failed\n')
                self.assertNotIn('has not said how', output)
        # It does not start on the new data: the two databases change places again.
        code, output, calls = self.load(BREAKS=self.START)
        self.assertEqual(code, 1)
        self.in_order(calls, self.SWAP, self.START, self.STOP, 'alter database pattic rename to pattic_new -c alter database pattic_old rename to pattic', self.START)
        self.assertIn('The site is up again.', output)

    def test_a_load_that_fails_before_the_site_is_stopped_leaves_it_up(self):
        code, output, calls = self.load(BREAKS='pg_restore')
        self.assertEqual(code, 1)
        self.assertNotRegex(calls, f'{self.STOP}|{self.START}')
        self.assertIn('It was not stopped.\nLOAD: failed\n', output)

    def wait_for_the_load(self):
        """What its log says once it has let go of the lock."""
        (self.folder / 'box/go').touch()
        kept = self.folder / 'box/kept'
        subprocess.run(['flock', '-w', '30', kept / 'load.lock', 'true'], check=True)
        return max((kept / 'backups').glob('load-*.log')).read_text()

    def test_a_load_goes_on_when_the_connection_ends(self):
        for interrupt, breaks, ends in [('closed', '', 'done'), ('INT', '', 'done'), ('HUP', '', 'done'), ('closed', self.SWAP, 'failed')]:
            with self.subTest(interrupt=interrupt, breaks=breaks):
                code, output, _ = self.load(INTERRUPT=interrupt, WAITS='setup_pattic', BREAKS=breaks)
                self.assertNotEqual(code, 0)
                self.assertNotIn('LOAD: done\n', output)
                self.assertRegex(output, r'ssh root@178\.105\.172\.243 tail -n \+1 -f /opt/pattic-knowledge/backups/load-[\d-]+\.log\n')
                self.assertLess(output.index('ssh root@178.105.172.243 "flock -n /opt/pattic-knowledge/load.lock echo'), output.index('Start it only when no load is running'))
                self.assertIn("ssh root@178.105.172.243 'cd /opt/pattic-knowledge && docker compose up -d --no-build --wait'\n", output)
                self.assertNotIn(self.SWAP + ' -c', (self.folder / 'calls').read_text().split("echo 'LOAD: done'\n")[1])
                said = self.wait_for_the_load()
                self.assertTrue(said.endswith(f'LOAD: {ends}\n'), said)
                self.assertIn('The site is up again', said)
                self.in_order((self.folder / 'calls').read_text().split("echo 'LOAD: done'\n")[1], self.STOP, 'setup_pattic', self.SWAP, self.START)

    def test_a_dump_that_is_cut_off_changes_nothing_and_the_next_load_works(self):
        kept = self.folder / 'box/kept'
        for wrong in [{'INTERRUPT': 'cut'}, {'FULL': '1'}]:
            with self.subTest(wrong=wrong):
                code, output, calls = self.script('load-data.sh', **wrong)
                self.assertEqual(code, 1)
                self.assertIn('The dump did not arrive whole. Nothing was changed.\nSTOPPED (exit 1) at: 2. Copy the dump to the box\n', output)
                self.assertNotRegex(output, 'has not said how|tail -n')
                self.assertNotIn('docker compose cp', calls)
                self.assertEqual([*kept.glob('load.dump*'), *(kept / 'backups').iterdir()], [])
                subprocess.run(['flock', '-n', kept / 'load.lock', 'true'], check=True)
        code, output, _ = self.script('load-data.sh', live=None, BAD_PATH='/api/knowledge/', PAGE='{"total": 1}')
        self.assertEqual(code, 0, output)
        self.assertIn('LOAD: done\n', output)
        self.assertEqual(list(kept.glob('load.dump*')), [])

    def test_no_lock_is_held_while_the_dump_is_on_its_way(self):
        _, output, _ = self.script('load-data.sh', '--dry-run')
        self.assertNotIn('flock', output.split('== 2.')[1].split('== 3.')[0])
        calls = self.script('load-data.sh')[2]
        self.assertEqual(len(re.findall('(?m)^ssh ', calls)), len(re.findall('(?m)^ssh -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ConnectTimeout=15 ', calls)))
        self.assertEqual(len(re.findall('(?m)^ssh ', calls)), 6)

    def test_only_an_old_dump_that_was_left_is_removed(self):
        kept = self.box() / 'kept'
        old, new = kept / 'load.dump.20261201-0900-1.part', kept / 'load.dump.20261227-0900-2.part'
        for path, minutes in [(old, 61), (new, 50)]:
            path.write_text('du')
            os.utime(path, (time.time() - minutes * 60,) * 2)
        self.assertIn('LOAD: done\n', self.script('load-data.sh', live=None)[1])
        self.assertEqual(list(kept.glob('load.dump*')), [new])

    def test_a_load_stops_when_another_one_ran_after_its_check(self):
        code, output, calls = self.script('load-data.sh', OTHER=str(DEPLOY / 'load-data.sh'), LOADED='1498 22 0 0 0')
        self.assertIn('LOAD: done\n', (self.folder / 'box/other').read_text())
        self.assertEqual(code, 1)
        self.assertIn("The site's data changed since the check. Nothing was changed.\nIt failed. The site keeps the data it had.\nIt was not stopped.\nLOAD: failed\n", output)
        self.assertNotRegex(calls.split("echo 'LOAD: done'\n")[-1], f'{self.STOP}|{self.START}')
        self.assertEqual(list((self.folder / 'box/kept').glob('load.dump*')), [])

    def test_a_load_whose_dump_is_gone_ends_with_failed(self):
        # A load that started in between has removed it.
        code, output, calls = self.load(GONE='1')
        self.assertEqual(code, 1)
        self.assertIn('It was not stopped.\nLOAD: failed\n', output)
        self.assertNotIn('docker compose cp', calls)

    def test_a_second_load_is_refused_while_one_runs(self):
        self.load(INTERRUPT='closed', WAITS='setup_pattic')
        code, output, calls = self.script('load-data.sh', '--force', live=None)
        self.assertEqual(code, 1)
        self.assertRegex(output, r'A load is already running\. To follow it: ssh root@178\.105\.172\.243 tail -n \+1 -f /opt/pattic-knowledge/backups/load-[\d-]+\.log\n')
        self.assertNotIn('.part', calls)
        self.assertTrue(self.wait_for_the_load().endswith('LOAD: done\n'))

    def test_a_load_that_is_cut_off_is_not_taken_for_done(self):
        code, output, _ = self.load(BREAKS=self.STOP, KILLS='1')
        self.assertEqual(code, 200)
        self.assertIn('The box has not said how the load ended.', output)

    def test_what_readers_sent_is_replaced_only_when_told_so(self):
        for held, said in [('1498 314 2 4 0', '4 suggestions and 0 form'), ('0 0 0 0 7', '0 suggestions and 7 form'), ('0 0 0 10 0', '10 suggestions')]:
            for options in [[], ['--force'], ['--drop-reader-messages']]:
                with self.subTest(held=held, options=options):
                    code, output, calls = self.script('load-data.sh', *options, RECORDS=held)
                    self.assertEqual(code, 1)
                    self.assertIn(said, output)
                    self.assertIn('/opt/pattic-knowledge/backups/before-load-', output)
                    self.assertNotRegex(calls, 'load.dump|pg_dump|create database')
        _, output, _ = self.script('load-data.sh', '--force', '--drop-reader-messages', RECORDS='1498 314 2 4 7')
        self.assertRegex(output, r'Replacing 1498 records, .* 4 suggestions and 7 form submissions .*/backups/before-load-[\d-]+\.dump')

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

    def test_questions_are_copied_again_once_the_new_image_answers(self):
        _, output, calls = self.script('deploy.sh')
        self.in_order(calls, 'setup_pattic', self.START + ' --no-build --wait', 'cache.clear', 'setup_pattic', 'caddy.d')

    def test_when_the_second_copy_fails_the_cache_is_empty_and_the_script_says_what_to_do(self):
        code, output, calls = self.script('deploy.sh', LOST='exec -T pattic-knowledge python manage.py setup_pattic')
        self.assertEqual(code, 1)
        self.in_order(calls, self.START + ' --no-build --wait', 'cache.clear', 'setup_pattic')
        self.assertIn('The site is up on the new image, abc1234, but setup_pattic did not finish there.', output)
        self.assertIn('Run pattic/deploy/deploy.sh again.\nSTOPPED (exit 1) at: 10. ', output)
        self.assertNotIn('pattic-knowledge:live"', calls.split('cache.clear')[1])
        self.assertNotIn('== 11.', output)

    LAUNCHED = {'SAYS': 'pattic.org True', 'BAD_PATH': '', 'PAGE': 'PATTIC <link href="/static/a.css"> <a href="https://github.com/folktaler/pattic-knowledge">\n'
                '<loc>https://pattic.org/</loc>\nSitemap: https://pattic.org/knowledge-sitemap.xml'}
    CLOSED = (DEPLOY / 'pattic-knowledge.caddy').read_text()
    LET_IN = CLOSED.replace('\theader X-Robots-Tag', '\theader @elsewhere X-Robots-Tag')

    def live(self):
        return (self.folder / 'box/live/pattic-knowledge.caddy').read_text()

    def test_without_the_setting_the_caddy_file_keeps_noindex_and_nothing_follows_the_checks(self):
        for answers, code in [({}, 0), ({'BAD_PATH': '/sitemap.xml', 'CODE': '500'}, 1), ({**self.LAUNCHED, 'SAYS': 'pattic.org False'}, 0)]:
            done, output, calls = self.script('deploy.sh', **answers)
            self.assertEqual((done, self.live(), calls.count('caddy reload --')), (code, self.CLOSED, 2), output)  # Sent to the box, and run there.
            self.assertNotIn('== 14.', output)
            self.assertNotIn('launch.caddy', calls)

    def test_search_engines_are_let_in_after_every_other_check(self):
        code, output, calls = self.script('deploy.sh', **self.LAUNCHED)
        self.assertEqual((code, self.live()), (0, self.LET_IN), output)
        self.assertIn('\n\t@elsewhere not header X-Pattic-Host pattic.org\n', self.LET_IN)
        self.assertLess(calls.index('docker tag ghcr'), calls.index('launch.caddy'))
        self.assertGreater(calls.index('/robots.txt'), calls.index('launch.caddy'))
        self.assertEqual(re.findall('Caddy file: (.*)', calls), ['closed', 'closed', 'open', 'open'])

    def test_the_checked_caddy_file_goes_back_when_letting_search_engines_in_fails(self):
        for wrong in [{'WORKER_ROBOTS': 'X-Robots-Tag: noindex, nofollow'}, {'PAGE': self.LAUNCHED['PAGE'].replace('Sitemap:', '')}, {'REFUSED': 'validate'},
                      {'REFUSED': 'reload'}]:
            with self.subTest(wrong=wrong):
                code, output, calls = self.script('deploy.sh', **{**self.LAUNCHED, **wrong})
                self.assertEqual((code, self.live()), (1, self.CLOSED), output)
                self.assertIn('launch.caddy', calls)
                self.assertIn('Caddy has the file from step 11 again, which sends noindex on every answer.\nThe new image is already the live one. '
                              'The one before it is rollback-', output)
                self.assertIn('STOPPED (exit 1) at: 14.', output)
        for wrong in [{'ROBOTS': ''}, {'SAYS': 'pattic.example True'}, {'SAYS': ''}, {'SAYS': 'pattic.org'}]:  # Stopped before step 14.
            with self.subTest(wrong=wrong):
                code, output, calls = self.script('deploy.sh', **{**self.LAUNCHED, **wrong})
                self.assertEqual((code, self.live()), (1, 'before' if 'SAYS' in wrong and 'True' not in wrong['SAYS'] else self.CLOSED), output)
                self.assertNotIn('launch.caddy', calls)

    def test_an_interrupted_launch_puts_the_checked_caddy_file_back(self):
        for signal in ['INT', 'HUP', 'TERM']:
            with self.subTest(signal=signal):
                code, output, calls = self.script('deploy.sh', **self.LAUNCHED, INTERRUPT=signal)
                self.assertNotEqual(code, 0)
                self.assertEqual(self.live(), self.CLOSED, output)
                self.assertEqual(re.findall('Caddy file: (.*)', calls), ['closed', 'closed', 'open', 'open', 'closed', 'closed'])
                self.assertIn('Caddy has the file from step 11 again', output)
                self.assertNotIn('== Done', output)

    def test_a_launched_site_never_closes_during_a_deploy(self):
        before = self.LET_IN.replace('encode zstd gzip', 'encode gzip')
        for wrong, code, stopped, left in [({}, 0, None, self.LET_IN), ({'ROBOTS': ''}, 1, 12, before), ({'BAD_PATH': '/sitemap.xml', 'CODE': '500'}, 1, 12, before),
                                           ({'WORKER_ROBOTS': 'X-Robots-Tag: noindex, nofollow'}, 1, 12, before), ({'INTERRUPT': 'INT'}, None, 12, before),
                                           ({'SAYS': ''}, 1, 11, before)]:
            with self.subTest(wrong=wrong):
                done, output, calls = self.script('deploy.sh', live=before, **{**self.LAUNCHED, **wrong})
                self.assertEqual((done, self.live()), (done if code is None else code, left), output)
                self.assertNotIn('Caddy file: closed', calls)
                self.assertEqual(('== Done' in output, 'Nothing to do: they were let in before this run' in output), (not stopped, not stopped), output)
                if stopped:
                    self.assertIn(f'== {stopped}.', output)
                    self.assertNotIn(f'== {stopped + 1}.', output)
                    self.assertEqual('Caddy has the file from the start of this run again.' in output, stopped == 12, output)
        # A second failed run saves the good file again, not the one that failed.
        for live in [before, None]:
            code, _, calls = self.script('deploy.sh', live=live, **{**self.LAUNCHED, 'ROBOTS': ''})
            self.assertEqual((code, self.live(), (self.folder / 'box/kept/earlier.caddy').read_text()), (1, before, before))
            self.assertIn('launch.caddy pattic-knowledge.caddy', calls)
        # Refused by Caddy: the earlier file is back.
        self.assertEqual((self.script('deploy.sh', live=before, REFUSED='validate', **self.LAUNCHED)[0], self.live()), (1, before))
        # The setting is off again: the closed file.
        code, output, _ = self.script('deploy.sh', live=before, **{**self.LAUNCHED, 'SAYS': 'pattic.org False'})
        self.assertEqual((code, self.live()), (0, self.CLOSED), output)

    def test_the_key_for_the_translations_is_put_in_dotenv_and_nothing_else_there_changes(self):
        kept = 'DJANGO_SECRET_KEY=a$b\nPATTIC_TYPST_KEY=old\n'
        for before in [kept, kept.rstrip(), f'PATTIC_BHASHINI_KEY=old\n{kept}', f'{kept}PATTIC_BHASHINI_KEY=bhashini-key\n']:
            with self.subTest(before=before):
                code, output, calls = self.script('deploy.sh', dotenv=before)
                dotenv = self.folder / 'box/kept/.env'
                self.assertEqual((code, dotenv.read_text(), dotenv.stat().st_mode & 0o777), (0, f'{kept}PATTIC_BHASHINI_KEY=bhashini-key\n', 0o600), output)
                self.assertNotRegex(output + calls, 'bhashini-key|typst-key')
        self.assertEqual(self.script('deploy.sh')[0], 0)  # The first run.
        self.assertRegex(dotenv.read_text(), r'^DJANGO_SECRET_KEY=\w+\nSECRETS_KEY=\S+\nPOSTGRES_PASSWORD=\w+\nPATTIC_TYPST_KEY=typst-key\nPATTIC_BHASHINI_KEY=bhashini-key\n$')
        for wrong in ['{}', '{"inferenceApiKey": ""}', '{"inferenceApiKey": "a\\nB=c"}']:
            (self.folder / '_work/bhashini-inference.json').write_text(wrong)
            code, output, _ = self.script('deploy.sh', dotenv=kept)
            self.assertEqual((code, dotenv.read_text()), (1, kept), output)
            self.assertIn('STOPPED (exit 1) at: 6.', output)

    def test_a_site_with_a_password_does_not_let_search_engines_in(self):
        folder = self.folder / 'deploy'
        shutil.copytree(DEPLOY, folder)
        (folder / 'pattic-knowledge.caddy').write_text('basic_auth {')
        (self.folder / '_work/pattic-test-site.json').write_text('{"user": "pattic", "password": "secret"}')
        for line, refused in [('PATTIC_INDEXING=on', True), ('PATTIC_INDEXING="on"', True), ("PATTIC_INDEXING='on'", True), ('PATTIC_INDEXING=', False),
                              ('#PATTIC_INDEXING=on', False), (None, False)]:
            with self.subTest(line=line):
                code, output, calls = self.script('deploy.sh', folder=folder, dotenv=line)
                self.assertEqual('PATTIC_INDEXING is on, and the Caddy file asks for a password' in output, refused, output)
                self.assertEqual((code, 'scp' in calls), (1, False) if refused else (0, True))

    def test_the_way_back_in_the_readme_never_says_so_unless_it_worked(self):
        script = next(part for part in re.findall(r'(?s)```sh\n(.*?)```', (DEPLOY / 'README.md').read_text()) if 'earlier.caddy' in part)
        there = 'Caddy has the earlier file.'
        failed = 'FAILED. Caddy does not have the earlier file.'
        for name, earlier, refused, left, said in [('all is well', 'earlier', '', 'earlier', [there, 'It asks for NO password.', 'It sends NO noindex.']),
                                                   ('closed', self.CLOSED, '', self.CLOSED, [there, 'It asks for NO password.', 'It sends noindex on every answer.']),
                                                   ('open, password', f'{self.LET_IN}\tbasic_auth {{', '', f'{self.LET_IN}\tbasic_auth {{',
                                                    [there, 'It asks for a password.', 'It sends noindex, except on what the Worker asks for.']),
                                                   ('missing', None, '', 'now', [failed]),
                                                   ('empty', '', '', 'now', [failed]),
                                                   ('refused', 'earlier', 'validate', 'now', ['FAILED. The current file is back.', failed]),
                                                   ('no reload', 'earlier', 'reload', 'now', ['FAILED. The current file is back.', failed])]:
            with self.subTest(name):
                box = self.box(live='now', earlier=earlier)
                done = subprocess.run(['bash', '-c', script.replace('/opt/scribe/caddy.d', f'{box}/live').replace('/opt/pattic-knowledge', f'{box}/kept')],
                                      capture_output=True, text=True, env={**os.environ, 'PATH': f'{self.folder / "bin"}:{os.environ["PATH"]}',
                                                                           'CALLS': str(self.folder / 'calls'), 'TEST_BOX': str(box), 'REFUSED': refused})
                self.assertEqual((self.live(), done.stdout.splitlines()), (left, said), done.stderr)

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


# The box and the site for newsletter-box.sh. What the script asks the box to do with files is done, in a folder of the test, and
# the home page follows what .env then holds. FAILS names the one thing that goes wrong.
NEWSLETTER_STAND_IN = '''#!/bin/bash
name=$(basename "$0")
printf '%s %s\\n' "$name" "$*" >>"$CALLS"
keys=$(grep -c '^PATTIC_TURNSTILE_[A-Z_]*=.' "$TEST_BOX/.env")
case "$name $*" in
    ssh*)
        [ "$FAILS" != undo ] || case "$*" in *TURNSTILE*'cat; }'*|*'grep -qF'*|*'image inspect'*) ;; *) exit 255 ;; esac
        script=${*: -1}
        exec bash -c "${script//\\/opt\\/pattic-knowledge/$TEST_BOX}" ;;
    docker*'grep -qF'*) [ "$FAILS" != old ] && grep -qF "$7" "$TEMPLATE" ;;
    docker*'image inspect'*) if [ "$FAILS" = 'no live image' ]; then exit 1; fi; echo sha256:live ;;
    docker*'{{.Image}}'*) case "$FAILS" in 'failed deploy') echo sha256:new ;; 'no container') exit 1 ;; *) echo sha256:live ;; esac ;;
    docker*inspect*) echo running-image ;;
    docker*' up '*)
        echo "image $PATTIC_IMAGE, $keys keys" >>"$CALLS"
        [ "$FAILS $keys" != 'start 2' ] ;;
    curl*)
        cat >/dev/null
        case "$FAILS $keys" in 'interrupt 2') kill -s INT 0; /bin/sleep 5 ;; 'page 2') exit 22 ;; esac
        while [ "$1" != -o ]; do shift; done
        if [ "$keys" = 2 ] && [ "$FAILS" != widget ]; then echo '<div data-newsletter="0xSITE">'; fi >"$2"
        if [ "$keys" = 2 ] && [ "$FAILS" != undo ] && [ "$FAILS" != line ]; then grep 'By subscribing' "$TEMPLATE"; fi >>"$2"
        [ "$FAILS" != stays ] || echo '<div data-newsletter="0xSITE">' >>"$2" ;;
esac
'''


class NewsletterBoxTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name in ['bin', '_work', 'box']:
            (self.folder / name).mkdir()
        for name in ['ssh', 'docker', 'curl']:
            path = self.folder / 'bin' / name
            path.write_text(NEWSLETTER_STAND_IN)
            path.chmod(0o755)

    OFF = 'POSTGRES_PASSWORD=keep\nLAST=x\n'
    ON = f'{OFF}PATTIC_TURNSTILE_SITE_KEY=0xSITE\nPATTIC_TURNSTILE_SECRET_KEY=0xSECRET\n'

    def script(self, *options, before=OFF, fails='', keys='{"site_key": "0xSITE", "secret": "0xSECRET"}'):
        """Exit code, output, the commands that ran, and .env afterwards."""
        calls, dotenv = self.folder / 'calls', self.folder / 'box/.env'
        calls.write_text('')
        dotenv.write_text(before)
        (self.folder / '_work/pattic-turnstile.json').write_text(keys)
        done = subprocess.run(['bash', DEPLOY / 'newsletter-box.sh', *options], capture_output=True, text=True, timeout=60, start_new_session=True, env={
            'PATH': f'{self.folder / "bin"}:{os.environ["PATH"]}', 'HOME': str(self.folder), 'CALLS': str(calls), 'FAILS': fails,
            'TEST_BOX': str(self.folder / 'box'), 'TEMPLATE': str(DEPLOY.parent / 'templates/pattic/home.html')})
        output = done.stdout + done.stderr
        self.assertNotIn('0xSECRET', output + calls.read_text())
        return done.returncode, output, calls.read_text(), dotenv.read_text()

    def test_on_and_off(self):
        for option, before, after in [('on', self.OFF, self.ON), ('on', self.ON, self.ON), ('off', self.ON, self.OFF), ('off', self.OFF, self.OFF)]:
            with self.subTest(option=option, before=before):
                code, output, calls, dotenv = self.script(option, before=before)
                self.assertEqual((code, dotenv), (0, after), output)
                self.assertIn(f'The newsletter box is {option}.\n', output)
                self.assertIn(f'image running-image, {2 if option == "on" else 0} keys', calls)
                self.assertLess(calls.index(' up '), calls.rindex('docker compose exec -T pattic-knowledge python manage.py'))
                self.assertLess(calls.rindex('cache.clear()'), calls.index('curl '))
                self.assertEqual((self.folder / 'box/.env').stat().st_mode & 0o777, 0o600)

    def test_nothing_changes_without_a_passed_deploy_the_consent_line_or_the_keys(self):
        for wrong, said in [*(({'fails': fails}, 'Finish that deploy or roll it back first.') for fails in ['failed deploy', 'no live image', 'no container']),
                            ({'fails': 'old'}, 'does not hold the consent line'), ({'keys': '{"site_key": "0xSITE"}'}, 'KeyError'),
                            ({'keys': '{"site_key": "0xSITE", "secret": ""}'}, 'do not look like keys')]:
            with self.subTest(wrong=wrong):
                code, output, calls, dotenv = self.script('on', **wrong)
                self.assertEqual((code, dotenv), (1, self.OFF), output)
                self.assertIn(said, output)
                self.assertNotIn(' up ', calls)

    def test_the_keys_go_out_again_when_a_check_fails(self):
        for fails in ['start', 'page', 'widget', 'line', 'interrupt']:
            for before in [self.OFF, self.ON]:
                with self.subTest(fails=fails, before=before):
                    code, output, calls, dotenv = self.script('on', before=before, fails=fails)
                    self.assertNotEqual(code, 0, output)
                    self.assertEqual(dotenv, self.OFF, output)
                    self.assertIn('The two keys are out of .env again, and the newsletter box is off.', output)
                    self.assertNotIn('The newsletter box is on.', output)
                    self.assertIn('image running-image, 0 keys', calls)

    def test_it_says_so_when_the_box_may_still_be_on(self):
        for option, before, fails in [('on', self.OFF, 'undo'), ('off', self.ON, 'undo'), ('off', self.ON, 'stays')]:
            with self.subTest(option=option, fails=fails):
                code, output, _, _ = self.script(option, before=before, fails=fails)
                self.assertNotEqual(code, 0)
                self.assertIn('The newsletter box may still be ON.', output)
                self.assertNotRegex(output, r'box is (on|off)\.')

    def test_anything_else_is_refused(self):
        for options in [[], ['--on'], ['on', 'off'], ['']]:
            code, output, calls, _ = self.script(*options)
            self.assertEqual((code, calls), (1, ''))
            self.assertIn('usage: newsletter-box.sh on | off', output)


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
