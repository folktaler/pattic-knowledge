#!/usr/bin/env python3
"""Deploy a published release by updating images in existing Nomad jobs."""
import argparse
import base64
import copy
import hashlib
import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen


GITEA = 'https://git.samagata.org'
REPOSITORY = 'mosaic/india-grants'
IMAGE = 'git.samagata.org/' + REPOSITORY
TASKS = {
    'indiagrants': {'migrate', 'web', 'exchange-rates'},
    'indiagrants-scrape': {'scrape'},
    'indiagrants-schedule-full': {'dispatch'},
    'indiagrants-schedule-partial': {'dispatch'},
}
SCHEDULES = tuple(name for name in TASKS if '-schedule-' in name)
RESUME = 'ci_deploy_resume_enabled'


class DeploymentError(Exception):
    pass


def request(url, headers, body=None, method=None):
    req = Request(url, headers=headers,
                  data=None if body is None else json.dumps(body).encode(), method=method)
    try:
        return urlopen(req, timeout=30)
    except HTTPError as exc:
        # Never include response bodies, headers, or credentials in CI logs.
        raise DeploymentError(f'{req.get_method()} {urlparse(url).path}: HTTP {exc.code}') from None
    except URLError as exc:
        raise DeploymentError(f'Cannot reach {urlparse(url).hostname}: {exc.reason}') from None


def successful_build(version, token):
    if not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?', version):
        raise DeploymentError('Use a release tag such as v0.2.0 or v0.2.0-rc.1.')
    headers = {'Authorization': 'token ' + token}
    base = GITEA + '/api/v1/repos/' + REPOSITORY
    with request(base + '/tags/' + quote(version, safe=''), headers) as response:
        commit = json.load(response)['commit']['sha']
    page = 1
    while True:
        query = urlencode({'event': 'push', 'head_sha': commit, 'limit': 50, 'page': page})
        with request(base + '/actions/workflows/build.yml/runs?' + query, headers) as response:
            runs = json.load(response)['workflow_runs']
        for run in runs:
            if (run.get('head_sha') == commit and run.get('event') == 'push'
                    and run.get('path') in (f'build.yml@refs/tags/{version}',
                                             f'.gitea/workflows/build.yml@refs/tags/{version}')):
                if run.get('status') != 'completed' or run.get('conclusion') != 'success':
                    raise DeploymentError('The latest build for this tag has not succeeded.')
                return commit, run['id']
        if len(runs) < 50:
            raise DeploymentError('No successful tag build was found for this version and commit.')
        page += 1


def image_digest(version, username, password):
    basic = 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()
    url = GITEA + '/v2/' + REPOSITORY + '/manifests/' + quote(version, safe='')
    headers = {'Authorization': basic, 'Accept': ', '.join([
        'application/vnd.oci.image.index.v1+json',
        'application/vnd.oci.image.manifest.v1+json',
        'application/vnd.docker.distribution.manifest.list.v2+json',
        'application/vnd.docker.distribution.manifest.v2+json',
    ])}
    try:
        response = urlopen(Request(url, headers=headers), timeout=30)
    except HTTPError as exc:
        if exc.code != 401:
            raise DeploymentError(f'Registry manifest lookup failed: HTTP {exc.code}') from None
        challenge = exc.headers.get('WWW-Authenticate', '')
        values = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        realm = values.get('realm', '')
        if not challenge.lower().startswith('bearer ') or urlparse(realm).netloc != 'git.samagata.org' or urlparse(realm).scheme != 'https':
            raise DeploymentError('Unexpected registry authentication endpoint.') from None
        query = urlencode({'service': values.get('service', 'container_registry'),
                           'scope': 'repository:' + REPOSITORY + ':pull'})
        with request(realm + '?' + query, {'Authorization': basic}) as response:
            data = json.load(response)
        headers['Authorization'] = 'Bearer ' + (data.get('token') or data['access_token'])
        response = request(url, headers)
    with response:
        digest = response.headers.get('Docker-Content-Digest', '')
        actual = 'sha256:' + hashlib.sha256(response.read()).hexdigest()
    if digest != actual:
        raise DeploymentError('Registry manifest digest did not match its contents.')
    return IMAGE + '@' + digest


