"""The sign-up box on the home page. Cloudflare Turnstile checks the reader, then the Ghost of pattic.org emails them its own
confirmation link, as its own boxes do. No key of Ghost's is needed, and nothing about the reader is kept or logged here."""
import http.client
import json
import logging
import urllib.error
import urllib.request

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from .sources.base import NoRedirect

logger = logging.getLogger(__name__)
GHOST = 'https://pattic.org/members/api'
TURNSTILE = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'
TIMEOUT = 5  # Seconds, for each of the three calls.


def site_key():
    """The public key for the page, or nothing unless both keys are set. The page then links to pattic.org's own sign-up."""
    return settings.PATTIC_TURNSTILE_SITE_KEY if settings.PATTIC_TURNSTILE_SECRET_KEY else ''


def portal():
    """A page that stays Ghost's once this site's home page is pattic.org's. Ghost's windows for members open there."""
    return 'https://pattic.org/topic/newsletters/' if settings.PATTIC_PUBLIC_HOST else ''


def sign_up_page():
    return f'{portal() or "https://pattic.org/"}#/portal/signup'


def call(url, data=None):
    request = urllib.request.Request(url, json.dumps(data).encode() if data else None, {
        'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0 (compatible; newsletter-sign-up/1.0)'})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=TIMEOUT) as response:
        return response.read(100_000).decode()


def check(token):
    """Cloudflare's answer about a reader: '' when all is well, or 'check' or 'failed'. The Ask a question form uses it too."""
    if not token or len(token) > 2048:  # Cloudflare's tokens are no longer than that.
        return 'check'
    try:
        answer = json.loads(call(TURNSTILE, {'secret': settings.PATTIC_TURNSTILE_SECRET_KEY, 'response': token}))
    except (OSError, ValueError, http.client.HTTPException) as error:
        logger.error('Turnstile: %r', error)
        return 'failed'
    if answer.get('success') is not True:
        logger.warning('Turnstile refused a reader: %s', answer.get('error-codes'))
        return 'check'
    return ''


def subscribe(email, token):
    """'sent', or what went wrong: 'email', 'check' (Cloudflare's), 'busy' or 'failed'."""
    try:
        validate_email(email)
    except ValidationError:
        return 'email'
    if wrong := check(token):
        return wrong
    try:
        # Ghost gives this token to anyone, for 5 minutes. A sign-up without a current one is refused.
        call(f'{GHOST}/send-magic-link/', {'email': email, 'emailType': 'subscribe', 'integrityToken': call(f'{GHOST}/integrity-token/')})
    except urllib.error.HTTPError as error:
        with error:
            said = error.read(2000).decode(errors='replace')
        if error.code == 400 and 'Email is not valid' in said:
            return 'email'
        logger.error('Newsletter sign-up: %s answered %s', error.url, error.code)
        # Ghost limits sign-ups by address, and for Ghost all readers here have this server's.
        return 'busy' if error.code == 429 else 'failed'
    except (OSError, ValueError, http.client.HTTPException) as error:
        logger.error('Newsletter sign-up: %r', error)
        return 'failed'
    return 'sent'
