"""Small, structured run observations and conservative adapter health rules."""
import urllib.error
from collections import defaultdict
from datetime import timedelta
from statistics import median

from django.utils import timezone

# Independent checks must be separated in time; request retries are not checks.
RECHECK_INTERVAL = timedelta(hours=12)
STALE_AFTER = timedelta(days=10)  # Weekly runs plus a three-day grace period.
COMPLETED = ('success', 'partial', 'failed')
ACTIONS = {
    'input_budget': 'Narrow the content selector or review the adapter’s input budget.',
    'tls_error': 'Check the source’s TLS certificate; an expired certificate needs a source-side fix.',
    'unknown_failure': 'Inspect the historical job log; the cause could not be reconstructed reliably.',
    'http_error': 'Inspect the job log to identify which endpoint returned the HTTP error.',
    'selector_missing': 'Inspect the source page and update the adapter selectors.',
    'document_missing': 'Find the replacement official URL, or remove the retired programme.',
    'access_blocked': 'Check source access and browser rendering; repeated retries may not help.',
    'network': 'Source unavailable. Retry later; persistent outages need a source review.',
    'empty_text': 'Inspect the document and parser; no usable text was extracted.',
    'discovery_drop': 'Check listing filters and pagination against the source page.',
    'text_drop': 'Check whether source documents or parsing have changed.',
    'pagination_limit': 'Check whether the configured page limit is omitting calls.',
    'optional_document': 'Check the optional attachment if important details are missing.',
}


class SourceError(ValueError):
    def __init__(self, reason, message, url='', stage='discovery'):
        super().__init__(message)
        self.reason, self.url, self.stage = reason, url, stage


def event(error, stage, url='', call=''):
    from .adapters.browser import SourceBlocked
    reason = getattr(error, 'reason', None) if isinstance(error, SourceError) else None
    if not reason:
        if isinstance(error, urllib.error.HTTPError):
            reason = ('document_missing' if error.code in (404, 410) else
                      'network' if error.code == 429 or error.code >= 500 else 'access_blocked')
            url = error.url
        elif isinstance(error, SourceBlocked):
            reason = 'access_blocked'
        elif isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError)):
            reason = 'network'
        else:
            reason = f'{stage}_failed'
    return {'stage': getattr(error, 'stage', stage), 'reason': reason,
            'url': getattr(error, 'url', '') or url, 'call': call, 'message': str(error)[:1000],
            'retryable': reason == 'network' and stage in ('discovery', 'fetch', 'prepare')}


def observe(job, error, stage, url='', call='', warning=False):
    item = event(error, stage, url, call)
    job.health.setdefault('warnings' if warning else 'errors', []).append(item)


def source_issues(job, *, warnings=True):
    """Extraction, evidence and editorial outcomes are not adapter failures."""
    if not job.health and job.status in ('failed', 'partial'):
        return [{'stage': 'unknown', 'reason': 'unknown_failure', 'url': '', 'call': '',
                 'message': 'This historical job has no structured diagnostics. Inspect its log.'}]
    events = job.health.get('errors', []) + (job.health.get('warnings', []) if warnings else [])
    return [dict(e) for e in events
            if e['stage'] in ('discovery', 'fetch', 'parse', 'prepare', 'unknown')
            and e['reason'] not in ('evidence_rejected', 'editorial')]


def source_checked(job):
    return job.status == 'success' or job.health.get('discovery_ok') or bool(source_issues(job))


def source_healthy(job):
    return source_checked(job) and not source_issues(job)


