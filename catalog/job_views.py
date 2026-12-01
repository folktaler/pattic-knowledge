from datetime import datetime, time

from django.contrib.auth.decorators import permission_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST
from wagtail.admin import messages

from . import jobs
from .maintenance import HistoryCleanupForm, MaintenanceForm
from .models import Job, PipelineSettings


@require_POST
@permission_required('catalog.retry_job', raise_exception=True)
def retry(request, pk):
    original = get_object_or_404(Job, pk=pk)
    try:
        job, created = jobs.enqueue(original.adapter, retry_of=original)
    except ValueError as error:
        messages.error(request, str(error))
        return redirect('wagtailsnippets_catalog_job:list')
    if job.status == 'running':
        message = f'Job #{job.pk} is already running; no duplicate was queued.'
    else:
        eligible = timezone.localtime(job.available_at).strftime('%d %b %Y %H:%M %Z')
        message = f'Job #{job.pk} {"queued" if created else "already queued"}. Waiting for a scraper; eligible from {eligible}. Queuing does not start a scraper.'
    messages.success(request, message)
    return redirect('wagtailsnippets_catalog_job:inspect', job.pk)


@require_POST
@permission_required('catalog.retry_job', raise_exception=True)
def cancel(request, pk):
    get_object_or_404(Job, pk=pk)
    try:
        jobs.cancel(pk)
        messages.success(request, 'Queued job cancelled.')
    except ValueError as error:
        messages.error(request, str(error))
    return redirect('wagtailsnippets_catalog_job:list')


@require_POST
@permission_required(['catalog.change_pipelinesettings', 'catalog.retry_job'], raise_exception=True)
def maintenance(request):
    form = MaintenanceForm(request.POST, enabled=PipelineSettings.load().adapters)
    if not form.is_valid():
        messages.error(request, 'Select at least one enabled adapter and a valid pipeline action.')
    else:
        try:
            with transaction.atomic():
                queued = [jobs.enqueue(key, llm_only=form.cleaned_data['mode'] == 'llm')
                          for key in form.cleaned_data['adapters']]
            created = sum(created for _, created in queued)
            messages.success(request, f'{created} job(s) queued; {len(queued) - created} already queued or running. New jobs wait for a scraper; queuing does not start one.')
        except ValueError as error:
            messages.error(request, str(error))
    return redirect('wagtailsettings:edit', 'catalog', 'pipelinesettings')


@require_POST
@permission_required(['catalog.change_pipelinesettings', 'catalog.retry_job'], raise_exception=True)
def retry_failed(request):
    count = jobs.retry_failed()
    messages.success(request, f'{count} retry job(s) queued. Waiting for a scraper; queuing does not start one.')
    return redirect('wagtailsettings:edit', 'catalog', 'pipelinesettings')


@require_POST
@permission_required(['catalog.change_pipelinesettings', 'catalog.retry_job'], raise_exception=True)
def queue_pending(request):
    count = jobs.queue_pending()
    messages.success(request, f'{count} pending adapter job(s) queued. Waiting for a scraper; queuing does not start one.')
    return redirect('wagtailsettings:edit', 'catalog', 'pipelinesettings')


@require_POST
@permission_required(['catalog.change_pipelinesettings', 'catalog.delete_job'], raise_exception=True)
def clear_history(request):
    form = HistoryCleanupForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Choose a valid cleanup date, no later than today.')
    else:
        cutoff = timezone.make_aware(datetime.combine(form.cleaned_data['before'], time.min))
        try:
            counts = jobs.clear_history(cutoff)
            messages.success(request, 'Cleared ' + ', '.join(f'{n} {label}' for label, n in counts.items()) + '.')
        except ValueError as error:
            messages.error(request, str(error))
    return redirect('wagtailsettings:edit', 'catalog', 'pipelinesettings')
