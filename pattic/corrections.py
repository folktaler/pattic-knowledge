"""Readers' corrections to records, as web.corrections takes them for grants and institutions. They land in the same Suggestions inbox,
where the page's address names the record: catalog.Suggestion has links to a scheme and an institution only."""
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from catalog.choices import SuggestionKind
from catalog.models import PipelineSettings, Suggestion
from web.corrections import CorrectionForm, notify

from . import newsletter, public


@require_POST
@never_cache
def submit(request, slug):
    # Any kind: an editor can change it while a reader has the page open.
    item = get_object_or_404(public.items(), slug=slug)
    if not newsletter.site_key():
        raise Http404
    form = CorrectionForm(request.POST)
    # The two messages are India Grants' own.
    if not form.is_valid():
        return JsonResponse({'error': 'Please describe the correction (up to 5,000 characters) '
                                      'and check the email address.'}, status=400)
    # With the secret of this site's widget, not the one in Settings. It logs what Cloudflare says, and nothing of the reader's.
    if newsletter.check(request.POST.get('cf-turnstile-response', '')):
        return JsonResponse({'error': 'Could not verify that you are human. Please try again.'}, status=400)
    suggestion = Suggestion.objects.create(kind=SuggestionKind.CORRECTION, url=request.build_absolute_uri(item.get_absolute_url()),
                                           **form.cleaned_data)
    notify(PipelineSettings.load(request_or_site=request), suggestion, item.title)
    return JsonResponse({'ok': True})