def image_update(job, image):
    updated = copy.deepcopy(job)
    expected = TASKS[job['ID']]
    found = set()
    for group in updated['TaskGroups']:
        for task in group['Tasks']:
            current = task.get('Config', {}).get('image', '')
            ours = current.startswith(IMAGE + ':') or current.startswith(IMAGE + '@')
            if task['Name'] in expected:
                if not ours or task['Name'] in found:
                    raise DeploymentError(f'Unexpected image/task layout in {job["ID"]}.')
                task['Config']['image'] = image
                found.add(task['Name'])
            elif ours:
                raise DeploymentError(f'Unrecognised application task in {job["ID"]}.')
    if found != expected or job.get('Namespace') != 'mosaic' or job.get('Stop'):
        raise DeploymentError(f'Unexpected or stopped job: {job["ID"]}.')
    return updated


class Nomad:
    def __init__(self, address, token):
        self.address = address.rstrip('/')
        self.headers = {'X-Nomad-Token': token, 'Content-Type': 'application/json'}

    def api(self, path, body=None):
        separator = '&' if '?' in path else '?'
        with request(self.address + '/v1/' + path + separator + 'namespace=mosaic&consistent=',
                     self.headers, body) as response:
            return json.load(response)

    def job(self, name):
        return self.api('job/' + quote(name, safe=''))

    def register(self, before, after):
        result = self.api('job/' + before['ID'], {
            'Job': after, 'EnforceIndex': True, 'JobModifyIndex': before['JobModifyIndex'],
        })
        current = self.job(before['ID'])
        if current['JobModifyIndex'] != result['JobModifyIndex']:
            raise DeploymentError('Job changed concurrently; inspect Nomad before retrying.')
        # Parent definitions are registered without scheduling an allocation/evaluation.
        if not result.get('EvalID'):
            if after.get('Periodic') or after.get('ParameterizedJob'):
                return current, result
            raise DeploymentError('Nomad did not return a web evaluation.')
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            evaluation = self.api('evaluation/' + result['EvalID'])
            if evaluation['Status'] == 'complete':
                break
            if evaluation['Status'] in ('failed', 'cancelled', 'blocked'):
                raise DeploymentError('Job evaluation failed or could not place the allocation.')
            time.sleep(2)
        else:
            raise DeploymentError('Timed out waiting for job evaluation.')
        return current, result

    def ensure_idle(self):
        jobs = self.api('jobs?prefix=indiagrants')
        for job in jobs:
            if any(job['ID'].startswith(name + '/') for name in TASKS if name != 'indiagrants'):
                if job['Status'] in ('pending', 'running'):
                    raise DeploymentError('A scraper or queue check is active. Let it finish, then retry.')
        for name in TASKS:
            evaluations = self.api('job/' + name + '/evaluations')
            if any(e['Status'] in ('pending', 'blocked') for e in evaluations):
                raise DeploymentError(f'{name} has an outstanding evaluation. Retry when idle.')
        deployment = self.api('job/indiagrants/deployment')
        if deployment and deployment['Status'] in ('running', 'pending', 'paused', 'initializing'):
            raise DeploymentError('A web deployment is already in progress.')

    def wait_web(self, job, registration, timeout=900):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            evaluation = self.api('evaluation/' + registration['EvalID'])
            if evaluation['Status'] in ('failed', 'cancelled', 'blocked'):
                raise DeploymentError('Web evaluation failed or could not place the allocation.')
            deployment = self.api('job/indiagrants/deployment')
            if deployment and deployment.get('JobVersion') == job['Version']:
                status = deployment['Status']
                if status == 'successful':
                    return
                if status in ('failed', 'cancelled', 'blocked'):
                    raise DeploymentError('Web deployment failed; inspect its migrations and allocation logs.')
            time.sleep(5)
        raise DeploymentError('Timed out waiting for the web deployment to become healthy.')