def finish(job, documents):
    """Compare only completed discovery/parse measurements with known-good live runs."""
    from .models import Job
    job.health['documents'] = len(documents)
    job.health['text_chars'] = sum(len(doc.text) for doc in documents)
    if job.llm_only or not job.health.get('discovery_ok'):
        return
    previous = list(Job.objects.filter(adapter=job.adapter, llm_only=False, status='success',
                                        health__discovery_ok=True, health__warnings__isnull=True, health__origin__isnull=True).exclude(pk=job.pk)
                    .order_by('-finished_at', '-pk')[:5])
    if len(previous) < 3:
        return
    for field, value, reason in [('found', job.found, 'discovery_drop'),
                                  ('text_chars', job.health['text_chars'], 'text_drop')]:
        if field == 'text_chars' and job.health.get('errors'):
            continue
        baseline = median([row.found if field == 'found' else row.health.get(field, 0) for row in previous])
        minimum = 5 if field == 'found' else 1000
        if baseline >= minimum and value < baseline * .3:
            observe(job, SourceError(reason, f'{value:,} now; recent healthy median {baseline:,.0f}.',
                                      stage='discovery' if field == 'found' else 'parse'), 'discovery', warning=True)


def adapter_rows(now=None):
    from .adapters import ADAPTERS
    from .models import Job, PipelineSettings
    now = now or timezone.now()
    enabled = set(PipelineSettings.load().adapters) & ADAPTERS.keys()
    histories = defaultdict(list)
    # Health history is small JSON, not document bodies or job logs.
    for job in Job.objects.filter(adapter__in=enabled).defer('log').order_by('-started_at', '-pk'):
        histories[job.adapter].append(job)
    rows = []
    for key in enabled:
        history = histories[key]
        live = [j for j in history if not j.llm_only and j.status in COMPLETED and source_checked(j)]
        latest = live[0] if live else None
        success = next((j for j in live if source_healthy(j)), None)
        discovery = next((j for j in live if j.health.get('discovery_ok')), None)
        recent = [j for j in live if j.finished_at and j.finished_at >= now - timedelta(days=30)]
        issues = []
        if latest:
            issues = source_issues(latest)
        seen = set()
        reasons = []
        for issue in issues:
            identity = (issue['stage'], issue['reason'], issue['url'] or issue['call'])
            if identity in seen:
                continue
            seen.add(identity)
            matches, first, last_counted = 1, latest.started_at, latest.started_at
            for older in live[1:]:
                old = source_issues(older)
                if not any((e['stage'], e['reason'], e['url'] or e['call']) == identity for e in old):
                    break
                first = older.started_at
                if last_counted - older.started_at >= RECHECK_INTERVAL:
                    matches += 1
                    last_counted = older.started_at
            issue.update(checks=matches, since=first, action=ACTIONS.get(issue['reason'],
                         'Inspect the job log and fix the failing pipeline stage.'))
            reasons.append(issue)
        repeated = any(e['checks'] >= 2 for e in reasons)
        stale = bool(latest and (not latest.finished_at or now - latest.finished_at > STALE_AFTER))
        failed = bool(latest and not source_healthy(latest))
        state = ('Unverified' if not latest else 'Needs attention' if repeated else
                 'Overdue' if stale else 'Watching' if reasons or failed else 'Healthy')
        active = next((j for j in history if j.status in ('queued', 'running')), None)
        rows.append({'key': key, 'name': ADAPTERS[key].organization['name'],
                     'source_url': ADAPTERS[key].organization.get('url', '') or ADAPTERS[key].base_url,
                     'state': state, 'unhealthy': state != 'Healthy', 'reasons': reasons,
                     'latest': latest, 'success': success, 'discovery': discovery, 'active': active,
                     'runs': len(recent), 'failures': sum(not source_healthy(j) for j in recent),
                     'llm': next((j for j in history if j.llm_only and j.status in COMPLETED), None),
                     'stale': stale,
                     'source_failed': len({e['call'] or e['url'] for e in source_issues(latest, warnings=False)}) if latest else 0,
                     'review_count': len({e['call'] or e['url'] for e in latest.health.get('errors', [])
                                          if e['reason'] in ('evidence_rejected', 'editorial')}) if latest else 0})
    priority = {'Needs attention': 0, 'Overdue': 1, 'Watching': 2, 'Unverified': 3, 'Healthy': 4}
    return sorted(rows, key=lambda r: (priority[r['state']], r['name']))
