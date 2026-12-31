"""India Grants settings plus the PATTIC app. Use with DJANGO_SETTINGS_MODULE=pattic.settings."""
import os

from grants.settings import *  # noqa: F403

INSTALLED_APPS = ['pattic', *INSTALLED_APPS, 'django.contrib.sitemaps', 'wagtail.contrib.forms']  # noqa: F405
ROOT_URLCONF = 'pattic.urls'
WAGTAIL_SITE_NAME = 'PATTIC'  # The name on the admin's home page.
MIDDLEWARE = ['pattic.middleware.PublicHost', *MIDDLEWARE]  # noqa: F405

# The official host of the site once it is launched, eg: pattic.org. While it is empty, addresses name the host that was asked for.
PATTIC_PUBLIC_HOST = os.getenv('PATTIC_PUBLIC_HOST', '')
if PATTIC_PUBLIC_HOST:
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, PATTIC_PUBLIC_HOST]  # noqa: F405
    CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, f'https://{PATTIC_PUBLIC_HOST}']  # noqa: F405
# "on" opens the official host to search engines: /robots.txt answers, and deploy.sh changes the Caddy file so that what the Worker asks for
# goes without the noindex header. The test address keeps it. It has no effect without the official host.
PATTIC_INDEXING = bool(PATTIC_PUBLIC_HOST) and os.getenv('PATTIC_INDEXING', '') == 'on'

# Where the source of this deployment can be downloaded. The AGPL asks for it once a changed version is public. The
# footer of every page and the "API & MCP" page link to it, and show nothing while it is empty.
PATTIC_SOURCE_URL = os.getenv('PATTIC_SOURCE_URL', '')

# typst-service, which lays out a record as a PDF (pattic.pdf). Record pages show "Download PDF" once the key is set.
PATTIC_TYPST_URL = os.getenv('PATTIC_TYPST_URL', 'https://typst.folktaler.com').rstrip('/')
PATTIC_TYPST_KEY = os.getenv('PATTIC_TYPST_KEY', '')

# Bhashini, which translates the records for their PDFs. Only the command translate_records asks it (pattic.translation).
PATTIC_BHASHINI_URL = os.getenv('PATTIC_BHASHINI_URL', 'https://dhruva-api.bhashini.gov.in/services/inference/pipeline')
PATTIC_BHASHINI_SERVICE = os.getenv('PATTIC_BHASHINI_SERVICE', 'ai4bharat/indictrans-v2-all-gpu--t4')
PATTIC_BHASHINI_KEY = os.getenv('PATTIC_BHASHINI_KEY', '')

# Cloudflare Turnstile, for the newsletter box on the home page (pattic.newsletter) and the form at /ask/ (pattic.ask). Without both keys
# the home page links to pattic.org's own sign-up instead, and /ask/ shows PATTIC's Tally form. The widget has to list this site's host.
PATTIC_TURNSTILE_SITE_KEY = os.getenv('PATTIC_TURNSTILE_SITE_KEY', '')
PATTIC_TURNSTILE_SECRET_KEY = os.getenv('PATTIC_TURNSTILE_SECRET_KEY', '')

# The site or sites in Plausible that count the visits, eg: pattic.org. While it is empty no page has the script and nothing is counted.
PATTIC_PLAUSIBLE_DOMAIN = os.getenv('PATTIC_PLAUSIBLE_DOMAIN', '')

# PDFs are kept apart from the default cache, whose 300 rows also hold the home page. A PDF is 20 to 60 KB. The table is
# made by createcachetable, which docker/start.sh and docker/init.sh run.
CACHES = {**CACHES, 'pdf': {**CACHES['default'], 'LOCATION': 'pattic_pdf_cache', 'OPTIONS': {'MAX_ENTRIES': 5000}}}  # noqa: F405

# Django writes errors to the console only when DEBUG is on. This puts a live site's errors in its container log.
if not DEBUG:  # noqa: F405
    LOGGING = {'version': 1, 'disable_existing_loggers': False, 'handlers': {'console': {'class': 'logging.StreamHandler'}},
               'root': {'handlers': ['console'], 'level': 'WARNING'}}

# Read-only source APIs (pattic.sources).
DISCOURSE_SITE = os.getenv('DISCOURSE_SITE', '')
DISCOURSE_API_KEY = os.getenv('DISCOURSE_API_KEY', '')
BOOKSTACK_URL = os.getenv('BOOKSTACK_URL', '')
BOOKSTACK_TOKEN_ID = os.getenv('BOOKSTACK_TOKEN_ID', '')
BOOKSTACK_TOKEN_SECRET = os.getenv('BOOKSTACK_TOKEN_SECRET', '')
GHOST_URL = os.getenv('GHOST_URL', '')
GHOST_ADMIN_API_KEY = os.getenv('GHOST_ADMIN_API_KEY', '')
JOBS_URL = os.getenv('JOBS_URL', 'https://aikyamjobs.org')  # Public, no key.

# LLM step (pattic.extract).
ANTHROPIC_API_KEY = os.getenv('ANTHROPIC_API_KEY', '')
PATTIC_CLASSIFY_MODEL = os.getenv('PATTIC_CLASSIFY_MODEL', 'claude-haiku-5-5')
PATTIC_EXTRACT_MODEL = os.getenv('PATTIC_EXTRACT_MODEL', 'claude-sonnet-5-6')
