from django.contrib.auth.decorators import permission_required
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST
from wagtail.admin import messages

from . import jobs
from .models import Job


@require_POST
@permission_required('catalog.retry_job', raise_exception=True)
def retry(request, pk):
    original = get_object_or_404(Job, pk=pk)
    try:
        job, created = jobs.enqueue(original.adapter, retry_of=original)
    except ValueError as error:
        messages.error(request, str(error))
        return redirect('wagtailsnippets_catalog_job:list')
    messages.success(request, f'Job #{job.pk} queued.' if created else f'Job #{job.pk} is already queued or running.')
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