def deploy(nomad, image, dry_run=False):
    jobs = {name: nomad.job(name) for name in TASKS}
    planned = {name: image_update(job, image) for name, job in jobs.items()}
    nomad.ensure_idle()
    for name in SCHEDULES:
        if not isinstance((jobs[name].get('Periodic') or {}).get('Enabled'), bool):
            raise DeploymentError('Missing periodic schedule configuration.')
    if dry_run:
        for name, job in planned.items():
            result = nomad.api('job/' + name + '/plan', {'Job': job, 'Diff': True})
            # The parameterized scraper intentionally has no nodes while its pool is at zero.
            # Registering batch/periodic definitions does not run or place their children.
            if name == 'indiagrants' and result.get('FailedTGAllocs'):
                raise DeploymentError(f'Nomad could not place the planned job: {name}.')
            enabled = (job.get('Periodic') or {}).get('Enabled', 'n/a')
            print(f'Validated {name}; schedule enabled: {enabled}', flush=True)
        print('Validation only: no jobs or schedules changed.', flush=True)
        return

    paused = []
    original_schedules = {name: copy.deepcopy(jobs[name]) for name in SCHEDULES}
    web_submitted = False
    try:
        for name in SCHEDULES:
            job = jobs[name]
            resume = job['Periodic']['Enabled'] or (job.get('Meta') or {}).get(RESUME) == 'true'
            if resume:
                after = copy.deepcopy(job)
                after['Periodic']['Enabled'] = False
                after['Meta'] = dict(after.get('Meta') or {}, **{RESUME: 'true'})
                jobs[name], _ = nomad.register(job, after)
                paused.append(name)
                print(f'Paused {name}; will restore enabled state after success.', flush=True)
        nomad.ensure_idle()
        before = jobs['indiagrants']
        after = image_update(before, image)
        if after != before:
            # A timed-out write may still have reached Nomad. Keep schedules paused.
            web_submitted = True
            current, result = nomad.register(before, after)
            nomad.wait_web(current, result)
        else:
            current = nomad.api('job/indiagrants/deployment')
            if not current or current['Status'] != 'successful':
                raise DeploymentError('The selected web image is already registered but is not healthy.')
        # Cloudflare's browser-integrity check rejects urllib's default user agent.
        health_headers = {'User-Agent': 'IndiaGrants-Deployment/1.0 (+https://indiagrants.org)',
                          'Accept': 'text/plain'}
        with request('https://indiagrants.org/health/', health_headers) as response:
            if response.status != 200 or response.read().strip() != b'ok':
                raise DeploymentError('Public web health check failed.')
        print('Web deployment is healthy.', flush=True)
        # Any subsequent failure also requires an explicit retry; never undo migrations.
        web_submitted = True
        for name in ('indiagrants-scrape', *SCHEDULES):
            before = jobs[name]
            after = image_update(before, image)
            if after != before:
                jobs[name], _ = nomad.register(before, after)
        for name in paused:
            before = jobs[name]
            after = copy.deepcopy(before)
            after['Periodic']['Enabled'] = True
            after['Meta'].pop(RESUME)
            jobs[name], _ = nomad.register(before, after)
        print('All four job definitions use the selected image; schedule state preserved.', flush=True)
    except Exception:
        if not web_submitted:
            for name in paused:
                before = jobs[name]
                after = original_schedules[name]
                nomad.register(before, after)
        else:
            print('Deployment incomplete. Schedules not yet resumed remain paused. '
                  'Inspect Nomad; retry the deployment after fixing the error. '
                  'Database migrations are not automatically rolled back.', file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    try:
        commit, build = successful_build(args.version, os.environ['GITEA_TOKEN'])
        image = image_digest(args.version, os.environ['REGISTRY_USER'], os.environ['REGISTRY_TOKEN'])
        print(f'Release {args.version}; commit {commit}; successful build {build}; image {image}', flush=True)
        deploy(Nomad(os.environ['NOMAD_ADDR'], os.environ['NOMAD_TOKEN']), image, args.dry_run)
    except (DeploymentError, KeyError, URLError) as exc:
        print(f'Deploy failed: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
