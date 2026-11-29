"""Job server: a temporary DigitalOcean droplet that runs queued jobs against this server's database.

`manage.py jobserver` calls `reconcile()` every few seconds to converge DigitalOcean with the active WorkerRun.
Each droplet is tagged and named after its run, so it is found, adopted or destroyed whatever crashed in between.
The droplet runs `scrape --queued --run <id>`, which heartbeats here and exits when the queue is empty."""
import json
import os
import shlex
import urllib.error
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.utils import timezone

from . import choices as c, cron, jobs
from .adapters import ADAPTERS
from .models import Job, JobServerSettings, PipelineSettings, WorkerRun

S = c.WorkerStatus
API = 'https://api.digitalocean.com/v2'
TAG = 'grants-worker'
CONTROLLER_LOCK = 743813
BOOT_TIMEOUT = timedelta(minutes=20)
HEARTBEAT_TIMEOUT = timedelta(minutes=5)
HEARTBEAT_INTERVAL = 30
# After a failed run, wait before starting another, so a broken setup doesn't churn droplets.
FAILURE_BACKOFF = timedelta(hours=1)


def do(token, method, path, body=None):
    request = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
    except urllib.error.HTTPError as error:
        if method == 'DELETE' and error.code == 404:
            return {}
        detail = error.read().decode(errors='replace')[:300]
        raise RuntimeError(f'DigitalOcean {method} {path.split("?")[0]}: HTTP {error.code} {detail}') from error
    return json.loads(data) if data else {}


def revision():
    """Commit of this server's checkout (deploy.sh checks out a detached HEAD)."""
    git = settings.BASE_DIR / '.git'
    head = (git / 'HEAD').read_text().strip()
    if not head.startswith('ref: '):
        return head
    ref = head.removeprefix('ref: ')
    if (git / ref).exists():
        return (git / ref).read_text().strip()
    return next(line.split()[0] for line in (git / 'packed-refs').read_text().splitlines() if line.endswith(' ' + ref))


def queue_all():
    return sum(jobs.enqueue(key)[1] for key in PipelineSettings.load().adapters if key in ADAPTERS)


def stop():
    """Cancel queued jobs and drain the droplet: running jobs finish, then it is destroyed."""
    with jobs.queue_lock():
        queued = list(Job.objects.filter(status=c.JobStatus.QUEUED))
        for job in queued:
            jobs.cancel(job.pk)
    run = WorkerRun.objects.exclude(status=S.DONE).first()
    if run and run.status in (S.STARTING, S.RUNNING):
        run.advance(S.STOPPING if run.status == S.RUNNING else S.DESTROYING, 'Stopped from the admin.')
    return len(queued)


def check_schedule(config, now):
    """Queue every enabled adapter once if a scheduled minute passed since the last check, even while down."""
    last = config.schedule_checked_at
    if config.enabled and config.schedule and last:
        minute = max(last, now - timedelta(days=1)).replace(second=0, microsecond=0) + timedelta(minutes=1)
        while minute <= now and not cron.matches(config.schedule, timezone.localtime(minute)):
            minute += timedelta(minutes=1)
        if minute <= now:
            print(f'Schedule "{config.schedule}": queued {queue_all()} job(s).', flush=True)
    JobServerSettings.objects.filter(pk=config.pk).update(schedule_checked_at=now)


def user_data(run, config):
    """Cloud-init script: build this server's commit and process the queue against this server's database."""
    db = settings.DATABASES['default']
    env = {'DJANGO_SECRET_KEY': settings.SECRET_KEY, 'SECRETS_KEY': settings.SECRETS_KEY,
           'POSTGRES_HOST': config.db_host, 'POSTGRES_PORT': db['PORT'], 'POSTGRES_DB': db['NAME'],
           'POSTGRES_USER': db['USER'], 'POSTGRES_PASSWORD': db['PASSWORD'], 'PGAPPNAME': run.name}
    auth = shlex.quote(f'http.extraHeader=Authorization: token {os.environ["GITEA_HTTPS_TOKEN"]}')
    return f'''#!/bin/sh
set -eu
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -yq docker.io docker-buildx git
# Containers render untrusted pages; keep them off the metadata service, which serves this script's secrets.
iptables -I DOCKER-USER -d 169.254.169.254 -j DROP
git -c {auth} clone -q {shlex.quote(config.repository)} /srv/grants
git -C /srv/grants checkout -q --detach {shlex.quote(run.revision)}
umask 077
cat > /root/worker.env <<'EOF'
{chr(10).join(f'{key}={value}' for key, value in env.items())}
EOF
docker build -q -f /srv/grants/docker/Dockerfile --target production -t grants /srv/grants
docker run --rm --init --env-file /root/worker.env grants \\
    python manage.py scrape --queued --concurrency {config.concurrency} --run {run.pk}
'''


