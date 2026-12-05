"""Reader corrections to grants and institutions, gated by Cloudflare Turnstile and filed in the Suggestions inbox."""
import json
import logging
from urllib.parse import urlencode
from urllib.request import urlopen

from django import forms
from django.conf import settings
from django.core.mail import send_mail
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.text import Truncator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from catalog import choices as c
from catalog.models import Organization, PipelineSettings, Scheme, Suggestion

log = logging.getLogger(__name__)

TURNSTILE_VERIFY_URL = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'
TURNSTILE_FIELD = 'cf-turnstile-response'


class CorrectionForm(forms.Form):
    message = forms.CharField(max_length=5000)
    submitter_email = forms.EmailField(required=False)


def verify_turnstile(config, request):
    """Fails closed: no keys, no token, or no answer from Cloudflare all reject the submission."""
    token = request.POST.get(TURNSTILE_FIELD, '')
    if not config.turnstile_enabled or not token or len(token) > 2048:
        return False
    data = urlencode({'secret': config.turnstile_secret_key, 'response': token}).encode()
    try:
        with urlopen(TURNSTILE_VERIFY_URL, data, timeout=10) as response:
            return json.load(response).get('success') is True
    except (OSError, ValueError):
        return False


def notify(config, suggestion, subject):
    if not config.notification_emails:
        return
    admin_url = settings.WAGTAILADMIN_BASE_URL + reverse('wagtailsnippets_catalog_suggestion:inspect', args=[suggestion.pk])
    body = '\n\n'.join(filter(None, [
        suggestion.message,
        f'Page: {suggestion.url}',
        suggestion.submitter_email and f'From: {suggestion.submitter_email}',
        f'Review: {admin_url}',
    ]))
    try:
        send_mail(f'Correction: {Truncator(" ".join(subject.split())).chars(120)}', body, None, config.notification_emails)
    except Exception:
        log.exception('Could not send the notification for suggestion %s', suggestion.pk)


# Public page name: (visible records, Suggestion field).
TARGETS = {
    'grant': (Scheme.objects.filter(live=True, organization__live=True), 'scheme'),
    'institution': (Organization.objects.filter(live=True), 'organization'),
}


@require_POST
@never_cache
def submit(request, page, slug):
    queryset, field = TARGETS[page]
    target = get_object_or_404(queryset, slug=slug)
    config = PipelineSettings.load(request_or_site=request)
    if not config.turnstile_enabled:
        raise Http404
    form = CorrectionForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'error': 'Please describe the correction (up to 5,000 characters) '
                                      'and check the email address.'}, status=400)
    if not verify_turnstile(config, request):
        return JsonResponse({'error': 'Could not verify that you are human. Please try again.'}, status=400)
    suggestion = Suggestion.objects.create(
        kind=c.SuggestionKind.CORRECTION, **{field: target},
        url=request.build_absolute_uri(target.get_absolute_url() if page == 'grant' else reverse(page, args=[slug])), **form.cleaned_data)
    notify(config, suggestion, target.name)
    return JsonResponse({'ok': True})
