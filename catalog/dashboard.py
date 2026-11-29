"""Operational overview on the native Wagtail home page."""
import math
from datetime import timedelta
from urllib.parse import urlencode

from django.db.models import Count, IntegerField, Min, Q, Sum
from django.db.models.functions import Cast, TruncDate
from django.urls import reverse
from django.utils import timezone
from wagtail.admin.ui.components import Component

from . import choices as c
from .adapters import ADAPTERS
from .models import LLMRequest, Extraction, FetchedDocument, Job, PipelineSettings, Scheme, SourceResource, Suggestion


def listing(model, **filters):
    url = reverse(f'wagtailsnippets_catalog_{model}:list')
    return url + ('?' + urlencode(filters) if filters else '')


def inspect(job_pk):
    return reverse('wagtailsnippets_catalog_job:inspect', args=[job_pk]) if job_pk else ''


def compact(n):
    for size, suffix in ((1e9, 'B'), (1e6, 'M'), (1e3, 'K')):
        if n >= size:
            return f'{n / size:.3g}{suffix}'
    return f'{n:g}'


def token_usage(today, days=90):
    """Daily LLM tokens as a stacked column chart, laid out for an inline SVG (viewBox units)."""
    start = today - timedelta(days=days - 1)
    rows = {row['day']: row for row in Extraction.objects.filter(created_at__date__gte=start, output_tokens__isnull=False)
            .annotate(day=TruncDate('created_at')).values('day')
            .annotate(calls=Count('pk'), input=Sum('input_tokens'), cache_write=Sum('cache_write_tokens'),
                      cache_read=Sum('cache_read_tokens'), output=Sum('output_tokens'))}
    # Legacy extractions retain their usage; new requests are counted at the API
    # boundary, including failed responses and categorization-only requests.
    requests = (LLMRequest.objects.filter(created_at__date__gte=start)
                .exclude(usage={}).annotate(day=TruncDate('created_at')).values('day')
                .annotate(calls=Count('pk'), **{
                    name: Sum(Cast(f'usage__{field}_tokens', IntegerField()))
                    for name, field in [('input', 'input'), ('cache_write', 'cache_write'),
                                        ('cache_read', 'cache_read'), ('output', 'output')]}))
    for request in requests:
        row = rows.setdefault(request['day'], dict.fromkeys(
            ('calls', 'input', 'cache_write', 'cache_read', 'output'), 0))
        for name in ('calls', 'input', 'cache_write', 'cache_read', 'output'):
            row[name] = (row[name] or 0) + (request[name] or 0)
    if not rows:
        return None
    # Cache writes are fresh input that is also cached, so they stack with uncached input.
    series = ('Input', 'Cached input', 'Output')
    stacks = {day: (row['input'] + (row['cache_write'] or 0), row['cache_read'] or 0, row['output']) for day, row in rows.items()}
    width, height, left, top, bottom, gap = 900, 220, 44, 8, 22, 2
    plot, slot = height - top - bottom, (width - left) / days
    bar = min(slot - 2, 24)
    peak = max(1, *map(sum, stacks.values()))
    raw = peak / 4
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    ticks = math.ceil(peak / step)
    scale = plot / (step * ticks)
    columns, labels = [], []
    for i in range(days):
        day = start + timedelta(days=i)
        x = left + i * slot
        if day.day in (1, 15):
            labels.append({'x': round(x + slot / 2, 1), 'text': f'{day.day} {day:%b}'})
        if day not in stacks:
            continue
        segments, base = [], top + plot
        last = max((n for n, v in enumerate(stacks[day]) if v), default=-1)
        for n, value in enumerate(stacks[day]):
            h = value * scale - (gap if n else 0)  # A surface gap separates each segment from the one below.
            y = base - value * scale
            if value and h > 0:
                bx, r = x + (slot - bar) / 2, min(2.5, bar / 2, h) if n == last else 0
                # Rounded data end on the topmost segment only; square at the baseline.
                segments.append({'series': n + 1, 'd': f'M{bx:.1f},{y + h:.1f}V{y + r:.1f}'
                                 f'q0,-{r:.1f} {r:.1f},-{r:.1f}h{bar - 2 * r:.1f}q{r:.1f},0 {r:.1f},{r:.1f}V{y + h:.1f}z'})
            base = y
        row = rows[day]
        columns.append({'x': round(x, 1), 'w': round(slot, 1), 'segments': segments, 'date': day, 'calls': row['calls'],
                        'tip': '|'.join(f'{n + 1}:{label}:{compact(v)}' for n, (label, v) in enumerate(zip(series, stacks[day]))), 'cache_write': row['cache_write'] or 0,
                        'input': row['input'], 'cache_read': row['cache_read'] or 0, 'output': row['output']})
    totals = [sum(s[n] for s in stacks.values()) for n in range(len(series))]
    return {'viewbox': f'0 0 {width} {height}', 'columns': columns, 'labels': labels, 'top': top, 'base': top + plot, 'plot': plot,
            'left': left, 'right': width, 'ticks': [{'y': round(top + plot - n * step * scale, 1), 'text': compact(n * step)} for n in range(ticks + 1)],
            'series': [{'n': n + 1, 'label': label, 'total': compact(totals[n])} for n, label in enumerate(series)],
            'days': days}


