import copy
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location('deploy_live', Path(__file__).parents[2] / 'scripts/deploy_live.py')
deploy_live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy_live)
IMAGE = deploy_live.IMAGE + '@sha256:' + 'a' * 64


def fixture(enabled=False):
    result = {}
    for name, tasks in deploy_live.TASKS.items():
        result[name] = {
            'ID': name, 'Namespace': 'mosaic', 'JobModifyIndex': 10, 'Version': 1,
            'Meta': {'keep': 'value'}, 'Stop': False, 'Periodic': None,
            'TaskGroups': [{'Tasks': [
                {'Name': task, 'Config': {'image': deploy_live.IMAGE + ':v0.1.0'},
                 'Resources': {'CPU': 500}, 'Templates': [{'EmbeddedTmpl': 'keep me'}]}
                for task in sorted(tasks)
            ]}],
        }
        if name in deploy_live.SCHEDULES:
            result[name]['Periodic'] = {'Enabled': enabled, 'Specs': ['0 4 * * *'], 'TimeZone': 'Asia/Kolkata'}
    result['indiagrants']['TaskGroups'][0]['Tasks'].append({'Name': 'postgres', 'Config': {'image': 'postgres:18'}})
    return result


class FakeNomad:
    def __init__(self, enabled=False):
        self.jobs = fixture(enabled)
        self.writes = []
        self.web_failed = False
        self.idle_checks = 0
        self.busy_on_check = None

    def job(self, name):
        return copy.deepcopy(self.jobs[name])

    def ensure_idle(self):
        self.idle_checks += 1
        if self.busy_on_check == self.idle_checks:
            raise deploy_live.DeploymentError('scraper active')

    def api(self, path, body=None):
        if path.endswith('/plan'):
            return {}
        if path.endswith('/deployment'):
            return {'Status': 'successful'}
        raise AssertionError(path)

    def register(self, before, after):
        name = before['ID']
        if before['JobModifyIndex'] != self.jobs[name]['JobModifyIndex']:
            raise deploy_live.DeploymentError('concurrent update')
        current = copy.deepcopy(after)
        current['JobModifyIndex'] += 1
        current['Version'] += 1
        self.jobs[name] = current
        self.writes.append((name, copy.deepcopy(current)))
        return copy.deepcopy(current), {'EvalID': 'eval'}

    def wait_web(self, job, result):
        if self.web_failed:
            raise deploy_live.DeploymentError('migration failed')


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.health = patch.object(deploy_live, 'request')
        self.request = self.health.start()
        self.request.return_value.__enter__.return_value.status = 200
        self.request.return_value.__enter__.return_value.read.return_value = b'ok'
        self.addCleanup(self.health.stop)

    def test_image_update_preserves_database_resources_and_templates(self):
        before = fixture()['indiagrants']
        after = deploy_live.image_update(before, IMAGE)
        self.assertEqual(before['TaskGroups'][0]['Tasks'][-1], after['TaskGroups'][0]['Tasks'][-1])
        for old, new in zip(before['TaskGroups'][0]['Tasks'][:-1], after['TaskGroups'][0]['Tasks'][:-1]):
            self.assertEqual(new['Config']['image'], IMAGE)
            self.assertEqual(old['Resources'], new['Resources'])
            self.assertEqual(old['Templates'], new['Templates'])
        self.assertNotEqual(before, after)

    def test_unexpected_task_layout_is_refused(self):
        job = fixture()['indiagrants']
        job['TaskGroups'][0]['Tasks'][0]['Config']['image'] = 'other/app:latest'
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.image_update(job, IMAGE)

    def test_dry_run_never_registers_jobs(self):
        nomad = FakeNomad(True)
        before = copy.deepcopy(nomad.jobs)
        deploy_live.deploy(nomad, IMAGE, dry_run=True)
        self.assertEqual(nomad.jobs, before)
        self.assertEqual(nomad.writes, [])

    def test_zero_scraper_capacity_does_not_block_registering_its_definition(self):
        nomad = FakeNomad()
        original = nomad.api
        def api(path, body=None):
            if path == 'job/indiagrants-scrape/plan':
                return {'FailedTGAllocs': {'scrape': {'NodesAvailable': 0}}}
            return original(path, body)
        nomad.api = api
        deploy_live.deploy(nomad, IMAGE, dry_run=True)
        self.assertEqual(nomad.writes, [])

    def test_web_placement_failure_blocks_validation(self):
        nomad = FakeNomad()
        nomad.api = lambda *args: {'FailedTGAllocs': {'web': {'NodesAvailable': 0}}}
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.deploy(nomad, IMAGE, dry_run=True)
        self.assertEqual(nomad.writes, [])

    def test_register_enforces_the_observed_job_index(self):
        nomad = deploy_live.Nomad('http://nomad', 'token')
        job = fixture()['indiagrants']
        current = copy.deepcopy(job)
        current['JobModifyIndex'] = 11
        with patch.object(nomad, 'api', side_effect=[{'EvalID': 'eval', 'JobModifyIndex': 11}, current, {'Status': 'complete'}]) as api:
            nomad.register(job, deploy_live.image_update(job, IMAGE))
            body = api.call_args_list[0].args[1]
            self.assertTrue(body['EnforceIndex'])
            self.assertEqual(body['JobModifyIndex'], 10)

    def test_register_refuses_concurrent_job_changes(self):
        nomad = deploy_live.Nomad('http://nomad', 'token')
        with patch.object(nomad, 'api', side_effect=[{'EvalID': 'eval', 'JobModifyIndex': 11}, {'JobModifyIndex': 12}]):
            with self.assertRaises(deploy_live.DeploymentError):
                nomad.register(fixture()['indiagrants'], fixture()['indiagrants'])

    def test_parent_registration_does_not_require_a_scheduling_evaluation(self):
        nomad = deploy_live.Nomad('http://nomad', 'token')
        for job in [fixture()['indiagrants-schedule-full'], fixture()['indiagrants-scrape']]:
            if job['ID'] == 'indiagrants-scrape':
                job['ParameterizedJob'] = {'Payload': 'forbidden'}
            current = copy.deepcopy(job)
            current['JobModifyIndex'] = 11
            with patch.object(nomad, 'api', side_effect=[{'EvalID': '', 'JobModifyIndex': 11}, current]) as api:
                nomad.register(job, deploy_live.image_update(job, IMAGE))
                self.assertEqual(api.call_count, 2)

    def test_disabled_schedules_stay_disabled(self):
        nomad = FakeNomad()
        deploy_live.deploy(nomad, IMAGE)
        for name in deploy_live.SCHEDULES:
            self.assertFalse(nomad.jobs[name]['Periodic']['Enabled'])
            self.assertEqual(nomad.jobs[name]['Periodic']['Specs'], ['0 4 * * *'])

    def test_health_response_must_come_from_application(self):
        self.request.return_value.__enter__.return_value.read.return_value = b'<html>challenge</html>'
        nomad = FakeNomad()
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.deploy(nomad, IMAGE)
        self.assertEqual([name for name, _ in nomad.writes], ['indiagrants'])
        headers = self.request.call_args.args[1]
        self.assertTrue(headers['User-Agent'].startswith('IndiaGrants-Deployment/'))

    def test_retry_same_image_does_not_redeploy_web(self):
        nomad = FakeNomad()
        nomad.jobs['indiagrants'] = deploy_live.image_update(nomad.jobs['indiagrants'], IMAGE)
        deploy_live.deploy(nomad, IMAGE)
        self.assertNotIn('indiagrants', [name for name, _ in nomad.writes])

    def test_enabled_schedules_pause_before_web_and_resume_last(self):
        nomad = FakeNomad(True)
        deploy_live.deploy(nomad, IMAGE)
        self.assertEqual([name for name, _ in nomad.writes[:3]], [*deploy_live.SCHEDULES, 'indiagrants'])
        for name in deploy_live.SCHEDULES:
            self.assertTrue(nomad.jobs[name]['Periodic']['Enabled'])
            self.assertNotIn(deploy_live.RESUME, nomad.jobs[name]['Meta'])
            self.assertEqual(nomad.jobs[name]['Periodic']['Specs'], ['0 4 * * *'])

    def test_busy_scraper_prevents_any_changes(self):
        nomad = FakeNomad(True)
        nomad.busy_on_check = 1
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.deploy(nomad, IMAGE)
        self.assertEqual(nomad.writes, [])

    def test_scraper_starting_during_pause_restores_schedule_state(self):
        nomad = FakeNomad(True)
        nomad.busy_on_check = 2
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.deploy(nomad, IMAGE)
        self.assertNotIn('indiagrants', [name for name, _ in nomad.writes])
        for name in deploy_live.SCHEDULES:
            self.assertTrue(nomad.jobs[name]['Periodic']['Enabled'])

    def test_failed_web_leaves_schedules_paused_and_workers_unchanged(self):
        nomad = FakeNomad(True)
        before = copy.deepcopy(nomad.jobs['indiagrants-scrape'])
        nomad.web_failed = True
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.deploy(nomad, IMAGE)
        self.assertEqual(nomad.jobs['indiagrants-scrape'], before)
        for name in deploy_live.SCHEDULES:
            self.assertFalse(nomad.jobs[name]['Periodic']['Enabled'])
            self.assertEqual(nomad.jobs[name]['Meta'][deploy_live.RESUME], 'true')

    def test_retry_restores_remembered_enabled_schedules(self):
        nomad = FakeNomad()
        for name in deploy_live.SCHEDULES:
            nomad.jobs[name]['Meta'][deploy_live.RESUME] = 'true'
        deploy_live.deploy(nomad, IMAGE)
        self.assertTrue(all(nomad.jobs[name]['Periodic']['Enabled'] for name in deploy_live.SCHEDULES))

    def test_aborted_retry_does_not_resume_previously_failed_deployment(self):
        nomad = FakeNomad()
        for name in deploy_live.SCHEDULES:
            nomad.jobs[name]['Meta'][deploy_live.RESUME] = 'true'
        nomad.busy_on_check = 2
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.deploy(nomad, IMAGE)
        self.assertTrue(all(not nomad.jobs[name]['Periodic']['Enabled'] for name in deploy_live.SCHEDULES))

    def test_invalid_version_is_rejected_before_network_access(self):
        for version in ['latest', 'v1.2.3; echo bad', '../v1', 'v1.2.3\n']:
            with self.assertRaises(deploy_live.DeploymentError):
                deploy_live.successful_build(version, 'token')
        self.request.assert_not_called()

    def test_build_must_match_tag_commit_and_success(self):
        def response(data):
            return io.BytesIO(json.dumps(data).encode())
        self.request.side_effect = [response({'commit': {'sha': 'abc'}}), response({'workflow_runs': [
            {'id': 1, 'head_sha': 'abc', 'event': 'push', 'path': 'build.yml@refs/tags/v0.1.0',
             'status': 'completed', 'conclusion': 'failure'},
        ]})]
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.successful_build('v0.1.0', 'token')

    def test_build_for_another_tag_is_not_accepted(self):
        self.request.side_effect = [io.BytesIO(b'{"commit":{"sha":"abc"}}'), io.BytesIO(json.dumps({'workflow_runs': [
            {'id': 1, 'head_sha': 'abc', 'event': 'push', 'path': 'build.yml@refs/tags/v0.2.0',
             'status': 'completed', 'conclusion': 'success'},
        ]}).encode())]
        with self.assertRaises(deploy_live.DeploymentError):
            deploy_live.successful_build('v0.1.0', 'token')


if __name__ == '__main__':
    unittest.main()