def reconcile():
    config = JobServerSettings.load()
    now = timezone.now()
    check_schedule(config, now)
    run = WorkerRun.objects.exclude(status=S.DONE).first()
    if (run is None and config.enabled
            and Job.objects.filter(status=c.JobStatus.QUEUED, available_at__lte=now).exists()
            and not WorkerRun.objects.filter(failed=True, finished_at__gt=now - FAILURE_BACKOFF).exists()):
        run = WorkerRun.objects.create(revision=revision())
        run.write('Queued jobs found; starting a droplet.')
    if not config.do_token:
        return

    token = config.do_token
    droplet = None
    for item in do(token, 'GET', f'/droplets?tag_name={TAG}&per_page=200')['droplets']:
        if run and item['name'] == run.name and droplet is None:
            droplet = item
        else:
            do(token, 'DELETE', f'/droplets/{item["id"]}')
            print(f'Destroyed stray droplet {item["name"]} ({item["id"]}).', flush=True)
    if run is None:
        return
    if droplet and not run.ip:
        run.ip = next((n['ip_address'] for n in droplet['networks']['v4'] if n['type'] == 'public'), None)
        WorkerRun.objects.filter(pk=run.pk).update(ip=run.ip)

    age = now - run.created_at
    if run.status == S.STARTING:
        if age > BOOT_TIMEOUT:
            run.advance(S.DESTROYING, 'No heartbeat since creation; destroying.', failed=True)
        elif not config.enabled:
            run.advance(S.DESTROYING, 'Job server disabled; destroying.')
        elif droplet is None:
            body = {'name': run.name, 'region': config.region, 'size': config.size, 'image': 'ubuntu-24-04-x64',
                    'tags': [TAG], 'user_data': user_data(run, config), 'monitoring': True}
            if config.vpc_uuid:
                body['vpc_uuid'] = config.vpc_uuid
            if config.ssh_key:
                body['ssh_keys'] = [config.ssh_key]
            created = do(token, 'POST', '/droplets', body)['droplet']
            run.write(f'Created droplet {created["id"]} ({config.size}, {config.region}).')
    elif run.status in (S.RUNNING, S.STOPPING):
        if now - run.heartbeat_at > HEARTBEAT_TIMEOUT:
            run.advance(S.DESTROYING, 'Heartbeat lost; destroying.', failed=True)
        elif age > timedelta(hours=config.max_hours):
            run.advance(S.DESTROYING, f'Exceeded {config.max_hours} hours; destroying.', failed=True)
        elif run.status == S.RUNNING and not config.enabled:
            run.advance(S.STOPPING, 'Job server disabled; draining.')
        elif run.status == S.RUNNING and run.revision != revision():
            run.advance(S.STOPPING, 'This server was deployed at a new commit; draining.')

    if run.status == S.DESTROYING:
        if droplet:
            do(token, 'DELETE', f'/droplets/{droplet["id"]}')
            return
        # A vanished droplet never closes its connections; end them so its job locks are released now.
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = %s',
                           [run.name])
        jobs.reap_stale()
        run.advance(S.DONE, 'Droplet destroyed.')


def heartbeat(pk, stop, done):
    """Worker side: report liveness and set `stop` once the controller asks the worker to finish."""
    runs = WorkerRun.objects.filter(pk=pk)
    try:
        runs.update(heartbeat_at=timezone.now())
        if (run := runs.get()).status == S.STARTING:
            run.advance(S.RUNNING, 'Worker started.')
        while True:
            runs.update(heartbeat_at=timezone.now())
            if runs.values_list('status', flat=True).get() != S.RUNNING:
                stop.set()
            if done.wait(HEARTBEAT_INTERVAL):
                return
    finally:
        connection.close()


def finish(pk):
    run = WorkerRun.objects.get(pk=pk)
    if run.status in (S.RUNNING, S.STOPPING):
        run.advance(S.DESTROYING, 'Worker finished; destroying.')
