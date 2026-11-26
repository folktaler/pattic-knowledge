"""Operational overview on the native Wagtail home page."""
from datetime import timedelta
from urllib.parse import urlencode

from django.db.models import Count, Max, Min, Q
from django.urls import reverse
from django.utils import timezone
from wagtail.admin.ui.components import Component

from . import choices as c
from .adapters import ADAPTERS
from .models import Extraction, FetchedDocument, Job, PipelineSettings, Scheme, SourceResource, Suggestion


def listing(model, **filters):
    url = reverse(f'wagtailsnippets_catalog_{model}:list')
    return url + ('?' + urlencode(filters) if filters else '')


class CatalogDashboardPanel(Component):
    name = 'catalog_dashboard'
    template_name = 'catalog/dashboard.html'
    order = 100

    def get_context_data(self, parent_context):
        user = parent_context['request'].user
        now = timezone.now()
        since = now - timedelta(days=30)
        groups = {name: [] for name in ('Schemes', 'Editorial review', 'Pipeline')}
        rows, review = [], []

        def tile(group, label, value, note, url=''):
            groups[group].append({'label': label, 'value': value, 'note': note, 'url': url})

        if user.has_perm('catalog.view_scheme'):
            counts = Scheme.objects.aggregate(
                total=Count('pk'), published=Count('pk', filter=Q(live=True)),
                expired=Count('pk', filter=Q(ends_at__lt=now)),
                closing=Count('pk', filter=Q(live=True, ends_at__gte=now, ends_at__lte=now + timedelta(days=7))),
                review=Count('pk', filter=Q(source_review_required=True)),
                drafts=Count('pk', filter=Q(has_unpublished_changes=True)),
                stale=Count('pk', filter=Q(live=True) & (Q(last_verified_at__lt=since) | Q(last_verified_at__isnull=True))))
            groups['Schemes'].append({'label': 'Schemes', 'blocks': [
                {'label': 'Live (published)', 'value': counts['published'], 'url': listing('scheme', live='True')},
                {'label': 'Expired', 'value': counts['expired'], 'url': listing('scheme')},
                {'label': 'Total', 'value': counts['total'], 'url': listing('scheme')},
            ], 'note': 'Published includes expired listings. Expired and total counts include unpublished listings.'})
            tile('Schemes', 'Closing in 7 days', counts['closing'], 'Published schemes with upcoming deadlines', listing('scheme'))
            review += [
                {'label': 'Source changes', 'value': counts['review'], 'url': listing('scheme', source_review_required='True')},
                {'label': 'Drafts', 'value': counts['drafts'], 'url': listing('scheme')},
                {'label': 'Verification overdue', 'value': counts['stale'], 'url': listing('scheme')},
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
            for label, kind in (('Full pipeline', Q(llm_only=False)), ('LLM only', Q(llm_only=True))):
                queued_at = Job.objects.filter(kind, status__in=pending).aggregate(at=Min('started_at'))['at']
                if queued_at:
                    batch = Job.objects.filter(kind).filter(Q(status__in=pending) | Q(finished_at__gte=queued_at))
                    job = batch.filter(status=c.JobStatus.RUNNING).first()
                    progress.append({'label': label, 'total': batch.count(), 'done': batch.exclude(status__in=pending).count(),
                                     'running': ADAPTERS[job.adapter].organization['name'] if job and job.adapter in ADAPTERS else '',
                                     'calls': f'{job.created + job.updated + job.failed} / {job.found} calls' if job and job.found else ''})
            groups['Pipeline'].append({'label': 'Job queue', 'progress': progress, 'url': listing('job'),
                                       'note': 'Finished / queued jobs per run.' if progress else 'No jobs queued or running.'})
            completed = [c.JobStatus.SUCCESS, c.JobStatus.PARTIAL, c.JobStatus.FAILED]
            stats = {row['adapter']: row for row in Job.objects.filter(finished_at__gte=since, status__in=completed)
                     .values('adapter').annotate(total=Count('pk'), failed=Count('pk', filter=Q(status=c.JobStatus.FAILED)),
                                                partial=Count('pk', filter=Q(status=c.JobStatus.PARTIAL)))}
            successes = dict(Job.objects.filter(status=c.JobStatus.SUCCESS).values('adapter')
                             .annotate(last=Max('finished_at')).values_list('adapter', 'last'))
            latest = dict(Job.objects.order_by('adapter', '-started_at', '-pk')
                          .distinct('adapter').values_list('adapter', 'status'))
            for key, adapter in ADAPTERS.items():
                if key not in enabled:
                    continue
                stat = stats.get(key, {'total': 0, 'failed': 0, 'partial': 0})
                last = latest.get(key)
                rows.append({'name': adapter.organization['name'], **stat,
                             'rate': round(100 * (stat['failed'] + stat['partial']) / stat['total'], 1) if stat['total'] else None,
                             'last_success': successes.get(key), 'status': last or '',
                             'status_label': c.JobStatus(last).label if last else 'Never run',
                             'rate_status': 'failed' if stat['failed'] else 'partial' if stat['partial'] else 'success',
                             'url': listing('job', adapter=key)})
            rows.sort(key=lambda row: (-(row['rate'] if row['rate'] is not None else -1), row['name']))
            total = sum(row['total'] for row in stats.values())
            failures = sum(row['failed'] + row['partial'] for row in stats.values())
            tile('Pipeline', 'Unsuccessful jobs · 30 days', failures, f'Failed or partial, out of {total} completed jobs', listing('job'))

        if user.has_perm('catalog.view_extraction'):
            review.append({'label': 'Held evidence', 'value': Extraction.objects.filter(status=c.ExtractionStatus.NEEDS_SOURCE).count(),
                           'url': listing('extraction', status='needs_source')})
        if user.has_perm('catalog.view_suggestion'):
            review.append({'label': 'Suggestions', 'value': Suggestion.objects.filter(status=c.SuggestionStatus.NEW).count(),
                           'url': listing('suggestion', status='new')})
        if review:
            groups['Editorial review'].append({'label': 'Awaiting editors', 'blocks': review, 'wide': True,
                                               'note': 'Source changes to review, unpublished drafts, live schemes unverified for 30 days, '
                                                       'extractions held for evidence and new reader suggestions.'})
        cache = []
        for model, label, field in [(SourceResource, 'Cached source responses', 'checked_at'),
                                    (FetchedDocument, 'Parsed documents', 'fetched_at'),
                                    (Extraction, 'Extraction records', 'created_at')]:
            if user.has_perm(f'catalog.view_{model._meta.model_name}'):
                data = model.objects.aggregate(total=Count('pk'), old=Count('pk', filter=Q(**{f'{field}__lt': since})))
                cache.append({'label': label, **data, 'url': listing(model._meta.model_name)})
        return {'groups': [{'heading': heading, 'tiles': tiles} for heading, tiles in groups.items() if tiles], 'adapters': rows, 'cache': cache,
                'maintenance_url': reverse('wagtailsettings:edit', args=['catalog', 'pipelinesettings']) + '#tab-maintenance'
                if user.has_perm('catalog.change_pipelinesettings') else ''}