class CatalogDashboardPanel(Component):
    name = 'catalog_dashboard'
    template_name = 'catalog/dashboard.html'
    order = 100

    def get_context_data(self, parent_context):
        user = parent_context['request'].user
        now = timezone.now()
        # Minute precision keeps the "since" filter in linked listing URLs readable.
        since = (now - timedelta(days=30)).replace(second=0, microsecond=0)
        week = timezone.localdate(now) + timedelta(days=7)
        groups = {name: [] for name in ('Schemes', 'Editorial review', 'Pipeline')}
        rows, review, tokens = [], [], None

        def tile(group, label, value, note, url='', note_url=''):
            groups[group].append({'label': label, 'value': value, 'note': note, 'url': url, 'note_url': note_url})

        if user.has_perm('catalog.view_scheme'):
            not_closed = Scheme.availability_q('current', now)
            counts = Scheme.objects.aggregate(
                total=Count('pk'), current=Count('pk', filter=not_closed),
                closed=Count('pk', filter=Scheme.availability_q('closed', now)),
                closing=Count('pk', filter=Q(ends_at__date__lte=week) & Scheme.availability_q('open', now)),
                review=Count('pk', filter=not_closed & Q(source_review_required=True)),
                drafts=Count('pk', filter=not_closed & Q(has_unpublished_changes=True)),
                stale=Count('pk', filter=not_closed & (Q(last_verified_at__lt=now - timedelta(days=30)) | Q(last_verified_at__isnull=True))))
            groups['Schemes'].append({'label': 'Schemes', 'blocks': [
                {'label': 'Open', 'value': counts['current'], 'url': listing('scheme', availability='current')},
                {'label': 'Closed', 'value': counts['closed'], 'url': listing('scheme', availability='closed')},
                {'label': 'Total', 'value': counts['total'], 'url': listing('scheme')},
            ], 'note': 'Open includes upcoming schemes. Counts include unpublished schemes.'})
            tile('Schemes', 'Closing in 7 days', counts['closing'], 'Open schemes with upcoming deadlines',
                 listing('scheme', availability='open', ends_at__date__lte=week.isoformat()))
            review += [
                {'label': 'Source changes', 'value': counts['review'],
                 'url': listing('scheme', availability='current', source_review_required='True')},
                {'label': 'Drafts', 'value': counts['drafts'],
                 'url': listing('scheme', availability='current', has_unpublished_changes='True')},
                {'label': 'Verification overdue', 'value': counts['stale'],
                 'url': listing('scheme', availability='current', verification_overdue='True')},
            ]

        if user.has_perm('catalog.view_job'):
            enabled = set(PipelineSettings.load().adapters) & ADAPTERS.keys()
            groups['Pipeline'].append({'label': 'Adapters enabled', 'value': f'{len(enabled)} / {len(ADAPTERS)}',
                             'note': 'Enabled sources / registered adapters',
                             'url': reverse('wagtailsettings:edit', args=['catalog', 'pipelinesettings'])
                             if user.has_perm('catalog.change_pipelinesettings') else ''})
            # A batch is a kind's pending jobs plus those finished since the oldest was queued
            # (a queued job's started_at is its queue time until it runs).
            pending = [c.JobStatus.QUEUED, c.JobStatus.RUNNING]
            progress = []
            pending_in = ','.join(pending)
            for label, llm_only in (('Full pipeline', False), ('LLM only', True)):
                queued_at = Job.objects.filter(llm_only=llm_only, status__in=pending).aggregate(at=Min('started_at'))['at']
                if queued_at:
                    batch = Job.objects.filter(llm_only=llm_only).filter(Q(status__in=pending) | Q(finished_at__gte=queued_at))
                    job = batch.filter(status=c.JobStatus.RUNNING).first()
                    progress.append({'label': label, 'total': batch.count(), 'done': batch.exclude(status__in=pending).count(),
                                     'url': listing('job', llm_only=llm_only, status__in=pending_in),
                                     'total_url': listing('job', llm_only=llm_only, batch_since=queued_at.isoformat()),
                                     'done_url': listing('job', llm_only=llm_only, finished_at__gte=queued_at.isoformat()),
                                     'running': ADAPTERS[job.adapter].organization['name'] if job and job.adapter in ADAPTERS else '',
                                     'running_url': inspect(job and job.pk),
                                     'calls': f'{job.created + job.updated + job.failed} / {job.found} calls' if job and job.found else ''})
            groups['Pipeline'].append({'label': 'Job queue', 'progress': progress, 'url': listing('job', status__in=pending_in),
                                       'note': 'Finished / queued jobs per run.' if progress else 'No jobs queued or running.'})
            completed = [c.JobStatus.SUCCESS, c.JobStatus.PARTIAL, c.JobStatus.FAILED]
            recent = {'finished_at__gte': since.isoformat()}
            stats = {row['adapter']: row for row in Job.objects.filter(finished_at__gte=since, status__in=completed)
                     .values('adapter').annotate(total=Count('pk'), failed=Count('pk', filter=Q(status=c.JobStatus.FAILED)),
                                                partial=Count('pk', filter=Q(status=c.JobStatus.PARTIAL)))}
            successes = {adapter: (pk, at) for adapter, pk, at in Job.objects.filter(status=c.JobStatus.SUCCESS)
                         .order_by('adapter', '-finished_at', '-pk').distinct('adapter').values_list('adapter', 'pk', 'finished_at')}
            latest = {adapter: (pk, status) for adapter, pk, status in Job.objects.order_by('adapter', '-started_at', '-pk')
                      .distinct('adapter').values_list('adapter', 'pk', 'status')}
            for key, adapter in ADAPTERS.items():
                if key not in enabled:
                    continue
                stat = stats.get(key, {'total': 0, 'failed': 0, 'partial': 0})
                latest_pk, last = latest.get(key, (None, ''))
                success_pk, last_success = successes.get(key, (None, None))
                rows.append({'name': adapter.organization['name'], **stat,
                             'rate': round(100 * (stat['failed'] + stat['partial']) / stat['total'], 1) if stat['total'] else None,
                             'last_success': last_success, 'last_success_url': inspect(success_pk),
                             'status': last, 'latest_url': inspect(latest_pk),
                             'status_label': c.JobStatus(last).label if last else 'Never run',
                             'rate_status': 'failed' if stat['failed'] else 'partial' if stat['partial'] else 'success',
                             'url': listing('job', adapter=key),
                             'total_url': listing('job', adapter=key, status__in=','.join(completed), **recent),
                             'failed_url': listing('job', adapter=key, status='failed', **recent),
                             'partial_url': listing('job', adapter=key, status='partial', **recent),
                             'rate_url': listing('job', adapter=key, status__in='failed,partial', **recent)})
            rows.sort(key=lambda row: (-(row['rate'] if row['rate'] is not None else -1), row['name']))
            total = sum(row['total'] for row in stats.values())
            failures = sum(row['failed'] + row['partial'] for row in stats.values())
            tile('Pipeline', 'Unsuccessful jobs · 30 days', failures, f'Failed or partial, out of {total} completed jobs',
                 listing('job', status__in='failed,partial', **recent), listing('job', status__in=','.join(completed), **recent))

        if user.has_perm('catalog.view_extraction'):
            tokens = token_usage(timezone.localdate(now))
        if user.has_perm('catalog.view_scheme'):
            from .review import pending_schemes
            review.append({'label': 'Pending review', 'value': pending_schemes(Scheme.objects.all()).count(),
                           'url': listing('scheme', pending_review='True')})
        if user.has_perm('catalog.view_suggestion'):
            review.append({'label': 'Suggestions', 'value': Suggestion.objects.filter(status=c.SuggestionStatus.NEW).count(),
                           'url': listing('suggestion', status='new')})
        if review:
            groups['Editorial review'].append({'label': 'Awaiting editors', 'blocks': review, 'wide': True,
                                               'note': 'For open and upcoming schemes: source changes to review, unpublished edits and no verification in 30 days. '
                                                       'Plus schemes pending review and new reader suggestions.'})
        cache = []
        for model, label, field in [(SourceResource, 'Cached source responses', 'checked_at'),
                                    (FetchedDocument, 'Parsed documents', 'fetched_at'),
                                    (Extraction, 'Extraction records', 'created_at')]:
            if user.has_perm(f'catalog.view_{model._meta.model_name}'):
                data = model.objects.aggregate(total=Count('pk'), old=Count('pk', filter=Q(**{f'{field}__lt': since})))
                cache.append({'label': label, **data, 'url': listing(model._meta.model_name),
                              'old_url': listing(model._meta.model_name, **{f'{field}__lt': since.isoformat()})})
        return {'groups': [{'heading': heading, 'tiles': tiles} for heading, tiles in groups.items() if tiles], 'adapters': rows, 'cache': cache, 'tokens': tokens,
                'maintenance_url': reverse('wagtailsettings:edit', args=['catalog', 'pipelinesettings']) + '#tab-maintenance'
                if user.has_perm('catalog.change_pipelinesettings') else ''}
